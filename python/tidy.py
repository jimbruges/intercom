"""Turns a raw transcript into the note that gets printed.

The `arduino:llm` brick (Qwen3.5 0.8B on a UNO Q) does the wording: it takes
out the ums, fixes the grammar, writes the list or the summary. It's a small
model, so (as in BirdBox) every reply is checked against the transcript: a
reply that brings in words the speaker never said, or loses most of what
they did say, is thrown away and the rule-based version is used instead.
The rule-based version is also what you get while the model is loading, or
with the LLM switched off in settings.

`tidy(transcript, intent, settings)` -> dict(body, items, summary, title, source)
"""

from __future__ import annotations

import logging
import re
import threading
import time

import parse

log = logging.getLogger("intercom.tidy")

FILLERS = r"\b(?:um+|uh+|erm+|er|ah+|hmm+|you know|i mean(?! it\b)|sort of|kind of|like,|basically|actually|literally)\b[,]?\s*"
STOP = set("""a an the and or but if then so to of in on at by for with from up down out over under is are was were be
been being am do does did have has had i me my we our you your he she it they them this that these those there here
what which who whom when where why how not no yes can could will would should shall may might must just also very
really too as into about than its it's i'm i'll don't let get got make made okay ok please thanks thank one""".split())

TIDY_PROMPT = """Rewrite this voice memo as a clean written note.
Rules: fix grammar and punctuation, remove filler words and false starts, where the speaker corrects themselves
keep only the corrected version, keep every fact, name, time and number,
add nothing new, keep it about the same length, write in the first person like the speaker. Reply with the note only.

Voice memo: {text}"""

SUMMARY_PROMPT = """Summarise this voice memo in at most {sentences} short sentences.
Keep names, times and numbers. Add nothing that isn't in the memo. Reply with the summary only.

Voice memo: {text}"""

LIST_PROMPT = """Turn this voice memo into a list. One item per line, each line starting with "- ".
Keep every item mentioned, short (a few words each), in the order given. Add nothing. Reply with the list only.

Voice memo: {text}"""

GIST_PROMPT = """Sum up this note in one short sentence of at most 20 words, for a to-do list.
Keep names, times and numbers. Add nothing that isn't in the note. Reply with the sentence only.

Note: {text}"""

TITLE_PROMPT = """Give this note a short title of 2 to 5 words. Reply with the title only, no quotes.

Note: {text}"""


def _stem(w: str) -> str:
    return re.sub(r"[^a-z0-9]", "", w.lower())[:5]


def content_words(text: str) -> list[str]:
    return [w for w in re.findall(r"[A-Za-z0-9']+", text) if w.lower() not in STOP and len(w) > 1]


def grounding(reply: str, source: str) -> tuple[float, float, list[str]]:
    """(fraction of the reply's content words found in the source,
        fraction of the source's content words kept in the reply, new words)."""
    src = {_stem(w) for w in content_words(source)}
    rep = content_words(reply)
    if not rep:
        return 0.0, 0.0, []
    missing = [w for w in rep if _stem(w) not in src]
    kept = {_stem(w) for w in rep} & src
    return 1 - len(missing) / len(rep), (len(kept) / len(src)) if src else 1.0, missing


# "the, uh, LED": after a word that can't end a phrase, the commas round a filler go too
_FILLER_WORDS = r"(?:um+|uh+|erm+|er|ah+|hmm+)"
_OPEN_WORDS = r"(?:the|a|an|to|of|at|for|with|and|or|my|your|our|in|on|from|about|into|by|some|this|that)"


def clean_fillers(text: str) -> str:
    t = re.sub(r"\b(" + _OPEN_WORDS + r"),\s*" + _FILLER_WORDS + r"\b,?\s*", r"\1 ", text, flags=re.I)
    t = re.sub(FILLERS, "", t, flags=re.I)
    t = re.sub(r"\b(\w+)( \1\b)+", r"\1", t, flags=re.I)  # "the the"
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    if t and t[-1] not in ".!?":
        t += "."
    return t[:1].upper() + t[1:] if t else t


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def extractive_summary(text: str, sentences: int = 2) -> str:
    """The sentences carrying the most of the memo's frequent content words."""
    sents = _sentences(text)
    if len(sents) <= sentences:
        return text
    freq: dict[str, int] = {}
    for w in content_words(text):
        freq[_stem(w)] = freq.get(_stem(w), 0) + 1
    scored = [(sum(freq.get(_stem(w), 0) for w in content_words(s)) / (len(content_words(s)) ** 0.5 + 1), i, s)
              for i, s in enumerate(sents)]
    best = sorted(sorted(scored, reverse=True)[:sentences], key=lambda x: x[1])
    return " ".join(s for _, _, s in best)


def _clean_reply(raw: str) -> str:
    t = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S).strip()
    t = re.sub(r"^(?:here(?:'s| is) (?:the|your) [a-z ]+:|note:|summary:|title:|list:)\s*", "", t, flags=re.I)
    return t.strip().strip('"').strip()


class Tidier:
    """Owns the LLM brick, created lazily: a missing brick or model only means rule-based notes."""

    def __init__(self) -> None:
        self._llm = None
        self._failed_at = 0.0
        self._lock = threading.Lock()
        self.last = {"status": "idle", "prompt": "", "reply": "", "seconds": 0, "grounded": None}

    def _get(self):
        if self._llm is None and time.monotonic() - self._failed_at > 120:
            try:
                from arduino.app_bricks.llm import LargeLanguageModel

                self._llm = LargeLanguageModel(temperature=0.2, max_tokens=400)
            except Exception as err:  # noqa: BLE001
                log.warning("LLM unavailable, using rule-based notes: %s", err)
                self._failed_at = time.monotonic()
        return self._llm

    def ask(self, prompt: str, timeout_s: float) -> str | None:
        with self._lock:  # one generation at a time: the board has 4 cores and it uses all of them
            llm = self._get()
            if llm is None:
                return None
            result: dict = {}

            def run() -> None:
                try:
                    try:
                        result["raw"] = llm.chat(prompt, reasoning_effort="none")
                    except (ValueError, TypeError):
                        result["raw"] = llm.chat(prompt)
                except Exception as err:  # noqa: BLE001
                    result["error"] = str(err)

            started = time.monotonic()
            self.last.update(status="thinking", prompt=prompt, reply="")
            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            worker.join(timeout_s)
            self.last["seconds"] = round(time.monotonic() - started, 1)
            if worker.is_alive() or "error" in result:
                err = result.get("error", "timed out")
                self.last.update(status=f"failed: {err}")
                log.warning("LLM failed: %s", err)
                if "error" in result:
                    self._llm = None  # rebuilt on the next memo, after a pause
                    self._failed_at = time.monotonic()
                return None
            reply = _clean_reply(result.get("raw", ""))
            self.last.update(status="ok", reply=reply)
            return reply

    # ------------------------------------------------------------------

    def warm_up(self) -> None:
        """Load the model before the first memo needs it (the first reply is the slow one)."""
        import time as _time

        for _ in range(20):
            if self.ask("Reply with the single word OK.", 180):
                log.info("LLM warmed up")
                return
            _time.sleep(30)

    def gist(self, text: str, settings: dict) -> tuple[str, str]:
        """One sentence for the summary slip: (text, "llm" | "rules"). Made in the
        background after a memo is printed, so the slip never waits for the LLM."""
        if bool(settings.get("llm_enabled", True)):
            reply = self.ask(GIST_PROMPT.format(text=text), float(settings.get("llm_timeout_s", 90)))
            if reply:
                reply = " ".join(reply.split())
                g, _, _ = grounding(reply, text)
                if g >= 0.7 and len(reply) < min(len(text), 200):
                    return reply, "llm"
        return extractive_summary(text, 1), "rules"

    def tidy(self, transcript: str, intent: parse.Intent, settings: dict) -> dict:
        """The printed note. Every field has a rule-based fallback."""
        spans = intent.reminder.spans if intent.reminder else []
        core = parse.strip_commands(clean_fillers(transcript), spans)
        base = clean_fillers(core) if core else ""
        use_llm = bool(settings.get("llm_enabled", True)) and len(content_words(base)) >= 2
        timeout = float(settings.get("llm_timeout_s", 90))
        out = {"body": base, "items": [], "summary": "", "title": intent.title, "source": "rules", "checks": {}}

        if intent.list_style:
            # without the clause that announces the list ("This is my Christmas list from the sale.")
            core = parse.strip_commands(parse.drop_list_intro(clean_fillers(transcript)), spans) or core
            items = parse.split_items(core)
            if use_llm:
                reply = self.ask(LIST_PROMPT.format(text=core), timeout)
                if reply:
                    llm_items = [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip() for line in reply.splitlines()]
                    llm_items = [i.rstrip(".") for i in llm_items if i]
                    g, kept, new = grounding(" ".join(llm_items), core)
                    out["checks"]["list"] = {"grounded": round(g, 2), "kept": round(kept, 2), "new": new[:6]}
                    if llm_items and g >= 0.8 and kept >= 0.6:
                        items, out["source"] = llm_items, "llm"
            out["items"] = [i[:1].upper() + i[1:] for i in items]
            out["body"] = ""
        elif use_llm and len(base.split()) >= int(settings.get("llm_tidy_min_words", 30)):
            # Whisper already punctuates and the rules strip the ums: on the UNO Q a
            # tidy pass costs 10-20 s, so it's only worth it for longer, rambling memos
            reply = self.ask(TIDY_PROMPT.format(text=core), timeout)
            if reply:
                g, kept, new = grounding(reply, core)
                out["checks"]["tidy"] = {"grounded": round(g, 2), "kept": round(kept, 2), "new": new[:6]}
                # at most a couple of words that weren't said: an LLM that adds an opening
                # ("I am writing this note to remind you of...") scores well on the ratio alone
                if g >= 0.9 and len(new) <= 2 and kept >= 0.7 and len(reply) < 2.0 * len(core) + 40:
                    out["body"], out["source"] = reply, "llm"

        if intent.summarise and (out["body"] or out["items"]):
            text = out["body"] or ". ".join(out["items"])
            sentences = int(settings.get("summary_sentences", 2))
            summary = extractive_summary(text, sentences)
            if use_llm:
                reply = self.ask(SUMMARY_PROMPT.format(text=text, sentences=sentences), timeout)
                if reply:
                    g, kept, new = grounding(reply, text)
                    out["checks"]["summary"] = {"grounded": round(g, 2), "new": new[:6]}
                    if g >= 0.7 and len(reply) < len(text):
                        summary = reply
            out["summary"] = summary

        # a list you named ("my Christmas list") is titled by its kind, not by the LLM's guess
        if not out["title"] and not intent.list_kind and settings.get("auto_title", True) and use_llm \
                and len(content_words(base)) >= 12:
            reply = self.ask(TITLE_PROMPT.format(text=out["body"] or ", ".join(out["items"])), min(timeout, 45))
            if reply:
                title = reply.splitlines()[0].strip(" .\"'")
                g, _, _ = grounding(title, core)
                if 1 <= len(title.split()) <= 6 and g >= 0.5:
                    out["title"] = title
        if not out["title"] and intent.list_kind:
            out["title"] = {"shopping": "Shopping list", "todo": "To do", "packing": "Packing list",
                            "christmas": "Christmas list", "gift": "Gift list", "birthday": "Birthday list",
                            "party": "Party list", "guest": "Guest list",
                            "reading": "Reading list", "wish": "Wish list", "bucket": "Bucket list"}.get(intent.list_kind, "List")
        if not (out["body"] or out["items"] or out["title"]):
            # "set a timer for five minutes": nothing left once the command is gone
            r = intent.reminder
            out["title"] = "Timer" if r and r.kind == "timer" else "Reminder" if r else ""
            out["body"] = f"({r.phrase})" if r else ""
        return out
