from coderedact.detector import detect_node
from coderedact.rewriter import allocate, apply, plan, used_numbers
from coderedact.validator import check_file

from conftest import candidates


def build(src, lex, block, lang="python"):
    sf, cands, _ = candidates(src, lang)
    results = [r for r in (detect_node(c, sf.text, lex, block) for c in cands) if r.hits]
    p = plan({sf.rel: results}, {sf.rel: sf.text}, "L2")
    allocate(p, used_numbers([sf.text]), {sf.rel: lang}, False)
    out_bytes, out_text, occs = apply(sf, p.replacements)
    return sf, cands, out_bytes, out_text, occs, p.entries


def test_good_output_passes(lex, block):
    sf, cands, ob, ot, occs, entries = build('import re\n# banana\nre.compile("^banana+$")\n', lex, block)
    assert check_file(sf, cands, ob, ot, occs, entries) == []


def _force_bracket(sf, cands, occs, entries, ot):
    """Counter-example: write [TEXT_001] into the regex instead of RX_TEXT_001."""
    bad = ot.replace("RX_TEXT_001", "[TEXT_001]")
    delta = 0
    fixed = []
    for o in sorted(occs, key=lambda o: o["out_start"]):
        o = dict(o)
        o["out_start"] += delta
        if o["written"].startswith("RX_"):
            o["written"] = o["written"].replace("RX_TEXT_001", "[TEXT_001]")
            delta += 1
        o["out_end"] = o["out_start"] + len(o["written"].encode())
        fixed.append(o)
    return bad, fixed


def test_bracket_placeholder_in_js_regex_fails(lex, block):
    sf, cands, ob, ot, occs, entries = build("const r = /banana+/;\n", lex, block, "javascript")
    bad, fixed = _force_bracket(sf, cands, occs, entries, ot)
    errors = check_file(sf, cands, bad.encode(), bad, fixed, entries)
    assert any("regex 特殊字元" in e for e in errors)


def test_bracket_placeholder_in_re_compile_fails(lex, block):
    sf, cands, ob, ot, occs, entries = build('import re\nre.compile("banana+")\n', lex, block)
    bad, fixed = _force_bracket(sf, cands, occs, entries, ot)
    errors = check_file(sf, cands, bad.encode(), bad, fixed, entries)
    assert any("regex 特殊字元" in e for e in errors)


def test_ast_change_fails(lex, block):
    sf, cands, ob, ot, occs, entries = build('x = "banana"\n', lex, block)
    bad = 'x = "a" + "b"\n'
    errors = check_file(sf, cands, bad.encode(), bad, occs, entries)
    assert any("AST" in e or "語法" in e for e in errors)


def test_restore_self_check_fails_on_wrong_mapping(lex, block):
    sf, cands, ob, ot, occs, entries = build('x = "banana"\n', lex, block)
    entries["TEXT_001"]["variants"]["V1"] = "bananaX"
    errors = check_file(sf, cands, ob, ot, occs, entries)
    assert any("還原自檢" in e for e in errors)
