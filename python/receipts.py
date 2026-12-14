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

from slotnames import LETTERS, drawn_as_icon, slot_name, slot_style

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


# A thermal head draws its current per heated dot, so a row that's solid black from
# edge to edge pulls the most at once and can brown out the board. Nothing here
# prints a long solid run: rules are dashed, bars are a 2x2 checker (an even 50% grey),
# and limit_runs() breaks up whatever is left before it goes to the printer.
MAX_RUN = 32  # dots (4 mm): longer horizontal runs of black get a checker inside


def checker(img: Image.Image, box: tuple[int, int, int, int], light: bool = False) -> None:
    """Fill a box with 2x2 blocks: a 50% checker, or with light, a 25% diagonal hatch
    (one block in four on every row) that black text reads clearly over."""
    x0, y0, x1, y1 = box
    px = img.load()
    for y in range(max(0, y0), min(img.height, y1 + 1)):
        for x in range(max(0, x0), min(img.width, x1 + 1)):
            if ((x // 2 + y // 2) % 4 == 0) if light else (x // 2 + y // 2) % 2 == 0:
                px[x, y] = 0


def limit_runs(image: Image.Image, max_run: int = MAX_RUN) -> Image.Image:
    """The image with no horizontal run of black longer than max_run dots: inside a
    longer run, a 2x2 checker replaces the solid (3 dots kept solid at each end, so
    edges stay crisp). Small text and drawings are untouched."""
    import numpy as np
    img = image.convert("1")
    a = ~np.array(img, dtype=bool)  # True = black
    if not a.any():
        return img
    pad = np.zeros((a.shape[0], 1), bool)
    edges = np.diff(np.concatenate([pad, a, pad], axis=1).astype(np.int8), axis=1)
    ys, xs = np.nonzero(edges)
    changed = False
    yy = np.arange(a.shape[0])[:, None]
    xx = np.arange(a.shape[1])[None, :]
    keep = ((xx // 2 + yy // 2) % 2 == 0)  # where the checker is black
    for y in np.unique(ys):
        row = edges[y]
        starts, ends = np.nonzero(row == 1)[0], np.nonzero(row == -1)[0]
        for x0, x1 in zip(starts, ends):
            if x1 - x0 > max_run:
                a[y, x0 + 3:x1 - 3] = keep[y, x0 + 3:x1 - 3]
                changed = True
    if not changed:
        return img
    return Image.fromarray(~a).convert("1")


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
        """A rule across the strip. Never solid: a full-width solid line heats every dot
        in its rows at once. Plain is 4-on 4-off dashes (half the dots); dashed is 4-on 8-off."""
        on, step = (4, 12) if dashed else (4, 8)
        for x in range(MARGIN, WIDTH - MARGIN, step):
            self.d.rectangle((x, self.y, min(x + on - 1, WIDTH - MARGIN), self.y + thick - 1), fill=0)
        self.y += thick

    def bar(self, left: str, right: str, f, pad: int = 6) -> None:
        """A grey band (2x2 checker, not solid black: see MAX_RUN) with black text
        haloed in white so it reads cleanly over the grey."""
        asc, desc = f.getmetrics()
        h = asc + desc + 2 * pad
        checker(self.img, (0, self.y, WIDTH - 1, self.y + h), light=True)
        self.d.text((MARGIN, self.y + pad), left, font=f, fill=0, stroke_width=3, stroke_fill=1)
        if right:
            self.d.text((WIDTH - MARGIN - self.width(right, f), self.y + pad), right, font=f, fill=0,
                        stroke_width=3, stroke_fill=1)
        self.y += h + 1

    def hatched_banner(self, label: str, f) -> None:
        asc, desc = f.getmetrics()
        h = asc + desc + 12
        top = self.y
        for x in range(-h, WIDTH, 8):  # thin hatching: thick lines this close add up to a heavy row
            self.d.line((x, top + h, x + h, top), fill=0, width=2)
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
        return limit_runs(self.img.crop((0, 0, WIDTH, self.y + 2)))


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


def module_icon(d: ImageDraw.ImageDraw, x: int, y: int, module: int, w: int = 12, h: int = 7, gap: int = 3) -> int:
    """Which Buttons module, as a 2x2 of small boards laid out like the modules on
    the case (1 top left, 2 top right, 3 bottom left, 4 bottom right), wider than
    tall like a Modulino: its own filled, the other three outlined. Returns the width."""
    for k in range(4):
        bx, by = x + (k % 2) * (w + gap), y + (k // 2) * (h + gap)
        box = (bx, by, bx + w - 1, by + h - 1)
        if k == module:
            d.rounded_rectangle(box, radius=2, fill=0)
        else:
            d.rounded_rectangle(box, radius=2, fill=1, outline=0, width=2 if h >= 7 else 1)
    return 2 * w + gap


def draw_slot(d: ImageDraw.ImageDraw, x: int, y: int, slot: int, f) -> int:
    """The slot's name inline in a line of text that starts at y (the small module
    icon + letter, or the name as text); returns the x after it."""
    if not drawn_as_icon(slot):
        name = slot_name(slot)
        d.text((x, y), name, font=f, fill=0)
        return x + int(f.getlength(name))
    w, h, gap = 9, 5, 2
    iy = y + (f.getmetrics()[0] - (2 * h + gap)) // 2 + 1
    x += module_icon(d, x, iy, slot // 3, w, h, gap) + 3
    letter = LETTERS[slot % 3]
    d.text((x, y), letter, font=f, fill=0)
    return x + int(f.getlength(letter))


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
    slot = memo.get("slot")
    corner = f"SLOT {slot_name(slot)}" if slot is not None else ("QUEUED" if queue else "")
    pips = slot is not None and drawn_as_icon(slot)
    bar_top, bf = c.y, font("cond", 20)
    left = f"{settings.get('device_name', 'INTERCOM').upper()} · {label}"
    corner_w = (c.width("SLOT", bf) + 12 + 25 + 6 + c.width(LETTERS[slot % 3], bf)) if pips else c.width(corner, bf)
    if corner and c.width(left, bf) + corner_w + 14 > WIDTH - 2 * MARGIN:
        left = label  # a long label ("APPOINTMENT") would run into the slot: drop the device name
    c.bar(left, "" if pips else corner, bf)
    if pips:  # SLOT, the module icon (on white, so it reads over the grey band), the letter
        asc, letter = bf.getmetrics()[0], LETTERS[slot % 3]
        xr = WIDTH - MARGIN - c.width(letter, bf)
        c.d.text((xr, bar_top + 6), letter, font=bf, fill=0, stroke_width=3, stroke_fill=1)
        iw, ih = 2 * 11 + 3, 2 * 6 + 3
        ix, iy = xr - 6 - iw, bar_top + 6 + (asc - ih) // 2 + 2
        c.d.rounded_rectangle((ix - 3, iy - 3, ix + iw + 2, iy + ih + 2), radius=4, fill=1)
        module_icon(c.d, ix, iy, slot // 3, 11, 6, 3)
        c.d.text((ix - 12 - c.width("SLOT", bf), bar_top + 6), "SLOT", font=bf, fill=0, stroke_width=3, stroke_fill=1)
    c.space(4)
    c.text(created.strftime("%a %-d %b %Y").upper(), font("monob", 18), gap=0)
    c.y -= font("monob", 18).getmetrics()[0] + font("monob", 18).getmetrics()[1]
    c.text(fmt_clock(created), font("monob", 18), align="right", gap=2)
    c.rule(2)
    c.space(8)

    if queue:
        line = "NEXT IN LINE" if queue["position"] == 1 else f"{ordinal(queue['position']).upper()} IN LINE"
        c.box(f"{queue['slots']} SLOTS FULL · {line}", [("Triple-press a slot to free it.", font("sans", 16))], font("cond", 16))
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
            sf = font("sans", 14)
            if drawn_as_icon(memo["slot"]):  # the icon can't go through text wrapping: its own line
                c.d.text((MARGIN + 42, c.y), "Slot", font=sf, fill=0)
                x = draw_slot(c.d, MARGIN + 42 + c.width("Slot ", sf), c.y, memo["slot"], sf)
                c.d.text((x + 4, c.y), "will flash.", font=sf, fill=0)
                c.y += sum(sf.getmetrics()) + 2
                c.text("Tap to hear it, hold to print it.", sf, x=MARGIN + 42)
            else:
                c.text(f"Slot {slot_name(memo['slot'])} will flash. Tap to hear it, hold to print it.", sf, x=MARGIN + 42)
        elif queue:
            c.text("The bell will ring. Waiting for a slot.", font("sans", 14), x=MARGIN + 42)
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
    icons = slot_style() == "icon"
    indent = MARGIN + (60 if icons else 38)  # the icon + letter badge is wider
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

    def badge(top: int, label: str | int, filled: bool = True) -> None:
        """A label ("Q1") or a slot (an int): its name, or the module icon + its letter."""
        x0, w = MARGIN, 26
        if isinstance(label, int):
            if drawn_as_icon(label):
                module_icon(c.d, MARGIN, top + 3, label // 3)
                x0, w, label = MARGIN + 31, 20, LETTERS[label % 3]
            else:
                label = slot_name(label)
        if filled:
            c.d.rounded_rectangle((x0, top + 1, x0 + w, top + 23), radius=5, fill=0)
        else:
            c.d.rounded_rectangle((x0, top + 1, x0 + w, top + 23), radius=5, outline=0, width=2)
        size, dy = {1: (16, 3), 2: (14, 4)}.get(len(label), (12, 5))  # "7", "1A", "Q1"…
        lf = font("bold", size)
        c.d.text((x0 + w // 2 - c.width(label, lf) // 2, top + dy), label, font=lf,
                 fill=1 if filled else 0)

    def memo_block(label: str | int, m: dict) -> None:
        note = m.get("note") or {}
        top = c.y
        badge(top, label)
        when = when_of(m)
        title, title_f = note.get("title"), font("bold", 19)
        if when:  # always its own line, on the left, above the note
            alarm_line(indent, when)
        if title:
            c.text(title, title_f, x=indent, gap=2)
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
            memo_block(slot, m)
        else:
            empty.append(slot)
    if empty and icons:
        c.d.text((MARGIN, c.y), "Empty:", font=small_f, fill=0)
        x = start = MARGIN + c.width("Empty:", small_f) + 8
        for slot in empty:
            if x > start and x + 34 > WIDTH - MARGIN:
                c.y += sum(small_f.getmetrics()) + 2
                x = start
            x = draw_slot(c.d, x, c.y, slot, small_f) + 12
        c.y += sum(small_f.getmetrics()) + 2
    elif empty:
        c.text(("Empty: slot " if len(empty) == 1 else "Empty: slots ") + ", ".join(map(slot_name, empty)), small_f, gap=2)
        c.space(3)

    if queued:
        c.rule(2, dashed=True)
        c.space(5)
        c.text(f"QUEUED ({len(queued)})", font("cond", 20), gap=3)
        for i, m in enumerate(queued, 1):
            memo_block(f"Q{i}" if i < 10 else str(i), m)
        c.text("Triple-press a slot to free it for the next.", small_f, gap=2)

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
        top = c.y
        summary_icon(c.d, MARGIN, top + 1)
        c.d.text((indent, top + 3), "Summary: hold the slot to print it in full.", font=small_f, fill=0)
        c.y = top + 25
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
    checker(c.img, (MARGIN, c.y, WIDTH - MARGIN, c.y + 30))  # grey, never solid black (see MAX_RUN)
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
