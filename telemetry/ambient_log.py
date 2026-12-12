"""Ambient-event log (objective O3): one row per cue per output device.

    event        engine event that triggered it (food_eaten, collision, ...)
    cue          ambient cue name (food, crash, portal, ...)
    output       sound or display
    outcome      ok          the device produced the cue
                 failed      the device raised, or had no free channel, or its
                             window was closed (detail says which)
                 unfinished  the session ended before the device got to it
    t_event_ns   when the engine emitted the event (time.perf_counter_ns)
    t_output_ns  sound: Sound.play() returned a playing channel
                 display: the frame showing the flash was flipped
    latency_ms   t_output - t_event

Targets: >= 95% ok across >= 100 triggers, and latency p95 <= 750 ms.
The software stamps stop at play()/flip(); the mixer buffer (512 samples,
about 12 ms) and the screen's own lag are on top. Check those once with
phone video if needed. Summarize with:

    python -m telemetry.ambient_report telemetry/logs/ambient_*.csv
"""

import csv
import logging
import pathlib
import time

log = logging.getLogger(__name__)

DEFAULT_DIR = pathlib.Path(__file__).parent / "logs"
HEADER = ("event", "cue", "output", "outcome", "detail", "condition",
          "t_event_ns", "t_output_ns", "latency_ms")


class AmbientLog:
    """Rows are written in batches by the Ambient controller. Never raises."""

    def __init__(self, participant="", directory=None, condition=lambda: ""):
        self.participant = participant
        self.condition = condition
        self.directory = pathlib.Path(directory or DEFAULT_DIR)
        self.path = None
        self.rows_written = 0
        self._disabled = False

    def write(self, triggers):
        if self._disabled or not triggers:
            return
        rows = []
        for t in triggers:
            latency = ""
            if t.t_output_ns is not None:
                latency = f"{(t.t_output_ns - t.t_event_ns) / 1e6:.1f}"
            rows.append([t.event, t.cue, t.output, t.outcome, t.detail, self.condition(),
                         t.t_event_ns, t.t_output_ns or "", latency])
        try:
            if self.path is None:
                self.directory.mkdir(parents=True, exist_ok=True)
                who = f"{self.participant}_" if self.participant else ""
                self.path = self.directory / f"ambient_{who}{time.strftime('%Y%m%d_%H%M%S')}.csv"
                log.info("ambient log -> %s", self.path)
            new = not self.path.exists()
            with self.path.open("a", newline="") as handle:
                writer = csv.writer(handle)
                if new:
                    writer.writerow(HEADER)
                writer.writerows(rows)
            self.rows_written += len(rows)
        except OSError:
            log.exception("ambient log write failed; disabling it")
            self._disabled = True
