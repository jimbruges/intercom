"""Always-on listening: a rolling buffer, a "someone's talking into me" detector
and the recorder.

How "close to the mic" is judged. Sound from a talker falls off with the
square of the distance, so speech from 10 cm is about 20 dB louder than the
same voice from a metre away, while the room's background stays where it
is. The detector tracks the background (the noise floor) and only starts a
memo for sound that is

  * loud in absolute terms: above `trigger_db` dBFS in the speech band, and
  * well clear of the room: `trigger_above_floor_db` over the noise floor, and
  * voice-like: most of its energy in 90-4000 Hz with a speech-like
    zero-crossing rate, which rejects door slams, claps and music bass, and
  * sustained: for `trigger_ms` within a short window.

The live meter shows this as a "proximity" value (0 = far, 1 = trigger), so
the Pixels and the web UI can say "come closer".

Recording keeps the `pre_roll_s` before the trigger (the rolling buffer), so
the first word isn't lost, and ends after `end_silence_s` (10 s by default)
with nothing above the continue threshold, which sits `hysteresis_db` below
the trigger so a quieter end of a sentence doesn't count as silence.
"""

from __future__ import annotations

import collections
import logging
import threading
import time
from dataclasses import dataclass

import numpy as np

from slotnames import slot_name


log = logging.getLogger("intercom.listener")

SR = 16000
BLOCK = 800  # 50 ms
PAUSE_S = 1.2  # a pause this long mid-memo hands the memo so far to on_pause (early transcription)


@dataclass
class Levels:
    db: float = -90.0          # speech-band level of the last block, dBFS
    floor: float = -70.0       # background estimate, dBFS
    proximity: float = 0.0     # 0..1, 1 = loud and close enough to trigger
    voiced: bool = False
    state: str = "idle"        # idle | armed | recording | muted | off


def _db(x: float) -> float:
    return 20 * np.log10(max(x, 1e-9))


class Detector:
    """Block-by-block analysis. No I/O, so it can be tested with arrays."""

    def __init__(self, settings: dict) -> None:
        self.s = settings
        self.floor = -60.0
        self._history = collections.deque(maxlen=int(8 * SR / BLOCK))  # 8 s of idle levels
        # Background talk (radio, TV, people across the room): voiced blocks of the last
        # minute that weren't loud enough to count as close. Someone leaning in to the
        # mic is much louder than that; with a hot or AGC mic, loudness alone isn't enough.
        self._bg: collections.deque = collections.deque()  # (block number, dB)
        self._n = 0
        self._rec_cont: float | None = None
        self._talk: collections.deque = collections.deque(maxlen=int(SR / BLOCK))  # last 1 s while recording
        self._recent: collections.deque = collections.deque(maxlen=60)  # trigger window (trimmed in step)
        self._hp = 0.0
        self._hp_prev = 0.0
        f = np.fft.rfftfreq(BLOCK, 1 / SR)
        self._speech = (f >= 90) & (f <= 4000)  # a low male voice starts around 85 Hz
        self._win = np.hanning(BLOCK).astype(np.float32)

    def analyse(self, block: np.ndarray) -> tuple[float, bool]:
        """(speech-band dBFS, voice-like) for one float32 block."""
        spec = np.abs(np.fft.rfft(block * self._win)) ** 2
        total = float(spec[1:].sum()) + 1e-12
        speech = float(spec[self._speech].sum())
        # Parseval with the Hann window's power (0.375): band energy back to an RMS
        rms = np.sqrt(speech / (len(block) ** 2 * 0.375 / 2))
        db = _db(rms)
        zc = float(np.mean(np.abs(np.diff(np.signbit(block).astype(np.int8)))))
        voiced = speech / total > 0.6 and 0.01 < zc < 0.35
        return db, voiced

    def update_floor(self, db: float, recording: bool) -> None:
        if recording:
            return
        self._history.append(db)
        if len(self._history) >= 10:
            # the 20th percentile of the last 8 s: speech bursts don't lift it, a fan does
            target = float(np.percentile(self._history, 20))
            rate = 0.05 if target > self.floor else 0.2
            self.floor += (target - self.floor) * rate
        self.floor = min(self.floor, float(self.s.get("trigger_db", -32)) - 6)

    def background_speech(self) -> float | None:
        """How loud the room's background talk is (dB), or None in a quiet room."""
        if len(self._bg) < int(SR / BLOCK):  # under 1 s of voiced background
            return None
        return float(np.percentile([d for _, d in self._bg], 80))

    def _track_background(self, db: float, voiced: bool, recording: bool) -> None:
        self._n += 1
        horizon = self._n - int(60 * SR / BLOCK)
        while self._bg and self._bg[0][0] < horizon:
            self._bg.popleft()
        if recording or not voiced:
            return
        # voiced blocks below the current trigger: what's above may be you leaning in.
        # The trigger sits 10 dB over the estimate, so loud background talk still pulls
        # the estimate (and with it the trigger) up until it settles above that talk.
        if db < self.thresholds()[0]:
            self._bg.append((self._n, db))

    def _base_trigger(self) -> float:
        return max(float(self.s.get("trigger_db", -32)), self.floor + float(self.s.get("trigger_above_floor_db", 18)))

    def thresholds(self) -> tuple[float, float]:
        trig = self._base_trigger()
        bg = self.background_speech()
        if bg is not None:
            trig = max(trig, bg + float(self.s.get("near_margin_db", 10)))
        cont = max(trig - float(self.s.get("hysteresis_db", 12)), self.floor + 6)
        return trig, cont

    def step(self, block: np.ndarray, recording: bool) -> tuple[Levels, bool]:
        """Levels for this block and whether a memo should start now."""
        db, voiced = self.analyse(block)
        self._track_background(db, voiced, recording)
        self.update_floor(db, recording)
        trig, _ = self.thresholds()
        near = db >= trig and voiced
        self._recent.append(near)
        need = max(1, int(float(self.s.get("trigger_ms", 300)) / (1000 * BLOCK / SR)))
        # speech is gappy (syllables): `need` near blocks anywhere in a window 2.5x as long
        window = max(need + 2, int(need * 2.5))
        while len(self._recent) > window:
            self._recent.popleft()
        # no automatic start until it has heard the room for a while (8 s): before
        # that it can't tell background talk from someone close
        warmed = len(self._history) >= self._history.maxlen
        start = not recording and warmed and sum(self._recent) >= need
        span = max(trig - self.floor, 1.0)
        prox = float(np.clip((db - self.floor) / span, 0, 1.2)) if voiced else float(np.clip((db - self.floor) / span, 0, 1)) * 0.5
        if start:
            self._recent.clear()
        return Levels(db=db, floor=self.floor, proximity=min(prox, 1.0), voiced=voiced), start

    def is_sound(self, db: float) -> bool:
        _, cont = self.thresholds()
        return db >= cont

    def begin_recording(self) -> None:
        """Freeze what counts as 'still talking' for this memo."""
        trig, cont = self.thresholds()
        bg = self.background_speech()
        self._rec_cont = cont if bg is None else max(cont, bg + float(self.s.get("continue_margin_db", 4)))
        self._talk.clear()

    def still_talking(self, db: float, voiced: bool) -> bool:
        """While recording: close-level speech in the last second (speech is gappy, and
        background talk only now and then reaches the close level)."""
        cont = self._rec_cont if self._rec_cont is not None else self.thresholds()[1]
        self._talk.append(voiced and db >= cont)
        return sum(self._talk) >= max(2, len(self._talk) // 6)


class Recording:
    def __init__(self, slot: int, pre: np.ndarray, manual: bool) -> None:
        self.slot = slot
        self.manual = manual
        self.blocks: list[np.ndarray] = [pre] if len(pre) else []
        self.started = time.time()
        self.last_sound = time.monotonic()
        self.voiced_blocks = 0
        self.stop_reason = ""
        self.paused_at: float | None = None  # last_sound of the pause already handed to on_pause

    @property
    def seconds(self) -> float:
        return sum(len(b) for b in self.blocks) / SR

    def audio(self) -> np.ndarray:
        return np.concatenate(self.blocks) if self.blocks else np.zeros(0, np.float32)


class Listener:
    """Owns the microphone. Callbacks run on the listener thread; keep them quick.

    on_start(slot, manual)            a memo has started recording into `slot`
    on_finish(slot, audio, info)      a memo ended: float32 16 kHz mono, trimmed
    on_discard(slot, reason)          it was too short / cancelled
    on_levels(Levels)                 ~20 times a second
    on_pause(slot, audio)             the talker paused mid-memo: the memo so far, trimmed exactly
                                      as on_finish would trim it if nothing more is said
    target_slot() -> int              where the next memo goes
    """

    def __init__(self, settings: dict, target_slot, on_start, on_finish, on_discard, on_levels, on_pause=None) -> None:
        self.s = settings
        self.detector = Detector(settings)
        self.target_slot = target_slot
        self.on_start, self.on_finish, self.on_discard, self.on_levels = on_start, on_finish, on_discard, on_levels
        self.on_pause = on_pause
        self.rec: Recording | None = None
        self.levels = Levels()
        self.device_status = "closed"
        self.device_name = ""
        self.last_error = ""
        self._mute_until = 0.0
        self._pre = collections.deque(maxlen=int(max(0.2, float(settings.get("pre_roll_s", 1.5))) * SR / BLOCK) + 1)
        self._cmd: collections.deque = collections.deque()
        self._reopen = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.paused = False

    # -- control (any thread) -----------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="listener", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def mute_for(self, seconds: float) -> None:
        """Ignore the mic (our own speaker, the printer motor) until then."""
        self._mute_until = max(self._mute_until, time.monotonic() + seconds)

    def unmute_after(self, seconds: float) -> None:
        self._mute_until = time.monotonic() + seconds

    def record_now(self, slot: int) -> bool:
        """Start recording into `slot` now (an empty slot was pressed). False with no mic."""
        if self.device_status != "open":
            return False
        self._cmd.append(("start", slot))
        return True

    def finish_now(self) -> None:
        self._cmd.append(("finish", None))

    def cancel(self) -> None:
        self._cmd.append(("cancel", None))

    def reopen(self) -> None:
        self._reopen.set()

    # -- the thread -----------------------------------------------------------

    def _open(self):
        from arduino.app_peripherals.microphone import Microphone

        dev = str(self.s.get("mic_device", "usb:1"))
        mic = Microphone(dev, sample_rate=SR, channels=1, format=np.int16, buffer_size=BLOCK)
        mic.start()
        self.device_name = getattr(mic, "name", dev)
        self.device_status = "open"
        try:
            log.info("mic gain: %s", set_hw_gain(self.device_name or "", int(self.s.get("mic_hw_gain", 67))))
        except Exception as err:  # noqa: BLE001
            log.warning("couldn't set the mic gain: %s", err)
        self.last_error = ""
        log.info("mic open: %s", self.device_name)
        return mic

    def _run(self) -> None:
        mic = None
        carry = np.zeros(0, np.float32)
        while not self._stop.is_set():
            if mic is None or self._reopen.is_set():
                self._reopen.clear()
                if mic is not None:
                    try:
                        mic.stop()
                    except Exception:  # noqa: BLE001
                        pass
                    mic = None
                try:
                    mic = self._open()
                except Exception as err:  # noqa: BLE001 - not plugged in yet
                    self.device_status = "missing"
                    self.last_error = str(err)
                    self.levels = Levels(state="off")
                    self._emit_levels()
                    time.sleep(3)
                    continue
            try:
                chunk = mic.capture()
            except Exception as err:  # noqa: BLE001 - unplugged mid-stream
                self.last_error = str(err)
                log.warning("mic read failed: %s", err)
                mic = None
                time.sleep(1)
                continue
            if chunk is None or len(chunk) == 0:
                time.sleep(0.01)
                continue
            if self.drop_while_muted():
                carry = carry[:0]
                del chunk  # thrown away as it's read: not analysed, not buffered, not kept
                continue
            x = np.asarray(chunk).reshape(-1).astype(np.float32) / 32768.0
            gain = 10 ** (float(self.s.get("mic_gain_db", 0)) / 20)
            if gain != 1:
                x = np.clip(x * gain, -1, 1)
            carry = np.concatenate([carry, x])
            while len(carry) >= BLOCK:
                self._block(carry[:BLOCK].copy())
                carry = carry[BLOCK:]
        if mic is not None:
            try:
                mic.stop()
            except Exception:  # noqa: BLE001
                pass

    def drop_while_muted(self) -> bool:
        """The mic is muted (the Knob's press, or the web UI): nothing it picks up is used.
        The device stays open, so a slot pressed to record starts at once, but until then
        every block is dropped unread: no pre-roll, no level, no background estimate.
        True while that's so."""
        if self.rec is not None or self._cmd or self.s.get("auto_listen", True):
            return False
        if self._pre:
            self._pre.clear()  # what it had buffered from before the mute goes too
        if self.levels.state != "off" or self.levels.db > -90:
            self.levels = Levels(state="off", floor=self.levels.floor)
        self._emit_levels()
        return True

    def _block(self, x: np.ndarray) -> None:
        while self._cmd:
            cmd, arg = self._cmd.popleft()
            if cmd == "start" and self.rec is None:
                self._begin(int(arg), manual=True)
            elif cmd == "finish" and self.rec is not None:
                self.rec.stop_reason = "button"
                self._end()
            elif cmd == "cancel" and self.rec is not None:
                slot = self.rec.slot
                self.rec = None
                self.on_discard(slot, "cancelled")

        muted = time.monotonic() < self._mute_until
        levels, start = self.detector.step(x, recording=self.rec is not None)
        if self.rec is not None:
            self.rec.blocks.append(x)
            # a slot pressed to record hears everything: neither the mute, the speaker nor the printer hold it back
            if self.detector.still_talking(levels.db, levels.voiced) and (not muted or self.rec.manual):
                self.rec.last_sound = time.monotonic()
                if levels.voiced:
                    self.rec.voiced_blocks += 1
            quiet = time.monotonic() - self.rec.last_sound
            if (self.on_pause is not None and quiet >= PAUSE_S and self.rec.paused_at != self.rec.last_sound
                    and self.rec.voiced_blocks * BLOCK / SR >= float(self.s.get("min_speech_s", 0.8))
                    and quiet < float(self.s.get("end_silence_s", 10))):
                self.rec.paused_at = self.rec.last_sound
                try:
                    self.on_pause(self.rec.slot, trim(self.rec.audio(), self.detector, keep_s=0.6))
                except Exception as err:  # noqa: BLE001
                    log.debug("on_pause: %s", err)
            if quiet >= float(self.s.get("end_silence_s", 10)):
                self.rec.stop_reason = "silence"
                self._end()
            elif self.rec is not None and self.rec.seconds >= float(self.s.get("max_memo_s", 300)):
                self.rec.stop_reason = "max length"
                self._end()
            levels.state = "recording"
        elif muted or self.paused or not self.s.get("auto_listen", True):
            levels.state = "muted" if muted else "off"
            self._pre.append(x)
        else:
            self._pre.append(x)
            levels.state = "armed" if levels.proximity > 0.5 else "idle"
            if start:
                slot = self.target_slot()
                if slot is not None:
                    self._begin(slot, manual=False)
        self.levels = levels
        self._emit_levels()

    def _emit_levels(self) -> None:
        try:
            self.on_levels(self.levels)
        except Exception as err:  # noqa: BLE001
            log.debug("levels callback: %s", err)

    def _begin(self, slot: int, manual: bool) -> None:
        pre = np.concatenate(list(self._pre)) if self._pre and not manual else np.zeros(0, np.float32)
        self._pre.clear()
        self.rec = Recording(slot, pre, manual)
        self.detector.begin_recording()
        self.rec.voiced_blocks = 0 if manual else int(float(self.s.get("trigger_ms", 300)) / 50)
        log.info("recording into slot %s (%s)", slot_name(slot), "button" if manual else "voice")
        try:
            self.on_start(slot, manual)
        except Exception as err:  # noqa: BLE001
            log.warning("on_start: %s", err)

    def _end(self) -> None:
        rec, self.rec = self.rec, None
        if rec is None:
            return
        audio = rec.audio()
        voiced_s = rec.voiced_blocks * BLOCK / SR
        trimmed = trim(audio, self.detector, keep_s=0.6)
        info = {"seconds": round(len(trimmed) / SR, 2), "voiced_s": round(voiced_s, 2), "reason": rec.stop_reason,
                "manual": rec.manual, "started": rec.started}
        if voiced_s < float(self.s.get("min_speech_s", 0.8)) or len(trimmed) < SR // 2:
            log.info("slot %s: discarded (%.1f s of speech)", slot_name(rec.slot), voiced_s)
            self.on_discard(rec.slot, "too short")
            return
        self.on_finish(rec.slot, trimmed, info)


def set_hw_gain(card_name: str, percent: int) -> str:
    """Set a USB mic's own capture gain (ALSA mixer). Many USB mics ship at maximum,
    which clips a voice up close. Returns what was done, for the log."""
    if percent < 0:
        return "left as it is"
    try:
        import alsaaudio
    except ImportError:
        return "no alsaaudio"
    cards = alsaaudio.cards()
    idx = next((i for i, c in enumerate(cards) if c and (c in card_name or card_name in c)), None)
    if idx is None:
        return f"no ALSA card called {card_name!r} ({cards})"
    for control in ("Mic", "Capture", "Mic Capture", "Microphone"):
        try:
            mixer = alsaaudio.Mixer(control, cardindex=idx)
        except alsaaudio.ALSAAudioError:
            continue
        try:
            mixer.setvolume(int(percent), pcmtype=alsaaudio.PCM_CAPTURE)
        except alsaaudio.ALSAAudioError:
            mixer.setvolume(int(percent))
        return f"{control} capture at {percent}%"
    return "no capture control"


def trim(audio: np.ndarray, det: Detector, keep_s: float = 0.6) -> np.ndarray:
    """Cut the trailing silence (and leading, past the pre-roll), keeping `keep_s` either side.
    'Silence' is anything below the memo's own continuation level, so background talk
    after you stop is cut too."""
    if len(audio) < BLOCK:
        return audio
    n = len(audio) // BLOCK
    cont = det._rec_cont if det._rec_cont is not None else det.thresholds()[1]
    flags = []
    for i in range(n):
        db, voiced = det.analyse(audio[i * BLOCK:(i + 1) * BLOCK])
        flags.append(voiced and db >= cont)
    # as in still_talking(): a lone loud syllable of background talk isn't you
    win = int(SR / BLOCK)
    need = max(2, win // 6)
    loud = [i for i in range(n) if flags[i] and (sum(flags[max(0, i - win + 1):i + 1]) >= need
                                                  or sum(flags[i:i + win]) >= need)]
    if not loud:
        return audio[: int(keep_s * SR)]
    keep = int(keep_s * SR)
    a = max(0, loud[0] * BLOCK - keep)
    b = min(len(audio), (loud[-1] + 1) * BLOCK + keep)
    return audio[a:b]
