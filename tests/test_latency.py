"""Per-turn latency log and its O3 report. A fake clock stands in for real time."""

import csv
import io
import random
import tempfile
import unittest
from contextlib import redirect_stdout

from engine import Direction, Game, GameState
from input import Turn
from telemetry import latency_report
from telemetry.latency_log import HEADER, LatencyLog

MS = 1_000_000


class FakeClock:
    def __init__(self):
        self.now = 1_000 * MS

    def __call__(self):
        return self.now

    def at(self, ms):
        self.now = ms * MS
        return self.now


class TestLatencyLog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = FakeClock()
        self.game = Game(width=20, height=15, rng=random.Random(0))
        self.log = LatencyLog(self.game, participant="P01", directory=self.tmp.name,
                              clock_ns=self.clock)
        self.game.start()

    def send(self, direction, recv_ms, applied_ms, zone="1.13"):
        turn = Turn(direction, t_recv_ns=recv_ms * MS, zone_key=zone)
        was_playing = self.game.state is GameState.PLAYING
        accepted = self.game.set_direction(direction)
        self.log.command(turn, accepted, was_playing, t_applied=applied_ms * MS)

    def rows(self):
        with open(self.log.path, newline="") as handle:
            return list(csv.DictReader(handle))

    def test_follows_a_turn_from_sensor_to_screen(self):
        self.send(Direction.UP, recv_ms=1000, applied_ms=1160)   # 160 ms debounce
        self.log.frame(self.clock.at(1175))                       # redrawn with the input
        self.clock.at(1600)
        self.game.step()                                         # snake turns on this tick
        self.log.frame(self.clock.at(1615))

        (row,) = self.rows()
        self.assertEqual(list(row), list(HEADER))
        self.assertEqual((row["source"], row["direction"], row["outcome"]),
                         ("fp2", "UP", "turned"))
        self.assertEqual(row["sensor_to_command_ms"], "160.0")
        self.assertEqual(row["sensor_to_frame_ms"], "175.0")
        self.assertEqual(row["tick_wait_ms"], "440.0")
        self.assertEqual(row["sensor_to_turn_ms"], "615.0")

    def test_row_waits_until_the_turn_is_on_screen(self):
        self.send(Direction.UP, 1000, 1010)
        self.log.frame(self.clock.at(1020))
        self.assertIsNone(self.log.path)          # still waiting for the tick

    def test_reversal_is_rejected_but_still_timed(self):
        self.send(Direction.LEFT, 1000, 1005, zone="")   # snake is heading RIGHT
        self.log.frame(self.clock.at(1020))
        (row,) = self.rows()
        self.assertEqual((row["source"], row["outcome"]), ("keyboard", "rejected"))
        self.assertEqual(row["sensor_to_frame_ms"], "20.0")
        self.assertEqual(row["sensor_to_turn_ms"], "")

    def test_later_input_in_the_same_tick_wins(self):
        self.send(Direction.UP, 1000, 1010)
        self.send(Direction.DOWN, 1100, 1110)
        self.log.frame(self.clock.at(1120))
        self.clock.at(1500)
        self.game.step()
        self.log.frame(self.clock.at(1510))
        outcomes = {r["direction"]: r["outcome"] for r in self.rows()}
        self.assertEqual(outcomes, {"UP": "superseded", "DOWN": "turned"})

    def test_input_while_paused(self):
        self.game.pause()
        self.send(Direction.UP, 1000, 1005)
        self.log.frame(self.clock.at(1010))
        (row,) = self.rows()
        self.assertEqual(row["outcome"], "not_playing")

    def test_round_ending_before_the_tick(self):
        self.send(Direction.UP, 1000, 1005)
        self.log.frame(self.clock.at(1010))
        self.game.pause()
        self.game._end()                          # e.g. the round was ended
        self.log.frame(self.clock.at(1020))
        (row,) = self.rows()
        self.assertEqual(row["outcome"], "round_ended")

    def test_close_writes_whatever_is_left(self):
        self.send(Direction.UP, 1000, 1005)
        self.log.close()
        (row,) = self.rows()
        self.assertEqual(row["outcome"], "session_end")
        self.assertIn("latency_P01_", self.log.path.name)


class TestLatencyReport(unittest.TestCase):
    def write(self, values, source="fp2"):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, newline="")
        self.addCleanup(lambda: __import__("os").remove(tmp.name))
        writer = csv.writer(tmp)
        writer.writerow(HEADER)
        for v in values:
            writer.writerow([source, "UP", "1.13", "turned", 1, 2, 3, 4, 5,
                             "", f"{v:.1f}", "", ""])
        tmp.close()
        return tmp.name

    def test_percentile_is_a_measured_value(self):
        self.assertEqual(latency_report.percentile(range(1, 101), 95), 95)
        self.assertEqual(latency_report.percentile([10, 20, 30], 95), 30)

    def test_pass_and_fail_against_the_target(self):
        fast = self.write([100] * 19 + [200])
        slow = self.write([180] * 20)
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(latency_report.main([fast]), 0)
        self.assertIn("PASS", out.getvalue())
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(latency_report.main([slow]), 2)
        self.assertIn("FAIL", out.getvalue())

    def test_summary_per_source(self):
        rows = latency_report.load([self.write([100, 140], "fp2"),
                                    self.write([10, 30], "keyboard")])
        stats = latency_report.summarize(rows)
        self.assertEqual(stats["fp2"]["sensor_to_frame_ms"], (2, 120.0, 140.0))
        self.assertEqual(stats["keyboard"]["sensor_to_frame_ms"], (2, 20.0, 30.0))


if __name__ == "__main__":
    unittest.main()
