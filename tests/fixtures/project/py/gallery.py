#!/usr/bin/env python3
import re
from fnmatch import fnmatch

# Banana loader for the gallery
TITLE = "Banana split"
LOWER = "banana"
FULL = "ｂａｎａｎａ"
BANNER = "show the banner"
LEGACY = "TEXT_001 is an old label"

PATTERN = re.compile(r"\bbanana+\d")
PATTERN2 = re.compile("^big banana (\\d+)$")
MIXED = re.compile(r"ban(ana)?")
FMT = "%s banana %d {name}"
ESC = "tab\tbanana\nnext"
ZH = "香蕉很好吃"
ZH_OK = "香蕉船很好吃"
KEYS = {"banana": 1}
VAL = KEYS["banana"]
SHA = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
HINT = "a plum maybe"
MAYBE = "cherry"


def label(count, name):
    """Return a Banana label."""
    if name == "banana":  # semantic check
        return f"{count} bananas\n"
    if fnmatch(name, "*banana*"):
        return "BANANA"
    return name
