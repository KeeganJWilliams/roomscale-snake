"""Sound effects, synthesized in code so there are no audio files to ship
or license. Each entry is a short int16 stereo clip at RATE.

Play them through a local speaker (pygame.mixer), not the Echo: the Echo
goes through the cloud and would add seconds of delay.
"""

import numpy as np

RATE = 44100
VOLUME = 0.5   # of full scale, before the system volume


def _t(seconds):
    return np.arange(int(RATE * seconds)) / RATE


def _env(n, attack=0.005, release=0.08):
    """Linear attack, exponential-ish release, so clips don't click."""
    env = np.ones(n)
    a = max(1, int(RATE * attack))
    r = max(1, min(n - a, int(RATE * release)))
    env[:a] = np.linspace(0, 1, a)
    env[-r:] *= np.linspace(1, 0, r) ** 2
    return env


def _tone(freq, seconds, shape="sine"):
    t = _t(seconds)
    if callable(freq):          # sweep: freq(t) in Hz
        phase = 2 * np.pi * np.cumsum(freq(t)) / RATE
    else:
        phase = 2 * np.pi * freq * t
    if shape == "square":
        wave = np.sign(np.sin(phase)) * 0.5
    elif shape == "triangle":
        wave = 2 / np.pi * np.arcsin(np.sin(phase))
    else:
        wave = np.sin(phase)
    return wave * _env(len(t))


def _notes(freqs, each, shape="square", gap=0.01):
    parts = []
    for f in freqs:
        parts.append(_tone(f, each, shape))
        parts.append(np.zeros(int(RATE * gap)))
    return np.concatenate(parts)


def _noise(seconds, rng):
    n = int(RATE * seconds)
    return rng.uniform(-1, 1, n) * _env(n, release=seconds * 0.9)


def _clip(mono):
    mono = mono / max(1e-9, np.max(np.abs(mono))) * VOLUME * 32767
    mono = mono.astype(np.int16)
    return np.ascontiguousarray(np.column_stack([mono, mono]))


def build():
    """{name: int16 array of shape (samples, 2)}."""
    rng = np.random.default_rng(7)
    crash = np.concatenate([
        _noise(0.18, rng) * 0.8 + _tone(lambda t: 180 - 300 * t, 0.18, "square") * 0.6,
        _tone(lambda t: 120 - 120 * t, 0.25, "triangle"),
    ])
    hiss = _noise(0.5, rng)
    hiss = np.convolve(hiss, np.ones(3) / 3, mode="same")   # soften: a hiss, not static
    start = np.concatenate([_notes([523, 659, 784], 0.07), hiss * 0.35])
    return {
        "start": _clip(start),
        "food": _clip(_tone(lambda t: 600 + 2400 * t, 0.12, "square")),
        "crash": _clip(crash),
        "win": _clip(_notes([523, 659, 784, 1047, 784, 1047], 0.09)),
        "portal": _clip(_tone(lambda t: 300 + 900 * np.sin(np.pi * t / 0.35), 0.35, "sine")),
        "key": _clip(_notes([1319, 1760], 0.08, "triangle")),
        "gate": _clip(_notes([392, 523, 784], 0.08, "triangle")),
    }
