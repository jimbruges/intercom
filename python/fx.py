"""Playback effects: the high-school intercom sound.

Memos are played back whole, not live, so every effect here works on a full
numpy array at once (FFT filtering and FFT convolution), with no per-sample
Python loops. The radio effect follows Humdrum's: a 450-2600 Hz band-pass and
a tanh overdrive mixed with the dry voice.

Presets (settings "fx"):
  clean      rumble filter and levelling only
  intercom   the PA horn: a peaky 400-3200 Hz band, light overdrive, a hallway
             slapback and room, mains hum and hiss, the mic key click and the chime
  radio      Humdrum's radio: narrower band, harder drive, a bed of static
  walkie     walkie-talkie: squashed and narrow, squelch burst and roger beep
  megaphone  hard-clipped horn with a metal ring
  telephone  300-3400 Hz at 8 kHz, mu-law grit

Every preset takes an `amount` (0..1) that scales how far it goes.
"""

from __future__ import annotations

import numpy as np

SR = 16000
PRESETS = {
    "clean": "Clean",
    "intercom": "School intercom",
    "radio": "Radio (Humdrum)",
    "walkie": "Walkie-talkie",
    "megaphone": "Megaphone",
    "telephone": "Telephone",
}
CHIMES = {
    "school": "School PA (three tones)",
    "dingdong": "Ding-dong",
    "none": "No chime",
}


# ---------------------------------------------------------------------------
# building blocks
# ---------------------------------------------------------------------------

def _next_pow2(n: int) -> int:
    return 1 << max(1, int(n - 1).bit_length())


def band(x: np.ndarray, lo: float, hi: float, sr: int = SR, order: int = 2,
         peak_hz: float = 0.0, peak_db: float = 0.0, peak_q: float = 2.0) -> np.ndarray:
    """Zero-phase Butterworth-shaped band-pass applied in the frequency domain,
    with an optional resonant peak (a horn's honk)."""
    if len(x) == 0:
        return x
    n = _next_pow2(len(x) + 1024)
    spec = np.fft.rfft(x, n)
    f = np.fft.rfftfreq(n, 1 / sr)
    gain = np.ones_like(f)
    if lo > 0:
        with np.errstate(divide="ignore"):
            gain *= 1 / np.sqrt(1 + (lo / np.maximum(f, 1e-3)) ** (2 * order))
    if hi > 0:
        gain *= 1 / np.sqrt(1 + (f / hi) ** (2 * order))
    if peak_hz and peak_db:
        bw = peak_hz / peak_q
        gain *= 1 + (10 ** (peak_db / 20) - 1) * np.exp(-0.5 * ((f - peak_hz) / bw) ** 2)
    return np.fft.irfft(spec * gain, n)[: len(x)].astype(np.float32)


def convolve(x: np.ndarray, ir: np.ndarray) -> np.ndarray:
    n = _next_pow2(len(x) + len(ir))
    y = np.fft.irfft(np.fft.rfft(x, n) * np.fft.rfft(ir, n), n)[: len(x) + len(ir) - 1]
    return y.astype(np.float32)


def room_ir(sr: int, length_s: float, decay_s: float, reflections: list[tuple[float, float]],
            seed: int = 7) -> np.ndarray:
    """A synthetic impulse response: the direct sound, a few early reflections
    (a corridor's slapback) and a noise tail decaying by 60 dB over decay_s."""
    rng = np.random.default_rng(seed)
    n = int(sr * length_s)
    ir = np.zeros(n, np.float32)
    ir[0] = 1.0
    for delay, gain in reflections:
        i = int(delay * sr)
        if i < n:
            ir[i] += gain
    t = np.arange(n) / sr
    tail = rng.standard_normal(n).astype(np.float32) * np.exp(-6.9 * t / max(decay_s, 1e-3))
    tail[: int(0.012 * sr)] = 0
    tail = band(tail, 300, 4000, sr)  # a tiled hallway: the tail is mid-heavy
    return ir + tail * 0.08


def drive(x: np.ndarray, amount: float) -> np.ndarray:
    d = 1 + amount
    return (np.tanh(x * d) / np.tanh(d)).astype(np.float32)


def normalize(x: np.ndarray, peak: float = 0.89) -> np.ndarray:
    m = float(np.max(np.abs(x))) if len(x) else 0.0
    return (x * (peak / m)).astype(np.float32) if m > 1e-6 else x.astype(np.float32)


def level(x: np.ndarray, target_db: float = -18.0, sr: int = SR) -> np.ndarray:
    """Bring speech to a steady loudness: RMS over the voiced 50 ms frames only,
    so pauses don't drag the estimate down. Then a soft limiter."""
    if len(x) == 0:
        return x
    hop = max(1, int(0.05 * sr))
    frames = x[: len(x) // hop * hop].reshape(-1, hop) if len(x) >= hop else x.reshape(1, -1)
    rms = np.sqrt(np.mean(frames ** 2, axis=1) + 1e-12)
    loud = rms[rms > np.max(rms) * 0.1] if np.max(rms) > 0 else rms
    cur = float(np.sqrt(np.mean(loud ** 2))) if len(loud) else 1e-6
    g = min(10 ** ((target_db - 20 * np.log10(max(cur, 1e-6))) / 20), 40.0)
    return limit(x * g)


def limit(x: np.ndarray, ceiling: float = 0.95) -> np.ndarray:
    """Soft knee: linear below 0.6 of the ceiling, tanh above."""
    knee = 0.6 * ceiling
    y = x.copy()
    over = np.abs(y) > knee
    y[over] = np.sign(y[over]) * (knee + (ceiling - knee) * np.tanh((np.abs(y[over]) - knee) / (ceiling - knee)))
    return y.astype(np.float32)


def compress(x: np.ndarray, sr: int, threshold_db: float = -30, ratio: float = 4.0,
             attack_s: float = 0.005, release_s: float = 0.08) -> np.ndarray:
    """A block-wise compressor: envelope on 5 ms blocks, gain interpolated."""
    hop = max(1, int(0.005 * sr))
    pad = (-len(x)) % hop
    xp = np.concatenate([x, np.zeros(pad, np.float32)])
    env = np.sqrt(np.mean(xp.reshape(-1, hop) ** 2, axis=1) + 1e-12)
    a, r = np.exp(-hop / (attack_s * sr)), np.exp(-hop / (release_s * sr))
    sm = np.empty_like(env)
    s = 0.0
    for i, e in enumerate(env):  # one step per 5 ms block: a few thousand at most
        s = a * s + (1 - a) * e if e > s else r * s + (1 - r) * e
        sm[i] = s
    db = 20 * np.log10(sm + 1e-9)
    over = np.maximum(db - threshold_db, 0)
    gain_db = -over * (1 - 1 / ratio)
    g = 10 ** (gain_db / 20)
    gi = np.interp(np.arange(len(xp)), np.arange(len(g)) * hop + hop / 2, g)
    return (xp * gi)[: len(x)].astype(np.float32)


def loudness_db(x: np.ndarray, sr: int = SR) -> float:
    """RMS over the 50 ms frames that carry sound, so pauses don't count."""
    hop = max(1, int(0.05 * sr))
    if len(x) < hop:
        return -90.0
    r = np.sqrt(np.mean(x[: len(x) // hop * hop].reshape(-1, hop) ** 2, axis=1) + 1e-12)
    r = r[r > r.max() * 0.1]
    return float(20 * np.log10(np.sqrt(np.mean(r ** 2)) + 1e-12))


def louder(x: np.ndarray, sr: int = SR, gain_db: float = 6.0) -> np.ndarray:
    """Raise the loudness by `gain_db` without raising the peaks: a compressor
    (envelope, so the waveform isn't clipped) with make-up gain, then the soft
    limiter for the odd fast peak, compressing harder until the target is met.
    The speaker's own volume stays below where it distorts."""
    if len(x) == 0 or gain_db <= 0:
        return x
    peak = float(np.max(np.abs(x)))
    if peak < 1e-6:
        return x
    target = loudness_db(x, sr) + gain_db
    ceiling = max(peak, 0.9)
    y = compress(x, sr, threshold_db=20 * np.log10(peak) - 14, ratio=4.0, attack_s=0.002, release_s=0.15)
    for _ in range(3):  # the limiter takes a little back each time: aim again
        z = limit(y * 10 ** ((target - loudness_db(y, sr)) / 20), ceiling)
        short = target - loudness_db(z, sr)
        if short < 0.3:
            break
        y = y * 10 ** (short / 20)
    return z


def noise(n: int, sr: int, lo: float, hi: float, gain: float, seed: int = 3) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return band(rng.standard_normal(n).astype(np.float32), lo, hi, sr) * gain


def hum(n: int, sr: int, gain: float, mains: float = 50.0) -> np.ndarray:
    t = np.arange(n) / sr
    h = np.sin(2 * np.pi * mains * t) + 0.5 * np.sin(2 * np.pi * mains * 3 * t) + 0.25 * np.sin(2 * np.pi * mains * 5 * t)
    return (h * gain / 1.75).astype(np.float32)


def click(sr: int, gain: float = 0.5) -> np.ndarray:
    """The PA mic key: a short thump and a tick."""
    n = int(0.03 * sr)
    t = np.arange(n) / sr
    thump = np.sin(2 * np.pi * 90 * t) * np.exp(-t / 0.006)
    tick = np.zeros(n)
    tick[: int(0.0015 * sr)] = np.random.default_rng(1).standard_normal(int(0.0015 * sr))
    return ((thump + tick * 0.5) * gain).astype(np.float32)


def _bell_note(freq: float, dur: float, sr: int, gain: float = 0.5) -> np.ndarray:
    """A chime bar: a few inharmonic partials, the upper ones dying fast."""
    t = np.arange(int(dur * sr)) / sr
    partials = [(1.0, 1.0, 1.6), (2.76, 0.35, 0.5), (5.4, 0.15, 0.2), (2.0, 0.2, 1.0)]
    y = sum(a * np.sin(2 * np.pi * freq * m * t) * np.exp(-t / d) for m, a, d in partials)
    attack = np.minimum(1, t / 0.004)
    return (y * attack * gain / 1.7).astype(np.float32)


def chime(kind: str = "school", sr: int = SR, gain: float = 0.6) -> np.ndarray:
    """The tones before an announcement."""
    if kind == "none":
        return np.zeros(0, np.float32)
    if kind == "dingdong":
        notes = [(659.25, 0.0), (523.25, 0.55)]
        total = 1.9
    else:  # the classic rising-falling three-tone PA chime (G4, B4, D5 ... down)
        notes = [(392.0, 0.0), (493.88, 0.42), (587.33, 0.84)]
        total = 2.4
    out = np.zeros(int(total * sr), np.float32)
    for f, start in notes:
        b = _bell_note(f, total - start, sr, gain)
        i = int(start * sr)
        out[i:i + len(b)] += b[: len(out) - i]
    return out


def alert(sr: int = SR, repeats: int = 3) -> np.ndarray:
    """The reminder alarm: a school bell, short bursts of a ringing 1.2 kHz
    tone with a fast 25 Hz clapper tremolo."""
    burst, gap = 0.45, 0.25
    t = np.arange(int(burst * sr)) / sr
    ring = np.sin(2 * np.pi * 1180 * t) + 0.4 * np.sin(2 * np.pi * 2360 * t) + 0.2 * np.sin(2 * np.pi * 3170 * t)
    trem = 0.55 + 0.45 * np.sign(np.sin(2 * np.pi * 25 * t))
    env = np.minimum(1, t / 0.005) * np.minimum(1, (burst - t) / 0.02)
    b = (ring * trem * env * 0.3).astype(np.float32)
    parts = []
    for _ in range(repeats):
        parts += [b, np.zeros(int(gap * sr), np.float32)]
    return np.concatenate(parts)


def roger_beep(sr: int) -> np.ndarray:
    t = np.arange(int(0.09 * sr)) / sr
    return (np.sin(2 * np.pi * 1750 * t) * 0.25).astype(np.float32)


def squelch(sr: int, dur: float = 0.18, gain: float = 0.25) -> np.ndarray:
    n = int(dur * sr)
    t = np.arange(n) / sr
    return noise(n, sr, 800, 6000, gain, seed=11) * np.exp(-t / (dur / 3))


def mulaw(x: np.ndarray, mu: float = 255.0, bits: int = 8) -> np.ndarray:
    y = np.sign(x) * np.log1p(mu * np.abs(np.clip(x, -1, 1))) / np.log1p(mu)
    q = 2 ** (bits - 1)
    y = np.round(y * q) / q
    return (np.sign(y) * (np.expm1(np.abs(y) * np.log1p(mu)) / mu)).astype(np.float32)


# ---------------------------------------------------------------------------
# presets
# ---------------------------------------------------------------------------

def _pad(x: np.ndarray, before: float, after: float, sr: int) -> np.ndarray:
    return np.concatenate([np.zeros(int(before * sr), np.float32), x, np.zeros(int(after * sr), np.float32)])


def process(x: np.ndarray, preset: str = "intercom", amount: float = 0.7, sr: int = SR,
            chime_kind: str = "school", mains_hz: float = 50.0) -> np.ndarray:
    """The whole announcement: voice through `preset`, with the preset's
    opening and closing sounds. `x` is float32 mono in -1..1."""
    amount = float(np.clip(amount, 0.0, 1.0))
    x = band(np.asarray(x, np.float32), 80, 0, sr)  # rumble
    x = level(x, -20, sr)
    if preset == "clean" or amount <= 0.001:
        return normalize(np.concatenate([chime(chime_kind, sr, 0.5), x]) if preset != "clean" else x, 0.9)

    if preset == "intercom":
        v = band(x, 350 + 100 * amount, 3400 - 300 * amount, sr, order=3, peak_hz=1800, peak_db=6 * amount, peak_q=1.5)
        v = compress(v, sr, -28, 3 + 3 * amount)
        v = drive(normalize(v, 0.8), 1.5 + 6 * amount)
        v = _pad(v, 0, 0.6, sr)
        ir = room_ir(sr, 0.7, 0.35 + 0.5 * amount,
                     [(0.045, 0.30 * amount), (0.093, 0.22 * amount), (0.141, 0.14 * amount)])
        wet = convolve(v, ir)[: len(v)]
        v = v * (1 - 0.35 * amount) + wet * 0.35 * amount
        v = normalize(v, 0.8)
        v = v + hum(len(v), sr, 0.012 * amount, mains_hz) + noise(len(v), sr, 2000, 7000, 0.010 * amount)
        k = click(sr, 0.5)
        pre = chime(chime_kind, sr, 0.5)
        if len(pre):
            pre = band(pre, 300, 4000, sr) * 1.2  # the chime comes through the same horn
        out = np.concatenate([pre, np.zeros(int(0.15 * sr), np.float32), k, v, k * 0.7,
                              hum(int(0.15 * sr), sr, 0.012 * amount, mains_hz)])
        return limit(normalize(out, 0.9))

    if preset == "radio":
        y = band(x, 450, 2600, sr, order=4)
        d = 1 + max(amount, 0.01) * 25
        y = np.tanh(y * d) / np.tanh(d) * 0.7
        mix = min(1.0, amount * 3)
        v = x * (1 - mix) + y * mix
        v = normalize(v, 0.8)
        v = v + noise(len(v), sr, 1000, 6000, 0.03 * amount, seed=5)
        out = np.concatenate([noise(int(0.25 * sr), sr, 800, 6000, 0.05, seed=9), v])
        return limit(normalize(out, 0.9))

    if preset == "walkie":
        v = band(x, 500, 2500, sr, order=4)
        v = compress(v, sr, -35, 8)
        v = drive(normalize(v, 0.8), 3 + 8 * amount)
        v = normalize(v, 0.8) + noise(len(v), sr, 1500, 6000, 0.02 * amount, seed=13)
        out = np.concatenate([squelch(sr, 0.08, 0.2), v, roger_beep(sr), squelch(sr, 0.2, 0.3)])
        return limit(normalize(out, 0.9))

    if preset == "megaphone":
        v = band(x, 600, 3200, sr, order=3, peak_hz=1400, peak_db=8, peak_q=3)
        v = np.clip(normalize(v, 1.0) * (2 + 8 * amount), -1, 1)
        v = band(v, 400, 4500, sr)
        ir = room_ir(sr, 0.05, 0.03, [(0.0021, 0.5), (0.0043, 0.3)])  # the horn's metal ring
        v = convolve(v, ir)[: len(v)]
        return limit(normalize(v, 0.9))

    if preset == "telephone":
        v = band(x, 300, 3400, sr, order=4)
        if sr >= 16000:
            step = sr // 8000
            v8 = mulaw(normalize(v[::step], 0.9))
            v = np.repeat(v8, step)[: len(x)]
            v = band(v, 300, 3400, sr)
        return limit(normalize(v + noise(len(v), sr, 300, 3400, 0.004 * amount), 0.9))

    return normalize(x, 0.9)


def announcement(text_audio: np.ndarray | None, kind: str, sr: int = SR, preset: str = "intercom",
                 amount: float = 0.7, chime_kind: str = "school") -> np.ndarray:
    """Alarm and system sounds through the same horn as the memos."""
    if kind == "alarm":
        bell = alert(sr)
        v = band(bell, 300, 4000, sr) if preset != "clean" else bell
        return limit(normalize(v, 0.85))
    if kind == "chime":
        return limit(normalize(band(chime(chime_kind, sr), 300, 4000, sr), 0.85))
    return process(text_audio if text_audio is not None else np.zeros(1, np.float32), preset, amount, sr, chime_kind)
