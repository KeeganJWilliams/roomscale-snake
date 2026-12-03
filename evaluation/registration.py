"""Projection registration error (objective O3: median <= 5 cm across at
least 12 control points).

The game projects the four calibration corners plus test markers at known
grid positions. The camera pipeline calibrates from the corners exactly as a
real scan does, then says where it thinks each test marker is. The error is
the distance between where the game drew a marker and where the pipeline
puts it: how far off the game would be about a paper marker stuck there.

Errors are in grid cells; pass the measured cell size (projected grid width
divided by the number of columns) to get centimetres.
"""

import csv
import logging
import pathlib
import statistics
import time
from dataclasses import dataclass

import numpy as np

from objects.calibration import CORNER_CELLS, Calibration, CalibrationError
from objects.markers import CORNER_IDS

log = logging.getLogger(__name__)

TARGET_CM = 5.0
MIN_POINTS = 12
POINT_SIZE = 1.5          # black square of each test marker, in cells
FIRST_POINT_ID = 10       # 10, 11, ... (only used on this screen, never as game objects)
DEFAULT_DIR = pathlib.Path(__file__).resolve().parent.parent / "telemetry" / "logs"


@dataclass(frozen=True)
class ControlPoint:
    id: int
    x: float      # centre, in grid units
    y: float

    def square(self):
        """(left, top, size) of its black square, in grid units."""
        half = POINT_SIZE / 2
        return self.x - half, self.y - half, POINT_SIZE


def control_points(width, height, cols=4, rows=3):
    """cols x rows points spread evenly over the board, clear of the
    calibration corners: 12 by default, the O3 minimum."""
    # Half a cell of white between a point and the corner blocks: each marker
    # needs a clear border to be detected.
    margin = CORNER_CELLS + 0.5 + POINT_SIZE / 2
    xs = np.linspace(margin, width - margin, cols)
    ys = np.linspace(margin, height - margin, rows)
    points, next_id = [], FIRST_POINT_ID
    for y in ys:
        for x in xs:
            points.append(ControlPoint(next_id, float(x), float(y)))
            next_id += 1
    return points


@dataclass
class PointResult:
    point: ControlPoint
    measured: tuple = None    # (x, y) in grid units, or None if never detected
    frames_seen: int = 0

    @property
    def error_cells(self):
        if self.measured is None:
            return None
        return float(np.hypot(self.measured[0] - self.point.x,
                              self.measured[1] - self.point.y))


@dataclass
class RegistrationResult:
    points: list
    calibration: Calibration
    cell_cm: float = None
    frames: int = 0

    @property
    def errors_cells(self):
        return [p.error_cells for p in self.points if p.error_cells is not None]

    @property
    def missing(self):
        return [p for p in self.points if p.measured is None]

    def to_cm(self, cells):
        return None if cells is None or not self.cell_cm else cells * self.cell_cm

    @property
    def median_cells(self):
        return statistics.median(self.errors_cells) if self.errors_cells else None

    @property
    def max_cells(self):
        return max(self.errors_cells) if self.errors_cells else None

    @property
    def passed(self):
        """Needs the cell size: the target is in centimetres."""
        median_cm = self.to_cm(self.median_cells)
        return (median_cm is not None and median_cm <= TARGET_CM
                and len(self.errors_cells) >= MIN_POINTS)

    def summary_lines(self):
        n = len(self.errors_cells)
        lines = []
        if self.cell_cm:
            verdict = "PASS" if self.passed else "FAIL"
            lines.append(f"median {self.to_cm(self.median_cells):.1f} cm, "
                         f"max {self.to_cm(self.max_cells):.1f} cm over {n} points  "
                         f"{verdict}")
        elif n:
            lines.append(f"median {self.median_cells:.2f} cells, max {self.max_cells:.2f} "
                         f"cells over {n} points (add --cell-cm for centimetres)")
        lines.append(f"target: median <= {TARGET_CM:.0f} cm over >= {MIN_POINTS} points")
        if self.missing:
            lines.append("not detected: " + ", ".join(f"ID {p.point.id}" for p in self.missing))
        return lines


def measure(detections_per_frame, width, height, points, cell_cm=None, min_fraction=0.6):
    """Calibrate from the corners (averaged over frames, as a scan does) and
    locate each control point (its centre averaged over the frames it was
    seen in). Raises CalibrationError if the corners aren't visible."""
    n = len(detections_per_frame)
    need = max(1, int(np.ceil(min_fraction * n)))

    corners = {i: [] for i in CORNER_IDS}
    centers = {p.id: [] for p in points}
    for detections in detections_per_frame:
        for d in detections:
            if d.id in corners:
                corners[d.id].append(d.corners)
            elif d.id in centers:
                centers[d.id].append(d.center)
    observed = {i: np.mean(c, axis=0) for i, c in corners.items() if len(c) >= need}
    calibration = Calibration.from_corners(observed, width, height)

    results = []
    for p in points:
        seen = centers[p.id]
        measured = None
        if len(seen) >= need:
            gx, gy = calibration.to_grid([np.mean(seen, axis=0)])[0]
            measured = (float(gx), float(gy))
        results.append(PointResult(p, measured, len(seen)))
    return RegistrationResult(results, calibration, cell_cm, n)


def write_registration_log(result, directory=None):
    """One row per control point plus a summary row. Returns the path or None."""
    directory = pathlib.Path(directory or DEFAULT_DIR)
    path = directory / f"registration_{time.strftime('%Y%m%d_%H%M%S')}.csv"
    header = ("point_id", "expected_x", "expected_y", "measured_x", "measured_y",
              "error_cells", "error_cm", "frames_seen")

    def fmt(v, digits=3):
        return "" if v is None else f"{v:.{digits}f}"

    try:
        directory.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            for r in result.points:
                mx, my = r.measured if r.measured else (None, None)
                writer.writerow([r.point.id, fmt(r.point.x), fmt(r.point.y), fmt(mx),
                                 fmt(my), fmt(r.error_cells), fmt(result.to_cm(r.error_cells), 2),
                                 r.frames_seen])
            writer.writerow(["MEDIAN", "", "", "", "", fmt(result.median_cells),
                             fmt(result.to_cm(result.median_cells), 2), result.frames])
            writer.writerow(["MAX", "", "", "", "", fmt(result.max_cells),
                             fmt(result.to_cm(result.max_cells), 2), ""])
    except OSError:
        log.exception("could not write registration log %s", path)
        return None
    log.info("registration log -> %s", path)
    return path


__all__ = ["CalibrationError", "ControlPoint", "RegistrationResult", "control_points",
           "measure", "write_registration_log"]
