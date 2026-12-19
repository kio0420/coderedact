"""Word splitting and text normalization shared by the detector and rewriter.

M1 only needs the splitting part (identifier style conversion is M2).
"""

from __future__ import annotations

import re
import unicodedata

# Scripts matched by substring (no word boundaries): Han, kana, Hangul.
CJK_CLASS = (
    "\u3040-\u30ff"  # hiragana + katakana
    "\u31f0-\u31ff"
    "\u3400-\u4dbf"  # CJK ext A
    "\u4e00-\u9fff"  # CJK unified
    "\uac00-\ud7af"  # hangul syllables
    "\uf900-\ufaff"  # compatibility ideographs
    "\uff66-\uff9f"  # halfwidth katakana
    "\U00020000-\U0003134f"
)
CJK_RUN = re.compile(f"[{CJK_CLASS}]+")
_CJK_CHAR = re.compile(f"[{CJK_CLASS}]")


def is_cjk(ch: str) -> bool:
    return bool(_CJK_CHAR.match(ch))


def is_word_char(ch: str) -> bool:
    """A character that can be part of an English/pinyin word token."""
    return ch.isalnum() and not is_cjk(ch)


def normalize(text: str) -> str:
    """The comparison key: Unicode NFKC + case folding."""
    return unicodedata.normalize("NFKC", text).casefold()


def _kind(ch: str) -> str:
    if ch.isdigit() or unicodedata.category(ch) == "Nd":
        return "d"
    if ch.isupper():
        return "u"
    if ch.islower():
        return "l"
    return "o"


def split_words(text: str, offset: int = 0) -> list[tuple[int, int]]:
    """Split text into word tokens, returned as (start, end) offsets.

    Splits at every non-word character (so snake_case and kebab-case split),
    then splits camelCase / PascalCase / ACRONYMWord and letter-digit
    boundaries: ``nsfwImage`` -> ``nsfw``, ``Image``.
    """
    tokens: list[tuple[int, int]] = []
    n = len(text)
    i = 0
    while i < n:
        if not is_word_char(text[i]):
            i += 1
            continue
        j = i
        while j < n and is_word_char(text[j]):
            j += 1
        tokens.extend(_split_camel(text, i, j, offset))
        i = j
    return tokens


def _split_camel(text: str, start: int, end: int, offset: int) -> list[tuple[int, int]]:
    out = []
    s = start
    for k in range(start + 1, end):
        prev, cur = _kind(text[k - 1]), _kind(text[k])
        nxt = _kind(text[k + 1]) if k + 1 < end else ""
        boundary = (
            (prev == "l" and cur == "u")
            or (prev == "u" and cur == "u" and nxt == "l")
            or (prev == "d") != (cur == "d")
        )
        if boundary:
            out.append((s + offset, k + offset))
            s = k
    out.append((s + offset, end + offset))
    return out
