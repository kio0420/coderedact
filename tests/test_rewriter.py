from coderedact.detector import detect_node
from coderedact.rewriter import allocate, apply, plan, used_numbers

from conftest import candidates


def redact_text(src, lex, block, lang="python", level="L2", keep_length=False):
    sf, cands, _ = candidates(src, lang)
    results = [r for r in (detect_node(c, sf.text, lex, block) for c in cands) if r.hits or r.uncertain or r.mixed]
    p = plan({sf.rel: results}, {sf.rel: sf.text}, level)
    allocate(p, used_numbers([sf.text]), {sf.rel: lang}, keep_length)
    out_bytes, out_text, occs = apply(sf, p.replacements)
    return out_text, p, occs


def test_escapes_and_format_specifiers_preserved(lex, block):
    out, _, _ = redact_text('x = "%s banana\\n{name} %d"\n', lex, block)
    assert out == 'x = "%s [TEXT_001]\\n{name} %d"\n'


def test_variants_get_suffixes(lex, block):
    out, p, _ = redact_text('a = "Banana"\nb = "banana"\nc = "ｂａｎａｎａ"\nd = "plum"\n', lex, block)
    assert out == 'a = "[TEXT_001_V1]"\nb = "[TEXT_001_V2]"\nc = "[TEXT_001_V3]"\nd = "[TEXT_002]"\n'
    assert p.entries["TEXT_001"]["variants"] == {"V1": "Banana", "V2": "banana", "V3": "ｂａｎａｎａ"}


def test_pattern_context_uses_rx_form(lex, block):
    out, _, _ = redact_text('import re\nre.compile(r"^banana\\d+$")\n', lex, block)
    assert 'r"^RX_TEXT_001\\d+$"' in out


def test_existing_placeholder_numbers_are_skipped(lex, block):
    out, _, _ = redact_text('a = "TEXT_001 old"\nb = "banana"\n', lex, block)
    assert 'b = "[TEXT_002]"' in out


def test_comment_keeps_symbols_and_line_count(lex, block):
    out, _, _ = redact_text("/*\n * banana\n * two\n */\nlet x = 1;\n", lex, block, lang="javascript")
    assert out.startswith("/*\n [REDACTED_COMMENT_001]\n\n */\n")
    assert out.count("\n") == 5


def test_l1_only_comments(lex, block):
    out, p, _ = redact_text('# banana\nx = "banana"\n', lex, block, level="L1")
    assert out == '# [REDACTED_COMMENT_001]\nx = "banana"\n'
    assert [s.reason for s in p.skipped] == ["not_in_level"]


def test_keep_length_python_code_points(lex, block):
    out, p, occs = redact_text('a = "banana"\nb = "really big banana bunch"\n', lex, block, keep_length=True)
    assert 'a = "xxxxxx"' in out  # shorter than the placeholder: x only
    assert 'b = "[TEXT_002]xxxxxxxxxxxxx"' in out  # 23 chars total
    assert occs[0]["fill_only"] is True and "fill_only" not in occs[1]


def test_keep_length_js_counts_utf16(lex, block):
    # "😀 banana" is not a hit as a whole; the hit is "banana" (6 units)
    out, _, _ = redact_text('const s = "😀banana";\n', lex, block, lang="javascript", keep_length=True)
    assert out == 'const s = "😀xxxxxx";\n'


def test_occurrence_positions_are_output_bytes(lex, block):
    out, _, occs = redact_text('a = "香蕉 banana"\n', lex, block)
    data = out.encode("utf-8")
    for o in occs:
        assert data[o["out_start"]:o["out_end"]].decode() == o["written"]
