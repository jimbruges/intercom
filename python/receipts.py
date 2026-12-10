"""Receipts for the CSN-A2 (58 mm paper, 384 dots across, 8 dots per mm).

Everything is drawn as a 1-bit image with PIL, so what the web UI previews is
exactly what prints. The look is a school office slip:

    ┌──────────────────────────────┐
    │ INTERCOM              SLOT 4 │   header bar (inverted)
    │ WED 9 DEC 2026        2:32PM │
    │ ▓▓▓▓▓▓▓▓ URGENT ▓▓▓▓▓▓▓▓▓▓▓ │   only if it's urgent
    │ Party plans                  │   title, if any
    │ Call mum about Saturday.     │   the note, or
    │ • Eggs   ☐ Book the venue    │   its list
    │ ┌ IN SHORT ───────────────┐  │   the summary
    │ └─────────────────────────┘  │
    │ (bell) ALARM 3:30PM TODAY    │   a reminder: when it'll ring
    │ ☎ 07700 900123               │   numbers / emails pulled out
    │ ✂ - - - - - - - - - - - - -  │
    │ MEMO #42 · 0:23 · TIDIED     │
    └──────────────────────────────┘
"""

from __future__ import annotations

import io
import re
import textwrap
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

WIDTH = 384
MARGIN = 10
FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
FONTS = {
    "sans": "DejaVuSans.ttf",
    "bold": "DejaVuSans-Bold.ttf",
    "cond": "DejaVuSansCondensed-Bold.ttf",
    "mono": "DejaVuSansMono.ttf",
    "monob": "DejaVuSansMono-Bold.ttf",
}
_cache: dict[tuple[str, int], ImageFont.ImageFont] = {}
CATEGORY_LABELS = {
    "note": "MEMO", "reminder": "REMINDER", "timer": "TIMER", "shopping": "SHOPPING", "todo": "TO DO",
    "call": "CALL", "appointment": "APPOINTMENT", "idea": "IDEA", "birthday": "BIRTHDAY",
}


def font(kind: str, size: int) -> ImageFont.ImageFont:
    key = (kind, size)
    if key not in _cache:
        try:
            _cache[key] = ImageFont.truetype(str(FONT_DIR / FONTS[kind]), size)
        except OSError:
            _cache[key] = ImageFont.load_default(size)
    return _cache[key]


class Canvas:
    """A tall white strip that's cropped to what was drawn."""

    def __init__(self, height: int = 4000) -> None:
        self.img = Image.new("1", (WIDTH, height), 1)
        self.d = ImageDraw.Draw(self.img)
        self.y = 0

    def width(self, text: str, f) -> int:
        return int(self.d.textlength(text, font=f))

    def wrap(self, text: str, f, width: int) -> list[str]:
        out: list[str] = []
        for para in text.split("\n"):
            words, line = para.split(), ""
            for w in words:
                trial = f"{line} {w}".strip()
                if self.width(trial, f) <= width:
                    line = trial
                    continue
                if line:
                    out.append(line)
                while self.width(w, f) > width:  # a word longer than the line: break it
                    cut = len(w)
                    while cut > 1 and self.width(w[:cut], f) > width:
                        cut -= 1
                    out.append(w[:cut])
                    w = w[cut:]
                line = w
            out.append(line)
        return out

    def text(self, text: str, f, x: int = MARGIN, width: int | None = None, gap: int = 4, fill: int = 0,
             align: str = "left") -> None:
        width = width or WIDTH - x - MARGIN
        asc, desc = f.getmetrics()
        for line in self.wrap(text, f, width):
            lx = x
            if align == "center":
                lx = x + (width - self.width(line, f)) // 2
            elif align == "right":
                lx = x + width - self.width(line, f)
            self.d.text((lx, self.y), line, font=f, fill=fill)
            self.y += asc + desc + gap

    def space(self, px: int) -> None:
        self.y += px

    def rule(self, thick: int = 2, dashed: bool = False) -> None:
        if dashed:
            for x in range(MARGIN, WIDTH - MARGIN, 12):
                self.d.rectangle((x, self.y, x + 6, self.y + thick - 1), fill=0)
        else:
            self.d.rectangle((MARGIN, self.y, WIDTH - MARGIN, self.y + thick - 1), fill=0)
        self.y += thick

    def bar(self, left: str, right: str, f, pad: int = 6) -> None:
        """An inverted band: white text on black."""
        asc, desc = f.getmetrics()
        h = asc + desc + 2 * pad
        self.d.rectangle((0, self.y, WIDTH - 1, self.y + h), fill=0)
        self.d.text((MARGIN, self.y + pad), left, font=f, fill=1)
        if right:
            self.d.text((WIDTH - MARGIN - self.width(right, f), self.y + pad), right, font=f, fill=1)
        self.y += h + 1

    def hatched_banner(self, label: str, f) -> None:
        asc, desc = f.getmetrics()
        h = asc + desc + 12
        top = self.y
        for x in range(-h, WIDTH, 8):
            self.d.line((x, top + h, x + h, top), fill=0, width=3)
        tw = self.width(label, f)
        x0 = (WIDTH - tw) // 2
        self.d.rectangle((x0 - 10, top + 2, x0 + tw + 10, top + h - 2), fill=1)
        self.d.text((x0, top + 6), label, font=f, fill=0)
        self.y += h + 2

    def box(self, label: str, body_lines: list[tuple[str, object]], f_label, gap: int = 4) -> None:
        """A rounded box with a label cut into its top edge."""
        top = self.y + 8
        self.y = top + 14
        for text, f in body_lines:
            self.text(text, f, x=MARGIN + 12, width=WIDTH - 2 * MARGIN - 24, gap=gap)
        bottom = self.y + 6
        self.d.rounded_rectangle((MARGIN, top, WIDTH - MARGIN, bottom), radius=8, outline=0, width=2)
        lw = self.width(label, f_label)
        self.d.rectangle((MARGIN + 12, top - 8, MARGIN + 20 + lw, top + 8), fill=1)
        self.d.text((MARGIN + 16, top - 9), label, font=f_label, fill=0)
        self.y = bottom + 6

    def crop(self) -> Image.Image:
        return self.img.crop((0, 0, WIDTH, self.y + 2))


def bell_icon(d: ImageDraw.ImageDraw, x: int, y: int, s: int = 26) -> None:
    """A school bell / alarm clock: dome, rim, clapper, two hammers."""
    d.pieslice((x + 2, y + 3, x + s - 2, y + s + s // 2), 180, 360, fill=0)
    d.rectangle((x, y + s * 3 // 4 - 1, x + s, y + s * 3 // 4 + 2), fill=0)
    d.ellipse((x + s // 2 - 3, y + s * 3 // 4 + 2, x + s // 2 + 3, y + s * 3 // 4 + 8), fill=0)
    d.line((x + 2, y + 2, x + 7, y + 6), fill=0, width=3)
    d.line((x + s - 2, y + 2, x + s - 7, y + 6), fill=0, width=3)


def small_bell(img: Image.Image, x: int, y: int, s: int = 18) -> None:
    """A bell that stays a bell when small: domed top, straight sides flaring into a
    lip, a clapper below, a loop on top. Drawn 8x larger and scaled down, so the
    curves survive 1-bit printing."""
    import math

    S = 8
    W = s * S
    big = Image.new("L", (W, W), 255)
    d = ImageDraw.Draw(big)
    cx, top, rim = W / 2, W * 0.12, W * 0.74
    dome, flare = 0.32, 0.46
    pts = []
    for i in range(41):
        t = i / 40
        if t < 0.35:  # the domed shoulder
            hw = dome * W * math.sqrt(max(0.0, 1 - (1 - t / 0.35) ** 2))
        else:         # straight, then flaring at the bottom
            hw = dome * W + (flare - dome) * W * ((t - 0.35) / 0.65) ** 3
        pts.append((cx + hw, top + t * (rim - top)))
    d.polygon(pts + [(2 * cx - px, py) for px, py in reversed(pts)], fill=0)
    d.rectangle((cx - flare * W - S * 0.5, rim - S * 0.5, cx + flare * W + S * 0.5, rim + S * 1.6), fill=0)
    d.ellipse((cx - W * 0.08, top - W * 0.10, cx + W * 0.08, top + W * 0.06), fill=0)
    g = W * 0.05
    d.ellipse((cx - W * 0.12, rim + S * 1.6 + g, cx + W * 0.12, rim + S * 1.6 + g + W * 0.17), fill=0)
    small = big.resize((s, s), Image.LANCZOS).point(lambda v: 255 if v < 140 else 0)  # ink as the mask
    img.paste(0, (x, y, x + s, y + s), mask=small)


def summary_icon(d: ImageDraw.ImageDraw, x: int, y: int, w: int = 26, h: int = 22) -> None:
    """An outlined rounded square with three lines: "this is a summary"."""
    d.rounded_rectangle((x, y, x + w, y + h), radius=5, outline=0, width=2)
    for i, frac in enumerate((0.75, 0.75, 0.45)):
        ly = y + 6 + i * 5
        d.line((x + 6, ly, x + 6 + int((w - 12) * frac), ly), fill=0, width=2)


def phone_icon(d: ImageDraw.ImageDraw, x: int, y: int, s: int = 18) -> None:
    d.rounded_rectangle((x + s // 4, y, x + s * 3 // 4, y + s), radius=3, outline=0, width=2)
    d.line((x + s // 2 - 2, y + s - 4, x + s // 2 + 2, y + s - 4), fill=0, width=2)


def checkbox(d: ImageDraw.ImageDraw, x: int, y: int, s: int = 16) -> None:
    d.rectangle((x, y, x + s, y + s), outline=0, width=2)


def fmt_clock(dt: datetime) -> str:
    return dt.strftime("%I:%M%p").lstrip("0")


def fmt_duration(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 60}:{s % 60:02d}"


def clip_text(text: str, limit: int) -> str:
    """At most `limit` characters, cut at a sentence or word, marked as cut."""
    text = text or ""
    if limit <= 0 or len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    cut = cut[: end + 1] if end > limit // 2 else cut[: cut.rfind(" ")].rstrip(",;:") + "…"
    return cut + " (cut short: the full note is in the web UI)"


def ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def memo_receipt(memo: dict, now: datetime | None = None, settings: dict | None = None, alarm_due: bool = False,
                 queue: dict | None = None) -> Image.Image:
    """queue: {"position": n, "slots": k} for a memo waiting for a slot (every slot was full)."""
    """The printout for one memo. `memo` is a store record (see store.py)."""
    settings = settings or {}
    limit = int(settings.get("receipt_max_chars", 700))
    note = dict(memo.get("note") or {})
    # a rambling memo (or a radio that started one) mustn't print a metre of paper
    note["body"] = clip_text(note.get("body") or "", limit)
    if len(note.get("items") or []) > 30:
        note["items"] = note["items"][:30] + [f"…and {len(note['items']) - 30} more (in the web UI)"]
    memo = {**memo, "transcript": clip_text(memo.get("transcript") or "", limit)}
    intent = memo.get("intent") or {}
    created = datetime.fromisoformat(memo["created"])
    now = now or created
    c = Canvas()
    big = int(settings.get("print_text_size", 24))

    label = CATEGORY_LABELS.get(intent.get("category", "note"), "MEMO")
    if alarm_due:
        label = "TIMER'S UP" if (memo.get("reminder") or {}).get("kind") == "timer" else "REMINDER NOW"
    corner = f"SLOT {memo['slot'] + 1}" if memo.get("slot") is not None else ("QUEUED" if queue else "")
    c.bar(f"{settings.get('device_name', 'INTERCOM').upper()} · {label}", corner, font("cond", 20))
    c.space(4)
    c.text(created.strftime("%a %-d %b %Y").upper(), font("monob", 18), gap=0)
    c.y -= font("monob", 18).getmetrics()[0] + font("monob", 18).getmetrics()[1]
    c.text(fmt_clock(created), font("monob", 18), align="right", gap=2)
    c.rule(2)
    c.space(8)

    if queue:
        ahead = queue["position"] - 1
        line = "next in line" if not ahead else f"{ordinal(queue['position'])} in line"
        c.box(f"ALL {queue['slots']} SLOTS FULL", [
            (f"Queued: {line}.", font("bold", 18)),
            ("To make room, tap a slot to hear it, then press it three times to delete it. "
             + ("This memo moves into the freed slot." if not ahead else
                f"The queue moves up one; this memo gets a slot once {ahead + 1} are freed."), font("sans", 16)),
        ], font("cond", 16))
        c.space(6)

    if intent.get("urgent"):
        c.hatched_banner("URGENT", font("cond", 26))
        c.space(6)

    if note.get("title"):
        c.text(note["title"], font("bold", big + 6), gap=4)
        c.space(4)

    if note.get("items"):
        f = font("sans", big)
        asc, desc = f.getmetrics()
        style = intent.get("list_style") or "bullets"
        for i, item in enumerate(note["items"], 1):
            top = c.y
            if style == "checklist":
                checkbox(c.d, MARGIN + 2, top + (asc - 14) // 2 + 2, 16)
                indent = 28
            elif style == "numbered":
                c.d.text((MARGIN, top), f"{i}.", font=font("bold", big), fill=0)
                indent = 30
            else:
                r = 4
                cy = top + asc * 6 // 10
                c.d.ellipse((MARGIN + 4, cy - r, MARGIN + 4 + 2 * r, cy + r), fill=0)
                indent = 22
            c.text(item, f, x=MARGIN + indent, gap=6)
        c.space(4)
    elif note.get("body"):
        c.text(note["body"], font("sans", big), gap=6)
        c.space(4)
    elif memo.get("transcript"):
        c.text(memo["transcript"], font("sans", big), gap=6)

    if note.get("summary"):
        c.box("IN SHORT", [(note["summary"], font("sans", big - 4))], font("cond", 16))

    rem = memo.get("reminder")
    if rem and rem.get("at") and not alarm_due:
        at = datetime.fromisoformat(rem["at"])
        c.space(6)
        top = c.y
        bell_icon(c.d, MARGIN, top + 2, 30)
        kind = "TIMER" if rem.get("kind") == "timer" else "ALARM"
        when = describe(at, now)
        if rem.get("vague"):
            when = "~" + when
        c.text(f"{kind} {when}".upper(), font("cond", 22), x=MARGIN + 42, gap=2)
        extra = []
        if rem.get("repeat"):
            extra.append(describe_repeat(rem["repeat"]))
        if rem.get("phrase"):
            extra.append(f'you said "{rem["phrase"]}"')
        if extra:
            c.text(" · ".join(extra), font("sans", 15), x=MARGIN + 42, gap=2)
        if memo.get("slot") is not None:
            c.text(f"Slot {memo['slot'] + 1} will flash. Tap to hear it, hold to print it.", font("sans", 14), x=MARGIN + 42)
        elif queue:
            c.text("The bell will ring. This memo is waiting for a slot.", font("sans", 14), x=MARGIN + 42)
        else:
            c.text("The bell will ring. This memo is in the archive.", font("sans", 14), x=MARGIN + 42)
        c.y = max(c.y, top + 40)

    for contact in intent.get("contacts") or []:
        top = c.y + 4
        phone_icon(c.d, MARGIN, top, 20)
        c.y = top
        c.text(contact, font("monob", 20), x=MARGIN + 26)

    c.space(10)
    c.rule(2, dashed=True)
    c.space(6)
    bits = [f"MEMO #{memo.get('number', 0)}", fmt_duration(memo.get("duration", 0))]
    bits.append("TIDIED" if note.get("source") == "llm" else "AS SAID")
    c.text(" · ".join(bits), font("mono", 14), align="center", gap=2)
    if settings.get("print_transcript") and memo.get("transcript") and note.get("source") == "llm":
        c.text("Heard: " + memo["transcript"], font("sans", 13), gap=2)
    c.space(4)
    return c.crop()


def describe(at: datetime, now: datetime) -> str:
    clock = fmt_clock(at)
    days = (at.date() - now.date()).days
    if days == 0:
        return f"{clock} today"
    if days == 1:
        return f"{clock} tomorrow"
    if 1 < days < 7:
        return f"{clock} {at.strftime('%A')}"
    return f"{clock} {at.strftime('%a %-d %b')}"


def describe_repeat(repeat: str) -> str:
    if repeat == "daily":
        return "every day"
    if repeat == "weekdays":
        return "every weekday"
    if repeat.startswith("weekly:"):
        return "every " + ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"][int(repeat[7:])]
    return repeat


def text_receipt(title: str, lines: list[str], settings: dict | None = None) -> Image.Image:
    """System slips: the test print, the day's list, the Wi-Fi card."""
    settings = settings or {}
    c = Canvas()
    c.bar(f"{settings.get('device_name', 'INTERCOM').upper()}", title.upper(), font("cond", 20))
    c.space(8)
    for line in lines:
        if line.startswith("# "):
            c.text(line[2:], font("bold", 22), gap=4)
        elif line == "---":
            c.rule(2, dashed=True)
            c.space(6)
        else:
            c.text(line, font("sans", 18), gap=4)
    c.space(8)
    return c.crop()


GIST_MIN_CHARS = 120  # on the summary slip, notes longer than this (about two lines) print their one-line summary


def _first_sentences(text: str, limit: int = GIST_MIN_CHARS) -> str:
    """Whole sentences up to about `limit` characters (at least one)."""
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    out = parts[0]
    for p in parts[1:]:
        if len(out) + 1 + len(p) > limit:
            break
        out += " " + p
    return out if len(out) <= 2 * limit else clip_text(out, 2 * limit).replace(" (cut short: the full note is in the web UI)", "")


def summary_receipt(now: datetime, slots: list[tuple[int, dict | None]], queued: list[dict],
                    pending: list[dict], settings: dict | None = None) -> Image.Image:
    """The summary (Knob hold, or hold an empty slot): every slot with its note and
    its reminder, then the queue, then reminders for memos that are in neither.
    Nothing is cut mid-sentence: a long note prints the one-sentence summary the LLM
    wrote in the background after it printed (or, before that, its first sentences),
    marked with a * in the margin under its slot number."""
    settings = settings or {}
    limit = int(settings.get("receipt_max_chars", 700))
    c = Canvas(height=16000)
    c.bar(f"{settings.get('device_name', 'INTERCOM').upper()} · SUMMARY", fmt_clock(now), font("cond", 20))
    c.space(2)
    c.text(now.strftime("%A %-d %B").upper(), font("monob", 16), gap=2)
    c.rule(2)
    c.space(5)
    indent = MARGIN + 38
    body_f, small_f, alarm_f = font("sans", 18), font("sans", 15), font("cond", 17)
    summarised: list[dict] = []

    def when_of(m: dict) -> str:
        al = m.get("alarm") or {}
        if al.get("state") == "ringing":
            return "NOW"
        if al.get("state") == "pending" and al.get("at"):
            return describe(datetime.fromisoformat(al["at"]), now).upper()
        return ""

    bell_s = 18
    bell_w = bell_s + 5

    def alarm_at(x: int, y: int, when: str) -> None:
        """The bell, then when it rings."""
        asc = alarm_f.getmetrics()[0]
        small_bell(c.img, x, y + asc - bell_s + 2, bell_s)
        c.d.text((x + bell_w, y), when, font=alarm_f, fill=0)

    def alarm_line(x: int, when: str) -> None:
        alarm_at(x, c.y, when)
        c.y += sum(alarm_f.getmetrics()) + 1

    def badge(top: int, label: str, filled: bool = True) -> None:
        if filled:
            c.d.rounded_rectangle((MARGIN, top + 1, MARGIN + 26, top + 23), radius=5, fill=0)
        else:
            c.d.rounded_rectangle((MARGIN, top + 1, MARGIN + 26, top + 23), radius=5, outline=0, width=2)
        lf = font("bold", 16 if len(label) < 2 else 12)
        c.d.text((MARGIN + 13 - c.width(label, lf) // 2, top + (3 if len(label) < 2 else 5)), label, font=lf,
                 fill=1 if filled else 0)

    def memo_block(label: str, m: dict) -> None:
        note = m.get("note") or {}
        top = c.y
        badge(top, label)
        when = when_of(m)
        alarm_w = bell_w + c.width(when, alarm_f) + 8 if when else 0
        title, title_f = note.get("title"), font("bold", 19)
        if title and when and c.width(title, title_f) <= WIDTH - indent - MARGIN - alarm_w:
            # the reminder fits at the right of the title row, so it costs no line of its own
            c.text(title, title_f, x=indent, gap=2)
            alarm_at(WIDTH - MARGIN - alarm_w + 8, top + 3, when)
        elif title:
            if when:
                alarm_line(indent, when)
            c.text(title, title_f, x=indent, gap=2)
        elif when:
            alarm_line(indent, when)
        items = note.get("items") or []
        body = note.get("body") or ("" if items else m.get("transcript", ""))
        summarised_here = False
        if items:
            for it in items:
                y0 = c.y
                c.d.ellipse((indent + 2, y0 + 8, indent + 8, y0 + 14), fill=0)
                c.text(it, body_f, x=indent + 14, gap=1)
        elif len(body) > GIST_MIN_CHARS:
            gist = m.get("gist") or {}
            short = gist.get("text") if gist.get("from") == body.strip() else ""
            c.text(short or note.get("summary") or _first_sentences(body), body_f, x=indent, gap=2)
            summarised.append(m)
            summarised_here = True
        elif body:
            c.text(clip_text(body, limit), body_f, x=indent, gap=2)
        if summarised_here:  # under the slot number, in the badge column
            summary_icon(c.d, MARGIN, top + 27)
        c.y = max(c.y, top + (51 if summarised_here else 25))
        c.space(5)

    empty = []
    for slot, m in slots:
        if m:
            memo_block(str(slot + 1), m)
        else:
            empty.append(str(slot + 1))
    if empty:
        c.text(("Empty: slot " if len(empty) == 1 else "Empty: slots ") + ", ".join(empty), small_f, gap=2)
        c.space(3)

    if queued:
        c.rule(2, dashed=True)
        c.space(5)
        c.text(f"QUEUED ({len(queued)})", font("cond", 20), gap=3)
        for i, m in enumerate(queued, 1):
            memo_block(f"Q{i}" if i < 10 else str(i), m)
        c.text("Listen to a slot and press it three times to delete it: the first in the queue moves in.",
               small_f, gap=2)

    others = [m for m in pending if m.get("slot") is None and not m.get("queued")]
    if others:  # reminders for memos in neither a slot nor the queue: this is the only place they show
        c.rule(2, dashed=True)
        c.space(5)
        c.text("OTHER REMINDERS", font("cond", 20), gap=3)
        for m in others:
            note = m.get("note") or {}
            what = note.get("title") or note.get("body") or ", ".join(note.get("items") or []) or m.get("transcript", "")
            alarm_line(MARGIN, when_of(m))
            c.text(clip_text(what, 200), body_f, x=MARGIN + 12, gap=4)

    if summarised:
        c.space(2)
        c.rule(1, dashed=True)
        c.space(3)
        queued_too = any(m.get("slot") is None for m in summarised)
        top = c.y
        summary_icon(c.d, MARGIN, top + 1)
        c.text("A summary. Hold the slot's button to print the whole note"
               + (" (queued ones are in full in the web UI)." if queued_too else "."), small_f, x=indent, gap=2)
        c.y = max(c.y, top + 25)
    c.space(6)
    return c.crop()


def qr_receipt(payload: str, caption: list[str], settings: dict | None = None) -> Image.Image:
    import segno

    c = text_receipt("Scan me", caption, settings)
    qr = segno.make(payload, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=8, border=2)
    q = Image.open(io.BytesIO(buf.getvalue())).convert("1")
    if q.width > WIDTH - 40:
        q = q.resize((WIDTH - 40, WIDTH - 40), Image.NEAREST)
    out = Image.new("1", (WIDTH, c.height + q.height + 16), 1)
    out.paste(c, (0, 0))
    out.paste(q, ((WIDTH - q.width) // 2, c.height + 8))
    return out


def darkness_strip(settings: dict | None = None) -> Image.Image:
    """Black, grey and fine lines, for choosing the heat time."""
    c = Canvas()
    c.bar("INTERCOM", "TEST", font("cond", 20))
    c.space(8)
    c.text("Printer test. If this reads well, printing works.", font("sans", 18))
    c.d.rectangle((MARGIN, c.y, WIDTH - MARGIN, c.y + 30), fill=0)
    c.y += 36
    for x in range(MARGIN, WIDTH - MARGIN, 2):
        c.d.line((x, c.y, x, c.y + 30), fill=0)
    c.y += 36
    for i in range(6):
        c.d.line((MARGIN, c.y + i * 4, WIDTH - MARGIN, c.y + i * 4), fill=0)
    c.y += 30
    c.d.rectangle((MARGIN, c.y, MARGIN + 240, c.y + 240), outline=0, width=2)
    c.text("30 mm square: measure it to set the vertical scale", font("sans", 14), x=MARGIN + 6)
    c.y += 240
    c.space(10)
    return c.crop()


def png(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.convert("L").save(buf, format="PNG")
    return buf.getvalue()


def paper_mm(image: Image.Image) -> float:
    return round(image.height / 8, 1)
