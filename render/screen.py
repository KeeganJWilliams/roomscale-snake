import time

import pygame

from engine import GameState
from objects.calibration import calibration_marker_bitmap, corner_cells, corner_targets

BACKGROUND = (12, 14, 20)
BORDER = (70, 78, 96)
WALL = (110, 116, 130)
FOOD = (235, 70, 80)
SNAKE_HEAD = (120, 230, 120)
SNAKE_BODY = (60, 170, 80)
TEXT = (235, 235, 235)
# One color per portal pair and per key/gate id, so players can see what
# goes with what. Portals and keys/gates use separate sets so a portal is
# never mistaken for a gate. Colors wrap around if there are more ids.
PORTAL_COLORS = [
    (80, 160, 255),   # blue
    (40, 220, 210),   # teal
    (255, 255, 255),  # white
]
KEY_COLORS = [
    (255, 170, 40),   # orange
    (200, 90, 255),   # purple
    (255, 230, 70),   # yellow
    (255, 120, 190),  # pink
]
OVERLAY = (0, 0, 0, 160)
NOTICE_BG = (0, 0, 0, 200)
WARNING = (255, 200, 90)
CALIBRATION_BG = (255, 255, 255)
SCAN_TEXT = (150, 150, 150)
GRID_LINE = (95, 105, 125)
TUTORIAL_BAND = 104   # height of the prompt band at the top
NO_MARKER = (200, 60, 60, 90)   # translucent red: corner blocks + snake start

# The on-screen d-pad mirrors the taped floor pad: lit zones are the ones
# the FP2 currently reports, so a player can see the sensor keeping up.
DPAD_DEAD = (26, 29, 38)
DPAD_IDLE = (46, 52, 66)
DPAD_EDGE = (70, 78, 96)
DPAD_GLYPH = (150, 158, 176)
DPAD_ON = (120, 230, 120)
DPAD_CENTER_ON = (90, 165, 255)

HUD_HEIGHT = 40
GUTTER = 10
# Below this the leftover strip is too cramped for a readable pad.
DPAD_MIN_PX = 120
# 3x3 pad: corners are the unassigned dead zones on the floor.
DPAD_CELLS = {"up": (1, 0), "left": (0, 1), "center": (1, 1),
              "right": (2, 1), "down": (1, 2)}
DPAD_DEAD_CELLS = ((0, 0), (2, 0), (0, 2), (2, 2))


def compute_layout(width, height, cols, rows):
    """Place the play area and, in the leftover space, the d-pad panel.

    The cell size is worked out from the whole window first, so the play
    area is exactly the size it would be with no d-pad at all. Whatever
    is left over becomes the panel and the grid shifts off it; if there is
    too little to be legible, the panel is None and the grid stays
    centred as before.
    """
    cell = max(1, min(width // cols, (height - HUD_HEIGHT) // rows))
    grid_w, grid_h = cell * cols, cell * rows
    slack_x = width - grid_w
    slack_y = height - HUD_HEIGHT - grid_h

    if slack_x >= DPAD_MIN_PX and slack_x >= slack_y:
        # Widest strip is beside the grid: pad on the right, grid flush left.
        return (cell, 0, HUD_HEIGHT + slack_y // 2,
                pygame.Rect(grid_w, HUD_HEIGHT, slack_x, height - HUD_HEIGHT))
    if slack_y >= DPAD_MIN_PX:
        # Widest strip is below: pad along the bottom, grid pushed up.
        return (cell, slack_x // 2, HUD_HEIGHT,
                pygame.Rect(0, HUD_HEIGHT + grid_h, width, slack_y))
    return cell, slack_x // 2, HUD_HEIGHT + slack_y // 2, None


class ScreenRenderer:
    """Draws the game to a pygame surface. Reads game state, never changes it.

    The grid is scaled to fit the window and centered, so resizing or
    switching to the projector's resolution just works. Keystone is
    handled by the projector itself, so no warping happens here.
    """

    def __init__(self, game, pad_state=None):
        self.game = game
        # Optional callable returning the live pad state (.occupied, .lost).
        # None for keyboard-only play, where the pad is drawn as a legend.
        self.pad_state = pad_state
        self.font = pygame.font.Font(None, 32)
        self.big_font = pygame.font.Font(None, 64)
        self.small_font = pygame.font.Font(None, 26)
        self.prompt_font = pygame.font.Font(None, 48)
        self._notice = None
        self._marker_cache = {}
        # Show cell lines and no-marker cells between rounds. main.py turns
        # this on when a camera is set up for scanning.
        self.placement_grid = False
        # Zone the tutorial wants the player to step into; outlined on the pad.
        self.pad_target = None

    def _layout(self, surface):
        grid = self.game.grid
        width, height = surface.get_size()
        return compute_layout(width, height, grid.width, grid.height)

    def draw(self, surface, hud=True):
        surface.fill(BACKGROUND)
        cell, left, top, panel = self._layout(surface)

        def rect(x, y, inset=0):
            return pygame.Rect(left + x * cell + inset, top + y * cell + inset,
                               cell - 2 * inset, cell - 2 * inset)

        grid = self.game.grid
        pygame.draw.rect(surface, BORDER,
                         (left, top, cell * grid.width, cell * grid.height), 2)
        for x, y in grid.walls:
            pygame.draw.rect(surface, WALL, rect(x, y))
        self._draw_objects(surface, cell, rect)

        if self.game.food is not None:
            pygame.draw.rect(surface, FOOD, rect(*self.game.food, inset=cell // 6),
                             border_radius=cell // 3)

        for i, (x, y) in enumerate(self.game.snake.body):
            color = SNAKE_HEAD if i == 0 else SNAKE_BODY
            pygame.draw.rect(surface, color, rect(x, y, inset=1), border_radius=cell // 5)

        if panel is not None:
            self._draw_dpad(surface, panel)
        if hud:
            self._draw_hud(surface)
        self._draw_overlay(surface, cell, left, top)
        self._draw_notice(surface)

    @staticmethod
    def _color(index, palette):
        return palette[index % len(palette)]

    def _draw_objects(self, surface, cell, rect):
        game = self.game
        thick = max(2, cell // 8)

        # Portals: a ring in the pair's color.
        for i, pair in enumerate(game.layout.portals):
            for x, y in pair:
                pygame.draw.ellipse(surface, self._color(i, PORTAL_COLORS), rect(x, y, inset=cell // 10),
                                    thick)

        # Gates: solid with bars while locked, a faint outline once open.
        for (x, y), gate_id in game.layout.gates.items():
            color = self._color(gate_id, KEY_COLORS)
            r = rect(x, y)
            if (x, y) in game.locked_gates:
                pygame.draw.rect(surface, color, r)
                for i in range(1, 3):
                    bx = r.left + r.width * i // 3
                    pygame.draw.line(surface, BACKGROUND, (bx, r.top), (bx, r.bottom - 1),
                                     max(1, thick // 2))
            else:
                pygame.draw.rect(surface, color, r, 1)

        # Keys: a diamond in the color of the gates they open.
        for (x, y), key_id in game.keys.items():
            r = rect(x, y, inset=cell // 5)
            points = [r.midtop, r.midright, r.midbottom, r.midleft]
            pygame.draw.polygon(surface, self._color(key_id, KEY_COLORS), points)

    def _draw_dpad(self, surface, panel):
        """Draw the floor d-pad, lighting the zones the sensor reports.

        Purely a mirror of the input state: with no sensor attached it is
        still drawn, unlit, as a legend for the taped layout.
        """
        state = self.pad_state() if self.pad_state is not None else None
        occupied = frozenset(getattr(state, "occupied", None) or ())
        lost = bool(getattr(state, "lost", False))

        pad = panel.inflate(-2 * GUTTER, -2 * GUTTER)
        caption_h = self.small_font.get_height() + GUTTER
        size = min(pad.width, pad.height - caption_h)
        if size < DPAD_MIN_PX:
            return

        cell = size // 3
        side = cell * 3
        ox = pad.centerx - side // 2
        oy = pad.top + max(0, (pad.height - caption_h - side) // 2)
        gap = max(2, cell // 14)
        radius = max(3, cell // 8)

        def cell_rect(cx, cy):
            return pygame.Rect(ox + cx * cell, oy + cy * cell,
                               cell, cell).inflate(-2 * gap, -2 * gap)

        # Unassigned corners, so the shape reads as the floor layout.
        for cx, cy in DPAD_DEAD_CELLS:
            pygame.draw.rect(surface, DPAD_DEAD, cell_rect(cx, cy),
                             border_radius=radius)

        for name, (cx, cy) in DPAD_CELLS.items():
            r = cell_rect(cx, cy)
            active = name in occupied and not lost
            if active:
                fill = DPAD_CENTER_ON if name == "center" else DPAD_ON
            else:
                fill = DPAD_IDLE
            pygame.draw.rect(surface, fill, r, border_radius=radius)
            pygame.draw.rect(surface, DPAD_EDGE, r, 2, border_radius=radius)
            if name == self.pad_target:
                pygame.draw.rect(surface, WARNING, r.inflate(gap * 2, gap * 2),
                                 max(3, gap), border_radius=radius)
            glyph = BACKGROUND if active else DPAD_GLYPH
            if name == "center":
                pygame.draw.circle(surface, glyph, r.center,
                                   max(3, min(r.width, r.height) // 7), 2)
            else:
                self._draw_arrow(surface, r, name, glyph)

        if self.pad_state is None:
            caption = "floor d-pad"
        elif lost:
            caption = "no player on pad"
        elif occupied:
            caption = " + ".join(sorted(occupied))
        else:
            caption = "pad empty"
        label = self.small_font.render(caption, True, DPAD_GLYPH)
        surface.blit(label, label.get_rect(midtop=(pad.centerx, oy + side + GUTTER)))
        # Stepping toward the wall is UP, the one mapping players get wrong.
        wall = self.small_font.render("wall", True, DPAD_GLYPH)
        surface.blit(wall, wall.get_rect(midbottom=(pad.centerx, oy - 2)))

    @staticmethod
    def _draw_arrow(surface, r, name, color):
        cx, cy = r.center
        h = max(3, min(r.width, r.height) // 4)
        if name == "up":
            points = [(cx, cy - h), (cx - h, cy + h), (cx + h, cy + h)]
        elif name == "down":
            points = [(cx, cy + h), (cx - h, cy - h), (cx + h, cy - h)]
        elif name == "left":
            points = [(cx - h, cy), (cx + h, cy - h), (cx + h, cy + h)]
        else:
            points = [(cx + h, cy), (cx - h, cy - h), (cx - h, cy + h)]
        pygame.draw.polygon(surface, color, points)

    def _draw_hud(self, surface):
        text = f"Score: {self.game.score}    Best: {self.game.best}"
        surface.blit(self.font.render(text, True, TEXT), (12, 10))

    def _draw_overlay(self, surface, cell, left, top):
        state = self.game.state
        if state is GameState.PLAYING:
            return

        between_rounds = state in (GameState.READY, GameState.GAME_OVER)
        if state is GameState.READY:
            lines = ["ROOM-SCALE SNAKE", "Press SPACE to start"]
        elif state is GameState.PAUSED:
            lines = ["PAUSED", "Press P to resume"]
        else:
            title = "YOU WIN!" if self.game.won else "GAME OVER"
            lines = [title, f"Score: {self.game.score}", "Press SPACE to play again"]
        if state is GameState.READY:
            lines.append("Press T for the tutorial")
        if between_rounds and self.placement_grid:
            lines.append("Press C to scan markers")

        shade = pygame.Surface(surface.get_size(), pygame.SRCALPHA)
        shade.fill(OVERLAY)
        surface.blit(shade, (0, 0))
        # Drawn on top of the shade so it stays bright enough to place markers by.
        if between_rounds and self.placement_grid:
            self._draw_placement_grid(surface, cell, left, top)

        cx, cy = surface.get_width() // 2, surface.get_height() // 2
        y = cy - 40 * (len(lines) - 1) // 2
        for i, line in enumerate(lines):
            font = self.big_font if i == 0 else self.font
            label = font.render(line, True, TEXT)
            surface.blit(label, label.get_rect(center=(cx, y)))
            y += 50 if i == 0 else 36

    # --- direction accuracy test ----------------------------------------------

    def draw_accuracy(self, surface, test):
        """Prompt screen for evaluation.AccuracyTest: one big instruction in
        the board area, progress on top, and the d-pad panel outlining the
        square to step into."""
        surface.fill(BACKGROUND)
        cell, left, top, panel = self._layout(surface)
        grid = self.game.grid
        board = pygame.Rect(left, top, cell * grid.width, cell * grid.height)
        pygame.draw.rect(surface, BORDER, board, 2)

        s = test.stats()
        done = min(len(test.trials), test.total)
        status = (f"Accuracy test  {done}/{test.total}   correct {s['correct']}   "
                  "X = tester stepped wrong (redo)   ESC = stop")
        surface.blit(self.small_font.render(status, True, SCAN_TEXT), (12, 10))

        title, subtitle, tone = test.prompt_lines()
        color = {"good": SNAKE_HEAD, "bad": FOOD, "warn": WARNING}.get(tone, TEXT)
        font = self.big_font if tone in ("prompt", "good", "bad") else self.prompt_font
        label = font.render(title, True, color)
        surface.blit(label, label.get_rect(center=(board.centerx, board.centery - 30)))
        if subtitle:
            sub = self.font.render(subtitle, True, SCAN_TEXT)
            surface.blit(sub, sub.get_rect(center=(board.centerx, board.centery + 20)))

        if test.complete:
            lines = [f"{d}: {ok}/{n}" for d, (ok, n) in s["per_direction"].items()]
            lines.append("mistakes: " + (", ".join(
                f"{e}->{g} x{n}" for (e, g), n in s["mistakes"].most_common()) or "none"))
            lines.append("X = redo the last trial    SPACE / ESC = done")
            y = board.centery + 60
            for line in lines:
                text = self.small_font.render(line, True, SCAN_TEXT)
                surface.blit(text, text.get_rect(center=(board.centerx, y)))
                y += 28

        if panel is not None:
            self.pad_target = test.target_zone
            try:
                self._draw_dpad(surface, panel)
            finally:
                self.pad_target = None
        self._draw_notice(surface)

    # --- tutorial -------------------------------------------------------------

    def draw_tutorial(self, surface, tutorial):
        """Draw the tutorial: its board (with the d-pad panel, outlining the
        square the current step wants), then a prompt band across the top."""
        main_game, self.game = self.game, tutorial.game
        self.pad_target = tutorial.step.target_zone
        try:
            self.draw(surface, hud=False)
        finally:
            self.game = main_game
            self.pad_target = None

        step = tutorial.step
        width = surface.get_width()
        band = pygame.Surface((width, TUTORIAL_BAND), pygame.SRCALPHA)
        band.fill(NOTICE_BG)
        surface.blit(band, (0, 0))

        number, total = tutorial.progress
        if step.kind != "done":
            surface.blit(self.small_font.render(f"Tutorial {number}/{total}    "
                                                "N = skip step, ESC = leave", True,
                                                SCAN_TEXT), (12, 8))
        title = self.prompt_font.render(step.title, True, TEXT)
        surface.blit(title, title.get_rect(midtop=(width // 2, 30)))
        if step.subtitle:
            sub = self.font.render(step.subtitle, True, SCAN_TEXT)
            surface.blit(sub, sub.get_rect(midtop=(width // 2, 74)))
        if tutorial.hint:
            hint = self.font.render(tutorial.hint, True, WARNING)
            surface.blit(hint, hint.get_rect(midtop=(width // 2, TUTORIAL_BAND + 8)))


    # --- marker placement ---------------------------------------------------

    def _draw_placement_grid(self, surface, cell, left, top):
        """Cell lines plus shaded no-marker cells, shown between rounds so
        whoever sets up the level can see which cell a marker will land in."""
        grid = self.game.grid
        blocked = corner_cells(grid.width, grid.height) | set(self.game.start_cells())
        shade = pygame.Surface((cell, cell), pygame.SRCALPHA)
        shade.fill(NO_MARKER)
        for x, y in blocked:
            surface.blit(shade, (left + x * cell, top + y * cell))

        right, bottom = left + cell * grid.width, top + cell * grid.height
        for x in range(1, grid.width):
            px = left + x * cell
            pygame.draw.line(surface, GRID_LINE, (px, top), (px, bottom - 1))
        for y in range(1, grid.height):
            py = top + y * cell
            pygame.draw.line(surface, GRID_LINE, (left, py), (right - 1, py))
        pygame.draw.rect(surface, GRID_LINE, (left, top, right - left, bottom - top), 2)

    # --- scan results -------------------------------------------------------

    def show_notice(self, lines, seconds=8.0):
        """Show a few lines (e.g. scan results) along the bottom for a while."""
        self._notice = (list(lines), time.monotonic() + seconds)

    def _draw_notice(self, surface):
        if not self._notice:
            return
        lines, expires = self._notice
        if time.monotonic() > expires:
            self._notice = None
            return
        line_h = 26
        height = 16 + line_h * len(lines)
        box = pygame.Surface((surface.get_width(), height), pygame.SRCALPHA)
        box.fill(NOTICE_BG)
        top = surface.get_height() - height
        surface.blit(box, (0, top))
        for i, line in enumerate(lines):
            color = WARNING if i > 0 else TEXT
            surface.blit(self.small_font.render(line, True, color), (12, top + 8 + i * line_h))

    # --- calibration screen -------------------------------------------------

    def draw_calibration(self, surface):
        """Plain white frame with the four calibration markers in the grid's
        corners. Shown while the camera scans: white lights the paper markers
        and no game graphics cover them."""
        surface.fill(CALIBRATION_BG)
        cell, left, top, _panel = self._layout(surface)
        grid = self.game.grid
        for marker_id, (gx, gy, size) in corner_targets(grid.width, grid.height).items():
            px = max(6, round(size * cell))
            surface.blit(self._calibration_marker(marker_id, px),
                         (round(left + gx * cell), round(top + gy * cell)))
        label = self.font.render("Scanning markers... keep clear of the wall", True,
                                 SCAN_TEXT)
        surface.blit(label, label.get_rect(center=(surface.get_width() // 2,
                                                   top + cell * grid.height // 2)))

    # --- registration error test ----------------------------------------------

    def draw_registration(self, surface, points):
        """Calibration screen plus test markers at known grid positions
        (evaluation.registration). The label goes above the board so it
        can't cover a marker."""
        surface.fill(CALIBRATION_BG)
        cell, left, top, _panel = self._layout(surface)
        grid = self.game.grid
        squares = [(i, t) for i, t in corner_targets(grid.width, grid.height).items()]
        squares += [(p.id, p.square()) for p in points]
        for marker_id, (gx, gy, size) in squares:
            px = max(6, round(size * cell))
            surface.blit(self._calibration_marker(marker_id, px),
                         (round(left + gx * cell), round(top + gy * cell)))
        label = self.small_font.render("Measuring registration... keep clear of the wall",
                                       True, SCAN_TEXT)
        surface.blit(label, (12, 10))

    def draw_registration_result(self, surface, result):
        """Each control point: a ring where the game drew it, a dot where the
        camera pipeline put it, and its error. Green within the target."""
        from evaluation.registration import TARGET_CM

        surface.fill(BACKGROUND)
        cell, left, top, _panel = self._layout(surface)
        grid = self.game.grid
        pygame.draw.rect(surface, BORDER, (left, top, cell * grid.width, cell * grid.height), 2)

        def screen(x, y):
            return round(left + x * cell), round(top + y * cell)

        for r in result.points:
            expected = screen(r.point.x, r.point.y)
            if r.measured is None:
                pygame.draw.circle(surface, FOOD, expected, max(6, cell // 3), 2)
                text = "not seen"
                color = FOOD
            else:
                err = r.error_cells
                cm = result.to_cm(err)
                ok = cm is None or cm <= TARGET_CM
                color = SNAKE_HEAD if ok else FOOD
                pygame.draw.circle(surface, BORDER, expected, max(6, cell // 3), 2)
                pygame.draw.line(surface, color, expected, screen(*r.measured), 2)
                pygame.draw.circle(surface, color, screen(*r.measured), 4)
                text = f"{cm:.1f} cm" if cm is not None else f"{err:.2f} cells"
            label = self.small_font.render(text, True, color)
            surface.blit(label, label.get_rect(midtop=(expected[0], expected[1] + cell // 2)))

        y = 8
        for i, line in enumerate(result.summary_lines()):
            color = TEXT if i == 0 else SCAN_TEXT
            text = self.font.render(line, True, color) if i == 0 else \
                self.small_font.render(line, True, color)
            surface.blit(text, (12, y))
            y += text.get_height() + 2
        hint = self.small_font.render("R = measure again    SPACE / ESC = done", True, SCAN_TEXT)
        surface.blit(hint, hint.get_rect(bottomleft=(12, surface.get_height() - 8)))
        self._draw_notice(surface)

    def _calibration_marker(self, marker_id, px):
        key = (marker_id, px)
        cache = self._marker_cache
        if key not in cache:
            bitmap = calibration_marker_bitmap(marker_id, bit_px=max(1, px // 6))
            rgb = bitmap[:, :, None].repeat(3, axis=2)
            # surfarray is (x, y), numpy images are (row, col): transpose.
            small = pygame.surfarray.make_surface(rgb.transpose(1, 0, 2))
            cache[key] = pygame.transform.scale(small, (px, px))   # nearest-neighbor
        return cache[key]
