"""Glue: config, file discovery, scan and redact pipelines."""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from . import mapping as mp
from .detector import Lexicon, NodeResult, blocked_identifiers, detect_node
from .parser import (
    Candidate,
    SourceFile,
    UnsupportedFile,
    extract,
    language_for,
    load_source,
    parse,
)
from .rewriter import Plan, allocate, apply, plan, used_numbers
from .validator import check_file, run_validate_cmd

LEVELS = ("L1", "L2", "L3")


class CodeRedactError(Exception):
    exit_code = 1


class BlockedError(CodeRedactError):
    """Blocklist hit: stop, write nothing."""

    exit_code = 3

    def __init__(self, locations: list[str]):
        self.locations = locations
        super().__init__("命中 blocklist")


class ValidationFailed(CodeRedactError):
    exit_code = 2

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("驗證失敗")


# ---------------------------------------------------------------------------
# config


@dataclass
class Config:
    level: str = "L2"
    keep_length: bool = False
    lexicon: list[Path] = field(default_factory=list)
    allowlist: Path | None = None
    blocklist: Path | None = None
    skip_paths: list[str] = field(default_factory=lambda: ["node_modules", ".git", "dist"])
    validate_cmd: str | dict[str, str] | None = None
    source: Path | None = None  # config file used, if any


def load_config(path: Path | None, cwd: Path) -> Config:
    if path is None and (cwd / "redact.toml").exists():
        path = cwd / "redact.toml"
    data: dict = {}
    base = cwd
    if path is not None:
        if not path.exists():
            raise CodeRedactError(f"找不到設定檔 {path}")
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        base = path.parent
    cfg = Config(source=path)
    cfg.level = str(data.get("level", cfg.level)).upper()
    cfg.keep_length = bool(data.get("keep_length", cfg.keep_length))
    lex = data.get("lexicon", ["lexicon/zh.txt", "lexicon/en.txt"])
    cfg.lexicon = [(base / p) for p in lex]
    cfg.allowlist = base / data.get("allowlist", "lexicon/allow.txt")
    cfg.blocklist = base / data.get("blocklist", "lexicon/blocklist.txt")
    cfg.skip_paths = list(data.get("skip_paths", cfg.skip_paths))
    cfg.validate_cmd = data.get("validate_cmd")
    if data.get("llm", {}).get("enabled"):
        raise CodeRedactError("本地 LLM 偵測是 M3 的功能，M1 尚未實作；請把 [llm] enabled 設成 false")
    return cfg


# ---------------------------------------------------------------------------
# discovery


def discover(root: Path, skip: list[str], exclude: list[Path]) -> tuple[list[tuple[Path, str]], list[str]]:
    """Return (supported files, unsupported relative paths)."""
    root = root.resolve()
    excl = [p.resolve() for p in exclude]
    if root.is_file():
        rel = root.name
        return ([(root, rel)], []) if language_for(root) else ([], [rel])
    supported, unsupported = [], []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(root).parts
        if any(part in skip for part in rel_parts):
            continue
        rp = path.resolve()
        if any(rp == e or e in rp.parents for e in excl):
            continue
        rel = "/".join(rel_parts)
        (supported if language_for(path) else unsupported).append((path, rel) if language_for(path) else rel)
    return supported, unsupported


# ---------------------------------------------------------------------------
# analysis


@dataclass
class FileAnalysis:
    sf: SourceFile
    cands: list[Candidate]
    results: list[NodeResult]


@dataclass
class Analysis:
    files: list[FileAnalysis] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)  # (rel, reason)
    warnings: list[str] = field(default_factory=list)
    excluded: int = 0


def analyze(root: Path, cfg: Config, exclude: list[Path] | None = None) -> Analysis:
    missing = [p for p in cfg.lexicon if not p.exists()]
    if missing:
        names = "、".join(str(p) for p in missing)
        raise CodeRedactError(f"找不到詞庫：{names}（可以從 lexicon/*.example.txt 複製一份開始）")
    lex = Lexicon.load(cfg.lexicon, cfg.allowlist)
    block = Lexicon.blocklist(cfg.blocklist)
    an = Analysis()
    an.warnings.extend(lex.warnings)
    an.warnings.extend(w for w in block.warnings if not w.startswith("builtin"))
    if lex.size == 0:
        an.warnings.append("詞庫是空的，不會偵測到任何內容")
    supported, an.unsupported = discover(root, cfg.skip_paths, exclude or [])
    blocked: list[str] = []
    for path, rel in supported:
        try:
            sf = load_source(path, rel)
        except UnsupportedFile as exc:
            an.failed.append((rel, str(exc)))
            continue
        tree = parse(sf)
        cands, idents = extract(sf, tree)
        results = []
        for c in cands:
            r = detect_node(c, sf.text, lex, block)
            if r.blocked:
                blocked.append(f"{rel}:{c.line}（{c.kind}）")
            an.excluded += r.excluded
            if r.hits or r.uncertain or r.mixed:
                results.append(r)
        for ident in blocked_identifiers(idents, sf.text, block):
            blocked.append(f"{rel}:{ident.line}（identifier）")
        an.files.append(FileAnalysis(sf, cands, results))
    if blocked:
        raise BlockedError(blocked)
    return an


# ---------------------------------------------------------------------------
# scan


def detections(an: Analysis, level: str) -> dict:
    nodes = []
    for fa in sorted(an.files, key=lambda f: f.sf.rel):
        sf = fa.sf
        for r in fa.results:
            c = r.cand
            if r.uncertain and not r.hits:
                action = "uncertain"
            elif c.kind == "string" and level == "L1":
                action = "not_in_level"
            elif c.skip:
                action = f"skip:{c.skip}"
            elif c.kind == "string" and c.high_entropy:
                action = "skip:high_entropy"
            elif c.kind == "string" and r.mixed:
                action = "skip:pattern_mixed"
            else:
                action = "replace"
            nodes.append(
                {
                    "id": c.id,
                    "file": c.file,
                    "kind": c.kind,
                    "context": c.context,
                    "byte_start": c.byte_start,
                    "byte_end": c.byte_end,
                    "level": r.level or "explicit",
                    "source": "lexicon",
                    "action": action,
                    "hits": [[sf.orig_byte(h.start), sf.orig_byte(h.end)] for h in r.hits + r.uncertain],
                }
            )
    nodes.sort(key=lambda n: (n["file"], n["byte_start"], n["byte_end"], n["kind"]))
    return {"version": 2, "level": level, "nodes": nodes}


def dump_json(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"


# ---------------------------------------------------------------------------
# redact


@dataclass
class RedactResult:
    level: str
    outputs: dict[str, bytes]
    mapping: dict
    plan: Plan
    analysis: Analysis
    downgraded_from: str | None = None
    validation_errors: list[str] = field(default_factory=list)


def _redact_at(an: Analysis, cfg: Config, level: str, keep_length: bool) -> tuple[RedactResult, list[str]]:
    texts = {fa.sf.rel: fa.sf.text for fa in an.files}
    langs = {fa.sf.rel: fa.sf.lang for fa in an.files}
    results = {fa.sf.rel: fa.results for fa in an.files}
    p = plan(results, texts, level)
    allocate(p, used_numbers(list(texts.values())), langs, keep_length)
    by_file: dict[str, list] = {}
    for r in p.replacements:
        by_file.setdefault(r.file, []).append(r)
    outputs: dict[str, bytes] = {}
    files: dict[str, dict] = {}
    occurrences: list[dict] = []
    errors: list[str] = []
    for fa in an.files:
        sf = fa.sf
        reps = by_file.get(sf.rel, [])
        out_bytes, out_text, occs = apply(sf, reps)
        if reps:
            errors.extend(check_file(sf, fa.cands, out_bytes, out_text, occs, p.entries))
            cmd = cfg.validate_cmd
            if isinstance(cmd, dict):
                cmd = cmd.get(Path(sf.rel).suffix) or cmd.get(sf.lang)
            if cmd:
                err = run_validate_cmd(cmd, sf.rel, out_bytes)
                if err:
                    errors.append(err)
        outputs[sf.rel] = out_bytes
        occurrences.extend(occs)
        files[sf.rel] = {
            "source": sf.rel,
            "lang": sf.lang,
            "encoding": sf.encoding,
            "bom": bool(sf.bom),
            "source_sha256": mp.sha256(sf.raw),
            "output_sha256": mp.sha256(out_bytes),
        }
    m = mp.build(level, files, p.entries, occurrences)
    return RedactResult(level, outputs, m, p, an), errors


def redact(root: Path, cfg: Config, level: str, keep_length: bool, exclude: list[Path] | None = None) -> RedactResult:
    if level == "L3":
        raise CodeRedactError("L3（識別字、URL、檔名）是 M2 的功能，M1 尚未實作；請用 L1 或 L2")
    if level not in LEVELS:
        raise CodeRedactError(f"不認得的等級 {level}")
    an = analyze(root, cfg, exclude)
    res, errors = _redact_at(an, cfg, level, keep_length)
    if errors and level == "L2":
        res2, errors2 = _redact_at(an, cfg, "L1", keep_length)
        if errors2:
            raise ValidationFailed(errors + errors2)
        res2.downgraded_from = "L2"
        res2.validation_errors = errors
        return res2
    if errors:
        raise ValidationFailed(errors)
    return res


# ---------------------------------------------------------------------------
# PROMPT.md


FENCE_LANG = {"python": "python", "javascript": "javascript", "typescript": "typescript", "tsx": "tsx"}


def preamble_text() -> str:
    return resources.files("coderedact").joinpath("prompts/preamble.md").read_text(encoding="utf-8")


def build_prompt(res: RedactResult, question: str | None) -> str:
    q = question or "（在這裡寫你的問題）"
    head = preamble_text().replace("{{question}}", q).rstrip() + "\n\n---\n\n"
    parts = [head]
    for rel in sorted(res.outputs):
        info = res.mapping["files"][rel]
        body = res.outputs[rel]
        if info["bom"]:
            body = body[3:]
        code = body.decode(info["encoding"])
        fence = "```"
        while fence in code:
            fence += "`"
        parts.append(f"### {rel}\n\n{fence}{FENCE_LANG.get(info['lang'], '')}\n{code.rstrip(chr(10))}\n{fence}\n\n")
    return "".join(parts)
