"""Per-turn latency log, sensor to screen (objective O3).

One row per Turn command the game receives, following it through:

    t_recv_ns          sensor event arrived on the laptop (keyboard: key press)
    t_applied_ns       main loop handed the Turn to the engine. For the FP2
                       this is after the debounce, so it includes debounce_ms
    t_applied_frame_ns first frame flipped after that: the game has the input
                       and the screen has been redrawn
    t_turn_ns          the engine tick where the snake actually turned
    t_turn_frame_ns    first frame flipped after that tick: the turn is visible

Derived columns (milliseconds):

    sensor_to_command_ms  t_applied - t_recv          (debounce + polling)
    sensor_to_frame_ms    t_applied_frame - t_recv    SYSTEM LATENCY: sensor to
                                                       a redrawn frame that has
                                                       the input. Compare to the
                                                       O3 target (median <= 150,
                                                       p95 <= 250)
    tick_wait_ms          t_turn - t_applied          waiting for the snake's next
                                                       step; set by --speed, not
                                                       by the hardware
    sensor_to_turn_ms     t_turn_frame - t_recv       until the snake visibly turns

outcome: turned, superseded (a later input in the same tick won), rejected
(reversal or same direction, which the engine ignores), not_playing (paused or
between rounds), round_ended (round ended before the next tick), session_end.

Software stamps stop at the frame flip; the projector's own display lag is
on top. Measure that once with 240 fps phone video.

All stamps use input.base.now_ns() (time.monotonic_ns), the same clock as the
FP2 telemetry, so they can be subtracted. Summarize with:

    python -m telemetry.latency_report telemetry/logs/latency_*.csv
"""

import csv
import logging
import pathlib
import time

from engine import EventType
from input.base import now_ns

log = logging.getLogger(__name__)

DEFAULT_DIR = pathlib.Path(__file__).parent / "logs"
HEADER = ("source", "direction", "zone_key", "outcome",
          "t_recv_ns", "t_applied_ns", "t_applied_frame_ns", "t_turn_ns", "t_turn_frame_ns",
          "sensor_to_command_ms", "sensor_to_frame_ms", "tick_wait_ms", "sensor_to_turn_ms")

TERMINAL = ("rejected", "not_playing", "superseded", "round_ended", "session_end")


class _Record:
    def __init__(self, turn, t_applied, outcome):
        self.turn = turn
        self.t_applied = t_applied
        self.outcome = outcome          # None while waiting for the snake to turn
        self.t_applied_frame = None
        self.t_turn = None
        self.t_turn_frame = None

    @property
    def done(self):
        if self.t_applied_frame is None:
            return False
        return self.outcome in TERMINAL or self.t_turn_frame is not None


def _ms(later, earlier):
    if later is None or earlier is None or not earlier:
        return ""
    return f"{(later - earlier) / 1e6:.1f}"


class LatencyLog:
    """Call command() for each Turn, frame() after each display flip.
    Never raises into the game."""

    def __init__(self, game, participant="", directory=None, clock_ns=now_ns):
        self.game = game
        self.participant = participant
        self.clock_ns = clock_ns
        self.directory = pathlib.Path(directory or DEFAULT_DIR)
        self.path = None
        self.rows_written = 0
        self._open = []          # records not yet written
        self._disabled = False
        game.events.subscribe(self._on_turned, EventType.DIRECTION_CHANGED)
        game.events.subscribe(self._on_round_over, EventType.GAME_OVER)

    # --- what main.py calls --------------------------------------------------

    def command(self, turn, accepted, was_playing, t_applied=None):
        """A Turn was handed to the engine; accepted is set_direction's result."""
        if accepted:
            outcome = None
        else:
            outcome = "rejected" if was_playing else "not_playing"
        self._open.append(_Record(turn, t_applied or self.clock_ns(), outcome))

    def frame(self, t_flip=None):
        """A frame was just flipped to the display."""
        t = t_flip or self.clock_ns()
        for r in self._open:
            if r.t_applied_frame is None:
                r.t_applied_frame = t
            if r.t_turn is not None and r.t_turn_frame is None:
                r.t_turn_frame = t
        self._flush()

    def close(self):
        for r in self._open:
            if r.outcome is None and r.t_turn is None:
                r.outcome = "session_end"
        self._flush(force=True)

    # --- engine events -------------------------------------------------------

    def _waiting(self):
        return [r for r in self._open if r.outcome is None and r.t_turn is None]

    def _on_turned(self, event):
        """The snake turned this tick. The latest accepted input for that
        direction caused it; earlier accepted inputs were overridden."""
        t = self.clock_ns()
        waiting = self._waiting()
        winner = next((r for r in reversed(waiting)
                       if r.turn.direction == event.data.get("direction")), None)
        for r in waiting:
            if r is winner:
                r.t_turn, r.outcome = t, "turned"
            else:
                r.outcome = "superseded"

    def _on_round_over(self, event):
        for r in self._waiting():
            r.outcome = "round_ended"

    # --- writing -------------------------------------------------------------

    def _flush(self, force=False):
        ready = [r for r in self._open if force or r.done]
        if not ready:
            return
        self._open = [r for r in self._open if r not in ready]
        self._write([self._row(r) for r in ready])

    def _row(self, r):
        t = r.turn
        if t.zone_key == "autopilot":     # soak test steering, not a person
            source = "autopilot"
        else:
            source = "fp2" if t.zone_key else "keyboard"
        return [source, t.direction.name, t.zone_key, r.outcome,
                t.t_recv_ns or "", r.t_applied, r.t_applied_frame or "", r.t_turn or "",
                r.t_turn_frame or "",
                _ms(r.t_applied, t.t_recv_ns), _ms(r.t_applied_frame, t.t_recv_ns),
                _ms(r.t_turn, r.t_applied), _ms(r.t_turn_frame, t.t_recv_ns)]

    def _write(self, rows):
        if self._disabled:
            return
        try:
            if self.path is None:
                self.directory.mkdir(parents=True, exist_ok=True)
                who = f"{self.participant}_" if self.participant else ""
                self.path = self.directory / f"latency_{who}{time.strftime('%Y%m%d_%H%M%S')}.csv"
                log.info("latency log -> %s", self.path)
            new = not self.path.exists()
            with self.path.open("a", newline="") as handle:
                writer = csv.writer(handle)
                if new:
                    writer.writerow(HEADER)
                writer.writerows(rows)
            self.rows_written += len(rows)
        except OSError:
            log.exception("latency log write failed; disabling it")
            self._disabled = True
