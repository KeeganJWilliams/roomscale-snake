"""Ambient output devices. Each has a `name` (the output class in the logs)
and trigger(cue, trigger), and must call trigger.done(t_ns) or
trigger.fail(reason), now or on a later frame().
"""

import logging
import time

import pygame

from . import sounds
from .panel import AmbientPanel

log = logging.getLogger(__name__)

PANEL_SIZE = (720, 450)
MIXER_BUFFER = 512   # samples: ~12 ms at 44.1 kHz, small enough not to lag


def pre_init_mixer():
    """Call before pygame.init() so the mixer opens with a small buffer."""
    pygame.mixer.pre_init(sounds.RATE, -16, 2, MIXER_BUFFER)


class SoundOutput:
    """Sound effects through the laptop's (or a plugged-in) speaker."""

    name = "sound"

    def __init__(self, clock_ns=time.perf_counter_ns):
        if not pygame.mixer.get_init():
            pygame.mixer.init(sounds.RATE, -16, 2, MIXER_BUFFER)
        _, _, channels = pygame.mixer.get_init()
        pygame.mixer.set_num_channels(16)
        self.clock_ns = clock_ns
        self.sounds = {}
        for name, clip in sounds.build().items():
            if channels == 1:
                clip = clip[:, 0].copy()
            self.sounds[name] = pygame.sndarray.make_sound(clip)

    def trigger(self, cue, trigger):
        channel = self.sounds[cue.sound].play()
        if channel is None:
            trigger.fail("no free mixer channel")
        else:
            trigger.done(self.clock_ns())

    def frame(self):
        pass

    def close(self):
        pass


def _display_position(index):
    """SDL_WINDOWPOS_CENTERED_DISPLAY(index): centered on that monitor."""
    value = 0x2FFF0000 | index
    return (value, value)


class DisplayOutput:
    """A second window: the ambient display. Flashes are drawn on the next
    frame(); the flip time is the output time."""

    name = "display"

    def __init__(self, game, enabled=lambda: True, display=None,
                 clock_ns=time.perf_counter_ns):
        self.panel = AmbientPanel(game, enabled)
        self.clock_ns = clock_ns
        self._waiting = []
        kwargs = {}
        if display is not None:
            kwargs["position"] = _display_position(display)
        self.window = pygame.Window("Room-Scale Snake - ambient display", PANEL_SIZE,
                                    resizable=True, **kwargs)
        if display is not None:
            self.window.set_fullscreen(desktop=True)

    @property
    def open(self):
        return self.window is not None

    def trigger(self, cue, trigger):
        if self.window is None:
            trigger.fail("ambient window closed")
            return
        self.panel.flash(cue)
        self._waiting.append(trigger)

    def frame(self):
        if self.window is None:
            return
        try:
            self.panel.draw(self.window.get_surface())
            self.window.flip()
        except pygame.error as exc:
            log.warning("ambient display failed: %s", exc)
            self._fail_waiting(f"draw failed: {exc}")
            return
        t = self.clock_ns()
        for trigger in self._waiting:
            trigger.done(t)
        self._waiting = []

    def handle_event(self, event):
        """True if this was the ambient window being closed (now handled).
        Keys pressed while this window has focus are left for the game."""
        if (self.window is None or event.type != pygame.WINDOWCLOSE
                or getattr(event, "window", None) is not self.window):
            return False
        log.info("ambient display window closed (game keeps running)")
        self.close()
        return True

    def toggle_fullscreen(self):
        if self.window is None:
            return
        if self.window.fullscreen:
            self.window.set_windowed()
        else:
            self.window.set_fullscreen(desktop=True)

    def _fail_waiting(self, reason):
        for trigger in self._waiting:
            trigger.fail(reason)
        self._waiting = []

    def close(self):
        self._fail_waiting("ambient window closed")
        if self.window is not None:
            self.window.destroy()
            self.window = None
