"""Direction accuracy test (objective O3: >= 90% correct direction
classification across >= 120 scripted zone transitions).

The screen prompts a direction; the tester steps from the center square into
that zone; the test records what the steering system recognized:

    correct   the first turn it reported was the prompted direction
    wrong     the first turn it reported was another direction
    missed    no turn within `timeout` seconds

Turns reported while the tester returns to center are counted as false
turns (extra_turns) against the trial before. Then "return to center" and
the next prompt.

The sequence is balanced (equal numbers of each direction) and seeded, so a
run can be repeated exactly. If the tester steps the wrong way themselves,
the facilitator presses X: that trial is discarded and redone at the end, so
human mistakes don't count against the sensor. Stepping off the pad cancels
the current trial and reruns it.

Pure logic, like the tutorial: main.py feeds it input Commands and frame
time, and the renderer draws `prompt_lines()` plus the d-pad panel.
"""

import logging
import random
from collections import Counter
from dataclasses import dataclass

from engine import Direction
from input.base import PlayerFound, PlayerLost, Turn

log = logging.getLogger(__name__)

TARGET = 0.90
DEFAULT_TRIALS = 120
TIMEOUT_S = 3.0          # time to step into the zone before it counts as missed
FEEDBACK_S = 0.7         # OK / WRONG / MISSED flash
CENTER_HOLD_S = 0.4      # FP2: stand on center this long before the next prompt
KEYBOARD_GAP_S = 0.6     # keyboard has no center square: just a short gap
COUNTDOWN_S = 3.0

DIRECTIONS = (Direction.UP, Direction.DOWN, Direction.LEFT, Direction.RIGHT)
PAD_HINTS = {Direction.UP: "toward the wall", Direction.DOWN: "away from the wall"}


@dataclass
class Trial:
    number: int
    expected: Direction
    got: Direction = None
    result: str = ""          # correct | wrong | missed
    response_s: float = None  # prompt to the reported turn (includes human reaction)
    extra_turns: int = 0
    zone_key: str = ""
    t_recv_ns: int = 0
    discarded: bool = False


def balanced_sequence(trials, rng):
    """Equal numbers of each direction (the remainder picked at random), shuffled."""
    sequence = [d for d in DIRECTIONS for _ in range(trials // len(DIRECTIONS))]
    sequence += rng.sample(DIRECTIONS, trials % len(DIRECTIONS))
    rng.shuffle(sequence)
    return sequence


class AccuracyTest:
    def __init__(self, trials=DEFAULT_TRIALS, has_pad=False, pad_zones=None, seed=None,
                 timeout=TIMEOUT_S):
        self.seed = seed if seed is not None else random.randrange(1_000_000)
        self.sequence = balanced_sequence(trials, random.Random(self.seed))
        self.has_pad = has_pad
        self.pad_zones = pad_zones or (lambda: None)
        self.timeout = timeout
        self.trials = []          # completed (and discarded) trials, in order
        self.index = 0            # position in self.sequence
        self.phase = "countdown"  # countdown | center | prompt | feedback | done
        self.phase_time = 0.0
        self.lost = False
        self.finished = False     # the tester left the results screen (or aborted)
        self.aborted = False
        self._current = None

    # --- state for the screen ------------------------------------------------

    @property
    def complete(self):
        return self.phase == "done"

    @property
    def counted(self):
        return [t for t in self.trials if not t.discarded]

    @property
    def total(self):
        return len(self.sequence)

    @property
    def target_zone(self):
        """d-pad square to outline: the prompted zone, or center between prompts."""
        if self.phase == "prompt":
            return self.sequence[self.index].name.lower()
        if self.phase == "center":
            return "center"
        return None

    def stats(self):
        counted = self.counted
        correct = sum(t.result == "correct" for t in counted)
        per_direction = {}
        for d in DIRECTIONS:
            mine = [t for t in counted if t.expected is d]
            if mine:
                per_direction[d.name] = (sum(t.result == "correct" for t in mine), len(mine))
        mistakes = Counter((t.expected.name, t.got.name if t.got else "none")
                           for t in counted if t.result != "correct")
        return {
            "trials": len(counted),
            "correct": correct,
            "wrong": sum(t.result == "wrong" for t in counted),
            "missed": sum(t.result == "missed" for t in counted),
            "accuracy": correct / len(counted) if counted else 0.0,
            "false_turns": sum(t.extra_turns for t in counted),
            "discarded": sum(t.discarded for t in self.trials),
            "per_direction": per_direction,
            "mistakes": mistakes,
        }

    def prompt_lines(self):
        """(title, subtitle, color hint) for the renderer."""
        if self.lost:
            return "Step back onto the pad", "This trial will be redone", "warn"
        if self.phase == "countdown":
            left = max(0, int(COUNTDOWN_S - self.phase_time) + 1)
            return "Direction accuracy test", f"Starting in {left}...", "plain"
        if self.phase == "center":
            what = "Return to the CENTER square" if self.has_pad else "Get ready..."
            return what, "", "plain"
        if self.phase == "prompt":
            d = self.sequence[self.index]
            if self.has_pad:
                return f"Step {d.name}", PAD_HINTS.get(d, ""), "prompt"
            return f"Press {d.name}", "", "prompt"
        if self.phase == "feedback":
            t = self._current
            if t.result == "correct":
                return "OK", t.expected.name, "good"
            if t.result == "wrong":
                return "WRONG", f"wanted {t.expected.name}, got {t.got.name}", "bad"
            return "MISSED", f"no turn for {t.expected.name}", "bad"
        s = self.stats()
        verdict = "PASS" if s["accuracy"] >= TARGET else "FAIL"
        return (f"{s['correct']}/{s['trials']} correct = {s['accuracy']:.1%}  {verdict}",
                f"target >= {TARGET:.0%}   wrong {s['wrong']}, missed {s['missed']}, "
                f"false turns {s['false_turns']}", "good" if verdict == "PASS" else "bad")

    # --- input ---------------------------------------------------------------

    def handle(self, command):
        if self.finished:
            return
        if isinstance(command, PlayerLost):
            self.lost = True
            if self.phase == "prompt":       # cancel; this direction gets redone
                self._set_phase("center")
            return
        if isinstance(command, PlayerFound):
            self.lost = False
            return
        if not isinstance(command, Turn):
            return
        if self.phase == "prompt" and not self.lost:
            expected = self.sequence[self.index]
            trial = Trial(len(self.trials) + 1, expected, got=command.direction,
                          result="correct" if command.direction is expected else "wrong",
                          response_s=self.phase_time, zone_key=command.zone_key,
                          t_recv_ns=command.t_recv_ns)
            self._record(trial)
        elif self.phase in ("feedback", "center") and self.trials:
            # A turn while returning to center is a false turn.
            self.trials[-1].extra_turns += 1

    def discard_last(self):
        """Facilitator: the tester stepped the wrong way. Throw out the last
        counted trial and redo that direction at the end."""
        for t in reversed(self.trials):
            if not t.discarded:
                t.discarded = True
                self.sequence.append(t.expected)
                if self.phase == "done":
                    self._set_phase("center")
                log.info("accuracy trial %d discarded (tester error); redo %s",
                         t.number, t.expected.name)
                return True
        return False

    def abort(self):
        self.aborted = not self.complete
        self.finished = True

    def leave(self):
        """Close the results screen."""
        self.finished = True

    # --- time ----------------------------------------------------------------

    def update(self, dt):
        if self.finished or self.lost:
            return
        self.phase_time += dt
        if self.phase == "countdown":
            if self.phase_time >= COUNTDOWN_S:
                self._set_phase("center")
        elif self.phase == "center":
            if self.has_pad:
                if set(self.pad_zones() or ()) != {"center"}:
                    self.phase_time = 0.0          # must hold center continuously
                elif self.phase_time >= CENTER_HOLD_S:
                    self._set_phase("prompt")
            elif self.phase_time >= KEYBOARD_GAP_S:
                self._set_phase("prompt")
        elif self.phase == "prompt":
            if self.phase_time >= self.timeout:
                self._record(Trial(len(self.trials) + 1, self.sequence[self.index],
                                   result="missed"))
        elif self.phase == "feedback":
            if self.phase_time >= FEEDBACK_S:
                self.index += 1
                if self.index >= len(self.sequence):
                    self._set_phase("done")
                    s = self.stats()
                    log.info("accuracy test: %d/%d = %.1f%% (seed %d)", s["correct"],
                             s["trials"], 100 * s["accuracy"], self.seed)
                else:
                    self._set_phase("center")

    def _record(self, trial):
        self.trials.append(trial)
        self._current = trial
        self._set_phase("feedback")

    def _set_phase(self, phase):
        self.phase = phase
        self.phase_time = 0.0
