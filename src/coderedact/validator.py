"""④ validator: nothing is written unless every check here passes."""

from __future__ import annotations

import shlex
import subprocess
import tempfile
from pathlib import Path

from .parser import Candidate, SourceFile, extract, has_error, parse, type_sequence
from .restorer import RestoreError, restore_positions


def check_file(
    sf: SourceFile,
    orig_cands: list[Candidate],
    out_bytes: bytes,
    out_text: str,
    occs: list[dict],
    entries: dict,
) -> list[str]:
    errors: list[str] = []
    orig_tree = parse(sf)
    out_sf = SourceFile(rel=sf.rel, lang=sf.lang, raw=out_bytes, encoding=sf.encoding, bom=sf.bom, text=out_text)
    out_tree = parse(out_sf)

    # 1. parses without new ERROR / MISSING nodes
    if has_error(out_tree.root_node) and not has_error(orig_tree.root_node):
        errors.append(f"{sf.rel}：替換後出現語法錯誤（ERROR 節點）")

    # 2. identical node-type sequence
    a, b = type_sequence(orig_tree.root_node), type_sequence(out_tree.root_node)
    if a != b:
        i = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        errors.append(f"{sf.rel}：AST 節點型別序列不同（第 {i} 個節點起）")
        return errors  # node alignment below would be meaningless

    # 3. regex metacharacter sequences of pattern nodes
    patterns = {c.preorder: c for c in orig_cands if c.kind == "string" and c.context == "pattern"}
    if patterns:
        out_cands, _ = extract(out_sf, out_tree, force_pattern=set(patterns))
        by_index = {c.preorder: c for c in out_cands if c.kind == "string"}
        for idx, oc in patterns.items():
            nc = by_index.get(idx)
            if nc is None or nc.meta != oc.meta:
                errors.append(f"{sf.rel}:{oc.line}：regex 特殊字元序列不同")

    # 4. restore self-check: byte-identical round trip
    try:
        back = restore_positions(out_bytes, occs, entries, sf.encoding)
        if back != sf.raw:
            errors.append(f"{sf.rel}：還原自檢失敗，還原結果和原檔不同")
    except RestoreError as exc:
        errors.append(f"{sf.rel}：還原自檢失敗，{exc}")
    return errors


def run_validate_cmd(cmd: str, rel: str, out_bytes: bytes) -> str | None:
    """Run a user-configured command on the output file in a temp dir."""
    with tempfile.TemporaryDirectory(prefix="coderedact-") as tmp:
        path = Path(tmp) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(out_bytes)
        args = [a.replace("{file}", str(path)) for a in shlex.split(cmd)]
        try:
            proc = subprocess.run(args, cwd=tmp, capture_output=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"{rel}：驗證指令無法執行（{exc}）"
        if proc.returncode != 0:
            return f"{rel}：驗證指令失敗（exit {proc.returncode}）"
    return None
