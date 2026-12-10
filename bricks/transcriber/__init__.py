# SPDX-License-Identifier: MPL-2.0
"""Offline speech-to-text on the UNO Q's CPU.

Arduino's arduino:asr brick runs Whisper on the Ventuno Q's NPU and isn't
available on the UNO Q, so this brick runs the same model family on the CPU
with faster-whisper (CTranslate2, int8 weights). On the UNO Q's four
Cortex-A53 cores base.en transcribes faster than real time for short memos.

The model is downloaded from Hugging Face on first start into
TRANSCRIBER_MODEL_DIR and loaded from there afterwards, so after one start
with internet the device transcribes with no network at all.

    from transcriber import Transcriber
    stt = Transcriber()
    text, info = stt.transcribe(samples_float32_16k)
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import numpy as np
from arduino.app_utils import Logger, brick

logger = Logger("Transcriber")

SAMPLE_RATE = 16000


def _env(name: str, default: str) -> str:
    value = os.getenv(name, "").strip()
    return value or default


@brick
class Transcriber:
    def __init__(self, model: str | None = None, language: str | None = None, initial_prompt: str = "") -> None:
        self.model_name = model or _env("TRANSCRIBER_MODEL", "base.en")
        lang = language or _env("TRANSCRIBER_LANGUAGE", "en")
        self.language = None if lang == "auto" else lang
        self.threads = max(1, min(4, int(_env("TRANSCRIBER_THREADS", "4"))))
        self.beam_size = max(1, min(5, int(_env("TRANSCRIBER_BEAM_SIZE", "1"))))
        self.model_dir = Path(_env("TRANSCRIBER_MODEL_DIR", "/app/models/whisper"))
        self.initial_prompt = initial_prompt
        self.status = "not started"
        self.error = ""
        self.last_seconds = 0.0
        self._model = None
        self._lock = threading.Lock()
        self._ready = threading.Event()

    # -- lifecycle -------------------------------------------------------

    def start(self) -> None:
        threading.Thread(target=self._load, name="whisper-load", daemon=True).start()

    def stop(self) -> None:
        self._model = None

    def _load(self) -> None:
        while self._model is None:
            try:
                from faster_whisper import WhisperModel

                self.model_dir.mkdir(parents=True, exist_ok=True)
                local = self._local_path()
                self.status = "loading" if local else f"downloading {self.model_name} (first start only)"
                logger.info(f"Whisper {self.model_name}: {self.status}")
                started = time.monotonic()
                self._model = WhisperModel(
                    str(local) if local else self.model_name,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=self.threads,
                    download_root=str(self.model_dir),
                    local_files_only=local is not None,
                )
                self.status = "ready"
                self.error = ""
                self._ready.set()
                logger.info(f"Whisper {self.model_name} ready in {time.monotonic() - started:.1f} s")
            except Exception as err:  # noqa: BLE001 - no network on first start, a bad cache...
                self.status = "unavailable"
                self.error = str(err)
                logger.warning(f"Whisper not available ({err}); retrying in 60 s")
                time.sleep(60)

    def _local_path(self) -> Path | None:
        """A model already in the cache (Hugging Face layout), so no network is needed."""
        repo = f"models--Systran--faster-whisper-{self.model_name}"
        snapshots = self.model_dir / repo / "snapshots"
        if snapshots.is_dir():
            for snap in sorted(snapshots.iterdir(), reverse=True):
                if (snap / "model.bin").exists():
                    return snap
        flat = self.model_dir / self.model_name
        return flat if (flat / "model.bin").exists() else None

    @property
    def ready(self) -> bool:
        return self._model is not None

    def wait_ready(self, timeout: float | None = None) -> bool:
        return self._ready.wait(timeout)

    # -- inference -------------------------------------------------------

    def transcribe(self, audio: np.ndarray, sample_rate: int = SAMPLE_RATE, initial_prompt: str | None = None,
                   word_timestamps: bool = False) -> tuple[str, dict]:
        """Text from mono audio (int16 or float32). Blocks; one at a time.
        With word_timestamps, info["words"] is [(start_s, end_s, word), ...]."""
        if self._model is None:
            raise RuntimeError(f"speech-to-text is {self.status}" + (f": {self.error}" if self.error else ""))
        x = audio.astype(np.float32)
        if audio.dtype == np.int16:
            x /= 32768.0
        if x.ndim > 1:
            x = x.mean(axis=1)
        if sample_rate != SAMPLE_RATE:
            n = int(len(x) * SAMPLE_RATE / sample_rate)
            x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
        with self._lock:
            started = time.monotonic()
            # No temperature fallback, and no more text than the audio could hold (per 30 s window):
            # on a short, unclear memo the default fallback re-decodes up to 6 times, each rambling
            # further ("Thanks for watching..."), and took 90 s for 3 s of audio on the UNO Q.
            window_s = min(len(x) / SAMPLE_RATE, 30.0)
            segments, info = self._model.transcribe(
                x,
                language=self.language,
                beam_size=self.beam_size,
                temperature=0.0,
                max_new_tokens=int(window_s * 8) + 24,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 700},
                condition_on_previous_text=False,
                initial_prompt=initial_prompt if initial_prompt is not None else (self.initial_prompt or None),
                word_timestamps=word_timestamps,
            )
            parts, words = [], []
            for s in segments:
                parts.append(s.text.strip())
                for w in (s.words or []) if word_timestamps else []:
                    words.append((round(w.start, 3), round(w.end, 3), w.word.strip()))
            self.last_seconds = time.monotonic() - started
        text = " ".join(p for p in parts if p).strip()
        return text, {
            "language": getattr(info, "language", self.language),
            "audio_seconds": round(len(x) / SAMPLE_RATE, 1),
            "seconds": round(self.last_seconds, 1),
            "model": self.model_name,
            **({"words": words} if word_timestamps else {}),
        }
