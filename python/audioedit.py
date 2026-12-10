"""Tidy a memo's audio: cut the ums and uhs, shorten long pauses. The original
recording is never touched; this makes a second copy that playback uses.

    words = [(start_s, end_s, "word"), ...]   from the transcriber, in order
    tidied, stats = tidy_audio(audio, words, sr, max_pause=0.8, keep_pause=0.45)

Whisper's word timings are rough (a filler often gets a sliver of its real
length, some words get zero length, and pauses get folded into the word next to
them), so the cutting is done on the audio's loudness, with the words as guides:

  1. loudness every 10 ms marks each moment speech or quiet;
  2. each filler Whisper heard is grown out from where it put it to the quiet
     dips either side (never past a real word's start), and counts as quiet;
  3. every stretch of quiet between speech is then:
       - longer than max_pause: cut down to keep_pause,
       - holding a filler: the filler cut out, a short natural pause left,
       - otherwise left alone;
  4. noise before the first word and after the last is cut, keeping a little.

Joins get 8 ms fades so there are no clicks.
"""

from __future__ import annotations

import re

import numpy as np

FILLERS = {
    "um", "umm", "ummm", "uh", "uhh", "uhhh", "uhm", "uhmm", "er", "erm", "err", "ah", "ahh",
    "eh", "hmm", "hm", "hmmm", "mm", "mmm", "mhm", "uh-huh",
}
# Whisper usually leaves fillers out of its text, and then their time just sits in a
# gap. A prompt written with fillers in it makes it write them down (and time them).
FILLER_PROMPT = "Umm, so, uh, I was like, hmm... Okay. Er, let me think, um, right."

HOP = 0.01          # s per loudness frame
FADE = 0.008        # s crossfade at each join
LEAD = 0.15         # s kept before the first word
TAIL = 0.25         # s kept after the last word
FILLER_DIP_DB = 6   # a filler ends where loudness drops this far below its own level
MAX_GROW = 0.8      # s a filler may be grown either side of Whisper's timing
NOISE_RUN = 0.25    # s: shorter sounds that overlap no word are treated as quiet


def is_filler(word: str) -> bool:
    return re.sub(r"[^a-z\-]", "", word.lower()) in FILLERS


def _envelope(audio: np.ndarray, sr: int) -> np.ndarray:
    hop = int(HOP * sr)
    n = len(audio) // hop
    if n == 0:
        return np.zeros(0)
    frames = audio[: n * hop].astype(np.float32).reshape(n, hop)
    db = 20 * np.log10(np.sqrt((frames ** 2).mean(axis=1) + 1e-12))
    # 3-frame median: one quiet frame inside a vowel isn't a dip
    pad = np.r_[db[:1], db, db[-1:]]
    return np.median(np.stack([pad[:-2], pad[1:-1], pad[2:]]), axis=0)


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """[start, end) index runs where mask is True."""
    out, i, n = [], 0, len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j < n and mask[j]:
                j += 1
            out.append((i, j))
            i = j
        else:
            i += 1
    return out


def _grow_filler(db: np.ndarray, s: float, e: float, lo: float, hi: float, quiet: float) -> tuple[int, int]:
    """Frames [a, b) of a filler Whisper put at s..e, grown out to the dips either side,
    staying within lo..hi (the neighbouring real words)."""
    n = len(db)
    a0 = max(0, min(n - 1, int(s / HOP)))
    b0 = max(a0 + 1, min(n, int(np.ceil(e / HOP))))
    stop = max(float(np.median(db[a0:b0])) - FILLER_DIP_DB, quiet)
    grow = int(MAX_GROW / HOP)
    a_min = max(0, int(lo / HOP), a0 - grow)
    b_max = min(n, int(hi / HOP), b0 + grow)
    a, b = a0, b0
    while a > a_min and db[a - 1] > stop:
        a -= 1
    while b < b_max and db[b] > stop:
        b += 1
    # then slide on to the bottom of each dip, so the filler's soft onset and
    # fade-out go too (looking 100 ms ahead each time, so small bumps don't stop it)
    look = int(0.1 / HOP)
    while a > a_min:
        lo_i = max(a_min, a - 1 - look)
        i = lo_i + int(np.argmin(db[lo_i:a]))
        if i >= a - 1 or db[i] >= db[a - 1] - 0.5:
            break
        a = i + 1
    while b < b_max - 1:
        hi_i = min(b_max, b + 1 + look)
        i = b + 1 + int(np.argmin(db[b + 1:hi_i]))
        if db[i] >= db[b] - 0.5:
            break
        b = i
    return a, b


def tidy_audio(audio: np.ndarray, words: list, sr: int = 16000, max_pause: float = 0.8,
               keep_pause: float = 0.45) -> tuple[np.ndarray, dict]:
    """(tidied audio, stats). Returns the audio unchanged when there's nothing to go on."""
    dur = len(audio) / sr
    stats = {"fillers": 0, "pauses": 0, "before_s": round(dur, 2), "after_s": round(dur, 2)}
    words = [(float(s), float(max(s, e)), str(w)) for s, e, w in words]
    real = [(s, e) for s, e, w in words if not is_filler(w)]
    db = _envelope(audio, sr)
    n = len(db)
    if not real or n < 10:
        return audio, stats

    floor = float(np.percentile(db, 10))
    quiet = min(floor + 18, -35.0)
    speech = db > quiet

    def overlaps_word(a: int, b: int) -> bool:
        return any(s <= b * HOP and max(e, s + HOP) >= a * HOP for s, e in real)

    # short sounds that overlap no word (a knock, a click, a breath) count as quiet
    for a, b in _runs(speech):
        if (b - a) * HOP < NOISE_RUN and not overlaps_word(a, b):
            speech[a:b] = False

    # fillers: grown to their real extent, then counted as quiet
    filler = np.zeros(n, bool)
    # Whisper often starts the next word early (it soaks up the filler before it), so a
    # filler may grow up to the middle of its neighbours; it still stops at the first dip
    mids = [(rs + re) / 2 if re - rs > 0.1 else rs + 0.05 for rs, re in real]
    for s, e, w in words:
        if not is_filler(w):
            continue
        lo = max([m for m in mids if m < s] or [0.0])
        hi = min([m for m in mids if m > e] or [dur])
        a, b = _grow_filler(db, s, e, lo, hi, quiet)
        filler[a:b] = True
        stats["fillers"] += 1
    speech &= ~filler

    runs = _runs(speech)
    worded = [r for r in runs if overlaps_word(*r)] or runs
    if not worded:
        return audio, stats
    first, last = worded[0][0], worded[-1][1]
    speech_runs = [r for r in runs if r[0] >= first and r[1] <= last]

    keep: list[tuple[int, int]] = [(max(0, first - int(LEAD / HOP)), first)]
    for (a0, b0), (a1, _) in zip(speech_runs, speech_runs[1:]):
        keep.append((a0, b0))
        gap_s = (a1 - b0) * HOP
        has_filler = bool(filler[b0:a1].any())
        quiet_parts = [(b0 + x, b0 + y) for x, y in _runs(~filler[b0:a1])]
        quiet_s = sum(y - x for x, y in quiet_parts) * HOP
        if gap_s > max_pause:
            target = keep_pause
            stats["pauses"] += 1
        elif has_filler:
            target = min(keep_pause, max(0.15, quiet_s))
        else:
            keep.append((b0, a1))
            continue
        keep.extend(_take_ends(quiet_parts, int(round(target / HOP))))
    keep.append(speech_runs[-1])
    keep.append((last, min(n, last + int(TAIL / HOP))))

    # frames -> samples, merge touching ranges, cut with fades
    hop = int(HOP * sr)
    spans: list[list[int]] = []
    for a, b in sorted(keep):
        if b <= a:
            continue
        a, b = a * hop, b * hop
        if spans and a <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    fade = max(1, int(FADE * sr))
    ramp = np.linspace(0, 1, fade, dtype=np.float32)
    pieces = []
    for a, b in spans:
        seg = audio[a:b].astype(np.float32).copy()
        if len(seg) > 2 * fade:
            seg[:fade] *= ramp
            seg[-fade:] *= ramp[::-1]
        pieces.append(seg)
    out = np.concatenate(pieces)
    stats["after_s"] = round(len(out) / sr, 2)
    return out, stats


def _take_ends(parts: list[tuple[int, int]], target: int) -> list[tuple[int, int]]:
    """From quiet frame ranges in order, keep `target` frames: half from the start
    (so the word before ends naturally) and half from the end (a breath in)."""
    total = sum(b - a for a, b in parts)
    if total <= target:
        return list(parts)
    out = []
    left = target // 2
    for a, b in parts:
        if left <= 0:
            break
        take = min(left, b - a)
        out.append((a, a + take))
        left -= take
    left = target - target // 2
    for a, b in reversed(parts):
        if left <= 0:
            break
        take = min(left, b - a)
        out.append((b - take, b))
        left -= take
    return out
