"""The ambient display: a second screen beside the projection (the laptop's
own screen, or a TV) that glows with the color of each game event, like
the Hue edge-glow planned in the proposal, and shows the score.

Drawing only reads the game; it never changes game state.
"""

import time

import pygame

from engine import GameState

FLASH_S = 0.7    # how long a flash takes to fade back to the base glow
LABEL_S = 1.4    # how long the event label stays up

# Dim glow for each game state, under the flashes.
BASE = {
    GameState.READY: (14, 22, 48),
    GameState.PLAYING: (8, 34, 20),
    GameState.PAUSED: (52, 40, 8),
    GameState.GAME_OVER: (44, 10, 10),
}
TEXT = (240, 240, 240)
DIM_TEXT = (190, 190, 190)


def _mix(a, b, w):
    return tuple(int(x + (y - x) * w) for x, y in zip(a, b))


def _readable_on(color):
    """Black text on light flashes, white on dark ones."""
    r, g, b = color
    return (15, 15, 15) if 0.299 * r + 0.587 * g + 0.114 * b > 150 else TEXT


class AmbientPanel:
    def __init__(self, game, enabled=lambda: True, clock=time.monotonic):
        self.game = game
        self.enabled = enabled
        self.clock = clock
        self.cue = None
        self.cue_at = None
        self._fonts = {}

    def flash(self, cue):
        self.cue = cue
        self.cue_at = self.clock()

    def _font(self, size):
        size = max(12, int(size))
        if size not in self._fonts:
            self._fonts[size] = pygame.font.Font(None, size)
        return self._fonts[size]

    def color(self):
        """Background color right now: base glow plus a fading flash."""
        base = BASE.get(self.game.state, BASE[GameState.READY])
        if self.cue is None:
            return base
        age = self.clock() - self.cue_at
        if age >= FLASH_S:
            return base
        return _mix(base, self.cue.color, (1 - age / FLASH_S) ** 1.5)

    def lines(self):
        """(text, size as a fraction of the height) top to bottom."""
        g = self.game
        out = []
        if self.cue is not None and self.clock() - self.cue_at < LABEL_S:
            out.append((self.cue.label, 0.22))
        elif g.state is GameState.PAUSED:
            out.append(("PAUSED", 0.2))
        elif g.state is GameState.GAME_OVER:
            out.append(("GAME OVER", 0.2))
        elif g.state is GameState.READY:
            out.append(("READY", 0.2))
        out.append((f"Score {g.score}", 0.16))
        out.append((f"Best {g.best}", 0.09))
        return out

    def draw(self, surface):
        if not self.enabled():
            surface.fill((0, 0, 0))   # baseline condition: no ambient output
            return
        bg = self.color()
        surface.fill(bg)
        w, h = surface.get_size()
        fg = _readable_on(bg)
        rendered = []
        for i, (text, frac) in enumerate(self.lines()):
            color = fg if i < 2 else _mix(fg, bg, 0.3)
            rendered.append(self._font(h * frac).render(text, True, color))
        gap = h * 0.03
        total = sum(r.get_height() for r in rendered) + gap * (len(rendered) - 1)
        y = (h - total) / 2
        for r in rendered:
            surface.blit(r, ((w - r.get_width()) / 2, y))
            y += r.get_height() + gap
