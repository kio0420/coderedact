"""③ rewriter: turn detections into placeholders and splice them in.

All splicing works on positions, back to front; there is no regex
search-and-replace over the file text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .detector import NodeResult
from .naming import normalize
from .parser import SourceFile

TEXT = "TEXT"
COMMENT = "REDACTED_COMMENT"
_NEWLINES = re.compile(r"\r\n|\n|\r")
_USED_TEXT = re.compile(r"TEXT_(\d+)")
_USED_COMMENT = re.compile(r"REDACTED_COMMENT_(\d+)")


@dataclass
class Replacement:
    file: str
    start: int  # char offsets in the source text
    end: int
    space: str  # TEXT | REDACTED_COMMENT
    key: str
    original: str
    context: str  # plain | pattern
    line: int
    code: str = ""
    variant: str = ""
    written: str = ""
    fill_only: bool = False


@dataclass
class Skipped:
    file: str
    line: int
    kind: str
    reason: str


@dataclass
class Plan:
    replacements: list[Replacement] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    uncertain: list[Skipped] = field(default_factory=list)
    semantic: list[Skipped] = field(default_factory=list)
    entries: dict[str, dict] = field(default_factory=dict)


def plan(results: dict[str, list[NodeResult]], texts: dict[str, str], level: str) -> Plan:
    p = Plan()
    for rel in sorted(results):
        text = texts[rel]
        for res in results[rel]:
            c = res.cand
            if res.uncertain:
                p.uncertain.append(Skipped(rel, c.line, c.kind, "uncertain"))
            if not res.hits:
                continue
            if c.kind == "string" and level == "L1":
                p.skipped.append(Skipped(rel, c.line, c.kind, "not_in_level"))
                continue
            reason = c.skip
            if reason is None and c.kind == "string":
                if c.high_entropy:
                    reason = "high_entropy"
                elif res.mixed:
                    reason = "pattern_mixed"
            if reason is not None:
                p.skipped.append(Skipped(rel, c.line, c.kind, reason))
                continue
            if c.kind == "comment":
                s, e = c.pieces[0]
                span = text[s:e]
                p.replacements.append(Replacement(rel, s, e, COMMENT, normalize(span), span, "plain", c.line))
            else:
                if c.semantic:
                    p.semantic.append(Skipped(rel, c.line, c.kind, "pattern" if c.context == "pattern" else "logic"))
                for h in res.hits:
                    p.replacements.append(
                        Replacement(rel, h.start, h.end, TEXT, h.key, text[h.start:h.end], c.context, c.line)
                    )
    return p


def used_numbers(texts: list[str]) -> dict[str, set[int]]:
    used = {TEXT: set(), COMMENT: set()}
    for t in texts:
        used[TEXT].update(int(m) for m in _USED_TEXT.findall(t))
        used[COMMENT].update(int(m) for m in _USED_COMMENT.findall(t))
    return used


def lang_length(s: str, lang: str) -> int:
    if lang == "python":
        return len(s)
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in s)


def allocate(p: Plan, used: dict[str, set[int]], langs: dict[str, str], keep_length: bool) -> None:
    """Assign codes in (file, position) order, then variants and written text."""
    p.replacements.sort(key=lambda r: (r.file, r.start))
    codes: dict[tuple[str, str], str] = {}
    nxt = {TEXT: 1, COMMENT: 1}
    variants: dict[str, list[str]] = {}
    for r in p.replacements:
        ident = (r.space, r.key)
        if ident not in codes:
            n = nxt[r.space]
            while n in used[r.space]:
                n += 1
            nxt[r.space] = n + 1
            codes[ident] = f"{r.space}_{n:03d}"
            variants[codes[ident]] = []
        r.code = codes[ident]
        vs = variants[r.code]
        if r.original not in vs:
            vs.append(r.original)
        r.variant = f"V{vs.index(r.original) + 1}"
    p.entries = {}
    for (space, key), code in sorted(codes.items(), key=lambda kv: kv[1]):
        p.entries[code] = {
            "kind": "comment" if space == COMMENT else "string",
            "key": key,
            "variants": {f"V{i + 1}": v for i, v in enumerate(variants[code])},
        }
    for r in p.replacements:
        suffix = f"_{r.variant}" if len(variants[r.code]) > 1 else ""
        if r.space == COMMENT:
            r.written = f"[{r.code}{suffix}]" + "".join(_NEWLINES.findall(r.original))
            continue
        ph = f"RX_{r.code}{suffix}" if r.context == "pattern" else f"[{r.code}{suffix}]"
        if keep_length:
            lang = langs[r.file]
            n_orig = lang_length(r.original, lang)
            if n_orig >= len(ph):
                ph = ph + "x" * (n_orig - len(ph))
            else:
                ph = "x" * n_orig
                r.fill_only = True
        r.written = ph


def apply(sf: SourceFile, reps: list[Replacement]) -> tuple[bytes, str, list[dict]]:
    """Splice the replacements of one file. Returns (output bytes, output
    text, occurrence records with output byte positions)."""
    reps = sorted(reps, key=lambda r: r.start)
    for a, b in zip(reps, reps[1:]):
        if b.start < a.end:
            raise ValueError(f"{sf.rel}: 重疊的替換位置 {a.start}-{a.end} / {b.start}-{b.end}")
    text = sf.text
    # back to front, by position
    for r in reversed(reps):
        text = text[: r.start] + r.written + text[r.end:]
    out_bytes = sf.bom + text.encode(sf.encoding)
    occs = []
    cursor = len(sf.bom)
    prev = 0
    for r in reps:
        cursor += len(sf.text[prev:r.start].encode(sf.encoding))
        w = r.written.encode(sf.encoding)
        occ = {
            "file": sf.rel,
            "out_start": cursor,
            "out_end": cursor + len(w),
            "code": r.code,
            "variant": r.variant,
            "written": r.written,
        }
        if r.fill_only:
            occ["fill_only"] = True
        occs.append(occ)
        cursor += len(w)
        prev = r.end
        assert out_bytes[occ["out_start"]:occ["out_end"]] == w
    return out_bytes, text, occs
