from coderedact.parser import node_id

from conftest import candidates


def strings(cands):
    return [c for c in cands if c.kind == "string"]


def test_python_string_pieces_exclude_quotes_prefix_and_escapes():
    sf, cands, _ = candidates('x = f"hi {name}\\tbanana %s"\n')
    c = strings(cands)[0]
    pieces = [sf.text[a:b] for a, b in c.pieces]
    assert pieces == ["hi ", "banana "]  # interpolation, \t and %s are not pieces


def test_python_pattern_contexts():
    src = (
        "import re\nimport re as R\nfrom re import sub\nimport glob\n"
        're.compile("a")\nR.search("b")\nsub("c", "d", s)\nglob.glob("e")\n'
        'p.rglob("f")\nx = "plain"\ny = "has.dot"\n'
    )
    sf, cands, _ = candidates(src)
    ctx = {sf.text[c.start:c.end]: c.context for c in strings(cands)}
    assert ctx['"a"'] == ctx['"b"'] == ctx['"c"'] == ctx['"e"'] == ctx['"f"'] == "pattern"
    assert ctx['"d"'] == "plain"  # replacement string, not the pattern
    assert ctx['"plain"'] == "plain"
    assert ctx['"has.dot"'] == "pattern"  # heuristic: contains a metacharacter


def test_js_pattern_contexts():
    src = 'const a = /x+/; new RegExp("y"); RegExp("z"); s.match("w"); f("v");\n'
    sf, cands, _ = candidates(src, "javascript")
    ctx = {sf.text[c.start:c.end]: c.context for c in strings(cands)}
    assert ctx["/x+/"] == ctx['"y"'] == ctx['"z"'] == ctx['"w"'] == "pattern"
    assert ctx['"v"'] == "plain"


def test_cooked_regex_escape_keeps_following_char():
    sf, cands, _ = candidates('import re\nre.compile("\\\\bbanana")\n')
    c = strings(cands)[0]
    assert [sf.text[a:b] for a, b in c.pieces] == ["banana"]
    assert c.meta == ["\\\\b"]


def test_skip_reasons():
    src = 'import x from "./p";\nconst o = {"k": 1}; o["z"]; require("q");\n'
    sf, cands, _ = candidates(src, "javascript")
    reasons = {sf.text[c.start:c.end]: c.skip for c in strings(cands)}
    assert reasons == {'"./p"': "import_path", '"k"': "serialization_key", '"z"': "attribute_access", '"q"': "import_path"}


def test_comment_bodies():
    sf, cands, _ = candidates("// line\n/** doc\n * more\n */\n/* b */\n", "javascript")
    bodies = [sf.text[c.pieces[0][0]:c.pieces[0][1]] for c in cands]
    assert bodies == ["line", "doc\n * more", "b"]


def test_ids_are_stable_and_positional():
    sf1, c1, _ = candidates('x = "a"\n# c\n')
    sf2, c2, _ = candidates('x = "a"\n# c\n')
    assert [c.id for c in c1] == [c.id for c in c2]
    assert c1[0].id == node_id("x.py", c1[0].kind, c1[0].byte_start, c1[0].byte_end)
    assert c1[0].id.startswith("n_") and len(c1[0].id) == 14


def test_identifiers_collected():
    _, _, idents = candidates("def showBanana(): pass\n")
    assert idents
