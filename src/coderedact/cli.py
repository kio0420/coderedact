"""coderedact CLI: scan / redact / restore / check."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import typer

from . import mapping as mp
from .parser import load_source, parse, extract, UnsupportedFile
from .pipeline import (
    BlockedError,
    CodeRedactError,
    ValidationFailed,
    analyze,
    build_prompt,
    detections,
    dump_json,
    load_config,
    redact as run_redact,
)
from .report import redact_report, scan_report
from .restorer import RestoreError, fill_only_count, restore_bytes
from .validator import check_file

app = typer.Typer(add_completion=False, no_args_is_help=True, help="把程式碼裡的敏感文字換成佔位符，問完 AI 再還原。")


def _err(msg: str) -> None:
    typer.echo(msg, err=True)


def _fail(exc: CodeRedactError) -> None:
    if isinstance(exc, BlockedError):
        _err("命中 blocklist（涉及未成年人的內容），已中止，沒有寫出任何檔案。")
        for loc in exc.locations:
            _err(f"  {loc}")
    elif isinstance(exc, ValidationFailed):
        _err("驗證沒通過，已中止，沒有寫出任何檔案：")
        for e in exc.errors:
            _err(f"  {e}")
    else:
        _err(f"錯誤：{exc}")
    raise typer.Exit(exc.exit_code)


def _inside(child: Path, parent: Path) -> bool:
    c, p = child.resolve(), parent.resolve()
    return c == p or p in c.parents


LevelOpt = typer.Option(None, "--level", help="L1 註解／L2 +字串（L3 是 M2）")
ConfigOpt = typer.Option(None, "--config", help="設定檔 redact.toml")


@app.command()
def scan(
    path: Path = typer.Argument(..., exists=True, help="檔案或資料夾"),
    output: Path = typer.Option(Path("detections.json"), "-o", "--output", help="偵測結果"),
    report: Path = typer.Option(Path("report.md"), "--report"),
    level: Optional[str] = LevelOpt,
    config: Optional[Path] = ConfigOpt,
    llm: bool = typer.Option(False, "--llm", help="本地 LLM 偵測（M3）"),
):
    """只偵測，輸出 detections.json 與報告，不改檔。"""
    if llm:
        _fail(CodeRedactError("--llm 是 M3 的功能，M1 尚未實作"))
    try:
        cfg = load_config(config, Path.cwd())
        lv = (level or cfg.level).upper()
        an = analyze(path, cfg, exclude=[output, report])
    except CodeRedactError as exc:
        _fail(exc)
    det = detections(an, lv)
    output.write_text(dump_json(det), encoding="utf-8")
    report.write_text(scan_report(an, det), encoding="utf-8")
    typer.echo(f"偵測到 {len(det['nodes'])} 個節點，結果寫在 {output}，報告在 {report}")


@app.command()
def redact(
    path: Path = typer.Argument(..., exists=True, help="檔案或資料夾"),
    output: Path = typer.Option(Path("output"), "-o", "--output", help="替換後的程式碼與 PROMPT.md"),
    mapping_path: Path = typer.Option(Path("mapping.json"), "-m", "--mapping", help="對照表（含原文，不要送出）"),
    report: Path = typer.Option(Path("report.md"), "--report"),
    level: Optional[str] = LevelOpt,
    keep_length: Optional[bool] = typer.Option(None, "--keep-length/--no-keep-length", help="字串保持原長度"),
    config: Optional[Path] = ConfigOpt,
    question: Optional[str] = typer.Option(None, "--question", "-q", help="寫進 PROMPT.md 的問題"),
    dry_run: bool = typer.Option(False, "--dry-run", help="跑完全部檢查但不寫檔"),
    llm: bool = typer.Option(False, "--llm", help="本地 LLM 偵測（M3）"),
):
    """偵測、替換、驗證，輸出替換後的程式碼、mapping.json、PROMPT.md。"""
    if llm:
        _fail(CodeRedactError("--llm 是 M3 的功能，M1 尚未實作"))
    if _inside(mapping_path, output) or _inside(report, output):
        _fail(CodeRedactError("mapping.json 和報告不能放在輸出資料夾裡，輸出資料夾是要拿去送出的"))
    if output.resolve() == path.resolve():
        _fail(CodeRedactError("輸出資料夾不能和輸入相同"))
    try:
        cfg = load_config(config, Path.cwd())
        lv = (level or cfg.level).upper()
        kl = cfg.keep_length if keep_length is None else keep_length
        res = run_redact(path, cfg, lv, kl, exclude=[output])
    except CodeRedactError as exc:
        _fail(exc)
    n = len(res.mapping["occurrences"])
    if dry_run:
        typer.echo(f"[dry-run] 會替換 {n} 處，驗證通過，沒有寫出任何檔案")
        return
    for rel, data in res.outputs.items():
        dest = output / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    (output / "PROMPT.md").write_text(build_prompt(res, question), encoding="utf-8")
    mp.save(res.mapping, mapping_path)
    report.write_text(redact_report(res), encoding="utf-8")
    if res.downgraded_from:
        _err(f"注意：{res.downgraded_from} 驗證沒通過，已降級成 {res.level}，字串沒有替換，細節在 {report}")
    typer.echo(f"替換了 {n} 處，輸出在 {output}/（含 PROMPT.md），對照表 {mapping_path}，報告 {report}")


@app.command()
def restore(
    path: Path = typer.Argument(..., exists=True, help="redact 的輸出（檔案或資料夾），或 AI 的回覆"),
    mapping_path: Path = typer.Option(Path("mapping.json"), "-m", "--mapping"),
    output: Optional[Path] = typer.Option(None, "-o", "--output", help="檔案預設印到畫面，資料夾預設 restored/"),
):
    """把佔位符換回原文。輸入是 redact 輸出且雜湊相符時，用位置模式還原成和原檔相同。"""
    try:
        m = mp.load(mapping_path)
    except (OSError, ValueError) as exc:
        _fail(CodeRedactError(f"讀不到對照表：{exc}"))
    jobs: list[tuple[Path, str]] = []
    if path.is_dir():
        for p in sorted(path.rglob("*")):
            if p.is_file():
                jobs.append((p, p.relative_to(path).as_posix()))
        out_dir = output or Path("restored")
    else:
        jobs.append((path, path.name))
        out_dir = None
    uncertain = unknown = 0
    for p, rel in jobs:
        try:
            data, mode, source, rep = restore_bytes(p.read_bytes(), m, rel)
        except RestoreError as exc:
            _fail(CodeRedactError(str(exc)))
        target_rel = source or rel
        if rep is not None:
            uncertain += len(rep.uncertain)
            unknown += len(rep.unknown)
        if out_dir is None:
            if output is None:
                sys.stdout.buffer.write(data)
                sys.stdout.flush()
            else:
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(data)
        else:
            dest = out_dir / target_rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        label = "位置模式（和原檔相同）" if mode == "position" else "文字模式"
        _err(f"{rel}：{label}")
    if uncertain:
        _err(f"有 {uncertain} 個佔位符沒有變體編號或編號不存在，已用 V1 還原（寫法不確定）")
    if unknown:
        _err(f"有 {unknown} 個佔位符在對照表裡找不到，保留原樣")
    fills = fill_only_count(m)
    if fills:
        _err(f"對照表裡有 {fills} 處只填了 x，只能用位置模式還原")
    if out_dir is not None:
        _err(f"還原結果在 {out_dir}/")


@app.command()
def check(
    path: Path = typer.Argument(..., exists=True, help="原始碼（檔案或資料夾）"),
    output: Path = typer.Option(Path("output"), "-o", "--output", help="redact 的輸出"),
    mapping_path: Path = typer.Option(Path("mapping.json"), "-m", "--mapping"),
):
    """只跑驗證器，比對原始碼與替換後的程式碼。"""
    try:
        m = mp.load(mapping_path)
    except (OSError, ValueError) as exc:
        _fail(CodeRedactError(f"讀不到對照表：{exc}"))
    root = path.resolve()
    errors: list[str] = []
    for rel, info in m["files"].items():
        src = root if root.is_file() else root / info["source"]
        out = output / rel
        if not out.exists() or not src.exists():
            errors.append(f"{rel}：找不到原始碼或輸出檔")
            continue
        try:
            sf = load_source(src, info["source"])
        except UnsupportedFile as exc:
            errors.append(f"{rel}：{exc}")
            continue
        if mp.sha256(sf.raw) != info["source_sha256"]:
            errors.append(f"{rel}：原始碼在 redact 之後改過")
            continue
        out_bytes = out.read_bytes()
        if mp.sha256(out_bytes) != info["output_sha256"]:
            errors.append(f"{rel}：輸出檔在 redact 之後改過")
            continue
        body = out_bytes[3:] if info["bom"] else out_bytes
        cands, _ = extract(sf, parse(sf))
        errors.extend(check_file(sf, cands, out_bytes, body.decode(info["encoding"]), mp.occurrences_for(m, rel), m["entries"]))
    if errors:
        _err("驗證沒通過：")
        for e in errors:
            _err(f"  {e}")
        raise typer.Exit(2)
    typer.echo(f"{len(m['files'])} 個檔案全部通過驗證")


@app.command()
def serve(
    port: int = typer.Option(8765, "--port", help="本機的埠號；0 表示隨機"),
    no_browser: bool = typer.Option(False, "--no-browser", help="不要自動開瀏覽器"),
    config: Optional[Path] = ConfigOpt,
):
    """開一個只在這台電腦上能用的網頁介面。"""
    from .web import serve as run_serve

    try:
        cfg = load_config(config, Path.cwd())
    except CodeRedactError as exc:
        _fail(exc)
    try:
        run_serve(cfg, port, not no_browser)
    except OSError as exc:
        _fail(CodeRedactError(f"無法在埠 {port} 啟動（{exc}）；可以用 --port 換一個"))


def main() -> None:
    app()


if __name__ == "__main__":
    main()
