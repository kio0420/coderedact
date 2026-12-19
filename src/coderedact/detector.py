"""② detector: lexicon matching (M1 has no LLM layer).

English / pinyin / abbreviations: whole-token matching after splitting
(revision 4) -- ``class`` is never hit by ``ass``.
Chinese (any CJK script): substring matching inside CJK runs, with
``allow.txt`` exceptions. The blocklist uses the same rules without allow.txt.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from .naming import CJK_RUN, is_cjk, normalize, split_words
from .parser import Candidate, Identifier

LEVELS = ("explicit", "suggestive", "uncertain")
REPLACE_LEVELS = ("explicit", "suggestive")
_GAP_OK = re.compile(r"[\s\-_]*")


@dataclass
class Hit:
    start: int  # char offsets
    end: int
    key: str  # comparison key (normalized)
    level: str


@dataclass
class _Entry:
    text: str
    tokens: tuple[str, ...]
    level: str


class Lexicon:
    def __init__(self, lines: list[tuple[str, str, str]], allow: list[str] | None = None):
        """lines: (word, level, origin-for-warnings)."""
        self.warnings: list[str] = []
        self._by_first: dict[str, list[_Entry]] = {}
        self._cjk_level: dict[str, str] = {}
        self.size = 0
        for word, level, origin in lines:
            w = normalize(word.strip())
            if not w:
                continue
            has_cjk = any(is_cjk(ch) for ch in w)
            all_cjk = all(is_cjk(ch) for ch in w)
            if has_cjk and not all_cjk:
                self.warnings.append(f"{origin}：混合中英文的詞無法比對，已略過")
                continue
            self.size += 1
            if all_cjk:
                if len(w) == 1:
                    self.warnings.append(f"{origin}：只有一個字的詞容易誤判")
                self._cjk_level.setdefault(w, level)
                continue
            toks = tuple(w[s:e] for s, e in split_words(w))
            if not toks:
                self.size -= 1
                continue
            self._by_first.setdefault(toks[0], []).append(_Entry(w, toks, level))
        for lst in self._by_first.values():
            lst.sort(key=lambda e: len(e.tokens), reverse=True)
        words = sorted(self._cjk_level, key=len, reverse=True)
        self._cjk_re = re.compile("|".join(map(re.escape, words))) if words else None
        self._allow = sorted({normalize(a.strip()) for a in (allow or []) if a.strip()}, key=len, reverse=True)

    # -- loading ---------------------------------------------------------------

    @staticmethod
    def read_lines(path: Path) -> list[tuple[str, str, str]]:
        out = []
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            word, level = line, "explicit"
            if "\t" in line:
                word, _, lv = line.partition("\t")
                lv = lv.strip().lower()
                if lv in LEVELS:
                    level = lv
            out.append((word, level, f"{path.name}:{no}"))
        return out

    @classmethod
    def load(cls, paths: list[Path], allow_path: Path | None = None) -> "Lexicon":
        lines = []
        for p in paths:
            lines.extend(cls.read_lines(p))
        allow = []
        if allow_path is not None and allow_path.exists():
            allow = [w for w, _, _ in cls.read_lines(allow_path)]
        return cls(lines, allow)

    @classmethod
    def blocklist(cls, user_path: Path | None) -> "Lexicon":
        """The built-in blocklist is always loaded; the user's adds to it."""
        builtin = resources.files("coderedact").joinpath("data/blocklist_builtin.txt")
        lines = []
        for no, line in enumerate(builtin.read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if line and not line.startswith("#"):
                lines.append((line, "explicit", f"builtin:{no}"))
        if user_path is not None and user_path.exists():
            lines.extend(cls.read_lines(user_path))
        return cls(lines)

    # -- matching --------------------------------------------------------------

    def find(self, text: str, offset: int = 0) -> tuple[list[Hit], int]:
        """Return (hits, number of CJK hits excluded by allow.txt)."""
        hits = self._find_tokens(text, offset)
        cjk_hits, excluded = self._find_cjk(text, offset)
        hits.extend(cjk_hits)
        hits.sort(key=lambda h: h.start)
        return hits, excluded

    def _find_tokens(self, text: str, offset: int) -> list[Hit]:
        if not self._by_first:
            return []
        toks = split_words(text)
        norms = [normalize(text[s:e]) for s, e in toks]
        hits = []
        i = 0
        while i < len(toks):
            matched = None
            for entry in self._by_first.get(norms[i], ()):
                k = len(entry.tokens)
                if i + k > len(toks) or tuple(norms[i:i + k]) != entry.tokens:
                    continue
                if all(_GAP_OK.fullmatch(text[toks[j][1]:toks[j + 1][0]]) for j in range(i, i + k - 1)):
                    matched = entry
                    break
            if matched is None:
                i += 1
                continue
            k = len(matched.tokens)
            s, e = toks[i][0], toks[i + k - 1][1]
            hits.append(Hit(s + offset, e + offset, " ".join(norms[i:i + k]), matched.level))
            i += k
        return hits

    def _find_cjk(self, text: str, offset: int) -> tuple[list[Hit], int]:
        if self._cjk_re is None:
            return [], 0
        hits = []
        excluded = 0
        for run in CJK_RUN.finditer(text):
            # normalise char by char, remembering where each char came from
            norm_chars, starts, ends = [], [], []
            for p in range(run.start(), run.end()):
                nc = normalize(text[p])
                for ch in nc:
                    norm_chars.append(ch)
                    starts.append(p)
                    ends.append(p + 1)
            norm = "".join(norm_chars)
            allowed = []
            for a in self._allow:
                pos = norm.find(a)
                while pos != -1:
                    allowed.append((pos, pos + len(a)))
                    pos = norm.find(a, pos + 1)
            for m in self._cjk_re.finditer(norm):
                if any(a <= m.start() and m.end() <= b for a, b in allowed):
                    excluded += 1
                    continue
                s, e = starts[m.start()], ends[m.end() - 1]
                hits.append(Hit(s + offset, e + offset, m.group(0), self._cjk_level[m.group(0)]))
        return hits, excluded


# ---------------------------------------------------------------------------


@dataclass
class NodeResult:
    cand: Candidate
    hits: list[Hit] = field(default_factory=list)  # to replace
    uncertain: list[Hit] = field(default_factory=list)
    excluded: int = 0
    mixed: bool = False  # pattern node where a word is split by regex syntax
    blocked: bool = False

    @property
    def level(self) -> str | None:
        levels = [h.level for h in self.hits + self.uncertain]
        for lv in LEVELS:
            if lv in levels:
                return lv
        return None


def detect_node(cand: Candidate, text: str, lex: Lexicon, block: Lexicon) -> NodeResult:
    res = NodeResult(cand)
    for a, b in cand.pieces:
        hits, excl = lex.find(text[a:b], a)
        res.excluded += excl
        for h in hits:
            (res.hits if h.level in REPLACE_LEVELS else res.uncertain).append(h)
        if block.find(text[a:b], a)[0]:
            res.blocked = True
    if cand.context == "pattern" and cand.joined:
        direct = {(h.start, h.end) for h in res.hits + res.uncertain}
        jhits, _ = lex.find(cand.joined)
        for h in jhits:
            s = cand.joined_map[h.start]
            e = cand.joined_map[h.end - 1] + 1
            if (s, e) not in direct:
                res.mixed = True
        if block.find(cand.joined)[0]:
            res.blocked = True
    return res


def blocked_identifiers(idents: list[Identifier], text: str, block: Lexicon) -> list[Identifier]:
    return [i for i in idents if block.find(text[i.start:i.end])[0]]
