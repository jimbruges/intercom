"""What the Modulino Pixels (8 LEDs in a row) show. Pure functions, no I/O.

    idle                      off
    someone speaking close    EQ of the mic, 8 bands (dimmer until it records)
    recording                 EQ of the mic over a faint red ON AIR glow
    waiting for the model     deep red breathing
    transcribing              amber comet
    tidying (the LLM)         rose ping-pong
    printing                  gold segments marching out, like the paper
    playing                   EQ of what's playing, warm white
    reminder ringing          orange flash
    knob turned               white bar: the volume, for a moment
    listening on / off        a green / red sweep, for a moment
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


class AutoEq:
    """Band levels (dBFS) to 0..1 bar heights that fit any mic and distance: each band
    tracks its own noise floor, and the scale follows the recent loudest band."""

    def __init__(self, min_span_db: float = 18.0) -> None:
        self.floor: np.ndarray | None = None
        self.peak = min_span_db
        self.min_span = min_span_db

    def __call__(self, band_db: np.ndarray) -> np.ndarray:
        if self.floor is None:
            self.floor = band_db.copy()
        # the floor drops at once and creeps up slowly (~3 dB/s at 20 blocks/s), so speech can't lift it
        self.floor = np.where(band_db < self.floor, band_db, self.floor + 0.15)
        above = band_db - self.floor
        self.peak = max(self.min_span, self.peak * 0.985, float(above.max()))
        return np.clip((above - 4.0) / (self.peak - 4.0), 0.0, 1.0)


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


def _add(a: tuple[int, int, int], b: tuple[int, int, int]) -> tuple[int, int, int]:
    return (min(255, a[0] + b[0]), min(255, a[1] + b[1]), min(255, a[2] + b[2]))


def _vu(h: float) -> tuple[int, int, int]:
    """Green when soft, through yellow, to red when loud."""
    if h < 0.5:
        return (int(510 * h), 255, 0)
    return (255, int(255 * (2 - 2 * h)), 0)


def eq(heights: np.ndarray, recording: bool, t: float) -> Frame:
    out = []
    for h in heights:
        c = _scale(_vu(h), h ** 0.8) if h > 0.04 else OFF
        if not recording:
            c = _scale(c, 0.5)
        else:
            c = _add(c, (int(14 + 8 * math.sin(t * 5)), 0, 0))  # ON AIR glow under the bars
        out.append(c)
    return out


def eq_playback(heights: np.ndarray) -> Frame:
    warm_white = (255, 190, 120)
    return [_scale(warm_white, h ** 0.9) if h > 0.04 else OFF for h in heights]


# --- the pipeline, each stage its own warm colour and motion -----------------

AMBER = (255, 120, 0)
ROSE = (255, 25, 60)
GOLD = (255, 170, 10)
DEEP_RED = (200, 10, 0)


def comet(t: float, colour, speed: float = 9.0, tail: int = 3) -> Frame:
    head = (t * speed) % N
    out = []
    for k in range(N):
        d = (head - k) % N
        out.append(_scale(colour, 1 - d / (tail + 1)) if d < tail + 1 else OFF)
    return out


def ping_pong(t: float, colour, speed: float = 7.0) -> Frame:
    p = (t * speed) % (2 * (N - 1))
    pos = p if p < N - 1 else 2 * (N - 1) - p
    return [_scale(colour, 1 - abs(k - pos) / 1.6) for k in range(N)]


def march(t: float, colour, speed: float = 6.0) -> Frame:
    off = t * speed
    return [_scale(colour, 1.0 if int(k - off) % 4 < 2 else 0.12) for k in range(N)]


def breathe(t: float, colour, period: float = 2.4) -> Frame:
    k = 0.15 + 0.85 * (0.5 - 0.5 * math.cos(2 * math.pi * t / period))
    return [_scale(colour, k)] * N


STAGES = {
    "waiting": lambda t: breathe(t, DEEP_RED),
    "transcribing": lambda t: comet(t, AMBER),
    "tidying": lambda t: ping_pong(t, ROSE),
    "printing": lambda t: march(t, GOLD),
}


def stage(name: str, t: float) -> Frame:
    return STAGES.get(name, STAGES["transcribing"])(t)


# --- moments ------------------------------------------------------------------

def volume(percent: float) -> Frame:
    n = max(0.0, min(100.0, percent)) / 100 * N
    out = []
    for k in range(N):
        lit = min(1.0, max(0.0, n - k))
        out.append(_scale((255, 255, 255), lit) if lit > 0 else (6, 6, 6))  # dim ticks show the scale
    return out


def sweep(t: float, on: bool) -> Frame:
    """t: seconds since the change. A sweep up (on, green) or down (off, red) over 0.6 s."""
    p = min(1.0, t / 0.6) * N
    colour = (0, 200, 40) if on else (220, 0, 0)
    fade = 1.0 if t < 0.8 else max(0.0, 1 - (t - 0.8) / 0.4)
    return [_scale(colour, fade) if (k < p if on else k >= N - p) else OFF for k in range(N)]


def alarm(t: float) -> Frame:
    return [(255, 90, 0) if int(t * 3) % 2 == 0 else OFF] * N
