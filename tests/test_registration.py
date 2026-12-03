"""Registration error (O3): control points, measurement through a tilted
camera, and agreement between the projected screen and the math."""

import csv
import os
import tempfile
import unittest

from evaluation.registration import (MIN_POINTS, CalibrationError, control_points, measure,
                                     write_registration_log)
from objects.calibration import CORNER_CELLS, corner_targets
from objects.detector import MarkerDetector
from tests.test_scan import H, W, camera_view, paste_marker

import numpy as np

CELL_CM = 8.2


def wall_with_points(points, shift=None, skip=(), corners=True):
    """The projected screen as a flat image. shift={id: (dx, dy)} draws that
    marker off its target by (dx, dy) cells; skip leaves markers out."""
    from tests.test_scan import PX

    img = np.full((H * PX, W * PX), 255, dtype=np.uint8)
    if corners:
        for marker_id, square in corner_targets(W, H).items():
            paste_marker(img, marker_id, *square)
    for p in points:
        if p.id in skip:
            continue
        left, top, size = p.square()
        dx, dy = (shift or {}).get(p.id, (0, 0))
        paste_marker(img, p.id, left + dx, top + dy, size)
    return img


def frames(wall, n=5):
    return [MarkerDetector().detect(camera_view(wall))] * n


class TestControlPoints(unittest.TestCase):
    def test_twelve_points_inside_and_clear_of_the_corners(self):
        points = control_points(W, H)
        self.assertEqual(len(points), MIN_POINTS)
        self.assertEqual([p.id for p in points], list(range(10, 22)))
        for p in points:
            left, top, size = p.square()
            self.assertGreaterEqual(left, 0)
            self.assertLessEqual(left + size, W)
            near_x = left < CORNER_CELLS + 0.5 or left + size > W - CORNER_CELLS - 0.5
            near_y = top < CORNER_CELLS + 0.5 or top + size > H - CORNER_CELLS - 0.5
            self.assertFalse(near_x and near_y, f"{p} crowds a corner marker")


class TestMeasure(unittest.TestCase):
    def setUp(self):
        self.points = control_points(W, H)

    def test_accurate_through_a_tilted_camera(self):
        result = measure(frames(wall_with_points(self.points)), W, H, self.points,
                         cell_cm=CELL_CM)
        self.assertEqual(result.missing, [])
        self.assertLess(result.max_cells, 0.05)
        self.assertTrue(result.passed)
        self.assertIn("PASS", result.summary_lines()[0])

    def test_a_marker_drawn_off_target_shows_its_error(self):
        moved = self.points[5].id
        result = measure(frames(wall_with_points(self.points, shift={moved: (1.0, 0)})),
                         W, H, self.points, cell_cm=CELL_CM)
        errors = {r.point.id: r.error_cells for r in result.points}
        self.assertAlmostEqual(errors[moved], 1.0, delta=0.05)
        self.assertAlmostEqual(result.to_cm(errors[moved]), CELL_CM, delta=0.5)
        self.assertLess(result.median_cells, 0.05)     # one bad point doesn't move the median

    def test_big_errors_fail(self):
        shift = {p.id: (0.8, 0) for p in self.points}
        result = measure(frames(wall_with_points(self.points, shift=shift)), W, H,
                         self.points, cell_cm=CELL_CM)
        self.assertGreater(result.to_cm(result.median_cells), 5)
        self.assertFalse(result.passed)

    def test_missing_points_are_reported_and_fail_the_minimum(self):
        result = measure(frames(wall_with_points(self.points, skip={10, 11})), W, H,
                         self.points, cell_cm=CELL_CM)
        self.assertEqual([r.point.id for r in result.missing], [10, 11])
        self.assertFalse(result.passed)                 # only 10 of 12 measured
        self.assertIn("not detected: ID 10, ID 11", result.summary_lines())

    def test_needs_the_cell_size_to_pass(self):
        result = measure(frames(wall_with_points(self.points)), W, H, self.points)
        self.assertFalse(result.passed)
        self.assertIn("--cell-cm", result.summary_lines()[0])

    def test_no_corners_is_a_calibration_error(self):
        with self.assertRaises(CalibrationError):
            measure(frames(wall_with_points(self.points, corners=False)), W, H, self.points)

    def test_log(self):
        result = measure(frames(wall_with_points(self.points)), W, H, self.points,
                         cell_cm=CELL_CM)
        with tempfile.TemporaryDirectory() as tmp:
            path = write_registration_log(result, directory=tmp)
            with open(path, newline="") as handle:
                rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), MIN_POINTS + 2)
        self.assertEqual(rows[-2]["point_id"], "MEDIAN")
        self.assertTrue(rows[0]["error_cm"])


class TestRegistrationScreen(unittest.TestCase):
    """What the renderer projects is what measure() expects: render the real
    screen, detect on its pixels, and the errors come out near zero."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
        import pygame
        pygame.init()
        cls.pygame = pygame

    @classmethod
    def tearDownClass(cls):
        cls.pygame.quit()

    def test_screen_matches_the_math(self):
        from engine import Game
        from render.screen import ScreenRenderer

        game = Game(width=W, height=H)
        renderer = ScreenRenderer(game)
        points = control_points(W, H)
        surface = self.pygame.Surface((1280, 760))
        renderer.draw_registration(surface, points)
        frame = self.pygame.surfarray.array3d(surface).transpose(1, 0, 2)[:, :, ::-1].copy()
        result = measure([MarkerDetector().detect(frame)], W, H, points, cell_cm=CELL_CM)
        self.assertEqual(result.missing, [])
        self.assertLess(result.max_cells, 0.05)

        renderer.draw_registration_result(surface, result)   # draws without error


if __name__ == "__main__":
    unittest.main()
