"""What a memo asks for, read from its transcript with plain rules.

The local LLM (Qwen 0.8B) tidies the wording, but it can't be trusted with
clock arithmetic or with deciding whether a reminder exists, so everything
that changes what the device *does* is decided here, deterministically:

  reminders   "remind me at 3:30", "in 20 minutes", "tomorrow morning",
              "later" (settings: later_minutes), "on Friday at 10",
              "every weekday at 8", "set a timer for 5 minutes"
  lists       "make a list", "shopping list", "to-do list", "bullet points"
  titles      "title: ...", "call this ...", "heading ...", "name it ..."
  summaries   "summarise", "sum up", "TL;DR", "in short", "the gist"
  urgency     "urgent", "important", "high priority", "ASAP"
  printing    "print two copies", "don't print", "no need to print"
  checklists  "to-do", "tick boxes", "checklist": [ ] boxes instead of bullets
  extras      phone numbers and email addresses are pulled out and printed
              in their own box; "shout it out" / "announce" plays it at once

`parse(text, now)` returns a Memo intent dict; `strip_commands` takes the
command phrases out so the printed note is just the note.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta

WORD_NUMBERS = {
    "zero": 0, "oh": 0, "one": 1, "a": 1, "an": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45,
    "fifty": 50, "sixty": 60, "ninety": 90, "couple": 2, "few": 3, "several": 3,
}
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december"]
UNITS = {"second": 1 / 60, "sec": 1 / 60, "minute": 1, "min": 1, "hour": 60, "hr": 60,
         "day": 1440, "week": 10080}
# Times of day for vague phrases, (hour, minute)
PARTS_OF_DAY = {
    "morning": (8, 0), "lunchtime": (12, 30), "lunch": (12, 30), "noon": (12, 0), "midday": (12, 0),
    "afternoon": (14, 0), "after lunch": (13, 30), "after school": (15, 30), "teatime": (17, 30),
    "evening": (18, 30), "tonight": (19, 30), "night": (21, 0), "bedtime": (21, 30), "midnight": (0, 0),
    "end of the day": (17, 0), "end of day": (17, 0),
}


@dataclass
class Reminder:
    at: str                     # ISO local time, no tz (the device's local clock)
    phrase: str                 # the words it came from, for the receipt
    kind: str = "reminder"      # reminder | timer
    repeat: str = ""            # "" | daily | weekdays | weekly:<0-6>
    vague: bool = False         # "later": a guess, shown as "~"
    spans: list[str] = field(default_factory=list)  # the words that set it, taken out of the note


@dataclass
class Intent:
    reminder: Reminder | None = None
    list_style: str = ""        # "" | bullets | checklist | numbered
    list_kind: str = ""         # shopping | todo | packing | ...
    title: str = ""
    summarise: bool = False
    urgent: bool = False
    copies: int = 1
    no_print: bool = False
    announce: bool = False
    category: str = "note"
    contacts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        return d


# ---------------------------------------------------------------------------
# numbers
# ---------------------------------------------------------------------------

def _num(tok: str) -> float | None:
    tok = tok.lower().strip(" ,.")
    if not tok:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", tok):
        return float(tok)
    if tok in WORD_NUMBERS:
        return float(WORD_NUMBERS[tok])
    m = re.fullmatch(r"(twenty|thirty|forty|fifty)[- ](one|two|three|four|five|six|seven|eight|nine)", tok)
    if m:
        return float(WORD_NUMBERS[m.group(1)] + WORD_NUMBERS[m.group(2)])
    return None


NUM = r"(\d+(?:\.\d+)?|(?:twenty|thirty|forty|fifty)[- ](?:one|two|three|four|five|six|seven|eight|nine)|" + \
      "|".join(sorted((k for k in WORD_NUMBERS if k not in ("a", "an", "oh")), key=len, reverse=True)) + r"|an?)"


def normalise(text: str) -> str:
    """Whisper's spellings of times to one form: 3 p.m. -> 3pm, 3.30 -> 3:30."""
    t = " " + text + " "
    t = re.sub(r"\b([ap])\.\s?m\.?", r"\1m", t, flags=re.I)
    t = re.sub(r"(\d)\s+([ap]m)\b", r"\1\2", t, flags=re.I)
    t = re.sub(r"\b(\d{1,2})\.(\d{2})(?=\s*[ap]m\b|\s)", r"\1:\2", t)
    t = re.sub(r"\bo'?clock\b", "oclock", t, flags=re.I)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


# ---------------------------------------------------------------------------
# times
# ---------------------------------------------------------------------------

def _clock(hour: int, minute: int, ampm: str, now: datetime, day: datetime | None) -> datetime | None:
    if not (0 <= minute < 60):
        return None
    ampm = (ampm or "").lower()
    if ampm == "pm" and hour < 12:
        hour += 12
    if ampm == "am" and hour == 12:
        hour = 0
    if hour > 23:
        return None
    base = day or now
    cand = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if day is not None:
        if not ampm and hour <= 12 and 1 <= hour <= 7:
            cand = cand.replace(hour=hour + 12)  # "Friday at 3" is the afternoon
        return cand
    if ampm or hour >= 13 or hour == 0:
        return cand if cand > now else cand + timedelta(days=1)
    # "at 7" with no am/pm: the next 7 o'clock, morning or evening, but awake
    # hours first: "half past four" said at 6pm is 4:30pm tomorrow, not 4:30am
    options = [cand, cand.replace(hour=(hour % 12) + 12) if hour < 12 else cand.replace(hour=hour)]
    options += [o + timedelta(days=1) for o in options]
    future = sorted(o for o in options if o > now)
    awake = [o for o in future if 7 <= o.hour <= 23]
    return awake[0] if awake else future[0]


TIME_RE = re.compile(
    r"(?:(?P<half>half past|quarter past|quarter to|(?P<mins>" + NUM + r") (?:minutes? )?(?P<rel>past|to))\s+(?P<h1>" + NUM + r")"
    r"|(?P<h2>\d{1,2}):(?P<m2>\d{2})\s*(?P<ap2>[ap]m)?"
    r"|(?P<h3>\d{1,2})\s*(?P<ap3>[ap]m)"
    r"|(?P<h4>" + NUM + r")\s*oclock"
    r"|(?<=\bat )(?P<h5>\d{1,2}|" + "|".join(k for k, v in WORD_NUMBERS.items() if 1 <= v <= 12 and k not in ("a", "an", "couple", "few", "several")) + r")\b(?!\s*(?:minutes?|mins?|hours?|days?|weeks?|people|of|items?|things?|%))"
    r")", re.I)


def _find_clock(t: str, now: datetime, day: datetime | None):
    m = TIME_RE.search(t)
    if not m:
        return None, None
    g = m.groupdict()
    ap = ""
    after = t[m.end():m.end() + 24].lower()
    if re.match(r"\s*(in the |this |tomorrow )?(morning|am)\b", after):
        ap = "am"
    elif re.match(r"\s*(in the |this |tomorrow )?(afternoon|evening|tonight|at night|pm)\b", after):
        ap = "pm"
    if g["half"] or g["rel"]:
        h = _num(g["h1"])
        if h is None:
            return None, None
        if g["half"] == "half past":
            mi = 30
        elif g["half"] == "quarter past":
            mi = 15
        elif g["half"] == "quarter to":
            mi, h = 45, h - 1
        else:
            mm = _num(g["mins"] or "")
            if mm is None:
                return None, None
            mi, h = (int(mm), h) if g["rel"].lower() == "past" else (60 - int(mm), h - 1)
        dt = _clock(int(h) % 24, mi, ap, now, day)
    elif g["h2"]:
        dt = _clock(int(g["h2"]), int(g["m2"]), g["ap2"] or ap, now, day)
    elif g["h3"]:
        dt = _clock(int(g["h3"]), 0, g["ap3"], now, day)
    elif g["h4"]:
        h = _num(g["h4"])
        dt = _clock(int(h), 0, ap, now, day) if h is not None else None
    else:
        h = _num(g["h5"])
        dt = _clock(int(h), 0, ap, now, day) if h is not None else None
    return dt, m


DURATION_RE = re.compile(
    r"\b(?:in|for|after)\s+(?:about\s+|around\s+|another\s+)?"
    r"(?:(?P<n>" + NUM + r")\s+(?:and\s+(?:a\s+)?(?P<half>half)\s+)?(?P<unit>seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?)"
    r"(?:\s+and\s+(?:a\s+)?(?P<half2>half))?"
    r"(?:\s+and\s+(?P<n2>" + NUM + r")\s+(?P<unit2>minutes?|mins?))?"
    r"|(?P<halfhour>half an hour|a half hour|half hour)"
    r"|(?P<quarter>a quarter of an hour|quarter of an hour|quarter hour))", re.I)


def _unit_minutes(unit: str) -> float:
    unit = unit.lower().rstrip("s")
    for k, v in UNITS.items():
        if unit.startswith(k):
            return v
    return 1


def _find_duration(t: str):
    m = DURATION_RE.search(t)
    if not m:
        return None, None
    g = m.groupdict()
    if g["halfhour"]:
        return 30.0, m
    if g["quarter"]:
        return 15.0, m
    n = _num(g["n"] or "")
    if n is None:
        return None, None
    mins = n * _unit_minutes(g["unit"])
    if g["half"] or g["half2"]:
        mins += 0.5 * _unit_minutes(g["unit"])
    if g["n2"]:
        n2 = _num(g["n2"])
        if n2:
            mins += n2
    return mins, m


def _find_day(t: str, now: datetime):
    """The day a reminder is on: today, tomorrow, a weekday, a date.
    Returns (datetime at 9:00 that day, phrase, match) or (None, None, None)."""
    tl = t.lower()
    nine = dict(hour=9, minute=0, second=0, microsecond=0)
    m = re.search(r"\b(?:the )?day after tomorrow\b", tl)
    if m:
        return (now + timedelta(days=2)).replace(**nine), "the day after tomorrow", m
    m = re.search(r"\btomorrow\b", tl)
    if m:
        return (now + timedelta(days=1)).replace(**nine), "tomorrow", m
    m = re.search(r"\b(?:on |this |next |coming )?(" + "|".join(WEEKDAYS) + r")\b", tl)
    if m:
        wd = WEEKDAYS.index(m.group(1))
        delta = (wd - now.weekday()) % 7 or 7  # "next Friday" is ambiguous in British English: the coming one
        return (now + timedelta(days=delta)).replace(**nine), m.group(1).title(), m
    m = re.search(r"\b(?:on )?(?:the )?(\d{1,2})(?:st|nd|rd|th)?(?: of)? (" + "|".join(MONTHS) + r")\b", tl) or \
        re.search(r"\b(?:on )?(" + "|".join(MONTHS) + r") (?:the )?(\d{1,2})(?:st|nd|rd|th)?\b", tl)
    if m:
        a, b = m.group(1), m.group(2)
        day, month = (int(a), MONTHS.index(b) + 1) if a.isdigit() else (int(b), MONTHS.index(a) + 1)
        try:
            d = now.replace(month=month, day=day, **nine)
        except ValueError:
            return None, None, None
        if d.date() < now.date():
            d = d.replace(year=d.year + 1)
        return d, d.strftime("%-d %B"), m
    m = re.search(r"\b(today|this (?:morning|afternoon|evening)|tonight)\b", tl)
    if m:
        return now.replace(second=0, microsecond=0), "today", m
    return None, None, None


REMIND_RE = re.compile(r"\b(remind(?:er)?s?|remember to|don'?t (?:let me )?forget|alarm|alert me|ping me|nudge me|"
                       r"tell me (?:again )?(?:at|in|later|tomorrow)|timer|wake me)\b", re.I)
LATER_RE = re.compile(r"\b(later(?: on| today)?|in a bit|in a while|soon|at some point)\b", re.I)
REPEAT_RE = re.compile(r"\b(every|each)\s+(day|morning|evening|night|weekday|week ?day|"
                       + "|".join(WEEKDAYS) + r")\b|\b(daily|on weekdays)\b", re.I)
# A day this far (characters) from the time belongs to the note, not the reminder:
# "remind me at 3:30 to call mum about the party on Saturday" is today at 3:30.
DAY_NEAR_CLOCK = 16


def find_reminder(text: str, now: datetime, later_minutes: int = 60) -> Reminder | None:
    t = normalise(text)
    tl = t.lower()
    km = REMIND_RE.search(tl)
    if not km:
        return None
    kind = "timer" if re.search(r"\btimer\b", tl) else "reminder"
    spans: list[str] = []

    repeat = ""
    rm = REPEAT_RE.search(tl)
    if rm:
        what = (rm.group(2) or rm.group(3) or "").lower().replace(" ", "")
        if what in ("day", "morning", "evening", "night", "daily"):
            repeat = "daily"
        elif what in ("weekday", "onweekdays"):
            repeat = "weekdays"
        elif what in WEEKDAYS:
            repeat = f"weekly:{WEEKDAYS.index(what)}"
        spans.append(t[rm.start():rm.end()])

    def done(at: datetime, phrase: str, vague: bool = False) -> Reminder:
        return Reminder(at=at.replace(microsecond=0).isoformat(), phrase=phrase, kind=kind, repeat=repeat,
                        vague=vague, spans=[s.strip() for s in spans if s.strip()])

    mins, dm = _find_duration(t)
    if mins is not None and mins > 0:
        spans.append(t[dm.start():dm.end()])
        return done(now + timedelta(minutes=mins), dm.group(0).strip())

    day, day_phrase, daym = _find_day(t, now)
    clock0, cm0 = _find_clock(t, now, None)
    if day is not None and cm0 is not None and day_phrase != "today":
        gap = max(daym.start() - cm0.end(), cm0.start() - daym.end())
        if gap > DAY_NEAR_CLOCK:
            day, day_phrase, daym = None, None, None
    if day is None and repeat.startswith("weekly:"):
        wd = int(repeat.split(":")[1])
        delta = (wd - now.weekday()) % 7 or 7
        day, day_phrase = (now + timedelta(days=delta)).replace(hour=9, minute=0, second=0, microsecond=0), WEEKDAYS[wd].title()
    if daym is not None:
        spans.append(t[daym.start():daym.end()])
    is_today = day_phrase == "today"
    on_day = day is not None and not is_today
    clock, cm = _find_clock(t, now, day if on_day else None)
    if clock is not None:
        if is_today and clock.date() != now.date() and clock - timedelta(days=1) > now:
            clock -= timedelta(days=1)
        spans.append(t[max(0, cm.start() - 3):cm.end()] if t[max(0, cm.start() - 3):cm.start()].lower() == "at " else t[cm.start():cm.end()])
        return done(clock, " ".join(p for p in (day_phrase if on_day else "", "at " + cm.group(0).strip()) if p))

    for part in sorted(PARTS_OF_DAY, key=len, reverse=True):
        pm = re.search(r"\b(?:in the |at |this |by )?" + part + r"\b", tl)
        if pm:
            h, mi = PARTS_OF_DAY[part]
            at = (day if on_day else now).replace(hour=h, minute=mi, second=0, microsecond=0)
            if at <= now:
                at += timedelta(days=1)
            spans.append(t[pm.start():pm.end()])
            return done(at, " ".join(p for p in (day_phrase if on_day else "", part) if p), vague=True)

    if on_day:
        return done(day, day_phrase, vague=True)

    if repeat == "daily":
        at = now.replace(hour=8, minute=0, second=0, microsecond=0)
        if at <= now:
            at += timedelta(days=1)
        return done(at, "every day", vague=True)

    lm = LATER_RE.search(tl)
    if lm:
        spans.append(t[lm.start():lm.end()])
    return done((now + timedelta(minutes=later_minutes)).replace(second=0), lm.group(0) if lm else "later", vague=True)


def next_repeat(at: datetime, repeat: str) -> datetime | None:
    """The next time a repeating reminder goes off after `at`."""
    if repeat == "daily":
        return at + timedelta(days=1)
    if repeat == "weekdays":
        nxt = at + timedelta(days=1)
        while nxt.weekday() >= 5:
            nxt += timedelta(days=1)
        return nxt
    if repeat.startswith("weekly:"):
        return at + timedelta(days=7)
    return None


# ---------------------------------------------------------------------------
# the other commands
# ---------------------------------------------------------------------------

LIST_KINDS = (r"shopping|grocery|to-?do|todo|packing|reading|wish|bucket|check|christmas|xmas|gift|present|"
              r"birthday|film|movie|book|music|song")
LIST_RE = re.compile(r"\b(make (?:a|me a|this a|it a) list|(?:" + LIST_KINDS + r") ?list|bullet ?points?|as a list|"
                     r"list (?:of|these|the following)|put (?:this|that|these|it) (?:in|into) (?:a )?list|"
                     # "this is my Christmas list", "here's the list for the trip"
                     r"(?:this is|here'?s|here is|heres) (?:my|a|the|our) (?:[a-z'-]+ ){0,2}list)\b", re.I)
# the opening clause that announces the list ("This is my Christmas list from the sale.",
# "Shopping list,"), not one of its items
LIST_INTRO_RE = re.compile(r"^[^.!?:,]*\blist\b[^.!?:,]*(?:[.!?:,]\s*|$)", re.I)


def drop_list_intro(text: str) -> str:
    """The items without the clause that announces them (unless that's all there is)."""
    rest = LIST_INTRO_RE.sub("", text.strip(), count=1).strip()
    return rest if rest else text
CHECK_RE = re.compile(r"\b(to-?do|todo|check ?list|tick ?box(?:es)?|check ?box(?:es)?|things to do)\b", re.I)
NUMBERED_RE = re.compile(r"\b(numbered list|number (?:them|these|it)|steps?)\b", re.I)
SUMMARY_RE = re.compile(r"\b(summari[sz]e|summary|sum (?:it|this|that) up|sum up|tl;? ?dr|too long didn'?t read|"
                        r"in short|the gist|short version|condense)\b", re.I)
URGENT_RE = re.compile(r"\b(urgent(?:ly)?|important|high priority|top priority|asap|as soon as possible|critical|"
                       r"emergency|don'?t forget)\b", re.I)
NOPRINT_RE = re.compile(r"\b(don'?t print|do not print|no need to print|no print(?:ing|out)?|don'?t need (?:a|to) print|"
                        r"skip (?:the )?print(?:ing|out)?)\b", re.I)
ANNOUNCE_RE = re.compile(r"\b(announce (?:it|this)|read (?:it|this) (?:back|out)|play (?:it|this) back|"
                         r"shout (?:it|this) out|say (?:it|this) back)\b", re.I)
COPIES_RE = re.compile(r"\b(?:print\s+)?(" + NUM + r"|double|twice)\s+(?:copies|copy|prints|times)\b|\bprint (?:it )?(twice)\b", re.I)
TITLE_RES = [
    # "Title: x" / "Title, x" (how Whisper writes a spoken colon) / "the title is x"; only where a
    # sentence starts, so "the subject of this..." mid-sentence isn't a title
    re.compile(r"(?:^(?:\W*(?:um+|uh+|er+|erm|so|okay|ok|right|and|new note)\b[,\s]*)*|[.!?]\s+|\b(?:the|a|with a|give it a|add a)\s+)(?:title|heading|headline|subject)(?: is|:|,| of)?\s*[\"']?(?P<t>[^.,;!?\"']{2,60})", re.I),
    re.compile(r"\b(?:call (?:this|it|the note)|name (?:this|it)|label (?:this|it)|file (?:this|it) under)\s+[\"']?(?P<t>[^.,;!?\"']{2,60})", re.I),
]
CATEGORY_RULES = [
    ("shopping", r"\b(shopping|groceries|grocery|buy|pick up|supermarket|milk|eggs|bread)\b"),
    ("todo", r"\b(to-?do|todo|tasks?|chores?|need to|have to|must)\b"),
    ("call", r"\b(call|ring|phone|text|email|message|reply to|get back to)\b"),
    ("appointment", r"\b(appointment|meeting|dentist|doctor|interview|dinner with|lunch with|book(?:ed)?|reservation)\b"),
    ("idea", r"\b(idea|what if|maybe we could|brainstorm|thought|invention|concept)\b"),
    ("birthday", r"\b(birthday|anniversary|present for|gift for)\b"),
]
PHONE_RE = re.compile(r"(?<![\w])(\+?\d[\d \-]{7,}\d)(?![\w])")
EMAIL_RE = re.compile(r"\b[\w.+-]+(?:@| at )[\w-]+(?:\.| dot )(?:com|co\.uk|org|net|io|cc|uk|de|it)\b", re.I)


def _title(t: str) -> str:
    for rx in TITLE_RES:
        m = rx.search(t)
        if m:
            title = m.group("t").strip()
            if re.match(r"(?:this|that|it|the note|my|our)\b", title, re.I):
                continue  # "the subject of this is...": not a title
            # a title ends where the note starts: "title shopping, eggs..." / "title is party then..."
            title = re.split(r"\b(?:and then|then|and the note is|note|which is)\b", title, 1, flags=re.I)[0].strip()
            words = title.split()
            if 1 <= len(words) <= 8:
                return " ".join(words).strip().title() if title.islower() else title
    return ""


# --- corrections you make while talking ------------------------------------------

# "Cancel that", "scratch that", "let me start again": what came before is withdrawn. The
# phrase has to stand on its own, between punctuation (as Whisper writes a pause), so
# "remind me to cancel that subscription" and "don't forget that Tom..." are left alone.
_THAT = r"(?:that|this|all that|all of that|that last (?:bit|part|one)|the last (?:bit|part|one)|everything|what i (?:just )?said)"
_RESTART = (
    r"(?:cancel|scratch|scrap|strike|delete|erase|undo|ignore|forget|disregard|bin|drop) " + _THAT
    + r"|(?:i'?ll|i will|let me|let's|i'?d|i'?m going to|i'?m gonna|gonna|just) (?:scratch|scrap|strike|disregard|ignore|forget|undo|erase) " + _THAT
    + r"|never ?mind(?: " + _THAT + r")?"
    + r"|(?:i )?take (?:that|it) back"
    + r"|(?:(?:let me|let's|i'?ll|i'?m going to|i'?m gonna|gonna|i need to|i want to) )?(?:start|begin) (?:again|over|afresh)"
    + r"|(?:(?:let me|let's|i'?ll) )?(?:start|begin|go) (?:again )?from the (?:beginning|top|start)|from the top"
    + r"|(?:(?:let me|let's|i'?ll) )?(?:try (?:that |this )?again|rephrase(?: that| this)?|say (?:that|it) again|redo(?: that| this)?|do (?:that|this) again)"
)
_LEAD = r"(?:(?:no|nope|sorry|oh|oops|ah|um+|uh+|er+|erm+|ok(?:ay)?|right|wait|hang on|hold on|actually|so)[,.]?\s+)*"
RESTART_RE = re.compile(r"(?:^|(?<=[.!?,;:\u2026-]))\s*" + _LEAD + r"(?:" + _RESTART + r")(?: too| as well| again)?(?=\s*(?:[.!?,;:\u2026-]|$))[\s.!?,;:\u2026-]*", re.I)
# what's left to open the corrected version: "Actually, just remind me..."
RESTART_LEAD_RE = re.compile(r"^(?:[\s.,;:\u2026-]*(?:actually|okay|ok|right|so|sorry|no|um+|uh+|er+|erm+)\b)*[\s.,;:\u2026-]*", re.I)
# "on Tuesday, I mean Wednesday": the word after the correction replaces the word before it
_SMALL = set("a an the and or but if so to of in on at by for with from is are was were be it i me my we you he she they "
             "this that yes no not do did have has can will just".split()
             # "no thanks", "no way", "no problem": a reply, not a correction
             + "thanks thank way problem problems worries idea chance rush matter longer more need".split())
_DET = r"(?:the|a|an|my|your|our|his|her|their|this|that)\s+"
SWAP_RE = re.compile(r"\b(" + _DET + r")?([\w'-]+)(,?\s+(?:i mean|sorry|no|or rather|i meant|correction)[,.]?\s+)(" + _DET
                     + r")?([\w'-]+)(?=(\s*(?:[,.!?;]|$))?)", re.I)
# "make... make a look", "to the - to the shop": a word or a few said twice in a row
STUTTER_RE = re.compile(r"\b((?:[\w']+\s+){0,3}[\w']+)(?:\s*(?:\.\.\.|…|-+|,))?\s+\1\b", re.I)


def kept_from(text: str) -> int:
    """Where what you kept starts in `text`, as apply_corrections sees it: just after the last
    "scratch that" (and an "actually," after it). 0 when nothing was withdrawn, or when the
    withdrawal ends the memo (then what came before is kept). For cutting the recording."""
    off = 0
    for _ in range(5):
        sub = text[off:]
        hits = list(RESTART_RE.finditer(sub))
        if not hits:
            break
        after = sub[hits[-1].end():]
        if not re.search(r"\w", after):
            break
        off += hits[-1].end() + RESTART_LEAD_RE.match(after).end()
    return off


def apply_corrections(text: str) -> str:
    """What you meant, from what you said: drops whatever you withdrew ("cancel that",
    "start again"), the word you corrected ("Tuesday, I mean Wednesday") and words you
    said twice while finding the next one. The transcript itself is kept as it was."""
    t = text or ""
    for _ in range(5):  # "scratch that, never mind." is two in a row: the second starts what's left
        hits = list(RESTART_RE.finditer(t))
        if not hits:
            break
        after = t[hits[-1].end():]
        if re.search(r"\w", after):
            t = RESTART_LEAD_RE.sub("", after).strip()
        else:  # "...cancel that." at the very end: keep what came before rather than lose the memo
            t = RESTART_RE.sub(" ", t).strip()
            t = re.sub(r"[\s,;:\u2026-]+$", "", t)
            t = t if not t or t[-1] in ".!?" else t + "."
        t = t[:1].upper() + t[1:]

    def swap(m: re.Match) -> str:
        det1, a, marker, det2, b, ends = m.groups()
        if a.lower() in _SMALL or b.lower() in _SMALL:
            return m.group(0)
        # the corrected word must end a phrase ("Tuesday, I mean Wednesday.") or the
        # correction must sit between commas ("Sarah, sorry, Sally about")
        if ends is None and not re.match(r"^,.*,\s+$", marker):
            return m.group(0)
        return (det2 or det1 or "") + b

    t = SWAP_RE.sub(swap, t)
    for _ in range(3):  # "to the... to the... to the shop"
        t2 = STUTTER_RE.sub(r"\1", t)
        if t2 == t:
            break
        t = t2
    # Whisper sometimes repeats the last word as a sentence of its own ("blue jumper. jumper.")
    t = re.sub(r"\b((?:[\w']+\s+){0,2}[\w']+)([.!?])\s+\1[.!?]?\s*$", r"\1\2", t, flags=re.I)
    return re.sub(r"\s{2,}", " ", t).strip()


def parse(text: str, now: datetime, later_minutes: int = 60) -> Intent:
    t = normalise(text or "")
    tl = t.lower()
    it = Intent()
    it.reminder = find_reminder(t, now, later_minutes)
    if LIST_RE.search(tl):
        it.list_style = "checklist" if CHECK_RE.search(tl) else ("numbered" if NUMBERED_RE.search(tl) else "bullets")
        m = re.search(r"\b(shopping|grocery|to-?do|todo|packing|reading|wish|bucket|christmas|xmas|gift|birthday|"
                      r"party|guest)\b(?= ?list)|\b(shopping|grocery|to-?do|todo|packing|reading)\b", tl)
        kind = (m.group(1) or m.group(2)) if m else ""
        it.list_kind = kind.replace("-", "").replace("grocery", "shopping").replace("xmas", "christmas")
    it.title = _title(t)
    it.summarise = bool(SUMMARY_RE.search(tl))
    it.urgent = bool(URGENT_RE.search(tl)) and not re.search(r"\bnot (urgent|important)\b", tl)
    it.no_print = bool(NOPRINT_RE.search(tl))
    it.announce = bool(ANNOUNCE_RE.search(tl))
    m = COPIES_RE.search(tl)
    if m:
        w = (m.group(1) or m.group(2) or "").lower()
        n = 2 if w in ("double", "twice") else _num(w)
        if n and 1 <= n <= 5:
            it.copies = int(n)
    for name, rx in CATEGORY_RULES:
        if re.search(rx, tl):
            it.category = name
            break
    if it.list_kind == "shopping":
        it.category = "shopping"
    elif it.list_kind == "todo":
        it.category = "todo"
    if it.reminder:
        it.category = "timer" if it.reminder.kind == "timer" else (it.category if it.category in ("call", "appointment", "birthday") else "reminder")
    it.contacts = sorted({m.group(1).strip() for m in PHONE_RE.finditer(t) if len(re.sub(r"\D", "", m.group(1))) >= 8}) + \
        sorted({m.group(0).replace(" at ", "@").replace(" dot ", ".") for m in EMAIL_RE.finditer(t)})
    return it


# Phrases that are instructions to the device, not part of the note
COMMAND_PHRASES = [
    r"^\W*(?:this is |it'?s )?(?:really |very )?(?:urgent|important|top priority)\b[,:.!]?",
    r"(?:(?<=[.!?,] )|^)(?:it'?s|this is|that'?s) (?:really |very |quite )?(?:urgent|important)[.!]?\s*$",
    r"\b(?:can you |could you |please )*(?:make|start|write|do) (?:a|me a|this a|it a|the) (?:shopping|grocery|to-?do|todo|packing|reading|wish|bucket|check) ?list(?: of| for)?[:,.]?",
    r"\b(?:this is |it'?s )?(?:a|my|the) (?:shopping|grocery|to-?do|todo|packing) list[:,.]?",
    r"\b(?:can you |could you |please |just )*(?:remind me|set (?:a|an) (?:reminder|alarm|timer)|don'?t let me forget|alert me|nudge me|ping me)(?: (?:to|that|about|for))?\b",
    r"\b(?:can you |could you |please )*(?:make (?:a|me a|this a|it a) list(?: of)?|put (?:this|that|these|it) (?:in|into) (?:a )?list|as a list|in bullet ?points?|bullet ?points?)[:,.]?",
    r"\b(?:can you |could you |please )*(?:summari[sz]e (?:this|that|it)?|sum (?:it|this|that) up|give me the gist|tl;? ?dr)[:,.]?",
    r"\b(?:please )?(?:don'?t print(?: (?:this|it))?|do not print(?: (?:this|it))?|no need to print(?: (?:this|it))?)[:,.]?",
    r"\b(?:please )?print (?:" + NUM + r"|two|three) cop(?:y|ies)[:,.]?",
    r"\b(?:the )?(?:title|heading|headline)(?: is|:|,)?\s*[^.,;!?]{2,60}[.,;:]?",
    r"\b(?:call (?:this|it|the note)|name (?:this|it))\s+[^.,;!?]{2,60}[.,;:]?",
    r"\b(?:and )?(?:announce (?:it|this)|read (?:it|this) (?:back|out)|play (?:it|this) back)[.,]?",
    r"^\s*(?:ok(?:ay)?|right|so|um+|uh+|er+|hey intercom|intercom)[,.]?\s+",
]


def strip_commands(text: str, spans: list[str] | None = None) -> str:
    t = normalise(text)
    for span in sorted(spans or [], key=len, reverse=True):
        t = re.sub(r"(?:\s|^)(?:on |at |by )?" + re.escape(span) + r"(?=\W|$)", " ", t, count=1, flags=re.I)
    t = re.sub(r"\s{2,}", " ", t)
    for rx in COMMAND_PHRASES:
        t = re.sub(rx, " ", t, flags=re.I)
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    t = re.sub(r"^[\s,.;:]+", "", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    t = re.sub(r"[,;:]+$", ".", t)
    return t[:1].upper() + t[1:] if t else t


def split_items(text: str) -> list[str]:
    """List items from speech: commas, "and", "then", "also", "next", numbered words."""
    t = re.sub(r"\b(?:first(?:ly)?|second(?:ly)?|third(?:ly)?|next|then|also|finally|and then|as well as|"
               r"plus|number (?:one|two|three|four|five|six|seven|eight|nine|ten))\b[,:]?", ",", text, flags=re.I)
    parts = re.split(r"[,;\n]|\.\s|(?<![\w-])and(?![\w-])", t)  # not the "and" in "plug-and-make"
    items = []
    for p in parts:
        p = p.strip(" .-:")
        # "I want the ...", "we need ...", "get ...": the item is what follows
        p = re.sub(r"^(?:i|we) (?:want|need|would like|'d like|d like)\s+|^(?:get|buy|pick up)\s+", "", p, flags=re.I)
        p = re.sub(r"^(?:the|a|an|some)\s+", "", p, flags=re.I).strip(" .-:")
        if p and not re.fullmatch(r"(?:um+|uh+|er+|so|okay|ok|right)", p, flags=re.I):
            items.append(p[:1].upper() + p[1:])
    return items[:30]


def describe_time(at: datetime, now: datetime) -> str:
    """'3:30pm today', 'tomorrow 8:00am', 'Fri 12 Dec 10:00am'."""
    clock = at.strftime("%I:%M%p").lstrip("0").lower()
    if at.date() == now.date():
        return f"{clock} today"
    if at.date() == (now + timedelta(days=1)).date():
        return f"{clock} tomorrow"
    if (at.date() - now.date()).days < 7:
        return f"{clock} {at.strftime('%A')}"
    return f"{clock} {at.strftime('%a %d %b')}"
