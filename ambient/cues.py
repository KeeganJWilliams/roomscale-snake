"""Which ambient cue each game event gets.

A Cue is what the room does for one event: a color for the ambient display
to flash, a sound to play, and a short label. Pure data, so it can be
tested without a window or a speaker.

Not every event has a cue: turns are too frequent, and pause/resume only
change the display's status line (they aren't counted as triggers).
"""

from dataclasses import dataclass

from engine import EventType
from render.screen import KEY_COLORS, PORTAL_COLORS

FOOD = (60, 220, 90)
CRASH = (235, 40, 40)
START = (80, 140, 255)
WIN = (255, 215, 60)


@dataclass(frozen=True)
class Cue:
    name: str          # stable id, used in the logs
    color: tuple       # RGB the ambient display flashes
    sound: str         # name in ambient.sounds.SOUNDS
    label: str         # big text on the ambient display


def _portal_color(game, cell):
    """Same color the projection uses for that portal pair."""
    for i, pair in enumerate(game.layout.portals):
        if cell in pair:
            return PORTAL_COLORS[i % len(PORTAL_COLORS)]
    return PORTAL_COLORS[0]


def cue_for(event, game):
    """The Cue for an engine Event, or None if it gets no ambient output."""
    t, d = event.type, event.data
    if t is EventType.GAME_START:
        return Cue("game_start", START, "start", "GO!")
    if t is EventType.FOOD_EATEN:
        return Cue("food", FOOD, "food", f"+1  ({d.get('score', game.score)})")
    if t is EventType.COLLISION:
        return Cue("crash", CRASH, "crash", "CRASH")
    if t is EventType.GAME_OVER and d.get("won"):
        # A crash already got its cue on COLLISION; only a win is new here.
        return Cue("win", WIN, "win", "YOU WIN!")
    if t is EventType.PORTAL_USED:
        return Cue("portal", _portal_color(game, d.get("entry")), "portal", "PORTAL")
    if t is EventType.KEY_COLLECTED:
        color = KEY_COLORS[d.get("key_id", 0) % len(KEY_COLORS)]
        return Cue("key", color, "key", "KEY!")
    if t is EventType.GATE_UNLOCKED:
        color = KEY_COLORS[d.get("gate_id", 0) % len(KEY_COLORS)]
        return Cue("gate", color, "gate", "GATE OPEN")
    return None
