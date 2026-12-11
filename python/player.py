"""Plays memos and alarms out of the USB speaker, one at a time.

Each job is rendered whole through fx.py (the intercom preset by default),
then streamed to the Speaker peripheral in small blocks so a press can stop
it halfway. While anything plays, the listener is muted, or the device would
record its own announcements.
"""

from __future__ import annotations

import logging
import queue
import threading
import time

import numpy as np

import fx
import leds

IDLE_CLOSE_S = 3.0  # close the speaker this long after the last sound
IDLE_LEVEL_EVERY_S = 10.0  # look for a (re)plugged speaker, which comes back at its own default
LOUDNESS_BOOST_DB = 6.0    # fx.louder: twice as loud at full volume as plain peak-normalised audio
HW_VOLUME_CAP = 85         # % this speaker's own volume never goes above (its top end distorts)


def sound_cards() -> tuple:
    try:
        import alsaaudio

        return tuple(alsaaudio.cards())
    except Exception:  # noqa: BLE001
        return ()


def set_hw_level(card_name: str, percent: int) -> str:
    """Set a USB speaker's own playback volume (ALSA mixer). Returns what was done."""
    try:
        import alsaaudio
    except ImportError:
        return "no alsaaudio"
    cards = alsaaudio.cards()
    idx = next((i for i, c in enumerate(cards) if c and card_name and (c in card_name or card_name in c)), None)
    if idx is None:
        return f"no ALSA card called {card_name!r}"
    for control in ("PCM", "Speaker", "Master", "Headphone"):
        try:
            mixer = alsaaudio.Mixer(control, cardindex=idx)
        except alsaaudio.ALSAAudioError:
            continue
        percent = max(0, min(100, int(percent)))
        # Linux skips a write when its cached value already matches, but some USB
        # speakers don't hold what they were sent, so the cache can be wrong. Step to
        # a neighbouring value first so the speaker always gets the real one.
        mixer.setvolume(percent + 1 if percent < 100 else percent - 1)
        mixer.setvolume(percent)
        try:  # never mute: some firmware won't unmute again. Just clear a mute left on.
            if any(mixer.getmute()):
                mixer.setmute(0)
        except alsaaudio.ALSAAudioError:
            pass
        return f"{control} at {percent}%"
    return "no playback control"

log = logging.getLogger("intercom.player")

SR_IN = fx.SR
CHUNK_S = 0.05


def resample(x: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    if sr_in == sr_out or len(x) == 0:
        return x
    n = int(len(x) * sr_out / sr_in)
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


VOLUME_DB_PER_STEP = 0.55  # 100% = the speaker at its own top (HW_VOLUME_CAP); 85% is about the old 100%


def volume_gain(volume: int) -> float:
    """0-100 to a gain on a loudness curve (-54 dB .. 0 dB), on top of the speaker's own
    volume, which is at its top whenever something plays."""
    v = max(0, min(100, int(volume)))
    return 0.0 if v == 0 else 10 ** ((v - 100) * VOLUME_DB_PER_STEP / 20)


class Player:
    def __init__(self, settings: dict, listener=None) -> None:
        self.s = settings
        self.listener = listener
        self.jobs: queue.Queue = queue.Queue(maxsize=8)
        self.current: dict | None = None
        self.device_status = "closed"
        self.device_name = ""
        self.last_error = ""
        self._spk = None
        self._spk_key = None
        self._hw_set: int | None = None  # the hardware volume sent since the speaker opened
        self._eq: tuple[float, np.ndarray, float] | None = None  # (started, 8-band dB per frame, frame s)
        self._stop_now = threading.Event()
        self._idle_since = time.monotonic()
        self._idle_level_at = 0.0
        self._cards: tuple = ()
        threading.Thread(target=self._run, name="player", daemon=True).start()

    def _settle_idle(self) -> None:
        """Open the speaker briefly, set its own volume to 0, close it again."""
        self._cards = sound_cards()
        try:
            self._open()
            self._hw_level(0)
            log.info("speaker volume held at 0 while idle")
        except Exception as err:  # noqa: BLE001
            log.info("no speaker yet: %s", err)
        self._close()
        self._spk_key = None
        self._idle_level_at = time.monotonic()

    def _hw_level(self, percent: int) -> None:
        """Only when it changes: a volume write while the stream runs can flip this USB
        speaker (UACDemoV1.0) into playing loud static until the next write."""
        if not self.device_name or percent == self._hw_set:
            return
        self._hw_set = percent
        try:
            done = set_hw_level(self.device_name, percent)
        except Exception as err:  # noqa: BLE001
            done = f"failed: {err}"
        log.debug("speaker volume: %s", done)

    # -- control ------------------------------------------------------------

    def play(self, audio: np.ndarray, label: str, slot: int | None = None, memo_id: str | None = None,
             preset: str | None = None, kind: str = "memo", sr: int = SR_IN) -> bool:
        """Queue a memo (kind "memo": FX applied) or a ready-made sound ("raw")."""
        try:
            self.jobs.put_nowait({"audio": audio, "label": label, "slot": slot, "memo_id": memo_id,
                                  "preset": preset, "kind": kind, "sr": sr})
            return True
        except queue.Full:
            log.warning("play queue full, dropping %s", label)
            return False

    def stop(self) -> None:
        """Stop what's playing and drop the queue."""
        while not self.jobs.empty():
            try:
                self.jobs.get_nowait()
            except queue.Empty:
                break
        self._stop_now.set()

    @property
    def playing_slot(self) -> int | None:
        return self.current.get("slot") if self.current else None

    @property
    def busy(self) -> bool:
        return self.current is not None or not self.jobs.empty()

    def eq_now(self) -> np.ndarray | None:
        """The 8-band levels (dBFS) of what's coming out of the speaker right now."""
        eq = self._eq
        if eq is None or self.current is None:
            return None
        started, frames, frame_s = eq
        i = int((time.monotonic() - started) / frame_s)
        return frames[i] if 0 <= i < len(frames) else None

    def reopen(self) -> None:
        self._spk_key = None

    # -- the thread -----------------------------------------------------------

    def _open(self):
        from arduino.app_peripherals.speaker import Speaker

        dev = str(self.s.get("speaker_device", "usb:1"))
        rate = int(self.s.get("speaker_rate", 48000))
        key = (dev, rate)
        if self._spk is not None and self._spk_key == key:
            return self._spk
        self._close()
        spk = Speaker(dev, sample_rate=rate, channels=1, format=np.int16, buffer_size=int(rate * CHUNK_S))
        spk.start()
        self._spk, self._spk_key = spk, key
        self.device_name = getattr(spk, "name", dev)
        self.device_status = "open"
        self.last_error = ""
        log.info("speaker open: %s at %d Hz", self.device_name, rate)
        return spk

    def _close(self) -> None:
        self._hw_set = None
        if self._spk is not None:
            try:
                self._spk.stop()
            except Exception:  # noqa: BLE001
                pass
        self._spk = None

    def render(self, job: dict) -> np.ndarray:
        x = job["audio"]
        if job["kind"] == "memo":
            preset = job.get("preset") or str(self.s.get("fx", "intercom"))
            x = fx.process(x, preset, float(self.s.get("fx_amount", 70)) / 100, job.get("sr", SR_IN),
                           str(self.s.get("chime", "school")), float(self.s.get("mains_hz", 50)))
        # +6 dB of loudness at the top of the range, peaks unchanged (the Knob turns it down from there)
        return fx.louder(np.asarray(x, np.float32), job.get("sr", SR_IN), LOUDNESS_BOOST_DB)

    def _run(self) -> None:
        # open the speaker once so we know its name and can set its volume to 0
        # (it only takes volume changes reliably while it's open)
        self._settle_idle()
        while True:
            try:
                job = self.jobs.get(timeout=1.0)
            except queue.Empty:
                # Close the device once idle: an open USB speaker streams silence and its
                # amp hums; closing also lets other apps (and hot-plugging) use it.
                if self._spk is not None and time.monotonic() - self._idle_since > IDLE_CLOSE_S:
                    log.info("speaker idle, closing it")
                    self._hw_level(0)  # while still open, so it takes
                    self._close()
                    self._spk_key = None
                    self.device_status = "idle"
                elif self._spk is None and time.monotonic() - self._idle_level_at > IDLE_LEVEL_EVERY_S:
                    self._idle_level_at = time.monotonic()
                    if sound_cards() != self._cards:  # a speaker came or went
                        self._settle_idle()
                continue
            self.current = job
            self._stop_now.clear()
            try:
                self._play(job)
            except Exception as err:  # noqa: BLE001
                self.last_error = str(err)
                self.device_status = "error"
                log.warning("playback of %s failed: %s", job["label"], err)
                self._close()
                self._spk_key = None
                time.sleep(0.5)
            finally:
                self.current = None
                if self.listener is not None:
                    self.listener.unmute_after(float(self.s.get("mute_after_play_s", 1.5)))
                # close the device when idle so other apps (and hot-plugging) work
                self._idle_since = time.monotonic()

    def _play(self, job: dict) -> None:
        y = self.render(job)
        spk = self._open()
        rate = self._spk_key[1]
        sr_in = job.get("sr", SR_IN)
        frame = int(sr_in * CHUNK_S)
        frames = np.array([leds.band_levels(y[i:i + frame], sr_in) for i in range(0, len(y), frame)]) if len(y) else None
        pcm = resample(y, sr_in, rate).astype(np.float32)  # volume goes on block by block, so the Knob works mid-sound
        step = int(rate * CHUNK_S)
        if self.listener is not None:
            self.listener.mute_for(len(pcm) / rate + 2)
        self._hw_level(min(HW_VOLUME_CAP, int(self.s.get("speaker_hw_max", HW_VOLUME_CAP))))
        log.info("playing %s (%.1f s)", job["label"], len(pcm) / rate)
        # a little silence first: some USB speakers wake up with a click and eat the start
        lead = np.zeros(int(rate * 0.15), np.float32)
        self._eq = None
        first = True
        for block in (lead, *[pcm[i:i + step] for i in range(0, len(pcm), step)]):
            if self._stop_now.is_set():
                log.info("stopped %s", job["label"])
                break
            if not len(block):
                continue
            g = volume_gain(int(self.s.get("volume", 80)))
            spk.play((np.clip(block * g, -1, 1) * 32767).astype(np.int16))
            if first:  # the speaker starts as the first block goes in; the sound follows the lead
                first = False
                if frames is not None:
                    self._eq = (time.monotonic() + len(lead) / rate, frames, CHUNK_S)
        self._eq = None
