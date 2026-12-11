"""What the Modulino Pixels (8 LEDs in a row) show. Pure functions, no I/O.

    idle                      off
    someone speaking close    a level meter, green to amber to red (dimmer until it records)
    recording, while you talk the same level meter, full brightness
    recording, once you pause the pulse of what runs next (transcribing), so the
                              strip goes straight from your voice to the work
    waiting for the model     a deep red pulse running along the strip (slower)
    transcribing              an amber pulse
    tidying (the LLM)         a red-orange pulse
    printing                  a gold pulse
    playing                   EQ of what's playing, warm white (unless a memo is on its way)
    mic muted                 all 8 dim red (a Knob press, or switched off in the web UI)
    reminder ringing          orange flash
    knob turned               white bar: the volume, for a moment
    holding to print          a gold bar filling up over the hold (slot or Knob)
"""

from __future__ import annotations

import math

import numpy as np

N = 8
OFF = (0, 0, 0)
Frame = list[tuple[int, int, int]]

# 8 log-spaced bands over the speech range
_EDGES_HZ = np.geomspace(120, 6000, N + 1)


def band_levels(x: np.ndarray, sr: int) -> np.ndarray:
    """dBFS of each of the 8 bands in a block (float32 audio, -1..1)."""
    if len(x) < 32:
        return np.full(N, -90.0)
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    freqs = np.fft.rfftfreq(len(x), 1 / sr)
    out = np.empty(N)
    norm = (np.hanning(len(x)).sum() / 2) ** 2
    for i in range(N):
        sel = (freqs >= _EDGES_HZ[i]) & (freqs < _EDGES_HZ[i + 1])
        e = spec[sel].sum() / norm if sel.any() else 0.0
        out[i] = 10 * np.log10(max(e, 1e-12))
    return out


class Smoother:
    """Fast rise, slow fall, so the EQ reads as bars, not flicker."""

    def __init__(self, rise: float = 0.7, fall: float = 0.18) -> None:
        self.v = np.zeros(N)
        self.rise, self.fall = rise, fall

    def __call__(self, target: np.ndarray) -> np.ndarray:
        k = np.where(target > self.v, self.rise, self.fall)
        self.v = self.v + (target - self.v) * k
        return self.v

    def reset(self) -> None:
        self.v[:] = 0


def _scale(c: tuple[int, int, int], k: float) -> tuple[int, int, int]:
    k = min(1.0, max(0.0, k))
    return (int(c[0] * k), int(c[1] * k), int(c[2] * k))


class Level:
    """The mic's speech-band level to a 0..1 meter, like a desk's: empty 10 dB above the
    room, full at 0 dBFS (clipping), so ordinary talking up close sits in the amber,
    louder words reach the red and the last LED needs near-clipping. Fast rise, slow fall,
    so it reads as a bar, not flicker."""

    def __init__(self, low_db: float = 10.0, top_dbfs: float = 0.0, min_span_db: float = 24.0) -> None:
        self.low, self.top, self.min_span = low_db, top_dbfs, min_span_db
        self.v = 0.0

    def __call__(self, db: float, floor: float) -> float:
        bottom = floor + self.low
        span = max(self.min_span, self.top - bottom)  # a loud room still leaves the meter some range
        target = min(1.0, max(0.0, (db - bottom) / span))
        self.v += (target - self.v) * (0.6 if target > self.v else 0.15)
        return self.v


def meter(level: float, dim: bool = False) -> Frame:
    """A level meter like a mixing desk's: 3 green, 3 amber, 2 red, the top LED of
    the bar partly lit so it moves smoothly."""
    n = max(0.0, min(1.0, level)) * N
    out = []
    for k in range(N):
        c = (0, 255, 0) if k < 3 else (255, 120, 0) if k < 6 else (255, 0, 0)
        lit = min(1.0, max(0.0, n - k))
        out.append(_scale(c, lit * (0.5 if dim else 1.0)) if lit > 0.05 else OFF)
    return out


def eq_playback(heights: np.ndarray) -> Frame:
    warm_white = (255, 190, 120)
    return [_scale(warm_white, h ** 0.9) if h > 0.04 else OFF for h in heights]


# --- the pipeline: one colour per stage, one pulse running along the strip ----

AMBER = (255, 110, 0)
RED_ORANGE = (255, 35, 0)
GOLD = (255, 185, 0)
DEEP_RED = (170, 0, 0)


def pulse(t: float, colour, period: float = 1.3, width: float = 1.3, base: float = 0.08) -> Frame:
    """A soft pulse moving left to right at a steady speed, wrapping round so the
    strip is never dark, over a faint glow of the same colour."""
    head = (t / period) % 1.0 * N
    out = []
    for k in range(N):
        d = min(abs(k - head), N - abs(k - head))  # around the ring, so the wrap is seamless
        out.append(_scale(colour, max(base, math.exp(-(d / width) ** 2))))
    return out


STAGES = {
    "waiting": lambda t: pulse(t, DEEP_RED, period=2.2),
    "transcribing": lambda t: pulse(t, AMBER),
    "tidying": lambda t: pulse(t, RED_ORANGE),
    "printing": lambda t: pulse(t, GOLD),
}


def stage(name: str, t: float) -> Frame:
    return STAGES.get(name, STAGES["transcribing"])(t)


def paused(t: float) -> Frame:
    """Mic muted (a Knob press, or switched off in the web UI): every LED dim red."""
    return [_scale((255, 0, 0), 0.12)] * N  # just enough to see in a dim room


# --- moments ------------------------------------------------------------------

def volume(percent: float) -> Frame:
    n = max(0.0, min(100.0, percent)) / 100 * N
    out = []
    for k in range(N):
        lit = min(1.0, max(0.0, n - k))
        out.append(_scale((255, 255, 255), lit) if lit > 0 else (6, 6, 6))  # dim ticks show the scale
    return out


def hold(progress: float) -> Frame:
    """Holding a slot or the Knob to print: a gold bar (the printing colour) fills
    left to right over the hold, over dim ticks that show how far it has to go."""
    n = max(0.0, min(1.0, progress)) * N
    out = []
    for k in range(N):
        lit = min(1.0, max(0.0, n - k))
        out.append(_scale(GOLD, lit) if lit > 0.05 else (8, 6, 0))
    return out


def alarm(t: float) -> Frame:
    return [(255, 90, 0) if int(t * 3) % 2 == 0 else OFF] * N
