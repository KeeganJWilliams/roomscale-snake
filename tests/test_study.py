"""Study setup: full vs. baseline conditions, and the per-round log."""

import csv
import random
import tempfile
import unittest

from engine import Direction, Game, GameState, Layout
from study import BASELINE, FULL, Conditions
from telemetry.round_log import HEADER, RoundLog

OBJECTS = Layout(portals=[((3, 3), (16, 11))], keys={(10, 2): 0},
                 gates={(18, 6): 0, (18, 7): 0}, walls={(1, 1)})


class TestConditions(unittest.TestCase):
    def test_full_has_the_objects_baseline_has_none(self):
        c = Conditions(FULL, OBJECTS)
        self.assertEqual(c.layout(), OBJECTS)
        self.assertTrue(c.scanning_allowed and c.ambient_enabled)
        c.toggle()
        self.assertEqual(c.current, BASELINE)
        self.assertEqual(c.layout().occupied_cells(), set())
        self.assertFalse(c.scanning_allowed or c.ambient_enabled)

    def test_switching_back_keeps_the_scanned_layout(self):
        c = Conditions(BASELINE, OBJECTS)
        self.assertEqual(c.layout(), Layout())
        c.toggle()
        self.assertEqual(c.layout(), OBJECTS)

    def test_unknown_condition_rejected(self):
        with self.assertRaises(ValueError):
            Conditions("half")

    def test_loads_into_the_game_between_rounds(self):
        c = Conditions(FULL, OBJECTS)
        game = Game(layout=c.layout())
        c.toggle()
        game.load_layout(c.layout())
        self.assertEqual(game.grid.walls, set())
        self.assertEqual(game.locked_gates, {})


class TestRoundLog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.condition = FULL
        self.game = Game(width=20, height=15, layout=OBJECTS, rng=random.Random(0))
        self.log = RoundLog(self.game, condition=lambda: self.condition,
                            participant="P07", input_name="fp2", speed=0.85,
                            directory=self.tmp.name)

    def rows(self):
        with open(self.log.path, newline="") as handle:
            return list(csv.DictReader(handle))

    def crash(self):
        """Drive right until the snake hits the boundary."""
        while self.game.state is GameState.PLAYING:
            self.game.step()

    def test_one_row_per_round_with_counts(self):
        g = self.game
        g.start()
        g.set_direction(Direction.DOWN)
        g.step()
        g.pause(reason="player_lost")
        g.resume()
        g.pause(reason="player")
        g.resume()
        self.assertTrue(self.log.assist())
        g.set_direction(Direction.RIGHT)
        self.crash()

        (row,) = self.rows()
        self.assertEqual(list(row), list(HEADER))
        self.assertEqual(row["participant"], "P07")
        self.assertEqual(row["condition"], "full")
        self.assertEqual(row["round"], "1")
        self.assertEqual(row["end"], "collision:boundary")
        self.assertEqual(row["turns"], "2")
        self.assertEqual(row["pauses"], "2")
        self.assertEqual(row["player_lost"], "1")
        self.assertEqual(row["assists"], "1")
        self.assertEqual(row["portal_pairs"], "1")
        self.assertEqual(row["gate_cells"], "2")
        self.assertEqual(row["walls"], "1")
        self.assertEqual(row["input"], "fp2")
        self.assertEqual(row["length"], "3")
        self.assertGreaterEqual(float(row["duration_s"]), float(row["active_s"]))

    def test_condition_and_layout_recorded_per_round(self):
        self.game.start()
        self.crash()
        self.condition = BASELINE
        self.game.load_layout(Layout())
        self.game.start()
        self.crash()
        first, second = self.rows()
        self.assertEqual((first["condition"], second["condition"]), ("full", "baseline"))
        self.assertEqual((first["portal_pairs"], second["portal_pairs"]), ("1", "0"))
        self.assertEqual(second["round"], "2")

    def test_gate_and_key_counted(self):
        g = Game(width=20, height=15, layout=Layout(keys={(12, 7): 0}, gates={(14, 7): 0}),
                 rng=random.Random(0))
        log = RoundLog(g, condition=lambda: FULL, directory=self.tmp.name)
        g.start()
        while g.state is GameState.PLAYING:
            g.step()
        with open(log.path, newline="") as handle:
            (row,) = list(csv.DictReader(handle))
        self.assertEqual(row["keys_collected"], "1")
        self.assertEqual(row["gates_unlocked"], "1")
        self.assertEqual(row["end"], "collision:boundary")   # went through the open gate

    def test_quitting_mid_round_is_logged(self):
        self.game.start()
        self.game.step()
        self.log.close()
        (row,) = self.rows()
        self.assertEqual(row["end"], "quit")

    def test_assist_between_rounds_is_ignored(self):
        self.assertFalse(self.log.assist())

    def test_no_file_until_a_round_ends(self):
        self.game.start()
        self.assertIsNone(self.log.path)

    def test_filename_has_the_participant(self):
        self.game.start()
        self.crash()
        self.assertIn("rounds_P07_", self.log.path.name)


if __name__ == "__main__":
    unittest.main()
