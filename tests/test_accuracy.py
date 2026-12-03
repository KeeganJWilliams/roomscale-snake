"""Direction accuracy test (O3): prompts, scoring, redo, logging and report."""

import csv
import io
import os
import random
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stdout

from engine import Direction
from evaluation.accuracy import (CENTER_HOLD_S, COUNTDOWN_S, FEEDBACK_S, KEYBOARD_GAP_S,
                                 TIMEOUT_S, AccuracyTest, balanced_sequence)
from input import PlayerFound, PlayerLost, Turn
from telemetry import accuracy_report
from telemetry.accuracy_report import write_accuracy_log

OTHER = {Direction.UP: Direction.LEFT, Direction.LEFT: Direction.UP,
         Direction.DOWN: Direction.RIGHT, Direction.RIGHT: Direction.DOWN}


def run(test, seconds, dt=0.05):
    for _ in range(int(round(seconds / dt))):
        test.update(dt)


def to_prompt(test):
    """Advance until a prompt is showing."""
    for _ in range(400):
        if test.phase == "prompt":
            return test.sequence[test.index]
        test.update(0.05)
    raise AssertionError(f"no prompt; stuck in {test.phase}")


def answer(test, direction):
    test.handle(Turn(direction, t_recv_ns=123, zone_key="1.13"))
    run(test, FEEDBACK_S + 0.05)


class TestSequence(unittest.TestCase):
    def test_balanced_and_repeatable(self):
        a = balanced_sequence(120, random.Random(7))
        b = balanced_sequence(120, random.Random(7))
        self.assertEqual(a, b)
        self.assertEqual(set(Counter(a).values()), {30})
        self.assertNotEqual(a, sorted(a, key=lambda d: d.name))   # shuffled

    def test_remainder(self):
        seq = balanced_sequence(10, random.Random(1))
        self.assertEqual(len(seq), 10)
        self.assertTrue(all(n in (2, 3) for n in Counter(seq).values()))


class TestKeyboardRun(unittest.TestCase):
    def test_scoring_correct_wrong_missed(self):
        t = AccuracyTest(trials=4, seed=3)
        first = to_prompt(t)
        answer(t, first)                         # correct
        second = to_prompt(t)
        answer(t, OTHER[second])                 # wrong
        to_prompt(t)
        run(t, TIMEOUT_S + FEEDBACK_S + 0.1)     # missed
        fourth = to_prompt(t)
        answer(t, fourth)
        self.assertTrue(t.complete)
        s = t.stats()
        self.assertEqual((s["trials"], s["correct"], s["wrong"], s["missed"]), (4, 2, 1, 1))
        self.assertEqual(s["accuracy"], 0.5)
        self.assertEqual(t.trials[1].got, OTHER[second])

    def test_countdown_then_short_gap_without_a_pad(self):
        t = AccuracyTest(trials=4, seed=1)
        run(t, COUNTDOWN_S - 0.1)
        self.assertEqual(t.phase, "countdown")
        run(t, 0.1 + KEYBOARD_GAP_S + 0.05)
        self.assertEqual(t.phase, "prompt")

    def test_turn_while_returning_is_a_false_turn(self):
        t = AccuracyTest(trials=4, seed=1)
        answer(t, to_prompt(t))
        t.handle(Turn(Direction.UP))             # stray, during "get ready"
        self.assertEqual(t.trials[0].extra_turns, 1)
        self.assertEqual(len(t.trials), 1)

    def test_discard_redoes_the_direction_at_the_end(self):
        t = AccuracyTest(trials=4, seed=2)
        first = to_prompt(t)
        answer(t, OTHER[first])                  # the tester stepped wrong
        self.assertTrue(t.discard_last())
        self.assertEqual(t.total, 5)
        self.assertEqual(t.sequence[-1], first)
        self.assertEqual(t.stats()["trials"], 0)
        self.assertEqual(t.stats()["discarded"], 1)

    def test_discard_on_results_screen_reopens_the_test(self):
        t = AccuracyTest(trials=4, seed=2)
        for _ in range(4):
            answer(t, to_prompt(t))
        self.assertTrue(t.complete)
        t.discard_last()
        self.assertFalse(t.complete)
        answer(t, to_prompt(t))
        self.assertTrue(t.complete)
        self.assertEqual(t.stats()["trials"], 4)


class TestPadRun(unittest.TestCase):
    def setUp(self):
        self.zones = set()
        self.t = AccuracyTest(trials=4, has_pad=True, pad_zones=lambda: self.zones, seed=5)
        run(self.t, COUNTDOWN_S + 0.05)

    def test_waits_for_center_before_prompting(self):
        run(self.t, 2)
        self.assertEqual(self.t.phase, "center")
        self.assertEqual(self.t.target_zone, "center")
        self.zones = {"center"}
        run(self.t, CENTER_HOLD_S + 0.05)
        self.assertEqual(self.t.phase, "prompt")
        self.assertEqual(self.t.target_zone, self.t.sequence[0].name.lower())

    def test_stepping_off_cancels_and_reruns_the_trial(self):
        self.zones = {"center"}
        expected = to_prompt(self.t)
        self.t.handle(PlayerLost())
        self.assertEqual(self.t.phase, "center")
        self.assertEqual(self.t.trials, [])      # not counted as missed
        run(self.t, 5)
        self.assertEqual(self.t.phase, "center")  # frozen while off the pad
        self.t.handle(PlayerFound())
        self.assertEqual(to_prompt(self.t), expected)


class TestLogAndReport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def finished_run(self, trials, wrong_every=None, seed=4):
        t = AccuracyTest(trials=trials, seed=seed)
        for i in range(trials):
            d = to_prompt(t)
            answer(t, OTHER[d] if wrong_every and i % wrong_every == 0 else d)
        return t

    def test_log_rows(self):
        t = self.finished_run(4, wrong_every=4)
        t.discard_last()
        path = write_accuracy_log(t, participant="T1", input_name="fp2",
                                  directory=self.tmp.name)
        with open(path, newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["result"], "wrong")
        self.assertEqual(rows[-1]["discarded"], "1")
        self.assertEqual(rows[0]["seed"], "4")
        self.assertIn("accuracy_T1_", os.path.basename(path))

    def test_report_combines_runs_and_checks_the_target(self):
        a = write_accuracy_log(self.finished_run(60), directory=self.tmp.name)
        os.rename(a, a.with_name("accuracy_a.csv"))
        b = write_accuracy_log(self.finished_run(60, wrong_every=10, seed=9),
                               directory=self.tmp.name)
        pattern = os.path.join(self.tmp.name, "accuracy_*.csv")
        with redirect_stdout(io.StringIO()) as out:
            code = accuracy_report.main([pattern])
        self.assertIn("114/120 correct = 95.0%", out.getvalue())
        self.assertIn("PASS", out.getvalue())
        self.assertEqual(code, 0)

    def test_report_needs_120_transitions(self):
        write_accuracy_log(self.finished_run(20), directory=self.tmp.name)
        with redirect_stdout(io.StringIO()) as out:
            code = accuracy_report.main([os.path.join(self.tmp.name, "accuracy_*.csv")])
        self.assertIn("only 20 transitions", out.getvalue())
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
