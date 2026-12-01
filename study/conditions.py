"""Study conditions: the full game vs. the movement-only baseline.

The proposal's within-subject study compares:
    full      the environment-integrated game: physical objects (portals,
              keys, gates, wall markers) on the board, plus ambient feedback
    baseline  movement-only: same projection and same floor steering, but an
              empty board and no ambient feedback

Everything else (speed, grid, steering, d-pad panel, tutorial) is identical,
so the comparison isolates the room integration.

The scanned (or demo) layout is kept while in baseline, so a session can
switch back and forth between rounds without rescanning the wall.
Ambient code should check `ambient_enabled` before reacting to events.
"""

from engine import Layout

FULL = "full"
BASELINE = "baseline"
CONDITIONS = (FULL, BASELINE)


class Conditions:
    def __init__(self, condition=FULL, full_layout=None):
        if condition not in CONDITIONS:
            raise ValueError(f"unknown condition {condition!r}; use one of {CONDITIONS}")
        self.current = condition
        self.full_layout = full_layout or Layout()

    @property
    def is_full(self):
        return self.current == FULL

    @property
    def scanning_allowed(self):
        """Objects aren't part of the baseline, so there's nothing to scan."""
        return self.is_full

    @property
    def ambient_enabled(self):
        return self.is_full

    def layout(self):
        """What the board should hold in the current condition."""
        return self.full_layout if self.is_full else Layout()

    def toggle(self):
        self.current = BASELINE if self.is_full else FULL
        return self.current

    def describe(self):
        if self.is_full:
            return "Condition: FULL (physical objects on)"
        return "Condition: BASELINE (movement only, no objects)"
