"""Slot names as they read on the hardware: module number + the button's letter.

Each Modulino Buttons has three buttons printed A, B and C, and modules are
numbered in plug-in order (see sketch.ino), so slot index 0 is "1A", 3 is
"2A" and 11 is "4C". Every place a person sees a slot uses this name.
"""

LETTERS = "ABC"


def slot_name(slot: int) -> str:
    return f"{slot // 3 + 1}{LETTERS[slot % 3]}"
