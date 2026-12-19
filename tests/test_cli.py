"""End-to-end tests over the fixtures: the M1 acceptance list."""

import json
import os
from pathlib import Path

from typer.testing import CliRunner

from coderedact.cli import app
from coderedact.parser import extract, has_error, load_source, parse, type_sequence

runner = CliRunner()


def run(*args):
    return runner.invoke(app, [str(a) for a in args])


def files_under(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def round_trip(workdir, *extra):
    r = run("redact", "project", "-o", "output", *extra)
    assert r.exit_code == 0, r.output
    r = run("restore", "output", "-m", "mapping.json", "-o", "restored")
    assert r.exit_code == 0, r.output
    orig = files_under(workdir / "project")
    back = files_under(workdir / "restored")
    back.pop("PROMPT.md")
    return orig, back


def test_redact_restore_byte_identical(workdir):
    orig, back = round_trip(workdir)
    assert orig == back


def test_redact_restore_keep_length(workdir):
    orig, back = round_trip(workdir, "--keep-length")
    assert orig == back
    m = json.loads((workdir / "mapping.json").read_text(encoding="utf-8"))
    assert any(o.get("fill_only") for o in m["occurrences"])


def test_outputs_parse_with_same_ast(workdir):
    assert run("redact", "project", "-o", "output").exit_code == 0
    for rel in ["py/gallery.py", "js/app.js", "js/types.ts"]:
        a = load_source(workdir / "project" / rel, rel)
        b = load_source(workdir / "output" / rel, rel)
        ta, tb = parse(a), parse(b)
        assert not has_error(tb.root_node)
        assert type_sequence(ta.root_node) == type_sequence(tb.root_node)


def test_expected_replacements(workdir):
    assert run("redact", "project", "-o", "output").exit_code == 0
    py = (workdir / "output/py/gallery.py").read_text(encoding="utf-8")
    js = (workdir / "output/js/app.js").read_text(encoding="utf-8")
    # case / fullwidth variants of one fake word share one code
    assert 'TITLE = "[TEXT_002_V2] split"' in py
    assert 'LOWER = "[TEXT_002_V1]"' in py
    assert 'FULL = "[TEXT_002_V3]"' in py
    # TEXT_001 already appeared in the source, so it is not used
    assert "[TEXT_001" not in py and "[TEXT_001" not in js
    # regex literal and re.compile use the RX form
    assert 'r"\\bRX_TEXT_002_V1+\\d"' in py
    assert "/\\bRX_TEXT_002_V1+/gi" in js
    # "ban" is in the lexicon, "banner" must not be hit
    assert 'BANNER = "show the banner"' in py
    # Chinese: 香蕉 hit, 香蕉船 excluded by allow.txt
    assert 'ZH = "[TEXT_003]很好吃"' in py and 'ZH_OK = "香蕉船很好吃"' in py
    assert 'const zh = "[TEXT_003]皮"' in js and 'const ok = "香蕉船"' in js
    # unreplaceable: import path, object key, regex split by syntax
    assert '"./banana-helper.js"' in js and '{ "banana": 1' in js and "/ban(ana)?/" in js
    # the uncertain word is left alone
    assert 'MAYBE = "cherry"' in py


def test_scan_is_deterministic(workdir):
    assert run("scan", "project", "-o", "d1.json", "--report", "r1.md").exit_code == 0
    assert run("scan", "project", "-o", "d2.json", "--report", "r2.md").exit_code == 0
    d1, d2 = (workdir / "d1.json").read_bytes(), (workdir / "d2.json").read_bytes()
    assert d1 == d2
    det = json.loads(d1)
    assert det["version"] == 2 and det["nodes"]
    assert all(n["id"].startswith("n_") for n in det["nodes"])


def test_blocklist_aborts_without_output(workdir):
    (workdir / "project/py/extra.py").write_text('# notes\nx = "kumquat"\n', encoding="utf-8")
    r = run("redact", "project", "-o", "output")
    assert r.exit_code == 3
    assert "blocklist" in r.output
    assert "kumquat" not in r.output  # the hit itself is not echoed
    assert not (workdir / "output").exists()
    assert not (workdir / "mapping.json").exists()
    r = run("scan", "project", "-o", "det.json")
    assert r.exit_code == 3 and not (workdir / "det.json").exists()


def test_blocklist_in_identifier_aborts(workdir):
    (workdir / "project/py/extra.py").write_text("kumquatCount = 1\n", encoding="utf-8")
    assert run("redact", "project", "-o", "output").exit_code == 3


def test_prompt_md(workdir):
    r = run("redact", "project", "-o", "output", "-q", "這段邏輯有 bug 嗎？")
    assert r.exit_code == 0
    prompt = (workdir / "output/PROMPT.md").read_text(encoding="utf-8")
    assert prompt.startswith("以下程式碼已經過去識別化處理")
    assert "我的問題：這段邏輯有 bug 嗎？" in prompt
    assert "### py/gallery.py" in prompt and "```python" in prompt
    assert not (workdir / "output/mapping.json").exists()


def test_mapping_inside_output_is_refused(workdir):
    r = run("redact", "project", "-o", "output", "-m", "output/mapping.json")
    assert r.exit_code == 1
    assert not (workdir / "output").exists()


def test_mapping_is_private(workdir):
    assert run("redact", "project", "-o", "output").exit_code == 0
    if os.name == "posix":
        assert (workdir / "mapping.json").stat().st_mode & 0o077 == 0


def test_dry_run_writes_nothing(workdir):
    r = run("redact", "project", "-o", "output", "--dry-run")
    assert r.exit_code == 0 and "dry-run" in r.output
    assert not (workdir / "output").exists() and not (workdir / "mapping.json").exists()


def test_l3_and_llm_not_in_m1(workdir):
    assert run("redact", "project", "-o", "output", "--level", "L3").exit_code == 1
    assert run("scan", "project", "--llm").exit_code == 1


def test_check_command(workdir):
    assert run("redact", "project", "-o", "output").exit_code == 0
    r = run("check", "project", "-o", "output", "-m", "mapping.json")
    assert r.exit_code == 0, r.output
    p = workdir / "output/py/gallery.py"
    p.write_bytes(p.read_bytes().replace(b"RX_TEXT_002_V1+", b"[TEXT_002_V1]+", 1))
    assert run("check", "project", "-o", "output", "-m", "mapping.json").exit_code == 2


def test_restore_ai_reply_text_mode(workdir):
    assert run("redact", "project", "-o", "output").exit_code == 0
    reply = workdir / "reply.md"
    reply.write_text("When name is [TEXT_002_V1] it returns RX_TEXT_002_V1; see [TEXT_002].", encoding="utf-8")
    r = run("restore", reply, "-m", "mapping.json", "-o", "reply.restored.md")
    assert r.exit_code == 0
    text = (workdir / "reply.restored.md").read_text(encoding="utf-8")
    assert text == "When name is banana it returns banana; see banana."
    assert "寫法不確定" in r.output


def test_restore_edited_file_falls_back_to_text_mode(workdir):
    assert run("redact", "project", "-o", "output").exit_code == 0
    p = workdir / "output/js/types.ts"
    p.write_text(p.read_text(encoding="utf-8") + "// edited by AI\n", encoding="utf-8")
    r = run("restore", "output", "-m", "mapping.json", "-o", "restored")
    assert r.exit_code == 0
    assert "js/types.ts：文字模式" in r.output
    restored = (workdir / "restored/js/types.ts").read_text(encoding="utf-8")
    assert 'type Fruit = "banana"' in restored and restored.endswith("// edited by AI\n")


def test_encodings_bom_crlf_round_trip(workdir):
    proj = workdir / "project"
    (proj / "py/bom.py").write_bytes(b"\xef\xbb\xbf# banana\r\nx = 'Banana'\r\n")
    (proj / "js/crlf.js").write_bytes(b"/*\r\n * banana\r\n */\r\nconst a = 'banana';\r\n")
    big5 = "# 這是 banana 的說明，香蕉\nname = '香蕉皮'\n".encode("cp950")
    (proj / "py/big5.py").write_bytes(big5)
    orig, back = round_trip(workdir)
    assert orig == back
    m = json.loads((workdir / "mapping.json").read_text(encoding="utf-8"))
    assert m["files"]["py/bom.py"]["bom"] is True
    out = (workdir / "output/js/crlf.js").read_bytes()
    assert out.count(b"\r\n") == 4


def test_unsupported_files_are_not_copied(workdir):
    (workdir / "project/notes.md").write_text("banana notes", encoding="utf-8")
    assert run("redact", "project", "-o", "output").exit_code == 0
    assert not (workdir / "output/notes.md").exists()
    assert "notes.md" in (workdir / "report.md").read_text(encoding="utf-8")
