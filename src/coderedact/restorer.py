"""⑤ restorer: position mode (byte-identical) and text mode (AI replies)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import mapping as mp


class RestoreError(Exception):
    pass


def restore_positions(out_bytes: bytes, occs: list[dict], entries: dict, encoding: str) -> bytes:
    """Replace every recorded occurrence back to front with its original."""
    data = out_bytes
    for o in sorted(occs, key=lambda o: o["out_start"], reverse=True):
        s, e = o["out_start"], o["out_end"]
        if data[s:e] != o["written"].encode(encoding):
            raise RestoreError(f"{o['file']} 位置 {s}-{e} 的內容和對照表不符")
        original = entries[o["code"]]["variants"][o["variant"]]
        data = data[:s] + original.encode(encoding) + data[e:]
    return data


_PLACEHOLDER = re.compile(r"\[?(?:RX_)?(?:TEXT|REDACTED_COMMENT)_\d+(?:_V\d+)?\]?")
_PARTS = re.compile(r"(\[)?(RX_)?(TEXT|REDACTED_COMMENT)_(\d+)((?:_V\d+)?)(\])?")


@dataclass
class TextReport:
    restored: int = 0
    unknown: list[str] = field(default_factory=list)
    uncertain: list[str] = field(default_factory=list)  # variant guessed


def restore_text(text: str, mapping: dict) -> tuple[str, TextReport]:
    entries = mapping["entries"]
    rep = TextReport()
    known: dict[str, set[str]] = {}
    for code in entries:
        space, _, num = code.rpartition("_")
        known.setdefault(space, set()).add(num)

    def sub(m: re.Match) -> str:
        full = m.group(0)
        lb, rx, space, digits, vpart, rb = _PARTS.fullmatch(full).groups()
        if rx and space != "TEXT":
            return full
        prev = text[m.start() - 1] if m.start() > 0 else ""
        if not lb and not rx and (prev.isalnum() or prev == "_"):
            return full  # part of some other identifier
        nums = known.get(space, set())
        num = next((digits[:k] for k in range(len(digits), 2, -1) if digits[:k] in nums), None)
        if num is None:
            rep.unknown.append(full)
            return full
        trailing = ""
        if len(num) < len(digits):
            # RX_TEXT_0012 -> code 001 followed by a literal "2"
            trailing = digits[len(num):] + vpart + (rb or "")
            vpart, rb = "", None
        code = f"{space}_{num}"
        variants = entries[code]["variants"]
        v = vpart[1:] if vpart else "V1"
        if v not in variants or (not vpart and len(variants) > 1):
            rep.uncertain.append(full)
            v = "V1"
        rep.restored += 1
        prefix = "[" if lb and not rb else ""
        suffix = "]" if rb and not lb else ""
        return prefix + variants[v] + suffix + trailing

    return _PLACEHOLDER.sub(sub, text), rep


@dataclass
class FileOutcome:
    rel: str
    mode: str  # position | text
    target: Path | None
    report: TextReport | None = None


def find_file_entry(mapping: dict, data: bytes, rel: str | None = None) -> tuple[str, dict] | None:
    digest = mp.sha256(data)
    files = mapping["files"]
    if rel is not None and rel in files and files[rel]["output_sha256"] == digest:
        return rel, files[rel]
    for out_rel, info in files.items():
        if info["output_sha256"] == digest:
            return out_rel, info
    return None


def restore_bytes(data: bytes, mapping: dict, rel: str | None = None) -> tuple[bytes, str, str | None, TextReport | None]:
    """Restore one file's content. Returns (bytes, mode, source_rel, text report)."""
    hit = find_file_entry(mapping, data, rel)
    if hit is not None:
        out_rel, info = hit
        occs = mp.occurrences_for(mapping, out_rel)
        restored = restore_positions(data, occs, mapping["entries"], info["encoding"])
        if mp.sha256(restored) != info["source_sha256"]:
            raise RestoreError(f"{out_rel} 還原後的雜湊和原檔不符")
        return restored, "position", info["source"], None
    enc = "utf-8"
    bom = b""
    if data.startswith(b"\xef\xbb\xbf"):
        bom, data = data[:3], data[3:]
    elif rel is not None and rel in mapping["files"]:
        enc = mapping["files"][rel]["encoding"]
    try:
        text = data.decode(enc)
    except UnicodeDecodeError as exc:
        raise RestoreError(f"無法用 {enc} 讀取：{exc}") from exc
    out, rep = restore_text(text, mapping)
    return bom + out.encode(enc), "text", None, rep


def fill_only_count(mapping: dict) -> int:
    return sum(1 for o in mapping["occurrences"] if o.get("fill_only"))
