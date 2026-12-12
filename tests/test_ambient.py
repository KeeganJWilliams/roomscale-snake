import csv
import os
import tempfile
import unittest

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import numpy as np
import pygame

from ambient import Ambient, cue_for
from ambient import sounds
from ambient.panel import AmbientPanel
from engine import Direction, Event, EventType, Game, GameState, Layout
from render.screen import KEY_COLORS, PORTAL_COLORS
from telemetry import ambient_report
from telemetry.ambient_log import AmbientLog


class FakeOutput:
    """Sound-like (done at once) or display-like (done on frame())."""

    def __init__(self, name, deferred=False, broken=False):
        self.name = name
        self.deferred = deferred
        self.broken = broken
        self.cues = []
        self.waiting = []
        self.closed = False

    def trigger(self, cue, trigger):
        if self.broken:
            raise RuntimeError("device offline")
        self.cues.append(cue.name)
        if self.deferred:
            self.waiting.append(trigger)
        else:
            trigger.done(trigger.t_event_ns + 5_000_000)

    def frame(self):
        for t in self.waiting:
            t.done(t.t_event_ns + 20_000_000)
        self.waiting = []

    def close(self):
        self.closed = True


class ListSink:
    def __init__(self):
        self.rows = []

    def write(self, triggers):
        self.rows.extend(triggers)


def demo_game():
    layout = Layout(portals=[((3, 3), (16, 11)), ((16, 3), (3, 11))],
                    keys={(10, 2): 1}, gates={(18, 6): 1})
    return Game(width=20, height=15, layout=layout)


class CueTests(unittest.TestCase):
    def setUp(self):
        self.game = demo_game()

    def cue(self, type_, **data):
        return cue_for(Event(type_, 0, data), self.game)

    def test_each_event_type(self):
        self.assertEqual(self.cue(EventType.GAME_START).name, "game_start")
        self.assertEqual(self.cue(EventType.FOOD_EATEN, score=3).name, "food")
        self.assertEqual(self.cue(EventType.COLLISION, kind="wall").name, "crash")
        self.assertEqual(self.cue(EventType.KEY_COLLECTED, key_id=1).name, "key")
        self.assertEqual(self.cue(EventType.GATE_UNLOCKED, gate_id=1).name, "gate")

    def test_no_cue_for_turns_pause_or_crash_game_over(self):
        self.assertIsNone(self.cue(EventType.DIRECTION_CHANGED, direction=Direction.UP))
        self.assertIsNone(self.cue(EventType.PAUSED))
        self.assertIsNone(self.cue(EventType.RESUMED))
        # the crash already got its cue on COLLISION
        self.assertIsNone(self.cue(EventType.GAME_OVER, won=False))
        self.assertEqual(self.cue(EventType.GAME_OVER, won=True).name, "win")

    def test_colors_match_the_projection(self):
        second_pair = self.cue(EventType.PORTAL_USED, entry=(16, 3), exit=(3, 11))
        self.assertEqual(second_pair.color, PORTAL_COLORS[1])
        self.assertEqual(self.cue(EventType.KEY_COLLECTED, key_id=1).color, KEY_COLORS[1])

    def test_every_cue_has_a_sound(self):
        clips = sounds.build()
        for type_, data in [(EventType.GAME_START, {}), (EventType.FOOD_EATEN, {}),
                            (EventType.COLLISION, {}), (EventType.GAME_OVER, {"won": True}),
                            (EventType.PORTAL_USED, {"entry": (3, 3)}),
                            (EventType.KEY_COLLECTED, {"key_id": 1}),
                            (EventType.GATE_UNLOCKED, {"gate_id": 1})]:
            self.assertIn(self.cue(type_, **data).sound, clips)


class SoundTests(unittest.TestCase):
    def test_clips_are_short_stereo_int16(self):
        for name, clip in sounds.build().items():
            self.assertEqual(clip.dtype, np.int16, name)
            self.assertEqual(clip.shape[1], 2, name)
            self.assertLess(clip.shape[0], sounds.RATE * 2, name)
            self.assertGreater(np.abs(clip).max(), 1000, name)


class AmbientTests(unittest.TestCase):
    def setUp(self):
        self.game = demo_game()
        self.sink = ListSink()

    def make(self, outputs, enabled=lambda: True):
        return Ambient(self.game, outputs, enabled=enabled, log_sink=self.sink)

    def test_one_trigger_per_output_with_latency(self):
        sound, display = FakeOutput("sound"), FakeOutput("display", deferred=True)
        amb = self.make([sound, display])
        self.game.start()
        self.assertEqual([t.output for t in self.sink.rows], ["sound"])  # display waits
        amb.frame()
        self.assertEqual(sorted(t.output for t in self.sink.rows), ["display", "sound"])
        self.assertTrue(all(t.outcome == "ok" for t in self.sink.rows))
        by = {t.output: t for t in self.sink.rows}
        self.assertEqual(by["display"].t_output_ns - by["display"].t_event_ns, 20_000_000)

    def test_disabled_in_baseline(self):
        sound = FakeOutput("sound")
        self.make([sound], enabled=lambda: False)
        self.game.start()
        self.assertEqual(sound.cues, [])
        self.assertEqual(self.sink.rows, [])

    def test_broken_device_never_breaks_the_game(self):
        good, bad = FakeOutput("display"), FakeOutput("sound", broken=True)
        amb = self.make([bad, good])
        with self.assertLogs("ambient", "WARNING"):
            self.game.start()
        self.assertIs(self.game.state, GameState.PLAYING)
        self.assertEqual(good.cues, ["game_start"])
        failed = [t for t in self.sink.rows if t.outcome == "failed"]
        self.assertEqual(len(failed), 1)
        self.assertIn("device offline", failed[0].detail)
        amb.close()

    def test_close_marks_undrawn_cues_unfinished(self):
        display = FakeOutput("display", deferred=True)
        display.frame = lambda: None          # never gets to draw
        amb = self.make([display])
        self.game.start()
        amb.close()
        self.assertEqual([t.outcome for t in self.sink.rows], ["unfinished"])
        self.assertTrue(display.closed)

    def test_real_round_cues(self):
        sound = FakeOutput("sound")
        self.make([sound])
        self.game.start()
        self.game.food = (11, 7)          # right in front of the snake
        self.game.step()
        self.assertEqual(sound.cues, ["game_start", "food"])
        for _ in range(30):                # run into the right wall
            self.game.step()
        self.assertEqual(sound.cues[-1], "crash")


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.font.init()

    def setUp(self):
        self.now = 100.0
        self.game = demo_game()
        self.on = True
        self.panel = AmbientPanel(self.game, enabled=lambda: self.on, clock=lambda: self.now)
        self.surface = pygame.Surface((320, 200))

    def test_flash_fades_back_to_base(self):
        base = self.panel.color()
        cue = cue_for(Event(EventType.COLLISION, 0, {}), self.game)
        self.panel.flash(cue)
        self.assertEqual(self.panel.color(), cue.color)
        self.now += 0.35
        mid = self.panel.color()
        self.assertNotEqual(mid, cue.color)
        self.assertNotEqual(mid, base)
        self.now += 1.0
        self.assertEqual(self.panel.color(), base)

    def test_shows_label_then_score(self):
        self.panel.flash(cue_for(Event(EventType.KEY_COLLECTED, 0, {"key_id": 1}), self.game))
        self.assertEqual(self.panel.lines()[0][0], "KEY!")
        self.now += 5
        self.assertEqual(self.panel.lines()[0][0], "READY")
        self.assertIn("Score 0", [text for text, _ in self.panel.lines()])

    def test_draw_and_baseline_is_black(self):
        self.panel.draw(self.surface)
        self.assertNotEqual(self.surface.get_at((0, 0))[:3], (0, 0, 0))
        self.on = False
        self.panel.draw(self.surface)
        self.assertEqual(self.surface.get_at((5, 5))[:3], (0, 0, 0))


class LogAndReportTests(unittest.TestCase):
    def test_log_round_trip_and_report(self):
        game = demo_game()
        with tempfile.TemporaryDirectory() as tmp:
            sink = AmbientLog(participant="P01", directory=tmp, condition=lambda: "full")
            amb = Ambient(game, [FakeOutput("sound"), FakeOutput("display", deferred=True)],
                          log_sink=sink)
            for _ in range(60):
                game.start()
                amb.frame()
            amb.close()
            with open(sink.path, newline="") as handle:
                rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 120)
        self.assertEqual(rows[0]["condition"], "full")
        summary = ambient_report.summarize(rows)
        self.assertEqual(summary["display"]["n"], 60)
        self.assertAlmostEqual(summary["display"]["median"], 20.0)
        self.assertAlmostEqual(summary["sound"]["p95"], 5.0)
        self.assertEqual(summary["sound"]["success"], 1.0)
        self.assertFalse(ambient_report.passes(summary["sound"]))   # 60 < 100 triggers
        enough = dict(summary["sound"], n=100)
        self.assertTrue(ambient_report.passes(enough))


if __name__ == "__main__":
    unittest.main()
