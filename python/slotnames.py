"""How slots are named, chosen in Settings → Slots ("slot_names"):

  icon     where the module sits on the case, then the button's letter: a 2x2 of
           small boards (1 top left, 2 top right, 3 bottom left, 4 bottom right)
           with its own filled in. Drawn on slips and in the web UI; text (the
           log, events) uses "1A".
  letters  the module's number, then the letter printed beside the button: 1A … 4C
  numbers  1 … 12, in order

Modules are numbered in plug-in order (see sketch.ino); each Modulino Buttons
has three buttons, printed A, B and C. The icon only has room for four modules:
a fifth and later fall back to "5A".
"""
from __future__ import annotations

from typing import Callable

LETTERS = "ABC"
STYLES = ("icon", "letters", "numbers")
ICON_MODULES = 4

_style: Callable[[], str] = lambda: "icon"


def configure(get_style: Callable[[], str]) -> None:
    """Where the chosen style comes from (the app's settings)."""
    global _style
    _style = get_style


def slot_style() -> str:
    try:
        s = _style()
    except Exception:  # noqa: BLE001 - a name must never break a print or a log line
        s = "icon"
    return s if s in STYLES else "icon"


def slot_name(slot: int) -> str:
    """The slot as text: "7" with numbers, otherwise "3A"."""
    if slot_style() == "numbers":
        return str(slot + 1)
    return f"{slot // 3 + 1}{LETTERS[slot % 3]}"


def drawn_as_icon(slot: int) -> bool:
    """True when the slot is shown as the module icon + letter (where it can be drawn)."""
    return slot_style() == "icon" and slot // 3 < ICON_MODULES
