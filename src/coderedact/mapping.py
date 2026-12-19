"""mapping.json (version 2): codes and originals, plus every occurrence.

The mapping holds the original text. It is written with owner-only
permissions and must never be sent along with the output.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path

VERSION = 2


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build(level: str, files: dict[str, dict], entries: dict, occurrences: list[dict]) -> dict:
    return {
        "version": VERSION,
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
        "level": level,
        "files": {k: files[k] for k in sorted(files)},
        "entries": entries,
        "occurrences": sorted(occurrences, key=lambda o: (o["file"], o["out_start"])),
        "renames": [],
    }


def save(mapping: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(mapping, ensure_ascii=False, indent=2) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(data)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def load(path: Path) -> dict:
    m = json.loads(path.read_text(encoding="utf-8"))
    if m.get("version") != VERSION:
        raise ValueError(f"mapping.json 版本 {m.get('version')} 不支援，需要第 {VERSION} 版")
    return m


def occurrences_for(mapping: dict, out_rel: str) -> list[dict]:
    return [o for o in mapping["occurrences"] if o["file"] == out_rel]
