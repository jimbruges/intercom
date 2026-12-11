"""Every setting in one table, so the web UI can build its form from it.

Each entry: key -> (type, default, group, label, help, extra)
  extra: {"min":, "max":, "step":} for numbers, {"choices": {value: label}} for choices
The web UI shows them in this order, the ADVANCED ones folded away under "More".
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import fx

SPEC: dict[str, tuple] = {
    # --- sound -------------------------------------------------------------------
    "volume": (int, 100, "Sound", "Volume", "Also on a Modulino Knob, if fitted.", {"min": 0, "max": 100, "step": 1}),
    "announce_new": (bool, False, "Sound", "Play each new memo back", "Right after the saved chime, while the receipt prints: the recording with the ums and long pauses cut (if that's on below). Off: say \"announce it\" in a memo to do it for just that one.", {}),
    "confirm_sound": (bool, True, "Sound", "Chime when a memo is saved", "", {}),
    "chime": (str, "school", "Sound", "Chime before a memo", "", {"choices": fx.CHIMES}),
    "fx": (str, "intercom", "Sound", "Voice effect", "", {"choices": fx.PRESETS}),
    "fx_amount": (int, 70, "Sound", "Effect amount", "", {"min": 0, "max": 100, "step": 5}),
    "tidy_audio": (bool, True, "Sound", "Cut ums and long pauses", "Uses Whisper's word timings to cut um, uh, er and shorten long pauses in what's played back. The original recording is kept (download it from the memo).", {}),
    "max_pause_s": (float, 0.8, "Sound", "Shorten pauses longer than (s)", "", {"min": 0.3, "max": 3, "step": 0.1}),
    "keep_pause_s": (float, 0.45, "Sound", "...down to (s)", "", {"min": 0.1, "max": 1, "step": 0.05}),
    "mains_hz": (int, 50, "Sound", "Mains hum", "The intercom's hum: 50 Hz (UK/EU) or 60 Hz (US).", {"choices": {50: "50 Hz", 60: "60 Hz"}}),
    "speaker_hw_max": (int, 85, "Sound", "Speaker hardware volume (%)", "The USB speaker's own volume while something plays: Volume = 100% is this loud, and the Knob turns it down from there in software. 85% is as high as this speaker goes before it distorts. The rest of the time it's held at 0, so an idle speaker stays as quiet as it can.", {"min": 0, "max": 85, "step": 5}),
    "speaker_device": (str, "usb:1", "Sound", "Speaker", "usb:1 = first USB speaker, jack:1 = the Media Carrier.", {}),
    "speaker_rate": (int, 48000, "Sound", "Speaker sample rate", "", {"choices": {48000: "48 kHz", 44100: "44.1 kHz", 16000: "16 kHz"}}),
    # --- listening ---------------------------------------------------------------
    "auto_listen": (bool, True, "Listening", "Listen for memos", "Start a memo when someone speaks close to the mic. Off: press an empty slot to record.", {}),
    "trigger_above_floor_db": (float, 18.0, "Listening", "Above the room (dB)", "How far above the room's background noise. 18 dB is about arm's length.", {"min": 6, "max": 40, "step": 1}),
    "end_silence_s": (float, 10.0, "Listening", "Pause that ends a memo (s)", "A memo ends after this long without speech. Or tap the flashing slot.", {"min": 2, "max": 30, "step": 0.5}),
    "max_memo_s": (int, 120, "Listening", "Longest memo (s)", "", {"min": 10, "max": 900, "step": 10}),
    "mute_while_printing": (bool, False, "Listening", "Ignore the mic while printing", "Turn on if the printer's motor is loud enough to start memos on its own.", {}),
    "trigger_db": (float, -32.0, "Listening", "Trigger level (dBFS)", "How loud speech must be to start a memo. Lower = from further away.", {"min": -60, "max": -10, "step": 1}),
    "near_margin_db": (float, 10.0, "Listening", "Louder than background talk by (dB)", "A radio, TV or people talking nearby set a background level: you have to be this much louder (closer) to start a memo. Raise it if they still start memos.", {"min": 3, "max": 25, "step": 1}),
    "continue_margin_db": (float, 4.0, "Listening", "Still talking above background by (dB)", "While recording, quieter than this counts as a pause, so background talk doesn't keep a memo going.", {"min": 0, "max": 15, "step": 1}),
    "hysteresis_db": (float, 12.0, "Listening", "Keep-going margin (dB)", "Once recording, quieter speech than the trigger still counts as speech.", {"min": 3, "max": 30, "step": 1}),
    "trigger_ms": (int, 300, "Listening", "Speech before starting (ms)", "How much close speech it takes to start.", {"min": 100, "max": 2000, "step": 50}),
    "min_speech_s": (float, 0.8, "Listening", "Shortest memo (s of speech)", "Anything shorter is a false start and is dropped.", {"min": 0.2, "max": 5, "step": 0.1}),
    "pre_roll_s": (float, 1.5, "Listening", "Keep before the trigger (s)", "Audio kept from just before the memo started, so the first word isn't lost.", {"min": 0.3, "max": 5, "step": 0.1}),
    "early_transcribe": (bool, True, "Listening", "Transcribe during the pause", "Starts transcribing as soon as you pause, so the receipt prints as the memo ends instead of several seconds later. Wasted work if you carry on talking, so turn it off if the board is short of CPU.", {}),
    "mic_hw_gain": (int, 67, "Listening", "Mic hardware gain (%)", "The USB mic's own input gain. Too high and a voice up close distorts (clips); too low and you have to lean right in. -1 leaves it as the mic sets it.", {"min": -1, "max": 100, "step": 5}),
    "mic_gain_db": (float, 0.0, "Listening", "Mic boost (dB)", "Digital gain for a quiet mic.", {"min": -12, "max": 30, "step": 1}),
    "mic_device": (str, "usb:1", "Listening", "Microphone", "usb:1 = first USB mic, jack:1 = the Media Carrier's, or an ALSA name.", {}),
    # --- printing ----------------------------------------------------------------
    "auto_print": (bool, True, "Printing", "Print every new memo", "Say \"don't print\" in a memo to skip it.", {}),
    "print_on_alarm": (bool, False, "Printing", "Print again when a reminder goes off", "", {}),
    "print_transcript": (bool, False, "Printing", "Print what was heard too", "Adds the raw transcript under a tidied note.", {}),
    "print_text_size": (int, 24, "Printing", "Text size", "", {"min": 16, "max": 36, "step": 1}),
    "printer_heat": (int, 0, "Printing", "Darkness (heat time)", "0 = the printer's own setting. 60-220: darker is slower.", {"min": 0, "max": 255, "step": 5}),
    "printer_flip": (bool, True, "Printing", "Turn receipts upside down", "", {}),
    "receipt_max_chars": (int, 700, "Printing", "Longest note on paper (characters)", "Longer notes are cut short on the receipt; the full text stays in the web UI. 0 = no limit.", {"min": 0, "max": 5000, "step": 100}),
    "printer_feed_mm": (int, 42, "Printing", "Feed after a receipt (mm)", "", {"min": 0, "max": 80, "step": 1}),
    "printer_stretch": (int, 136, "Printing", "Vertical scale (%)", "The CSN-A2 squashes images; print the test and set width / height x 100.", {"min": 50, "max": 200, "step": 1}),
    "printer_port": (str, "serial", "Printing", "Printer connection", "", {"choices": {"serial": "MCU serial (SCL = TX, SDA = RX)", "usb": "USB"}}),
    "printer_uart": (int, 3, "Printing", "Printer UART", "", {"choices": {3: "Serial3 on SCL/SDA (recommended)", 1: "Serial1 on D0/D1"}}),
    "printer_baud": (int, 9600, "Printing", "Printer baud rate", "On the CSN-A2's self-test page (hold FEED while powering on).", {"choices": {9600: "9600", 19200: "19200", 38400: "38400", 57600: "57600", 115200: "115200"}}),
    "printer_raster": (str, "gs_v0", "Printing", "Image command", "", {"choices": {"gs_v0": "GS v 0 (CSN-A2, ESC/POS)", "dc2_star": "DC2 * (Adafruit family)", "esc_star": "ESC *", "esc_k": "ESC K (SPRT)"}}),
    "printer_rate": (int, 0, "Printing", "Send rate limit (bytes/s)", "0 = as fast as the baud rate. Lower it if long receipts print garbage.", {"min": 0, "max": 2000, "step": 50}),
    # --- reminders ---------------------------------------------------------------
    "alarm_sound": (bool, True, "Reminders", "Ring the bell", "", {}),
    "alarm_play_memo": (bool, True, "Reminders", "Play the memo after the bell", "", {}),
    "alarm_repeat_min": (int, 5, "Reminders", "Ring again every (min)", "Until the slot is pressed. 0 = once.", {"min": 0, "max": 60, "step": 1}),
    "alarm_rings": (int, 3, "Reminders", "Rings at most", "", {"min": 1, "max": 20, "step": 1}),
    "quiet_hours": (str, "", "Reminders", "Quiet hours", "e.g. 22:00-07:00: reminders only flash, no bell.", {}),
    # --- slots -------------------------------------------------------------------
    "slot_names": (str, "icon", "Slots", "Slot names", "How slots are named on the slips and here. Modules count in the order they were plugged in; each one's buttons are printed A, B, C. The log always uses 1A … 4C (or numbers).", {"choices": {"icon": "Where the module sits + its letter (pips)", "letters": "Module number + letter: 1A … 4C", "numbers": "Numbers: 1 … 12"}}),
    "slot_order": (str, "shift", "Slots", "Slot order", "Oldest first: memos sit in the order you made them, the oldest in slot 1A. Clear one and the memos after it move along a slot, and a new memo goes after the last. Fixed: a memo stays in its slot, and a new one fills the first empty slot.", {"choices": {"shift": "Oldest first: the rest move along when one is cleared", "fixed": "Each memo stays in its slot"}}),
    "full_slots": (str, "queue", "Slots", "When every slot is full", "Queue: new memos wait in line and the receipt asks you to listen to a slot and triple-press it to delete it; the first memo in line then moves into the freed slot. Overwrite: a new memo replaces the oldest one (which stays in the archive).", {"choices": {"queue": "Queue new memos until a slot is freed", "overwrite": "Record over the oldest memo"}}),
    "show_next_slot": (bool, True, "Slots", "Blip the next free slot", "", {}),
    "pixels_brightness": (int, 4, "Slots", "Pixels brightness", "", {"min": 1, "max": 31, "step": 1}),
    "delete_keeps_audio": (bool, True, "Slots", "Triple press keeps the recording", "Cleared memos stay in the archive. Off: deleted for good.", {}),
    "hold_ms": (int, 700, "Slots", "Long press (ms)", "", {"min": 300, "max": 2000, "step": 50}),
    "multi_press_ms": (int, 400, "Slots", "Gap between presses (ms)", "How quickly presses must follow to count as a double / triple press.", {"min": 200, "max": 800, "step": 25}),
    "slots_without_buttons": (int, 6, "Slots", "Slots with no Buttons fitted", "So the web UI works before any module is plugged in.", {"min": 1, "max": 18, "step": 1}),
    # --- notes -------------------------------------------------------------------
    "llm_enabled": (bool, True, "Notes", "Tidy with the local LLM", "Off: notes are cleaned up by rules only (faster).", {}),
    "auto_title": (bool, True, "Notes", "Give long notes a title", "", {}),
    "summary_sentences": (int, 2, "Notes", "Summary length (sentences)", "", {"min": 1, "max": 5, "step": 1}),
    "later_minutes": (int, 60, "Notes", "\"Later\" means (minutes)", "For \"remind me later\" with no time.", {"min": 5, "max": 480, "step": 5}),
    "llm_tidy_min_words": (int, 30, "Notes", "Reword memos longer than (words)", "Shorter memos keep Whisper's wording, cleaned by rules: the LLM takes 10-20 s a pass on the UNO Q. Lists, summaries and titles still use it.", {"min": 0, "max": 200, "step": 5}),
    "llm_timeout_s": (int, 90, "Notes", "LLM time limit (s)", "", {"min": 15, "max": 300, "step": 5}),
    "whisper_prompt": (str, "Remind me at 3:30pm to call Sam. Make a list: eggs, milk, bread.", "Notes", "Speech-to-text hint", "Example text that steers spelling and punctuation (names you use often help).", {}),
    # --- device ------------------------------------------------------------------
    "device_name": (str, "INTERCOM", "Device", "Name on receipts", "", {}),
    "timezone": (str, "Europe/London", "Device", "Time zone", "Set from your phone when you open this page.", {}),
}


# tuning most people never touch: the web UI folds these away
ADVANCED = {
    "max_pause_s",
    "keep_pause_s",
    "mains_hz",
    "speaker_hw_max",
    "speaker_device",
    "speaker_rate",
    "trigger_db",
    "near_margin_db",
    "continue_margin_db",
    "hysteresis_db",
    "trigger_ms",
    "min_speech_s",
    "pre_roll_s",
    "early_transcribe",
    "mic_hw_gain",
    "mic_gain_db",
    "mic_device",
    "receipt_max_chars",
    "printer_feed_mm",
    "printer_stretch",
    "printer_port",
    "printer_uart",
    "printer_baud",
    "printer_raster",
    "printer_rate",
    "hold_ms",
    "multi_press_ms",
    "slots_without_buttons",
    "llm_tidy_min_words",
    "llm_timeout_s",
    "whisper_prompt",
}


def defaults() -> dict:
    return {k: v[1] for k, v in SPEC.items()}


def coerce(key: str, value):
    typ, default, _, _, _, extra = SPEC[key]
    if typ is bool:
        if isinstance(value, str):
            return value.lower() in ("1", "true", "yes", "on")
        return bool(value)
    if typ in (int, float):
        v = typ(float(value))
        if "min" in extra:
            v = max(typ(extra["min"]), v)
        if "max" in extra:
            v = min(typ(extra["max"]), v)
        if "choices" in extra and v not in extra["choices"]:
            v = default
        return v
    v = str(value)[:300]
    if "choices" in extra and v not in extra["choices"]:
        v = default
    return v


class Settings(dict):
    def __init__(self, path: Path) -> None:
        super().__init__(defaults())
        self.path = path
        try:
            saved = json.loads(path.read_text())
            for k, v in saved.items():
                if k in SPEC:
                    try:
                        self[k] = coerce(k, v)
                    except (TypeError, ValueError):
                        pass
        except (OSError, ValueError):
            pass

    def update_from(self, changes: dict) -> dict:
        changed = {}
        for k, v in changes.items():
            if k not in SPEC:
                continue
            try:
                nv = coerce(k, v)
            except (TypeError, ValueError):
                continue
            if self.get(k) != nv:
                self[k] = nv
                changed[k] = nv
        if changed:
            self.save()
        return changed

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(self), indent=1))
        os.replace(tmp, self.path)

    @staticmethod
    def schema() -> list[dict]:
        out = []
        for k, (typ, default, group, label, help_, extra) in SPEC.items():
            out.append({"key": k, "type": typ.__name__, "default": default, "group": group, "label": label,
                        "help": help_, "advanced": k in ADVANCED, **{kk: (list(vv.items()) if kk == "choices" else vv) for kk, vv in extra.items()}})
        return out
