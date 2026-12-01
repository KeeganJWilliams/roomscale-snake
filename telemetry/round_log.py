"""CSV of every round played, for the user study.

One file per session (telemetry/logs/rounds_<participant>_<timestamp>.csv),
one row per round, appended the moment the round ends so a crash loses
nothing. It only listens to engine events, like Ambient: it never changes
the game.

Columns:
    participant, condition   who played, and "full" or "baseline"
    round                    1, 2, 3... within this session
    started_at               wall-clock start, e.g. 2026-11-30T14:05:12
    duration_s               start to end, including pauses
    active_s, paused_s       ...split into playing and paused time
    pauses, player_lost      pauses of any kind / the ones from leaving the pad
    end                      collision:wall, collision:self, collision:gate,
                             collision:boundary, won, or quit
    score, length            food eaten, snake length at the end
    turns                    direction changes the snake actually made
    portals_used, keys_collected, gates_unlocked
    assists                  times the facilitator pressed H ("helped")
    portal_pairs, keys, gate_cells, walls   objects on the board that round
    input, speed             steering source and snake speed
"""

import csv
import datetime
import logging
import pathlib
import time

from engine import EventType

log = logging.getLogger(__name__)

DEFAULT_DIR = pathlib.Path(__file__).parent / "logs"
HEADER = ("participant", "condition", "round", "started_at", "duration_s", "active_s",
          "paused_s", "pauses", "player_lost", "end", "score", "length", "turns",
          "portals_used", "keys_collected", "gates_unlocked", "assists",
          "portal_pairs", "keys", "gate_cells", "walls", "input", "speed")

COUNTED = {
    EventType.DIRECTION_CHANGED: "turns",
    EventType.PORTAL_USED: "portals_used",
    EventType.KEY_COLLECTED: "keys_collected",
    EventType.GATE_UNLOCKED: "gate_unlocked",
}


class _Round:
    def __init__(self, number, start_ns, condition, layout):
        self.number = number
        self.start_ns = start_ns
        self.started_at = datetime.datetime.now().isoformat(timespec="seconds")
        self.condition = condition
        self.layout = layout
        self.paused_ns = 0
        self.pause_start = None
        self.counts = {"turns": 0, "portals_used": 0, "keys_collected": 0,
                       "gate_unlocked": 0, "pauses": 0, "player_lost": 0, "assists": 0}
        self.collision = None


class RoundLog:
    """Subscribe to a Game and write a row per round. Never raises into the game."""

    def __init__(self, game, condition, participant="", input_name="", speed=0.0,
                 directory=None, clock_ns=time.perf_counter_ns):
        """condition: callable returning the current condition name, read at
        the start of each round (it can change between rounds)."""
        self.game = game
        self.condition = condition
        self.participant = participant
        self.input_name = input_name
        self.speed = speed
        self.clock_ns = clock_ns   # same clock as engine Event.timestamp_ns
        self.directory = pathlib.Path(directory or DEFAULT_DIR)
        self.path = None           # created when the first round ends
        self.rounds = 0
        self._round = None
        self._disabled = False
        game.events.subscribe(self._on_event)

    # --- facilitator ---------------------------------------------------------

    def assist(self):
        """Facilitator helped the player this round. False if no round is on."""
        if self._round is None:
            return False
        self._round.counts["assists"] += 1
        return True

    # --- events --------------------------------------------------------------

    def _on_event(self, event):
        kind, r = event.type, self._round
        if kind is EventType.GAME_START:
            if r is not None:   # shouldn't happen: a round restarted without ending
                self._finish(event.timestamp_ns, "restarted")
            self.rounds += 1
            self._round = _Round(self.rounds, event.timestamp_ns, self.condition(),
                                 self.game.layout)
            return
        if r is None:
            return
        if kind in COUNTED:
            r.counts[COUNTED[kind]] += 1
        elif kind is EventType.PAUSED:
            r.counts["pauses"] += 1
            if event.data.get("reason") == "player_lost":
                r.counts["player_lost"] += 1
            r.pause_start = event.timestamp_ns
        elif kind is EventType.RESUMED and r.pause_start is not None:
            r.paused_ns += event.timestamp_ns - r.pause_start
            r.pause_start = None
        elif kind is EventType.COLLISION:
            r.collision = event.data.get("kind")
        elif kind is EventType.GAME_OVER:
            if event.data.get("won"):
                end = "won"
            else:
                end = f"collision:{r.collision}" if r.collision else "game_over"
            self._finish(event.timestamp_ns, end)

    def close(self):
        """End of session: a round still in progress is logged as quit."""
        if self._round is not None:
            self._finish(self.clock_ns(), "quit")

    # --- writing -------------------------------------------------------------

    def _finish(self, end_ns, end):
        r, self._round = self._round, None
        if r.pause_start is not None:   # ended while paused
            r.paused_ns += end_ns - r.pause_start
        duration = (end_ns - r.start_ns) / 1e9
        paused = r.paused_ns / 1e9
        c, layout = r.counts, r.layout
        row = [self.participant, r.condition, r.number, r.started_at,
               f"{duration:.2f}", f"{duration - paused:.2f}", f"{paused:.2f}",
               c["pauses"], c["player_lost"], end, self.game.score, len(self.game.snake),
               c["turns"], c["portals_used"], c["keys_collected"], c["gate_unlocked"],
               c["assists"], len(layout.portals), len(layout.keys), len(layout.gates),
               len(layout.walls), self.input_name, self.speed]
        log.info("round %d (%s): %s, score %s, %.1fs", r.number, r.condition, end,
                 self.game.score, duration)
        self._write(row)

    def _write(self, row):
        if self._disabled:
            return
        try:
            if self.path is None:
                self.directory.mkdir(parents=True, exist_ok=True)
                who = f"{self.participant}_" if self.participant else ""
                self.path = self.directory / f"rounds_{who}{time.strftime('%Y%m%d_%H%M%S')}.csv"
                log.info("round log -> %s", self.path)
            new = not self.path.exists()
            with self.path.open("a", newline="") as handle:
                writer = csv.writer(handle)
                if new:
                    writer.writerow(HEADER)
                writer.writerow(row)
        except OSError:
            log.exception("round log write failed; disabling it")
            self._disabled = True
