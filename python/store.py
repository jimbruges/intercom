"""Memos on disk, and which slot holds which.

    data/memos/<id>.json   the record: transcript, note, intent, reminder, ...
    data/audio/<id>.wav    16 kHz mono 16-bit, as recorded
    data/slots.json        {"slots": {"0": "<id>", ...}, "queue": ["<id>", ...], "next_number": 43}

A slot only points at a memo. Recording over a full slot (or clearing one)
unlinks the old memo from the slot but keeps its files, so every recording
stays downloadable from the web UI's archive until it's deleted there.

When every slot is full, the "full_slots" setting decides: record over the
oldest memo, or (the default) queue the new one. A queued memo has no slot;
it moves into the first slot that's cleared, oldest in the queue first.
"""

from __future__ import annotations

import io
import json
import os
import threading
import time
import uuid
import wave
from pathlib import Path

import numpy as np

SR = 16000


def durable_replace(tmp: Path, path: Path) -> None:
    """Swap a finished temporary file in, on the card for real. Without the fsyncs a file
    saved just before a power cut or reboot can come back empty (ext4 holds new files in
    memory for a few seconds): memo #29 did, and its slot stopped answering."""
    with open(tmp, "rb+") as f:
        os.fsync(f.fileno())
    os.replace(tmp, path)
    try:
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def write_wav(path: Path, audio: np.ndarray, sr: int = SR) -> None:
    pcm = np.clip(audio, -1, 1)
    pcm = (pcm * 32767).astype("<i2") if pcm.dtype != np.int16 else pcm.astype("<i2")
    tmp = path.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    durable_replace(tmp, path)


class DamagedAudio(Exception):
    """A memo's recording that can't be read (an empty or cut-off file)."""


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        sr, ch, width, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    if width != 2:
        raise ValueError("only 16-bit WAV")
    x = np.frombuffer(raw, "<i2").astype(np.float32) / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x, sr


def wav_bytes(audio: np.ndarray, sr: int = SR) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


class Store:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.memos_dir = root / "memos"
        self.audio_dir = root / "audio"
        self.memos_dir.mkdir(parents=True, exist_ok=True)
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self.index_path = root / "slots.json"
        self.lock = threading.RLock()
        self.slots: dict[int, str] = {}
        self.queue: list[str] = []      # memo ids waiting for a slot, first in line first
        self.next_number = 1
        self._cache: dict[str, dict] = {}
        self._load()

    # -- persistence --------------------------------------------------------

    def _load(self) -> None:
        try:
            data = json.loads(self.index_path.read_text())
            self.slots = {int(k): v for k, v in data.get("slots", {}).items() if (self.memos_dir / f"{v}.json").exists()}
            self.next_number = int(data.get("next_number", 1))
            self.queue = [v for v in data.get("queue", []) if (self.memos_dir / f"{v}.json").exists()]
        except (OSError, ValueError):
            pass
        for p in self.memos_dir.glob("*.json"):
            try:
                m = json.loads(p.read_text())
                self._cache[m["id"]] = m
            except (OSError, ValueError, KeyError):
                continue
        in_slots = set(self.slots.values())
        self.queue = [v for v in dict.fromkeys(self.queue) if v in self._cache and v not in in_slots]
        if self._cache:
            self.next_number = max(self.next_number, max(m.get("number", 0) for m in self._cache.values()) + 1)

    def _save_index(self) -> None:
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"slots": {str(k): v for k, v in self.slots.items()}, "queue": self.queue,
                                  "next_number": self.next_number}))
        durable_replace(tmp, self.index_path)

    def save(self, memo: dict) -> None:
        with self.lock:
            memo["updated"] = time.time()
            self._cache[memo["id"]] = memo
            p = self.memos_dir / f"{memo['id']}.json"
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(memo, indent=1))
            durable_replace(tmp, p)

    # -- queries ------------------------------------------------------------

    def get(self, memo_id: str) -> dict | None:
        return self._cache.get(memo_id)

    def in_slot(self, slot: int) -> dict | None:
        mid = self.slots.get(slot)
        return self._cache.get(mid) if mid else None

    def all(self) -> list[dict]:
        return sorted(self._cache.values(), key=lambda m: m.get("created", ""), reverse=True)

    def audio_path(self, memo_id: str) -> Path:
        return self.audio_dir / f"{memo_id}.wav"

    def tidy_path(self, memo_id: str) -> Path:
        """The playback copy without ums and long pauses (audioedit.py)."""
        return self.audio_dir / f"{memo_id}.tidy.wav"

    def save_tidy(self, memo_id: str, audio: np.ndarray) -> None:
        write_wav(self.tidy_path(memo_id), audio)

    def audio(self, memo_id: str, tidy: bool = False) -> np.ndarray | None:
        p = self.audio_path(memo_id)
        if tidy and self.tidy_path(memo_id).exists():
            p = self.tidy_path(memo_id)
        if not p.exists():
            return None
        try:
            x, sr = read_wav(p)
        except (EOFError, wave.Error, ValueError) as err:
            if p != self.audio_path(memo_id):  # a damaged playback copy: the recording itself may be fine
                return self.audio(memo_id)
            raise DamagedAudio(f"the recording of {memo_id} is damaged ({type(err).__name__}, {p.stat().st_size} bytes)") from err
        if sr != SR:
            n = int(len(x) * SR / sr)
            x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
        return x

    def queued(self) -> list[dict]:
        return [self._cache[m] for m in self.queue if m in self._cache]

    def queue_position(self, memo_id: str) -> int | None:
        """1 = next to get a slot; None = not queued."""
        try:
            return self.queue.index(memo_id) + 1
        except ValueError:
            return None

    def empty_slot(self, slot_count: int, busy: set[int] | None = None) -> int | None:
        busy = busy or set()
        with self.lock:
            return next((s for s in range(slot_count) if s not in self.slots and s not in busy), None)

    def choose_slot(self, slot_count: int, busy: set[int] | None = None, overwrite: bool = True) -> int | None:
        """The next slot to record into: the first empty one, else (overwrite)
        the one holding the oldest memo (its recording stays in the archive),
        else None: the slots are full and the memo should be queued."""
        busy = busy or set()
        with self.lock:
            empty = self.empty_slot(slot_count, busy)
            if empty is not None or not overwrite:
                return empty
            filled = [(self._cache.get(self.slots[s], {}).get("created", ""), s) for s in range(slot_count)
                      if s in self.slots and s not in busy]
            return min(filled)[1] if filled else None

    # -- changes ------------------------------------------------------------

    def new_memo(self, slot: int | None, audio: np.ndarray, created_iso: str, info: dict) -> dict:
        """slot None: every slot is full, so the memo joins the end of the queue."""
        with self.lock:
            memo_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
            write_wav(self.audio_path(memo_id), audio)
            old = self.slots.get(slot) if slot is not None else None
            if old and old in self._cache:
                self._cache[old]["slot"] = None
                self._cache[old]["replaced_by"] = memo_id
                self.save(self._cache[old])
            memo = {
                "id": memo_id, "number": self.next_number, "slot": slot, "created": created_iso,
                "duration": round(len(audio) / SR, 2), "status": "transcribing", "transcript": "",
                "note": {}, "intent": {}, "reminder": None, "alarm": {"state": "none"},
                "printed": 0, "played": 0, "trigger": info.get("trigger") or ("button" if info.get("manual") else "voice"),
            }
            self.next_number += 1
            if slot is None:
                memo["queued"] = time.time()
                self.queue.append(memo_id)
            else:
                self.slots[slot] = memo_id
            self._save_index()
            self.save(memo)
            return memo

    def clear_slot(self, slot: int) -> dict | None:
        with self.lock:
            mid = self.slots.pop(slot, None)
            self._save_index()
            memo = self._cache.get(mid) if mid else None
            if memo:
                memo["slot"] = None
                memo["cleared"] = time.time()
                if memo.get("alarm", {}).get("state") in ("pending", "ringing"):
                    memo["alarm"]["state"] = "cancelled"
                self.save(memo)
            return memo

    def fill_from_queue(self, slot_count: int, busy: set[int] | None = None) -> list[tuple[int, dict]]:
        """Move queued memos into empty slots, first in line first. Returns [(slot, memo)]."""
        moved = []
        with self.lock:
            while self.queue:
                slot = self.empty_slot(slot_count, busy)
                if slot is None:
                    break
                memo_id = self.queue.pop(0)
                memo = self._cache.get(memo_id)
                if memo is None:
                    continue
                self.slots[slot] = memo_id
                memo["slot"] = slot
                memo.pop("queued", None)
                memo["from_queue"] = time.time()
                self.save(memo)
                moved.append((slot, memo))
            if moved:
                self._save_index()
        return moved

    def compact(self, slot_count: int, last: str | None = None) -> dict[int, int]:
        """Slot order "oldest first": the memos in slots 0..slot_count-1, sorted by when
        they were made, oldest in slot 0, with no gaps. `last`, if given, goes after all
        the others. Returns {old slot: new slot} for those that moved."""
        with self.lock:
            held = [(s, self.slots[s]) for s in self.slots if s < slot_count]
            held.sort(key=lambda h: (self._cache.get(h[1], {}).get("created", ""), self._cache.get(h[1], {}).get("number", 0)))
            if last is not None:
                held = [h for h in held if h[1] != last] + [(self.slots_of(last), last)]
            moved = {}
            for new, (old, mid) in enumerate(held):
                if old != new:
                    moved[old] = new
            if not moved:
                return {}
            for old, _ in held:
                self.slots.pop(old, None)
            for new, (old, mid) in enumerate(held):
                self.slots[new] = mid
                memo = self._cache.get(mid)
                if memo is not None and memo.get("slot") != new:
                    memo["slot"] = new
                    self.save(memo)
            self._save_index()
            return moved

    def slots_of(self, memo_id: str) -> int:
        return next((s for s, m in self.slots.items() if m == memo_id), -1)

    def unqueue(self, memo_id: str) -> None:
        """Take a memo out of the queue: it stays in the archive."""
        with self.lock:
            if memo_id in self.queue:
                self.queue.remove(memo_id)
                memo = self._cache.get(memo_id)
                if memo:
                    memo.pop("queued", None)
                    self.save(memo)
                self._save_index()

    def assign(self, memo_id: str, slot: int) -> None:
        """Put an archived (or queued) memo into a slot (web UI)."""
        with self.lock:
            memo = self._cache[memo_id]
            if memo_id in self.queue:
                self.queue.remove(memo_id)
                memo.pop("queued", None)
            if memo.get("slot") is not None:
                self.slots.pop(memo["slot"], None)
            old = self.slots.get(slot)
            if old and old in self._cache:
                self._cache[old]["slot"] = None
                self.save(self._cache[old])
            self.slots[slot] = memo_id
            memo["slot"] = slot
            self._save_index()
            self.save(memo)

    def delete(self, memo_id: str) -> None:
        """Gone for good: the record and the recording."""
        with self.lock:
            memo = self._cache.pop(memo_id, None)
            if memo and memo.get("slot") is not None and self.slots.get(memo["slot"]) == memo_id:
                self.slots.pop(memo["slot"])
                self._save_index()
            if memo_id in self.queue:
                self.queue.remove(memo_id)
                self._save_index()
            for p in (self.memos_dir / f"{memo_id}.json", self.audio_path(memo_id), self.tidy_path(memo_id)):
                try:
                    p.unlink()
                except FileNotFoundError:
                    pass

    def disk_usage(self) -> dict:
        total = sum(p.stat().st_size for p in self.audio_dir.glob("*.wav"))
        return {"memos": len(self._cache), "audio_mb": round(total / 1e6, 1)}
