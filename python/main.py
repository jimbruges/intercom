"""INTERCOM: Linux side.

Speak close to the mic and the device records a memo into the next Modulino
Buttons slot (flashing it while it records), transcribes it on the board,
tidies it with the local LLM, prints it with the date and time, and keeps
it in the slot:

    tap        play it back over the "school intercom"
    hold       print it again
    3 taps     clear the slot (the recording stays in the web UI's archive)
    2 taps     play it back clean, without the effect

A memo that asks for a reminder ("remind me at 3:30...", "in 20 minutes",
"later") rings a bell then and flashes its slot until it's pressed.

Glue between: the MCU (sketch/sketch.ino) over the Bridge; listener.py (mic);
the transcriber brick (Whisper); tidy.py (the LLM brick); receipts.py +
printer.py (CSN-A2); player.py + fx.py (USB speaker); the web UI (assets/).
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import math
import queue
import threading
import time
import zipfile
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from fastapi import HTTPException, Request
from fastapi.responses import Response

from arduino.app_bricks.web_ui import WebUI
from arduino.app_utils import App, Bridge

import audioedit
import clock as clockmod
import fx
import hostlink
import leds
import slotnames
from slotnames import slot_name
import parse
import receipts
from listener import Levels, Listener
from player import Player
from printer import Printer
from settings import Settings
from store import DamagedAudio, Store, wav_bytes
from tidy import Tidier
from transcriber import Transcriber

try:
    from arduino.app_utils.logger import configure_library_logger

    for name in ("intercom", "intercom.listener", "intercom.player", "intercom.printer", "intercom.tidy"):
        configure_library_logger(name, name.split(".")[-1].title())
except ImportError:
    logging.basicConfig(level=logging.INFO)
log = logging.getLogger("intercom")


def data_dir() -> Path:
    import os

    override = os.environ.get("INTERCOM_DATA")  # tests on a laptop
    for p in ([Path(override)] if override else []) + [Path("/app/data"), Path(__file__).resolve().parent.parent / "data"]:
        try:
            p.mkdir(parents=True, exist_ok=True)
            return p
        except OSError:
            continue
    raise RuntimeError("no writable data folder")


DATA = data_dir()
settings = Settings(DATA / "settings.json")
slotnames.configure(lambda: settings["slot_names"])
store = Store(DATA)
clock = clockmod.Clock(DATA / "clock.json")
if settings["timezone"] != clock.tz_name:
    clock.tz_name = settings["timezone"]
tidier = Tidier()
stt = Transcriber(initial_prompt=settings["whisper_prompt"])
ui = WebUI()

# Slot LED states, as the sketch knows them
EMPTY, LOADED, RECORDING, PROCESSING, PLAYING, ALARM, PRINTING, NEXT, ARMED = range(9)
QUEUE = -1  # "slot" a memo records into when every slot is full and full_slots is "queue"

topology = {"buttons": 0, "addrs": "", "knobs": 0, "pixels": 0, "bus": "", "enrol": "", "sketch": False}
mcu_calls: queue.SimpleQueue = queue.SimpleQueue()  # Bridge.call isn't allowed inside Bridge handlers
jobs: queue.Queue = queue.Queue()                   # memo ids waiting for transcription
processing: set[str] = set()
printing_slots: dict[int, float] = {}               # slot -> until (monotonic)
recording_slot: int | None = None
events: list[dict] = []                             # recent activity, for the web UI


def note_event(text: str, kind: str = "info") -> None:
    events.insert(0, {"t": clock.now().strftime("%H:%M:%S"), "text": text, "kind": kind})
    del events[40:]
    log.info(text)
    push_state()


# ---------------------------------------------------------------------------
# slots
# ---------------------------------------------------------------------------

def slot_count() -> int:
    return topology["buttons"] * 3 if topology["buttons"] else int(settings["slots_without_buttons"])


def queue_mode() -> bool:
    return settings["full_slots"] == "queue"


def next_slot() -> int | None:
    """Where the next memo goes: a slot, QUEUE (every slot full, or memos already
    waiting, so it joins the end of the line) or None (nowhere to record)."""
    n = slot_count()
    busy = {recording_slot} if recording_slot is not None else set()
    if queue_mode() and store.queue:
        return QUEUE
    slot = store.choose_slot(n, busy=busy, overwrite=not queue_mode())
    if slot is None and queue_mode() and n:
        return QUEUE
    return slot


def shift_mode() -> bool:
    return settings.get("slot_order", "shift") == "shift"


def compact_slots(last: str | None = None) -> None:
    """Oldest-first slot order: close any gap left by a cleared slot, so the memos keep
    the order they were made in and the next one goes after the last. Not while a memo
    is being recorded into a slot: it closes up once that memo is saved."""
    if not shift_mode() or (recording_slot is not None and recording_slot != QUEUE):
        return
    moved = store.compact(slot_count(), last=last)
    if not moved:
        return
    for old, new in moved.items():  # what's flashing or playing moves with its memo
        if old in printing_slots:
            printing_slots[new] = printing_slots.pop(old)
    cur = player.current
    if cur is not None and cur.get("slot") in moved:
        cur["slot"] = moved[cur["slot"]]
    note_event("Slots moved along: " + ", ".join(f"{slot_name(o)}→{slot_name(n)}" for o, n in sorted(moved.items())))


def fill_from_queue() -> None:
    """A slot was freed: the first memo in the queue moves into it."""
    if not store.queue:
        return
    busy = {recording_slot} if recording_slot is not None and recording_slot != QUEUE else set()
    for slot, memo in store.fill_from_queue(slot_count(), busy=busy):
        note_event(f"Memo #{memo['number']} moved from the queue into slot {slot_name(slot)}"
                   + (f" ({len(store.queue)} still waiting)" if store.queue else ""), "saved")
        printing_slots[slot] = time.monotonic() + 2  # a short flash so you can see where it went
        if settings["confirm_sound"]:
            player.play(fx.announcement(None, "chime", preset=settings["fx"]), "queue chime", kind="raw")


def slot_state(slot: int) -> int:
    if slot == recording_slot:
        return RECORDING
    if player.playing_slot == slot:
        return PLAYING
    if printing_slots.get(slot, 0) > time.monotonic():
        return PRINTING
    memo = store.in_slot(slot)
    if memo is None:
        return NEXT if settings["show_next_slot"] and slot == next_slot() and recording_slot is None else EMPTY
    if memo["id"] in processing or memo.get("status") in ("transcribing", "tidying", "waiting"):
        return PROCESSING
    if memo.get("alarm", {}).get("state") == "ringing":
        return ALARM
    return LOADED


# ---------------------------------------------------------------------------
# recording -> memo
# ---------------------------------------------------------------------------

def on_rec_start(slot: int, manual: bool) -> None:
    global recording_slot
    recording_slot = slot
    player.stop()
    where = "the queue (every slot is full)" if slot == QUEUE else f"slot {slot_name(slot)}"
    note_event(f"Recording into {where}" + (" (button)" if manual else ""), "rec")


def on_rec_finish(slot: int, audio: np.ndarray, info: dict) -> None:
    global recording_slot, _stage_last
    recording_slot = None
    # the Pixels go straight on to the memo's first stage, not via the chime or a dark moment
    _stage_last = ("transcribing" if stt.ready else "waiting", time.monotonic())
    target = None if slot == QUEUE else slot
    old = store.in_slot(target) if target is not None else None
    memo = store.new_memo(target, audio, clock.now().isoformat(timespec="seconds"), info)
    claim_early(memo["id"], audio)
    if old:
        note_event(f"Slot {slot_name(slot)}: memo #{old['number']} moved to the archive")
    # oldest first: recorded over the oldest, the new memo goes after the rest (and any gap closes)
    compact_slots(last=memo["id"] if old and target is not None else None)
    if target is None:
        note_event(f"Memo #{memo['number']} queued, number {store.queue_position(memo['id'])} in line: every slot is full "
                   f"({memo['duration']:.0f} s)", "saved")
    else:
        note_event(f"Memo #{memo['number']} saved in slot {slot_name(memo['slot'])} ({memo['duration']:.0f} s)", "saved")
    if settings["confirm_sound"]:
        player.play(fx.announcement(None, "chime", preset=settings["fx"]), "saved chime", kind="raw")
    processing.add(memo["id"])
    jobs.put(memo["id"])


def on_rec_discard(slot: int, reason: str) -> None:
    global recording_slot, early_current
    recording_slot = None
    if early_current is not None:
        early_current.cancelled = True
        early_current = None
    note_event(("Queue" if slot == QUEUE else f"Slot {slot_name(slot)}") + f": nothing recorded ({reason})")


def on_levels(lv: Levels) -> None:
    global _levels_sent, _mic_level
    _mic_level = _mic_meter(lv.db, lv.floor)  # on every block, so it rises and falls at a steady rate
    now = time.monotonic()
    if now - _levels_sent > 0.2:
        _levels_sent = now
        try:
            ui.send_message("levels", {"db": round(lv.db, 1), "floor": round(lv.floor, 1), "proximity": round(lv.proximity, 2),
                                       "voiced": lv.voiced, "state": lv.state, "trigger": round(listener.detector.thresholds()[0], 1),
                                       "seconds": round(listener.rec.seconds, 1) if listener.rec else 0,
                                       "activity": activity()[1],
                                       "pixels": _last_pixels[:24].hex() if topology["pixels"] else ""})
        except Exception:  # noqa: BLE001 - no browser connected
            pass


_levels_sent = 0.0
listener = Listener(settings, next_slot, on_rec_start, on_rec_finish, on_rec_discard, on_levels,
                    lambda slot, audio: on_pause(slot, audio))  # defined further down
player = Player(settings, listener)
printer = Printer(lambda name, *args: Bridge.call(name, *args, timeout=5))


def apply_printer_settings() -> None:
    printer.port = settings["printer_port"]
    printer.baud = int(settings["printer_baud"])
    printer.uart = int(settings["printer_uart"])
    printer.raster_mode = settings["printer_raster"]
    printer.heat_time = int(settings["printer_heat"])
    printer.stretch = int(settings["printer_stretch"])
    printer.feed_mm = int(settings["printer_feed_mm"])
    printer.flip = bool(settings["printer_flip"])
    mcu_calls.put(("printer_begin", printer.baud, printer.uart))
    mcu_calls.put(("printer_set_rate", int(settings["printer_rate"])))


def process(memo_id: str) -> None:
    memo = store.get(memo_id)
    if memo is None:
        return
    audio = store.audio(memo_id)
    if audio is None:
        return
    if not stt.ready:
        memo["status"] = "waiting"
        store.save(memo)
        push_state()
        note_event(f"Memo #{memo['number']}: waiting for the speech model ({stt.status})")
        while not stt.wait_ready(10):
            pass
    memo["status"] = "transcribing"
    store.save(memo)
    push_state()
    try:
        early = early_results.pop(memo_id, None)
        result = early.wait() if early else None
        if result:
            text, info = result
            info = {**info, "early": True}
            log.info("memo #%s: using the transcript made during the pause", memo["number"])
        else:
            text, info = transcribe(audio)
    except Exception as err:  # noqa: BLE001
        memo["status"] = f"failed: {err}"
        store.save(memo)
        note_event(f"Memo #{memo['number']}: transcription failed: {err}", "error")
        return
    words = info.pop("words", None)
    memo["transcript"] = text
    memo["stt"] = info
    if words:
        memo["words"] = words
        make_tidy_audio(memo, audio)
    note_event(f"Memo #{memo['number']}: \"{text[:80]}\" ({info['seconds']} s)")
    if not text.strip():
        memo["status"] = "ready"
        memo["note"] = {"body": "(nothing heard)", "items": [], "summary": "", "title": "", "source": "rules"}
        store.save(memo)
        return
    finish_memo(memo, reprint=not memo.get("printed"))  # transcribing again doesn't print again


def transcribe(audio: np.ndarray) -> tuple[str, dict]:
    tidy_audio = bool(settings["tidy_audio"])
    prompt = settings["whisper_prompt"] or ""
    if tidy_audio:  # so Whisper writes the ums down (and times them) instead of skipping them
        prompt = (audioedit.FILLER_PROMPT + " " + prompt).strip()
    return stt.transcribe(audio, initial_prompt=prompt or None, word_timestamps=tidy_audio)


# ---------------------------------------------------------------------------
# early transcription: while a memo waits out its end-of-memo pause, transcribe
# what's been said so far. If nothing more is said, the memo ends with exactly
# that audio and its transcript is already done (the 10 s pause hides Whisper).
# ---------------------------------------------------------------------------

class Early:
    def __init__(self, audio: np.ndarray) -> None:
        self.audio = audio
        self.done = threading.Event()
        self.result: tuple[str, dict] | None = None
        self.cancelled = False

    def wait(self, timeout: float = 180) -> tuple[str, dict] | None:
        self.done.wait(timeout)
        return self.result


early_q: queue.Queue = queue.Queue(maxsize=1)
early_current: Early | None = None              # the latest pause's attempt
early_results: dict[str, Early] = {}            # memo id -> the attempt whose audio it ended with


def on_pause(slot: int, audio: np.ndarray) -> None:
    global early_current
    if not stt.ready or not settings["early_transcribe"]:
        return
    if early_current is not None and not early_current.done.is_set():
        early_current.cancelled = True  # superseded: more was said since
    early_current = Early(audio.copy())
    try:
        early_q.get_nowait()  # only the latest pause matters
    except queue.Empty:
        pass
    early_q.put_nowait(early_current)


def early_worker() -> None:
    while True:
        e = early_q.get()
        try:
            if not e.cancelled:
                t0 = time.monotonic()
                e.result = transcribe(e.audio)
                log.info("early transcript ready in %.1f s (%.1f s of audio)", time.monotonic() - t0, len(e.audio) / fx.SR)
        except Exception as err:  # noqa: BLE001
            log.warning("early transcription failed: %s", err)
        finally:
            e.done.set()


def claim_early(memo_id: str, audio: np.ndarray) -> None:
    """The memo ended: keep the early attempt if it heard exactly this audio."""
    global early_current
    e, early_current = early_current, None
    if e is not None and not e.cancelled and len(e.audio) == len(audio) and np.array_equal(e.audio, audio):
        early_results[memo_id] = e
    elif e is not None:
        e.cancelled = True


def finish_memo(memo: dict, reprint: bool) -> None:
    again = memo.get("intent") is not None  # this memo was made sense of before (transcribed again)
    created = datetime.fromisoformat(memo["created"])
    said = parse.apply_corrections(memo["transcript"])  # without what you took back ("cancel that")
    intent = parse.parse(said, created, int(settings["later_minutes"]))
    memo["intent"] = intent.to_dict()
    memo["reminder"] = asdict(intent.reminder) if intent.reminder else None
    memo["status"] = "tidying"
    store.save(memo)
    push_state()
    memo["note"] = tidier.tidy(said, intent, settings)
    if intent.reminder:
        arm_reminder(memo, intent.reminder, again=again)
    memo["status"] = "ready"
    store.save(memo)
    try:
        if reprint and settings["auto_print"] and not intent.no_print:
            for _ in range(intent.copies):
                print_memo(memo)  # drawing the receipt takes a moment: the memo stays "in progress" till it's queued
    finally:
        processing.discard(memo["id"])
        push_state()
    if intent.announce or settings["announce_new"]:
        play_memo(memo)


def arm_reminder(memo: dict, reminder, again: bool) -> None:
    """Set the memo's reminder. `again`: the memo was transcribed or edited again, so the
    reminder it already had stands: rung, missed or cancelled, it doesn't ring a second time.
    A time that's already past never rings, and nor does a memo in the archive (no slot to
    flash or press): put it back in a slot to set it again."""
    old = memo.get("alarm") or {}
    at = reminder.at
    when = receipts.describe(datetime.fromisoformat(at), clock.now())
    if again and old.get("at") == at and old.get("state") not in (None, "none"):
        return
    queued = memo["id"] in store.queue
    if again and memo.get("slot") is None and not queued:
        memo["alarm"] = {"state": "cancelled", "at": at, "rings": 0}
        note_event(f"Memo #{memo['number']}: {reminder.kind} for {when} not set: it's in the archive")
        return
    if again and datetime.fromisoformat(at) <= clock.now():
        memo["alarm"] = {"state": "missed", "at": at, "rings": 0}
        note_event(f"Memo #{memo['number']}: {reminder.kind} for {when} not set: that's already past")
        return
    memo["alarm"] = {"state": "pending", "at": at, "rings": 0}
    note_event(f"Memo #{memo['number']}: {reminder.kind} set for {when}", "alarm")


def where(memo: dict) -> str:
    """'slot 3', 'in the queue' or 'in the archive': for the activity log."""
    if memo.get("slot") is not None:
        return f"slot {slot_name(memo['slot'])}"
    return "in the queue" if memo["id"] in store.queue else "in the archive"


def make_tidy_audio(memo: dict, audio: np.ndarray | None = None) -> None:
    """The playback copy: ums cut, long pauses shortened. The recording stays as it was."""
    words = memo.get("words")
    if not words:
        return
    if audio is None:
        audio = store.audio(memo["id"])
    if audio is None:
        return
    # what you withdrew ("...scratch that.") goes from the playback copy too: it starts at
    # the first word you kept
    withdrawn = 0.0
    spoken = [(float(s), float(e), str(w).strip()) for s, e, w in words]
    starts, pos = [], 0
    for _, _, w in spoken:
        starts.append(pos)
        pos += len(w) + 1
    cut = parse.kept_from(" ".join(w for _, _, w in spoken))
    first = next((i for i, c in enumerate(starts) if c >= cut), None) if cut else None
    if first:
        withdrawn = max(spoken[first - 1][1], spoken[first][0] - 0.15)
        audio = audio[int(withdrawn * fx.SR):]
        words = [(s - withdrawn, e - withdrawn, w) for s, e, w in spoken[first:]]
    try:
        tidied, stats = audioedit.tidy_audio(audio, words, fx.SR, float(settings["max_pause_s"]), float(settings["keep_pause_s"]))
    except Exception:  # noqa: BLE001
        log.exception("tidying the audio of memo #%s", memo.get("number"))
        return
    if withdrawn:
        stats["withdrawn_s"] = round(withdrawn, 2)
        stats["before_s"] = round(stats["before_s"] + withdrawn, 2)
        note_event(f"Memo #{memo['number']}: cut the first {withdrawn:.1f} s from playback (you took it back)")
    store.save_tidy(memo["id"], tidied)
    memo["tidy_audio"] = stats
    store.save(memo)
    if stats["before_s"] - stats.get("withdrawn_s", 0) - stats["after_s"] >= 0.3:
        note_event(f"Memo #{memo['number']}: cut {stats['fillers']} um(s) and {stats['pauses']} long pause(s), "
                   f"{stats['before_s']:.1f} s -> {stats['after_s']:.1f} s")


def worker() -> None:
    while True:
        memo_id = jobs.get()
        try:
            process(memo_id)
        except Exception:  # noqa: BLE001
            log.exception("processing %s", memo_id)
        finally:
            processing.discard(memo_id)
            push_state()


# ---------------------------------------------------------------------------
# actions
# ---------------------------------------------------------------------------

def play_memo(memo: dict, clean: bool = False) -> None:
    try:
        audio = store.audio(memo["id"], tidy=bool(settings["tidy_audio"]))
    except DamagedAudio:
        audio = None
    if audio is None:  # say so rather than do nothing: the press still gets an answer
        note_event(f"Memo #{memo['number']}: its recording is missing or damaged, so it can't play. "
                   "Hold the slot to print it, or triple-press to clear it.", "error")
        t = np.arange(int(0.12 * fx.SR)) / fx.SR
        buzz = (np.sign(np.sin(2 * np.pi * 180 * t)) * 0.12 * np.sin(np.pi * t / t[-1])).astype(np.float32)
        player.play(np.concatenate([buzz, np.zeros(int(0.08 * fx.SR), np.float32), buzz]), "error blip", kind="raw")
        return
    memo["played"] = memo.get("played", 0) + 1
    store.save(memo)
    player.play(audio, f"memo #{memo['number']}", slot=memo.get("slot"), memo_id=memo["id"], preset="clean" if clean else None)


def queue_info(memo: dict) -> dict | None:
    pos = store.queue_position(memo["id"])
    return {"position": pos, "slots": slot_count()} if pos else None


def print_memo(memo: dict, alarm_due: bool = False) -> bool:
    image = receipts.memo_receipt(memo, clock.now(), settings, alarm_due=alarm_due, queue=queue_info(memo))
    ok = printer.submit(image, f"memo #{memo['number']}")
    if ok:
        memo["printed"] = memo.get("printed", 0) + 1
        store.save(memo)
        if memo.get("slot") is not None:
            printing_slots[memo["slot"]] = time.monotonic() + 3 + image.height / 8 / 15
        if settings["mute_while_printing"]:
            listener.mute_for(3 + image.height / 8 / 15)
    else:
        note_event("No printer to print on", "error")
    return ok


def clear_slot(slot: int) -> None:
    memo = store.in_slot(slot)
    if memo is None:
        return
    if player.playing_slot == slot:
        player.stop()
    store.clear_slot(slot)
    compact_slots()
    if not settings["delete_keeps_audio"]:
        store.delete(memo["id"])
        note_event(f"Slot {slot_name(slot)} cleared, memo #{memo['number']} deleted")
    else:
        note_event(f"Slot {slot_name(slot)} cleared (memo #{memo['number']} kept in the archive)")
    player.play(fx.announcement(None, "chime", preset=settings["fx"], chime_kind="dingdong")[: int(0.5 * fx.SR)], "clear blip", kind="raw")


def ack_alarm(memo: dict) -> None:
    al = memo.get("alarm") or {}
    if al.get("state") != "ringing":
        return
    rem = memo.get("reminder") or {}
    nxt = parse.next_repeat(datetime.fromisoformat(al["at"]), rem.get("repeat", "")) if rem.get("repeat") else None
    if nxt:
        while nxt <= clock.now():
            nxt = parse.next_repeat(nxt, rem["repeat"])
        memo["alarm"] = {"state": "pending", "at": nxt.isoformat(), "rings": 0}
        note_event(f"Memo #{memo['number']}: next reminder {receipts.describe(nxt, clock.now())}", "alarm")
    else:
        memo["alarm"] = {**al, "state": "done", "acked": clock.now().isoformat(timespec="seconds")}
    store.save(memo)


# ---------------------------------------------------------------------------
# summaries for the summary slip, made in the background while nothing else runs
# ---------------------------------------------------------------------------

GIST_IDLE_S = 20  # quiet this long (no recording, transcribing, printing) before the LLM summarises

_last_busy = time.monotonic()


def gist_source(m: dict) -> str:
    """The text the slip would otherwise print in full (lists print whole, so no gist)."""
    note = m.get("note") or {}
    return "" if note.get("items") else (note.get("body") or m.get("transcript", "")).strip()


def needs_gist(m: dict) -> bool:
    text = gist_source(m)
    return len(text) > receipts.GIST_MIN_CHARS and (m.get("gist") or {}).get("from") != text


def gist_worker() -> None:
    global _last_busy
    while True:
        time.sleep(2)
        try:
            if recording_slot is not None or processing or jobs.qsize() or printer.busy or player.busy:
                _last_busy = time.monotonic()
                continue
            if time.monotonic() - _last_busy < GIST_IDLE_S:
                continue
            todo = [m for m in [store.in_slot(s) for s in range(slot_count())] + store.queued() if m and needs_gist(m)]
            if not todo:
                continue
            m = todo[0]
            text = gist_source(m)
            t0 = time.monotonic()
            gist, source = tidier.gist(text, settings)
            if store.get(m["id"]) is m and gist_source(m) == text:  # not edited or deleted meanwhile
                m["gist"] = {"text": gist, "source": source, "from": text}
                store.save(m)
                log.info("memo #%s: summary for the slip ready (%s, %.1f s)", m["number"], source, time.monotonic() - t0)
        except Exception:  # noqa: BLE001
            log.exception("background summary")
            time.sleep(30)


def print_agenda() -> None:
    """The summary: reminders coming up, every slot with its whole note, the queue."""
    now = clock.now()
    pending = sorted((m for m in store.all() if (m.get("alarm") or {}).get("state") in ("pending", "ringing")),
                     key=lambda m: m["alarm"]["at"])
    slots = [(s, store.in_slot(s)) for s in range(slot_count())]
    printer.submit(receipts.summary_receipt(now, slots, store.queued(), pending[:12], settings), "summary")


# ---------------------------------------------------------------------------
# slot buttons: tap / double / triple / hold
# ---------------------------------------------------------------------------

press = {}  # slot -> {"count": n, "deadline": t, "held": bool}
press_lock = threading.Lock()


# a press that will print if it's held: the Pixels fill a bar over the hold
# only over the second half of the hold, so a press (or a slow tap) never shows one
holding: dict = {}  # {"since": monotonic, "secs": hold length, "fired": monotonic or 0}
HOLD_DONE_SHOW_S = 0.4    # the full bar stays this long once the hold fires


def hold_start(secs: float) -> None:
    holding.clear()
    holding.update(since=time.monotonic(), secs=max(0.2, secs), fired=0.0)


def hold_fired() -> None:
    if holding:
        holding["fired"] = time.monotonic()


def hold_end() -> None:
    if holding and not holding.get("fired"):
        holding.clear()


def hold_progress() -> float | None:
    """0..1 while a print-hold is under way (or just done), else None."""
    if not holding:
        return None
    now = time.monotonic()
    if holding["fired"]:
        if now - holding["fired"] > HOLD_DONE_SHOW_S:
            holding.clear()
            return None
        return 1.0
    held, half = now - holding["since"], holding["secs"] / 2
    if held < half:
        return None
    if held > holding["secs"] + 2:  # the release never came (a lost event): drop it
        holding.clear()
        return None
    return min(1.0, (held - half) / half)


def on_pad_down(pad: int) -> None:
    """An empty slot records as soon as it's pressed: let go quickly and it carries on
    until you pause (or tap it), keep holding and letting go ends the memo (push to talk).
    A slot with a memo in it: holding it prints it, with the bar on the Pixels."""
    empty = recording_slot is None and store.in_slot(int(pad)) is None
    if recording_slot is None and not empty:
        hold_start(settings["hold_ms"] / 1000)
    with press_lock:
        p = press.setdefault(int(pad), {"count": 0, "deadline": 0.0, "held": False})
        p["held"] = False
        p["records"] = empty
    if empty:
        gesture(int(pad), "press")


def on_pad_hold(pad: int) -> None:
    with press_lock:
        p = press.setdefault(int(pad), {"count": 0, "deadline": 0.0, "held": False})
        p["held"] = True
        p["count"] = 0
        p["deadline"] = 0
        if p.get("records"):  # push to talk: the release ends it
            return
    hold_fired()
    gesture(int(pad), "hold")


def on_pad_up(pad: int, ms: int) -> None:
    hold_end()
    fire = None
    with press_lock:
        p = press.setdefault(int(pad), {"count": 0, "deadline": 0.0, "held": False})
        if p.get("records"):  # this press started a recording
            p["records"] = False
            held, p["held"] = p["held"] or ms >= settings["hold_ms"], False
            fire = "release" if held else None  # held down while talking: letting go ends the memo
            # a quick one isn't a tap either: it records until you pause, or tap it again
        elif p["held"]:
            p["held"] = False
            return
        else:
            p["count"] += 1
            p["deadline"] = time.monotonic() + settings["multi_press_ms"] / 1000
            if p["count"] >= 3:
                p["count"], p["deadline"] = 0, 0
                fire = "triple"
    if fire:
        gesture(int(pad), fire)


def poll_presses() -> None:
    now = time.monotonic()
    fire = []
    with press_lock:
        for pad, p in press.items():
            if p["count"] and now >= p["deadline"]:
                fire.append((pad, "tap" if p["count"] == 1 else "double"))
                p["count"], p["deadline"] = 0, 0
    for pad, g in fire:
        gesture(pad, g)


gesture_q: queue.Queue = queue.Queue(maxsize=32)


def gesture(slot: int, g: str) -> None:
    """Queue a gesture: Bridge handlers share one dispatch thread, so the work
    (rendering receipts, starting playback, touching the store) runs elsewhere."""
    try:
        gesture_q.put_nowait((slot, g))
    except queue.Full:
        log.warning("gesture queue full, dropping %s on slot %s", g, slot_name(slot))


def gesture_worker() -> None:
    while True:
        slot, g = gesture_q.get()
        run_gesture(slot, g)


def run_gesture(slot: int, g: str) -> None:
    """What a press does depends on what's in the slot."""
    try:
        _gesture(slot, g)
    except Exception:  # noqa: BLE001
        log.exception("gesture %s on slot %d", g, slot)
    push_state()


def _gesture(slot: int, g: str) -> None:
    log.info("slot %s: %s", slot_name(slot), g)
    if recording_slot == QUEUE and g in ("tap", "hold"):
        listener.finish_now()  # recording into the queue: no slot flashes, so any slot ends it
        return
    if g == "press":  # an empty slot pressed down: start recording now, even with the mic muted
        if recording_slot is None and store.in_slot(slot) is None:
            player.stop()  # so the speaker doesn't drown you out (or end up in the memo)
            if not listener.record_now(slot):
                note_event(f"Slot {slot_name(slot)}: can't record, no microphone ({listener.last_error or listener.device_status})", "error")
        return
    if g == "release":  # let go after holding it down while talking
        if slot == recording_slot:
            listener.finish_now()
        return
    if slot == recording_slot:
        if g == "triple":
            listener.cancel()
        else:
            listener.finish_now()  # tap or hold: done talking
        return
    memo = store.in_slot(slot)
    if memo is None:
        if g == "tap" and recording_slot is None:  # the web UI's tap (the device starts on press)
            if not listener.record_now(slot):
                note_event(f"Slot {slot_name(slot)}: can't record, no microphone ({listener.last_error or listener.device_status})", "error")
        return  # holding an empty slot doesn't print anything (the Knob prints the summary)
    if player.playing_slot == slot and g == "tap":
        player.stop()
        return
    ringing = (memo.get("alarm") or {}).get("state") == "ringing"
    if g == "tap":
        player.stop()
        if ringing:
            ack_alarm(memo)
        play_memo(memo)
    elif g == "double":
        player.stop()
        play_memo(memo, clean=True)
    elif g == "hold":
        if ringing:
            ack_alarm(memo)
        print_memo(memo, alarm_due=ringing)
    elif g == "triple":
        clear_slot(slot)


# ---------------------------------------------------------------------------
# alarms
# ---------------------------------------------------------------------------

def in_quiet_hours(now: datetime) -> bool:
    q = str(settings["quiet_hours"]).strip()
    try:
        a, b = (datetime.strptime(x.strip(), "%H:%M").time() for x in q.split("-"))
    except ValueError:
        return False
    t = now.time()
    return a <= t < b if a < b else (t >= a or t < b)


def check_alarms() -> None:
    now = clock.now()
    for memo in store.all():
        al = memo.get("alarm") or {}
        state = al.get("state")
        if state not in ("pending", "ringing"):
            continue
        at = datetime.fromisoformat(al["at"])
        if state == "pending" and at <= now:
            if now - at > timedelta(hours=12):
                memo["alarm"] = {**al, "state": "missed"}  # the board was off; don't ring for yesterday
                store.save(memo)
                continue
            memo["alarm"] = {**al, "state": "ringing", "rings": 0, "last_ring": 0}
            store.save(memo)
            note_event(f"Reminder: memo #{memo['number']} ({where(memo)})", "alarm")
            if settings["print_on_alarm"]:
                print_memo(memo, alarm_due=True)
            al = memo["alarm"]
        if memo["alarm"]["state"] == "ringing":
            ring(memo)


def ring(memo: dict) -> None:
    al = memo["alarm"]
    now = time.time()
    every = int(settings["alarm_repeat_min"]) * 60
    if al.get("rings", 0) >= int(settings["alarm_rings"]) and memo.get("slot") is None:
        # done ringing, and no slot button can stop it (its slot was cleared or recorded over)
        memo["alarm"] = {**al, "state": "missed"}
        store.save(memo)
        return
    if al.get("rings", 0) >= int(settings["alarm_rings"]) or (al.get("rings", 0) and (every == 0 or now - al.get("last_ring", 0) < every)):
        return
    al["rings"] = al.get("rings", 0) + 1
    al["last_ring"] = now
    store.save(memo)
    if not settings["alarm_sound"] or in_quiet_hours(clock.now()) or recording_slot is not None:
        return
    player.play(fx.announcement(None, "alarm", preset=settings["fx"]), "reminder bell", slot=memo.get("slot"), kind="raw")
    if settings["alarm_play_memo"]:
        play_memo(memo)


# ---------------------------------------------------------------------------
# MCU events
# ---------------------------------------------------------------------------

def on_topology(buttons: int, addrs: str, knob_addrs: str, pixels_addrs: str) -> None:
    topology["notified_at"] = time.monotonic()
    topology.update(buttons=int(buttons), addrs=addrs, knobs=len([a for a in knob_addrs.split(",") if a]),
                    pixels=len([a for a in pixels_addrs.split(",") if a]), sketch=True)
    note_event(f"Modules: {buttons} Buttons ({int(buttons) * 3} slots), {topology['knobs']} Knob, {topology['pixels']} Pixels")
    mcu_calls.put(("set_hold_ms", int(settings["hold_ms"])))
    mcu_calls.put(("set_pixels_brightness", int(settings["pixels_brightness"])))
    apply_printer_settings()


def on_bus(report: str) -> None:
    topology["bus"] = report


def on_enrol(addr: int, state: int) -> None:
    msgs = {1: f"New module given address 0x{int(addr):02x}: unplug it and plug it back in. Add one module at a time.",
            2: "", 3: "Every module was sent back to its factory address. Unplug them all, then plug them back in "
                      "one at a time, in slot order, replugging each when asked."}
    topology["enrol"] = msgs.get(int(state), "")
    if topology["enrol"]:
        note_event(topology["enrol"])
    push_state()


def on_knob_turn(knob: int, steps: int) -> None:
    """Turn: volume (a second Knob: effect amount). The Pixels show the level in white."""
    if int(knob) == 0:
        settings.update_from({"volume": settings["volume"] + 2 * int(steps)})
        moments["volume"] = time.monotonic()
        _volume_tick.set()
    else:
        settings.update_from({"fx_amount": settings["fx_amount"] + 5 * int(steps)})
    push_state()


_volume_tick = threading.Event()


def volume_ticker() -> None:
    """Once the Knob stops turning, a short blip at the new volume, unless something's playing already."""
    while True:
        _volume_tick.wait()
        while time.monotonic() - moments["volume"] < 0.35:
            time.sleep(0.05)
        _volume_tick.clear()
        if not player.busy and recording_slot is None:
            player.play(fx.announcement(None, "chime", preset=settings["fx"], chime_kind="dingdong")[: int(0.25 * fx.SR)],
                        "volume blip", kind="raw")




# The Knob's press and hold are timed here, from knob_down / knob_up: a press is a mute,
# a hold prints the summary, and letting go once the bar is showing does neither.
KNOB_LONG_S = 1.2   # hold this long to print; the bar fills over the second half
knob_press: dict = {}  # {"since": monotonic, "fired": bool} while the Knob is down


def toggle_mic() -> None:
    """Mute the mic, or unmute it. A falling / rising blip, and while muted the Pixels
    glow dim red. Slots still record when tapped (empty) while it's muted."""
    settings.update_from({"auto_listen": not settings["auto_listen"]})
    on = bool(settings["auto_listen"])
    t = np.arange(int(0.09 * fx.SR)) / fx.SR
    env = np.sin(np.pi * t / t[-1]) * 0.35
    notes = (660, 990) if on else (990, 660)
    blip = np.concatenate([np.sin(2 * np.pi * f * t) * env for f in notes]).astype(np.float32)
    player.play(blip, "mic on blip" if on else "mic muted blip", kind="raw")
    note_event("Knob: mic " + ("on, listening again" if on else "muted (press an empty slot to record)"))
    push_state()


def on_knob_down(knob: int) -> None:
    knob_press.clear()
    knob_press.update(since=time.monotonic(), fired=False)
    hold_start(KNOB_LONG_S)


def on_knob_up(knob: int) -> None:
    p = dict(knob_press)
    knob_press.clear()
    hold_end()
    if not p or p["fired"]:
        return
    if time.monotonic() - p["since"] < KNOB_LONG_S / 2:  # let go before the bar showed: a press
        toggle_mic()
    # let go while the bar was filling: changed your mind, nothing happens


def knob_tick() -> None:
    """Called every loop: a Knob held long enough prints the summary, once per hold."""
    if not knob_press or knob_press["fired"]:
        return
    held = time.monotonic() - knob_press["since"]
    if held > 30:  # the release never came (a lost event)
        knob_press.clear()
    elif held >= KNOB_LONG_S:
        knob_press["fired"] = True
        hold_fired()
        note_event("Knob: printing the summary")
        print_agenda()


def on_knob_click(knob: int) -> None:
    """The sketch's own press event (on release, under 0.7 s): timed here instead."""


def on_knob_long(knob: int) -> None:
    """The sketch's own 0.7 s hold: timed here instead (KNOB_LONG_S)."""


def logged(fn):
    def wrapper(*args):
        try:
            fn(*args)
        except Exception:  # noqa: BLE001
            log.exception("%s%s", fn.__name__, args)
    return wrapper


Bridge.provide("topology", logged(on_topology))
Bridge.provide("bus", logged(on_bus))
Bridge.provide("enrol", logged(on_enrol))
Bridge.provide("pad_down", logged(on_pad_down))
Bridge.provide("pad_up", logged(on_pad_up))
Bridge.provide("pad_hold", logged(on_pad_hold))
Bridge.provide("knob_turn", logged(on_knob_turn))
Bridge.provide("knob_click", logged(on_knob_click))
Bridge.provide("knob_long", logged(on_knob_long))
Bridge.provide("knob_down", logged(on_knob_down))
Bridge.provide("knob_up", logged(on_knob_up))


# ---------------------------------------------------------------------------
# Pixels + LED matrix
# ---------------------------------------------------------------------------

def _pipeline_stage() -> str | None:
    if printer.busy or any(v > time.monotonic() for v in printing_slots.values()):
        return "printing"
    if not processing and not jobs.qsize():
        return None
    statuses = {(store.get(mid) or {}).get("status") for mid in list(processing)}
    for name in ("tidying", "transcribing", "waiting"):
        if name in statuses:
            return name
    return "transcribing"


_stage_last = (None, 0.0)  # (stage, when last seen), to bridge the moment between two stages
STAGE_HOLD_S = 1.5


def pipeline_stage() -> str | None:
    """Which part of a memo's journey is running, for the Pixels. A blink of nothing
    between two stages keeps showing the last one, so the animation never drops out."""
    global _stage_last
    st = _pipeline_stage()
    now = time.monotonic()
    if st:
        _stage_last = (st, now)
        return st
    if _stage_last[0] and now - _stage_last[1] < STAGE_HOLD_S:
        return _stage_last[0]
    return None


_mic_meter = leds.Level()
_mic_level = 0.0
_eq_out = leds.Smoother()
moments = {"volume": 0.0}  # when the Knob last changed the volume (monotonic)
VOLUME_SHOW_S = 1.5
QUIET_PULSE_S = 0.8  # this long without speech mid-memo and the Pixels move on from the meter to the pulse


def _stage_words(st: str) -> str:
    if st == "printing":
        return "printing"
    memos = [store.get(mid) or {} for mid in list(processing)]
    nums = sorted(m["number"] for m in memos if m.get("status") == st and "number" in m)
    which = f" memo #{nums[0]}" if nums else ""
    return {"waiting": f"memo{which.replace(' memo', '')} waiting for the speech model ({stt.status})",
            "transcribing": f"transcribing{which}",
            "tidying": f"tidying{which} with the LLM"}.get(st, st)


def activity() -> tuple[str, str]:
    """What INTERCOM is doing right now, the most important thing first: (key, words).
    The Pixels show the key and the web UI says the words, so the two always agree."""
    now = time.monotonic()
    if now - moments["volume"] < VOLUME_SHOW_S:
        return "volume", f"volume {settings['volume']:.0f}%"
    hp = hold_progress()
    if hp is not None:
        return "hold", "printing" if hp >= 1 else "hold to print"
    # a queued memo's reminder has no slot to flash: the Pixels flash for it all the same
    ringing = [m for m in [store.in_slot(s) for s in range(slot_count())] + store.queued()
               if m and (m.get("alarm") or {}).get("state") == "ringing"]
    if ringing:
        return "ringing", f"reminder ringing: memo #{ringing[0]['number']}"
    rec = listener.rec
    if recording_slot is not None:
        secs = f"{rec.seconds:.0f} s" if rec else ""
        if rec is None or now - rec.last_sound < QUIET_PULSE_S:
            return "speaking", f"recording {secs}"
        # a pause: what you said so far is being transcribed (early), so show that
        st = "transcribing" if stt.ready else "waiting"
        return st, f"transcribing so far · still recording {secs}" if stt.ready else f"still recording {secs} · speech model {stt.status}"
    if listener.levels.state == "armed":
        return "armed", "someone close: speak up to record"
    st = pipeline_stage()  # a memo on its way: its stage runs unbroken (only a voice interrupts)
    if st:
        return st, _stage_words(st)
    label = (player.current or {}).get("label") or ""
    if player.busy and not label.endswith("blip"):  # a blip is too short to take over the Pixels
        return "playing", f"playing {label or 'a sound'}"
    if not settings["auto_listen"]:
        return "paused", "mic muted"
    if listener.device_status != "open":
        return "idle", "no microphone"
    return "idle", "listening"


def pixels_frame(t: float) -> list[tuple[int, int, int]]:
    """8 LEDs: off at idle, a level meter while someone talks, an EQ of what plays, a
    pulse for each stage of a memo, white for the Knob's volume (leds.py)."""
    key, _ = activity()
    if key == "volume":
        return leds.volume(settings["volume"])
    if key == "ringing":
        return leds.alarm(t)
    if key == "hold":
        return leds.hold(hold_progress() or 1.0)
    if key in ("speaking", "armed"):
        return leds.meter(_mic_level, dim=key == "armed")
    if key in leds.STAGES:
        _eq_out.reset()
        return leds.stage(key, t)
    out = player.eq_now() if key == "playing" else None
    if out is not None:
        return leds.eq_playback(_eq_out(np.clip((out + 52) / 40, 0, 1)))
    _eq_out.reset()
    if key == "paused":
        return leds.paused(t)
    return [leds.OFF] * leds.N


_last_pixels: bytes = b""
_last_pixels_at = 0.0
_last_states: bytes = b""
_last_states_at = 0.0
_last_frame: bytes = b""


def matrix_frame(t: float) -> bytes:
    """The UNO Q's own 8x13 matrix: proximity bars, or a big dot while recording."""
    f = bytearray(104)
    lv = listener.levels
    if recording_slot is not None:
        on = int(t * 2) % 2 == 0
        for y in range(2, 6):
            for x in range(5, 8):
                f[y * 13 + x] = 7 if on else 2
        return bytes(f)
    cols = int(round(lv.proximity * 13))
    for x in range(cols):
        h = 1 + x * 7 // 12
        for y in range(8 - h, 8):
            f[y * 13 + x] = 5
    return bytes(f)


# ---------------------------------------------------------------------------
# main loop
# ---------------------------------------------------------------------------

_last_alarm_check = 0.0
_last_printer_begin = 0.0
_last_topology_poll = 0.0
_notify_warned = False


def poll_topology() -> None:
    """Ask the sketch for its modules: covers a missed topology notification."""
    global _notify_warned
    try:
        reply = str(Bridge.call("get_topology", timeout=2))
    except Exception as err:  # noqa: BLE001 - old sketch or MCU busy
        log.debug("get_topology failed: %s", err)
        return
    parts = (reply.split(";") + ["", "", "", "", ""])[:5]
    try:
        buttons = int(parts[0])
    except ValueError:
        return
    topology["bus"] = parts[4] or topology["bus"]
    if buttons != topology["buttons"] or parts[1] != topology["addrs"]:
        if topology.get("notified_at") and not _notify_warned:
            _notify_warned = True
            log.warning("module change seen by polling, not by notification: Bridge notifications may be stuck")
        on_topology(buttons, parts[1], parts[2], parts[3])


def loop() -> None:
    global _last_pixels, _last_pixels_at, _last_states, _last_states_at, _last_frame, _last_alarm_check, _last_printer_begin
    global _last_topology_poll
    now = time.monotonic()
    t = time.time()
    while not mcu_calls.empty():
        name, *args = mcu_calls.get()
        try:
            Bridge.call(name, *args, timeout=2)
        except Exception as err:  # noqa: BLE001
            log.debug("MCU call %s failed: %s", name, err)
    poll_presses()

    states = bytes(slot_state(s) for s in range(min(slot_count(), 18)))
    if states != _last_states or now - _last_states_at > 2.0:
        try:
            Bridge.call("set_states", states, timeout=1)
            _last_states, _last_states_at = states, now
            if not topology["sketch"]:
                topology["sketch"] = True
                apply_printer_settings()
                mcu_calls.put(("rescan",))
        except Exception as err:  # noqa: BLE001
            log.debug("set_states failed: %s", err)

    if topology["pixels"]:
        frame = bytes(c for px in pixels_frame(t) for c in px) * topology["pixels"]
        if frame != _last_pixels or now - _last_pixels_at > 3:
            try:
                Bridge.call("set_pixels", frame, timeout=1)
                _last_pixels, _last_pixels_at = frame, now
            except Exception as err:  # noqa: BLE001
                log.debug("set_pixels failed: %s", err)

    mf = matrix_frame(t)
    if mf != _last_frame:
        try:
            Bridge.notify("draw", mf)
            _last_frame = mf
        except Exception:  # noqa: BLE001
            pass

    knob_tick()

    if now - _last_topology_poll > 5.0:
        _last_topology_poll = now
        poll_topology()

    if now - _last_alarm_check > 1.0:
        _last_alarm_check = now
        check_alarms()
        compact_slots()  # after a delete or a web UI move too
        fill_from_queue()
        for s, until in list(printing_slots.items()):
            if until < now and not printer.busy:
                printing_slots.pop(s, None)
        if printer.busy and settings["mute_while_printing"]:
            listener.mute_for(2)
    time.sleep(0.04)


def user_loop() -> None:
    try:
        loop()
    except Exception:  # noqa: BLE001
        log.exception("main loop")
        time.sleep(0.5)


# ---------------------------------------------------------------------------
# web UI
# ---------------------------------------------------------------------------

_state_due = 0.0


def push_state() -> None:
    try:
        ui.send_message("state", state())
    except Exception:  # noqa: BLE001
        pass


def memo_view(m: dict | None) -> dict | None:
    if m is None:
        return None
    out = {k: m.get(k) for k in ("id", "number", "slot", "created", "duration", "status", "transcript", "note", "intent",
                                 "reminder", "alarm", "printed", "played", "trigger", "stt", "tidy_audio")}
    out["queue_pos"] = store.queue_position(m["id"])
    al = m.get("alarm") or {}
    if al.get("state") == "pending":
        out["alarm_in"] = clockmod.fmt_delta(clock.until(al["at"]))
        out["alarm_when"] = receipts.describe(datetime.fromisoformat(al["at"]), clock.now())
    return out


def state() -> dict:
    n = slot_count()
    return {
        "slots": [{"slot": s, "state": slot_state(s), "memo": memo_view(store.in_slot(s))} for s in range(n)],
        "next_slot": next_slot(),
        "slot_names": slotnames.slot_style(),
        "queue": [memo_view(m) for m in store.queued()],
        "full_slots": settings["full_slots"],
        "recording": recording_slot,
        "processing": len(processing) + jobs.qsize(),
        "topology": topology,
        "clock": clock.status(),
        "mic": {"status": listener.device_status, "name": listener.device_name, "error": listener.last_error,
                "listening": settings["auto_listen"]},
        "speaker": {"status": player.device_status, "name": player.device_name, "error": player.last_error, "busy": player.busy},
        "printer": {"device": printer.device, "status": printer.describe_status(), "printed": printer.printed,
                    "error": printer.last_error, "busy": printer.busy},
        "stt": {"status": stt.status, "model": stt.model_name, "error": stt.error, "last_s": round(stt.last_seconds, 1)},
        "llm": tidier.last,
        "events": events[:15],
        "disk": store.disk_usage(),
        "fx": settings["fx"], "volume": settings["volume"],
        "pixels": _last_pixels.hex() if topology["pixels"] else "",
        "activity": activity()[1],
    }


def api_state() -> dict:
    return state()


def api_settings() -> dict:
    return {"values": dict(settings), "schema": Settings.schema()}


def api_settings_save(body: dict) -> dict:
    changed = settings.update_from(body or {})
    if any(k.startswith("printer_") for k in changed):
        apply_printer_settings()
    if "hold_ms" in changed:
        mcu_calls.put(("set_hold_ms", int(settings["hold_ms"])))
    if "pixels_brightness" in changed:
        mcu_calls.put(("set_pixels_brightness", int(settings["pixels_brightness"])))
    if {"max_pause_s", "keep_pause_s", "tidy_audio"} & set(changed) and settings["tidy_audio"]:
        def recut() -> None:
            for m in store.all():
                if m.get("words"):
                    make_tidy_audio(m)
        threading.Thread(target=recut, name="recut", daemon=True).start()
    if "mic_hw_gain" in changed and listener.device_status == "open":
        from listener import set_hw_gain

        note_event("Mic gain: " + set_hw_gain(listener.device_name, int(settings["mic_hw_gain"])))
    if "mic_device" in changed:
        listener.reopen()
    if {"speaker_device", "speaker_rate"} & set(changed):
        player.reopen()
    if "timezone" in changed:
        clock.tz_name = settings["timezone"]
    push_state()
    return {"changed": changed}


def api_time(body: dict) -> dict:
    tz = str(body.get("tz") or "")
    result = clock.sync(float(body["epoch_ms"]), tz or None, host_set=hostlink.set_time)
    if result.get("tz"):
        settings.update_from({"timezone": result["tz"]})
    if result.get("corrected"):
        note_event(f"Clock set from your phone ({result['drift_s']:+.0f} s)")
    return {**result, "clock": clock.status()}


def _memo(memo_id: str) -> dict:
    m = store.get(memo_id)
    if m is None:
        raise HTTPException(status_code=404, detail="no such memo")
    return m


def api_memos() -> dict:
    return {"memos": [memo_view(m) for m in store.all()]}


def api_memo(memo_id: str) -> dict:
    return memo_view(_memo(memo_id))


def api_memo_audio(memo_id: str, fx_preset: str = "", original: int = 0) -> Response:
    m = _memo(memo_id)
    audio = store.audio(memo_id, tidy=not original and bool(settings["tidy_audio"]))
    if audio is None:
        raise HTTPException(status_code=404, detail="recording missing")
    if fx_preset:
        audio = fx.process(audio, fx_preset if fx_preset in fx.PRESETS else "intercom", settings["fx_amount"] / 100,
                           chime_kind=settings["chime"], mains_hz=settings["mains_hz"])
    name = f"intercom-memo-{m['number']:04d}-{m['created'][:16].replace(':', '').replace('T', '-')}{'' if original else '-tidy'}.wav"
    return Response(content=wav_bytes(audio), media_type="audio/wav",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


def api_memo_receipt(memo_id: str) -> Response:
    m = _memo(memo_id)
    img = receipts.memo_receipt(m, clock.now(), settings, queue=queue_info(m))
    return Response(content=receipts.png(img), media_type="image/png", headers={"Cache-Control": "no-store"})


def api_memo_action(memo_id: str, body: dict) -> dict:
    m = _memo(memo_id)
    action = str(body.get("action", ""))
    if action == "play":
        play_memo(m, clean=bool(body.get("clean")))
    elif action == "print":
        print_memo(m)
    elif action == "clear" and m.get("slot") is not None:
        clear_slot(m["slot"])
    elif action == "clear" and store.queue_position(memo_id):
        store.unqueue(memo_id)
        note_event(f"Memo #{m['number']} taken out of the queue (kept in the archive)")
    elif action == "delete":
        if m.get("slot") is not None:
            store.clear_slot(m["slot"])
        store.delete(memo_id)
        note_event(f"Memo #{m['number']} deleted")
    elif action == "assign":
        store.assign(memo_id, int(body["slot"]))
    elif action == "edit":
        note = dict(m.get("note") or {})
        for k in ("title", "body", "summary"):
            if k in body:
                note[k] = str(body[k])[:2000]
        if "items" in body:
            note["items"] = [str(i)[:200] for i in body["items"] if str(i).strip()][:40]
        note["source"] = "edited"
        m["note"] = note
        if "alarm_at" in body:
            if body["alarm_at"]:
                at = datetime.fromisoformat(str(body["alarm_at"]))
                m["reminder"] = {**(m.get("reminder") or {"kind": "reminder", "repeat": "", "phrase": "set in the web UI", "vague": False, "spans": []}), "at": at.isoformat()}
                m["alarm"] = {"state": "pending", "at": at.isoformat(), "rings": 0}
            else:
                m["alarm"] = {"state": "none"}
                m["reminder"] = None
        store.save(m)
    elif action == "transcript":
        m["transcript"] = str(body.get("transcript", ""))[:5000]
        store.save(m)
        threading.Thread(target=finish_memo, args=(m, False), daemon=True).start()
    elif action == "retranscribe":
        processing.add(memo_id)
        jobs.put(memo_id)
    elif action == "ack":
        ack_alarm(m)
    else:
        raise HTTPException(status_code=400, detail=f"unknown action {action!r}")
    push_state()
    return {"ok": True, "memo": memo_view(store.get(memo_id))}


def api_slot_action(body: dict) -> dict:
    slot = int(body.get("slot", -1))
    g = str(body.get("gesture", "tap"))
    if not 0 <= slot < slot_count() or g not in ("tap", "double", "triple", "hold"):
        raise HTTPException(status_code=400, detail="bad slot or gesture")
    gesture(slot, g)
    return {"ok": True}


def api_stop() -> dict:
    player.stop()
    if listener.rec is not None:
        listener.finish_now()
    return {"ok": True}


def api_test(body: dict) -> dict:
    what = str(body.get("what", ""))
    if what == "print":
        printer.submit(receipts.darkness_strip(settings), "test print")
    elif what == "agenda":
        print_agenda()
    elif what == "wifi_card":
        ssid = str(body.get("ssid", "INTERCOM"))
        printer.submit(receipts.qr_receipt(f"WIFI:T:WPA;S:{ssid};P:{body.get('password', '')};;",
                                           [f"# Join {ssid}", "Scan to change settings."], settings), "wifi card")
    elif what == "bell":
        player.play(fx.announcement(None, "alarm", preset=settings["fx"]), "test bell", kind="raw")
    elif what == "chime":
        player.play(fx.announcement(None, "chime", preset=settings["fx"], chime_kind=settings["chime"]), "test chime", kind="raw")
    elif what == "fx":
        latest = next((m for m in store.all() if store.audio_path(m["id"]).exists()), None)
        if latest:
            player.play(store.audio(latest["id"]), "fx test", preset=str(body.get("preset") or settings["fx"]))
        else:
            t = np.arange(int(1.5 * fx.SR)) / fx.SR
            player.play((np.sin(2 * np.pi * 200 * t) * 0.3).astype(np.float32), "fx test", preset=str(body.get("preset") or settings["fx"]))
    elif what == "status":
        printer.check()
    else:
        raise HTTPException(status_code=400, detail="unknown test")
    return {"ok": True}


def api_modules(body: dict) -> dict:
    action = str(body.get("action", ""))
    if action == "reset_addresses":
        mcu_calls.put(("reset_addresses",))
    elif action == "identify":
        mcu_calls.put(("identify", int(body.get("addr", 0))))
    elif action == "rescan":
        mcu_calls.put(("rescan",))
    return {"ok": True}


def api_archive_zip() -> Response:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for m in store.all():
            base = f"memo-{m['number']:04d}-{m['created'][:16].replace(':', '').replace('T', '-')}"
            z.writestr(base + ".json", json.dumps(m, indent=1))
            p = store.audio_path(m["id"])
            if p.exists():
                z.write(p, base + ".wav")
    return Response(content=buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="intercom-memos.zip"'})


MAX_UPLOAD = 40 * 1024 * 1024


def decode_audio(path: str, sr: int) -> np.ndarray:
    """Any audio file PyAV can open (m4a, webm, ogg, mp3, wav...) as float32 mono at `sr`."""
    import av

    chunks = []
    with av.open(path) as container:
        stream = next(s for s in container.streams if s.type == "audio")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=sr)
        for frame in container.decode(stream):
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):  # flush
            chunks.append(out.to_ndarray().reshape(-1))
    if not chunks:
        return np.zeros(0, np.float32)
    return np.concatenate(chunks).astype(np.float32) / 32768.0


async def api_upload(request: Request) -> dict:
    """A voice memo from the browser: a phone recording or any audio file.
    The body is the file itself; ?slot=N picks the slot (default: the next one)."""
    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="empty upload")
    if len(body) > MAX_UPLOAD:
        raise HTTPException(status_code=413, detail="that recording is too long (40 MB max)")
    return await asyncio.to_thread(_import_audio, body, request.query_params.get("slot", ""))


def _import_audio(data: bytes, slot_arg: str) -> dict:
    import tempfile


    with tempfile.NamedTemporaryFile(suffix=".audio", dir=DATA) as f:
        f.write(data)
        f.flush()
        try:
            audio = decode_audio(f.name, fx.SR)
        except Exception as err:  # noqa: BLE001
            raise HTTPException(status_code=415, detail=f"can't read that audio: {err}") from err
    seconds = len(audio) / fx.SR
    if seconds < 0.5:
        raise HTTPException(status_code=400, detail="that recording is too short")
    audio = audio[: int(float(settings["max_memo_s"]) * fx.SR)]
    if slot_arg.strip():
        slot = int(slot_arg)
        if not 0 <= slot < slot_count():
            raise HTTPException(status_code=400, detail="no such slot")
    else:
        slot = next_slot()
    if slot is None or (slot == recording_slot and slot != QUEUE):
        raise HTTPException(status_code=409, detail="no free slot right now")
    target = None if slot == QUEUE else slot
    old = store.in_slot(target) if target is not None else None
    memo = store.new_memo(target, audio, clock.now().isoformat(timespec="seconds"),
                          {"seconds": round(seconds, 2), "trigger": "upload"})
    if old:
        note_event(f"Slot {slot_name(slot)}: memo #{old['number']} moved to the archive")
    where = f"the queue (number {store.queue_position(memo['id'])} in line)" if target is None else f"slot {slot_name(slot)}"
    note_event(f"Memo #{memo['number']} uploaded into {where} ({seconds:.0f} s)", "saved")
    processing.add(memo["id"])
    jobs.put(memo["id"])
    return {"ok": True, "memo": memo_view(memo)}


def api_host() -> dict:
    return hostlink.status()


def api_host_action(body: dict) -> dict:
    action = str(body.get("action", ""))
    try:
        if action == "hotspot":
            return hostlink.call("POST", "/hotspot", {"on": bool(body.get("on"))}, timeout=45)
        if action == "scan":
            return hostlink.call("GET", "/wifi/scan", timeout=45)
        if action == "connect":
            return hostlink.call("POST", "/wifi/connect", {"ssid": body.get("ssid", ""), "password": body.get("password", "")})
    except (ConnectionError, RuntimeError) as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    raise HTTPException(status_code=400, detail="unknown action")


def api_preview(body: dict) -> dict:
    """Try the parser on any text: what the device would make of it."""
    text = str(body.get("text", ""))[:2000]
    now = clock.now()
    said = parse.apply_corrections(text)
    intent = parse.parse(said, now, int(settings["later_minutes"]))
    use_llm = bool(body.get("llm"))
    note = tidier.tidy(said, intent, {**settings, "llm_enabled": use_llm})
    slot = next_slot()
    memo = {"id": "preview", "number": 0, "slot": None if slot == QUEUE else slot, "created": now.isoformat(timespec="seconds"), "duration": 0,
            "transcript": text, "note": note, "intent": intent.to_dict(), "reminder": asdict(intent.reminder) if intent.reminder else None}
    queue = {"position": len(store.queue) + 1, "slots": slot_count()} if slot == QUEUE else None
    import base64
    png = base64.b64encode(receipts.png(receipts.memo_receipt(memo, now, settings, queue=queue))).decode()
    return {"intent": intent.to_dict(), "note": note, "receipt": "data:image/png;base64," + png}


ui.expose_api("GET", "/api/state", api_state)
ui.expose_api("GET", "/api/settings", api_settings)
ui.expose_api("POST", "/api/settings", api_settings_save)
ui.expose_api("POST", "/api/time", api_time)
ui.expose_api("GET", "/api/memos", api_memos)
ui.expose_api("GET", "/api/memo/{memo_id}", api_memo)
ui.expose_api("GET", "/api/memo/{memo_id}/audio", api_memo_audio)
ui.expose_api("GET", "/api/memo/{memo_id}/receipt", api_memo_receipt)
ui.expose_api("POST", "/api/memo/{memo_id}", api_memo_action)
ui.expose_api("POST", "/api/slot", api_slot_action)
ui.expose_api("POST", "/api/stop", api_stop)
ui.expose_api("POST", "/api/test", api_test)
ui.expose_api("POST", "/api/modules", api_modules)
ui.expose_api("GET", "/api/archive.zip", api_archive_zip)
ui.expose_api("POST", "/api/upload", api_upload)
ui.expose_api("GET", "/api/host", api_host)
ui.expose_api("POST", "/api/host", api_host_action)
ui.expose_api("POST", "/api/preview", api_preview)
ui.on_connect(lambda sid: push_state())

# memos interrupted by a restart pick up where they left off
for m in store.all():
    if m.get("status") in ("transcribing", "tidying", "waiting"):
        processing.add(m["id"])
        jobs.put(m["id"])

threading.Thread(target=worker, name="memos", daemon=True).start()
threading.Thread(target=gesture_worker, name="gestures", daemon=True).start()
threading.Thread(target=volume_ticker, name="volume-blip", daemon=True).start()
threading.Thread(target=early_worker, name="early-stt", daemon=True).start()
threading.Thread(target=gist_worker, name="gists", daemon=True).start()


def clock_watch() -> None:
    """Whether the internet has set the board's clock, for the 'approximate time' warning."""
    first = True
    while True:
        was = clock.trustworthy
        clock.ntp = hostlink.ntp_synced()
        if was != clock.trustworthy and not first:
            note_event("Clock set" if clock.trustworthy else "Clock may be behind: open the web UI from your phone, or join the hotspot")
        first = False
        time.sleep(60)


threading.Thread(target=clock_watch, name="clock", daemon=True).start()
if settings["llm_enabled"]:
    threading.Thread(target=tidier.warm_up, name="llm-warmup", daemon=True).start()
apply_printer_settings()
listener.start()
log.info("INTERCOM: %d memos, %d in slots, data in %s", len(store.all()), len(store.slots), DATA)
App.run(user_loop=user_loop)
