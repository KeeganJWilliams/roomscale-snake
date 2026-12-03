"""Soak test (objective O3: no unhandled failure during a 15-minute run).

The real game runs unattended for `minutes`, steered by an Autopilot that
sends Turn commands through the normal input path, so the engine, renderer
and telemetry are all exercised. Rounds restart automatically after a crash,
and the game is paused and resumed now and then. With the real FP2 attached,
the sensor runs the whole time too.

What counts:
    unhandled exception   the run stops: FAIL, traceback in the summary
    logged errors         errors something caught and logged (a listener that
                          raised, a log file that couldn't be written...): FAIL
    frame stalls          frames slower than STALL_S; reported, not a failure
    memory                traced Python memory sampled each minute, to spot leaks

Results: telemetry/logs/soak_<time>.csv (one row per minute) and
soak_<time>_summary.txt.
"""

import collections
import csv
import logging
import pathlib
import random
import time
import tracemalloc
import traceback

from engine import Direction, EventType, GameState
from input.base import Turn, now_ns

log = logging.getLogger(__name__)

DEFAULT_DIR = pathlib.Path(__file__).resolve().parent.parent / "telemetry" / "logs"
STALL_S = 0.25            # a frame slower than this is a stall
RESTART_DELAY_S = 1.0     # pause on the game-over screen before restarting
PAUSE_EVERY_S = (60, 120) # pause/resume the game at random intervals in this range
PAUSE_FOR_S = 2.0
SAMPLE_EVERY_S = 60.0
AUTOPILOT_KEY = "autopilot"   # Turn.zone_key, so the latency log can tell it apart


class Autopilot:
    """Steers the snake: never into an immediately fatal cell if it can help
    it, prefers the move that leaves the most open space, and leans toward
    food. A little randomness sends it through portals, keys and gates."""

    def __init__(self, game, rng=None, wander=0.15):
        self.game = game
        self.rng = rng or random.Random()
        self.wander = wander
        self._decided_at = None   # (tick, round start) we last decided on

    def poll(self):
        g = self.game
        if g.state is not GameState.PLAYING:
            return []
        key = (g.tick_count, id(g.snake))
        if key == self._decided_at:
            return []
        self._decided_at = key
        choice = self.choose()
        if choice is None or choice is g.snake.direction:
            return []
        return [Turn(choice, t_recv_ns=now_ns(), zone_key=AUTOPILOT_KEY)]

    def choose(self):
        g = self.game
        current = g.snake.direction
        options = [d for d in Direction if d is not current.opposite]
        scored = []
        for d in options:
            cell = self._next_cell(d)
            if self._blocked(cell):
                continue
            space = self._space(cell)
            food = 0
            if g.food is not None:
                food = -(abs(cell[0] - g.food[0]) + abs(cell[1] - g.food[1]))
            scored.append((space, food + self.rng.random() * 3, d))
        if not scored:
            return None   # boxed in: let it crash, which tests restarts
        if self.rng.random() < self.wander:
            safe = [d for space, _, d in scored if space >= len(g.snake)]
            if safe:
                return self.rng.choice(safe)
        scored.sort(key=lambda s: (s[0] >= len(g.snake), s[1], s[0]), reverse=True)
        return scored[0][2]

    def _next_cell(self, d):
        x, y = self.game.snake.head
        cell = (x + d.dx, y + d.dy)
        return self.game._portal_links.get(cell, cell)

    def _blocked(self, cell):
        g = self.game
        if not g.grid.in_bounds(cell) or cell in g.grid.walls or cell in g.locked_gates:
            return True
        return cell in g.snake and cell != g.snake.tail

    def _space(self, start, limit=60):
        """Open cells reachable from start (capped): a cheap dead-end check."""
        seen, queue = {start}, collections.deque([start])
        while queue and len(seen) < limit:
            x, y = queue.popleft()
            for d in Direction:
                n = (x + d.dx, y + d.dy)
                if n not in seen and not self._blocked(n):
                    seen.add(n)
                    queue.append(n)
        return len(seen)

    def close(self):
        pass


class _ErrorCounter(logging.Handler):
    """Counts ERROR records logged anywhere while the soak runs."""

    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.records = []

    def emit(self, record):
        self.records.append(f"{record.name}: {record.getMessage()}")


class SoakTest:
    def __init__(self, game, minutes=15.0, directory=None, clock=time.monotonic, rng=None):
        self.game = game
        self.duration_s = minutes * 60
        self.clock = clock
        self.rng = rng or random.Random()
        self.directory = pathlib.Path(directory or DEFAULT_DIR)
        self.started = clock()
        self.finished = False
        self.crash = None
        self.rounds = 0
        self.player_lost = 0
        self.frames = 0
        self.stalls = 0
        self.worst_frame_s = 0.0
        self.samples = []
        self._minute = self._new_minute()
        self._over_since = None
        self._next_pause = self.started + self.rng.uniform(*PAUSE_EVERY_S)
        self._resume_at = None
        self._errors = _ErrorCounter()
        logging.getLogger().addHandler(self._errors)
        if not tracemalloc.is_tracing():
            tracemalloc.start()
        self._mem_start = tracemalloc.get_traced_memory()[0]
        game.events.subscribe(self._on_start, EventType.GAME_START)
        log.info("soak test: %.0f minutes", minutes)

    # --- progress ------------------------------------------------------------

    @property
    def elapsed_s(self):
        return self.clock() - self.started

    @property
    def errors(self):
        return self._errors.records

    @property
    def passed(self):
        return self.crash is None and not self.errors and self.elapsed_s >= self.duration_s

    def status_line(self):
        m, s = divmod(int(self.elapsed_s), 60)
        tm, ts = divmod(int(self.duration_s), 60)
        mem = tracemalloc.get_traced_memory()[0] / 1e6
        return (f"SOAK {m:02d}:{s:02d} / {tm:02d}:{ts:02d}   rounds {self.rounds}   "
                f"errors {len(self.errors)}   stalls {self.stalls}   mem {mem:.1f} MB")

    # --- called by main.py ---------------------------------------------------

    def player_lost_seen(self):
        """The sensor reported an empty pad; counted, not paused on."""
        self.player_lost += 1

    def frame(self, dt):
        """Once per frame, with the frame time in seconds."""
        if self.finished:
            return
        now = self.clock()
        self.frames += 1
        self._minute["frames"] += 1
        self.worst_frame_s = max(self.worst_frame_s, dt)
        self._minute["worst_ms"] = max(self._minute["worst_ms"], dt * 1000)
        if dt > STALL_S:
            self.stalls += 1
            self._minute["stalls"] += 1
        self._drive_game(now)
        if now - self._minute["t0"] >= SAMPLE_EVERY_S:
            self._sample(now)
        if now - self.started >= self.duration_s:
            self.finish()

    def record_crash(self, exc):
        self.crash = "".join(traceback.format_exception(exc))
        log.error("soak test crashed: %r", exc)
        self.finish()

    def finish(self):
        if self.finished:
            return
        self.finished = True
        if self._minute["frames"]:   # a partial last minute; skip it if empty
            self._sample(self.clock())
        logging.getLogger().removeHandler(self._errors)
        self.write_report()

    # --- driving the game ----------------------------------------------------

    def _drive_game(self, now):
        g = self.game
        if g.state in (GameState.READY, GameState.GAME_OVER):
            if self._over_since is None:
                self._over_since = now
            elif now - self._over_since >= RESTART_DELAY_S:
                self._over_since = None
                g.start()
        elif g.state is GameState.PLAYING and now >= self._next_pause:
            g.pause(reason="soak")
            self._resume_at = now + PAUSE_FOR_S
            self._next_pause = now + self.rng.uniform(*PAUSE_EVERY_S)
        elif g.state is GameState.PAUSED and self._resume_at and now >= self._resume_at:
            self._resume_at = None
            g.resume()

    def _on_start(self, event):
        self.rounds += 1
        self._minute["rounds"] += 1

    # --- reporting -----------------------------------------------------------

    def _new_minute(self, t0=None):
        return {"t0": self.clock() if t0 is None else t0, "frames": 0, "worst_ms": 0.0,
                "stalls": 0, "rounds": 0}

    def _sample(self, now):
        m = self._minute
        span = max(1e-9, now - m["t0"])
        self.samples.append({
            "minute": len(self.samples) + 1,
            "elapsed_s": f"{now - self.started:.0f}",
            "fps": f"{m['frames'] / span:.1f}",
            "worst_frame_ms": f"{m['worst_ms']:.1f}",
            "stalls": m["stalls"],
            "rounds": m["rounds"],
            "errors_total": len(self.errors),
            "mem_mb": f"{tracemalloc.get_traced_memory()[0] / 1e6:.2f}",
        })
        self._minute = self._new_minute(now)

    def summary(self):
        mem_end = tracemalloc.get_traced_memory()[0] if tracemalloc.is_tracing() else 0
        verdict = "PASS" if self.passed else "FAIL"
        lines = [
            f"Soak test: {verdict}",
            f"ran {self.elapsed_s / 60:.1f} of {self.duration_s / 60:.0f} minutes",
            f"rounds {self.rounds}, frames {self.frames}, "
            f"avg fps {self.frames / max(1e-9, self.elapsed_s):.1f}",
            f"frame stalls (> {STALL_S * 1000:.0f} ms): {self.stalls}, "
            f"worst frame {self.worst_frame_s * 1000:.0f} ms",
            f"sensor dropouts (empty pad / offline): {self.player_lost}",
            f"memory: {self._mem_start / 1e6:.1f} MB at start, {mem_end / 1e6:.1f} MB at end",
            f"logged errors: {len(self.errors)}",
        ]
        lines += [f"  {e}" for e in self.errors[:20]]
        if self.crash:
            lines += ["", "UNHANDLED EXCEPTION:", self.crash]
        elif self.elapsed_s < self.duration_s:
            lines.append("stopped early")
        return "\n".join(lines)

    def write_report(self):
        stamp = time.strftime("%Y%m%d_%H%M%S")
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            csv_path = self.directory / f"soak_{stamp}.csv"
            with csv_path.open("w", newline="") as handle:
                fields = ["minute", "elapsed_s", "fps", "worst_frame_ms", "stalls",
                          "rounds", "errors_total", "mem_mb"]
                writer = csv.DictWriter(handle, fieldnames=fields)
                writer.writeheader()
                writer.writerows(self.samples)
            summary_path = self.directory / f"soak_{stamp}_summary.txt"
            summary_path.write_text(self.summary() + "\n")
        except OSError:
            log.exception("could not write the soak report")
            return None
        log.info("soak report -> %s\n%s", summary_path, self.summary())
        return summary_path
