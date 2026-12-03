"""Soak test (O3): the autopilot, auto-restarts, and the PASS/FAIL report.
A fake clock lets a 15-minute soak run in milliseconds."""

import logging
import random
import tempfile
import unittest
from pathlib import Path

from engine import Direction, EventType, Game, GameState, Layout
from evaluation.soak import AUTOPILOT_KEY, RESTART_DELAY_S, Autopilot, SoakTest


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def drive(game, pilot, ticks):
    """Let the autopilot play for up to `ticks` steps; returns steps survived."""
    for i in range(ticks):
        for turn in pilot.poll():
            game.set_direction(turn.direction)
        game.step()
        if game.state is not GameState.PLAYING:
            return i + 1
    return ticks


class TestAutopilot(unittest.TestCase):
    def test_turns_away_from_a_wall_ahead(self):
        game = Game(width=20, height=15, walls={(11, 7)}, rng=random.Random(0))
        game.start()
        pilot = Autopilot(game, rng=random.Random(0), wander=0)
        (turn,) = pilot.poll()
        self.assertIn(turn.direction, (Direction.UP, Direction.DOWN))
        self.assertEqual(turn.zone_key, AUTOPILOT_KEY)

    def test_decides_once_per_tick(self):
        game = Game(width=20, height=15, walls={(11, 7)}, rng=random.Random(0))
        game.start()
        pilot = Autopilot(game, rng=random.Random(0))
        pilot.poll()
        self.assertEqual(pilot.poll(), [])

    def test_survives_a_long_time_and_scores(self):
        game = Game(width=20, height=15, rng=random.Random(1))
        game.start()
        survived = drive(game, Autopilot(game, rng=random.Random(1)), 400)
        self.assertGreater(survived, 150)
        self.assertGreater(game.score, 3)

    def test_plays_through_objects(self):
        layout = Layout(portals=[((3, 3), (16, 11))], keys={(10, 2): 0},
                        gates={(18, 6): 0, (18, 7): 0}, walls={(5, 9), (6, 9)})
        used = []
        for seed in range(5):
            game = Game(width=20, height=15, layout=layout, rng=random.Random(seed))
            game.events.subscribe(used.append, EventType.PORTAL_USED)
            game.events.subscribe(used.append, EventType.KEY_COLLECTED)
            game.start()
            drive(game, Autopilot(game, rng=random.Random(seed)), 300)
        self.assertTrue(used, "never used a portal or key in 5 games")

    def test_idle_between_rounds(self):
        game = Game()
        self.assertEqual(Autopilot(game).poll(), [])


class TestSoakTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = FakeClock()
        self.game = Game(width=20, height=15, rng=random.Random(0))
        self.soak = SoakTest(self.game, minutes=15, directory=self.tmp.name,
                             clock=self.clock, rng=random.Random(0))
        self.addCleanup(self.soak.finish)   # always detach the log handler

    def frames(self, seconds, dt=0.5, crash_every=None):
        steps = int(seconds / dt)
        for i in range(steps):
            self.clock.now += dt
            if crash_every and self.game.state is GameState.PLAYING and i % crash_every == 0:
                self.game._end()
            self.soak.frame(dt)
            if self.soak.finished:
                return

    def test_full_run_passes_and_writes_the_report(self):
        self.frames(15 * 60 + 5, crash_every=40)
        self.assertTrue(self.soak.finished)
        self.assertTrue(self.soak.passed)
        self.assertGreater(self.soak.rounds, 5)          # restarted after each crash
        self.assertEqual(len(self.soak.samples), 15)
        summary = next(Path(self.tmp.name).glob("soak_*_summary.txt")).read_text()
        self.assertTrue(summary.startswith("Soak test: PASS"))
        self.assertTrue(list(Path(self.tmp.name).glob("soak_*[0-9].csv")))

    def test_starts_and_restarts_rounds_itself(self):
        self.frames(RESTART_DELAY_S + 0.5)
        self.assertEqual(self.game.state, GameState.PLAYING)
        self.game._end()
        self.frames(RESTART_DELAY_S + 0.5)
        self.assertEqual(self.game.state, GameState.PLAYING)
        self.assertEqual(self.soak.rounds, 2)

    def test_pauses_and_resumes_now_and_then(self):
        events = []
        self.game.events.subscribe(events.append, EventType.PAUSED)
        self.game.events.subscribe(events.append, EventType.RESUMED)
        self.frames(5 * 60)
        kinds = {e.type for e in events}
        self.assertEqual(kinds, {EventType.PAUSED, EventType.RESUMED})

    def test_a_logged_error_fails_the_run(self):
        logging.getLogger("some.listener").error("Hue bridge exploded")
        self.frames(15 * 60 + 5)
        self.assertFalse(self.soak.passed)
        self.assertIn("Hue bridge exploded", self.soak.summary())

    def test_a_crash_fails_the_run_with_the_traceback(self):
        try:
            raise ValueError("boom")
        except ValueError as exc:
            self.soak.record_crash(exc)
        self.assertFalse(self.soak.passed)
        self.assertIn("UNHANDLED EXCEPTION", self.soak.summary())
        self.assertIn("ValueError: boom", self.soak.summary())

    def test_stopping_early_fails(self):
        self.frames(60)
        self.soak.finish()
        self.assertFalse(self.soak.passed)
        self.assertIn("stopped early", self.soak.summary())

    def test_stalls_are_counted(self):
        self.soak.frame(0.5)
        self.soak.frame(0.016)
        self.assertEqual(self.soak.stalls, 1)
        self.assertIn("stalls 1", self.soak.status_line())


if __name__ == "__main__":
    unittest.main()
