"""Ambient feedback: the room reacting to game events.

Two output classes (objective O2):
    sound    synthesized sound effects through a local speaker
    display  a second screen beside the projection that glows with each
             event's color and shows the score (stands in for Hue lighting,
             which couldn't be reached on the Aware Home network)

Ambient only listens to engine events; it never changes game state, and a
device that fails is logged and skipped, so gameplay can't break. It is on
only in the study's full condition (see study.Conditions.ambient_enabled).

Every cue on every device is logged for O3 (see telemetry.ambient_log).
"""

import logging
import time
from dataclasses import dataclass

from .cues import Cue, cue_for

log = logging.getLogger(__name__)

__all__ = ["Ambient", "Cue", "cue_for"]


@dataclass
class Trigger:
    """One cue on one output device."""
    event: str
    cue: str
    output: str
    t_event_ns: int
    t_output_ns: int = None
    outcome: str = None     # ok, failed, unfinished
    detail: str = ""

    def done(self, t_ns):
        if self.outcome is None:
            self.t_output_ns, self.outcome = t_ns, "ok"

    def fail(self, reason):
        if self.outcome is None:
            self.outcome, self.detail = "failed", reason


class Ambient:
    def __init__(self, game, outputs, enabled=lambda: True, log_sink=None):
        self.game = game
        self.outputs = list(outputs)
        self.enabled = enabled
        self.log_sink = log_sink
        self.counts = {}            # (output, outcome) -> n, for the session summary
        self._pending = []
        game.events.subscribe(self._on_event)

    def _on_event(self, event):
        if not self.enabled():
            return
        cue = cue_for(event, self.game)
        if cue is None:
            return
        for output in self.outputs:
            trigger = Trigger(event.type.value, cue.name, output.name, event.timestamp_ns)
            try:
                output.trigger(cue, trigger)
            except Exception as exc:   # a broken device must never stop the game
                log.warning("ambient %s failed on %s: %r", output.name, cue.name, exc)
                trigger.fail(repr(exc))
            self._pending.append(trigger)
        self._flush()

    def frame(self):
        """Call once per main-loop iteration: draws the display, writes logs."""
        for output in self.outputs:
            try:
                output.frame()
            except Exception as exc:
                log.warning("ambient %s frame failed: %r", output.name, exc)
        self._flush()

    def output(self, name):
        return next((o for o in self.outputs if o.name == name), None)

    def _flush(self, force=False):
        ready = [t for t in self._pending if force or t.outcome is not None]
        if not ready:
            return
        self._pending = [t for t in self._pending if t not in ready]
        for t in ready:
            if t.outcome is None:
                t.outcome = "unfinished"
            key = (t.output, t.outcome)
            self.counts[key] = self.counts.get(key, 0) + 1
        if self.log_sink is not None:
            self.log_sink.write(ready)

    def close(self):
        for output in self.outputs:
            try:
                output.close()
            except Exception as exc:
                log.warning("ambient %s close failed: %r", output.name, exc)
        self._flush(force=True)
        if self.counts:
            log.info("ambient cues: %s", ", ".join(
                f"{o} {oc} {n}" for (o, oc), n in sorted(self.counts.items())))


def build(game, mode="on", enabled=lambda: True, display=None, log_sink=None):
    """Create the outputs `mode` asks for ("on" = sound + display, "sound",
    "display", "off"). A device that can't start is skipped with a warning.
    Returns an Ambient, or None if nothing is on."""
    from .outputs import DisplayOutput, SoundOutput

    if mode == "off":
        return None
    outputs = []
    if mode in ("on", "sound"):
        try:
            outputs.append(SoundOutput())
        except Exception as exc:
            log.warning("no sound output (%r); continuing without it", exc)
    if mode in ("on", "display"):
        try:
            outputs.append(DisplayOutput(game, enabled, display=display))
        except Exception as exc:
            log.warning("no ambient display (%r); continuing without it", exc)
    if not outputs:
        return None
    return Ambient(game, outputs, enabled=enabled, log_sink=log_sink)
