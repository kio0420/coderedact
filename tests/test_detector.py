from coderedact.detector import Lexicon, detect_node

from conftest import candidates


def keys(lex, text):
    hits, _ = lex.find(text)
    return [(text[h.start:h.end], h.key) for h in hits]


def test_whole_token_only(lex):
    # lexicon has "ban": banner must not match
    assert keys(lex, "show the banner") == []
    assert keys(lex, "a ban list") == [("ban", "ban")]
    assert keys(lex, "showBananaGallery") == [("Banana", "banana")]


def test_case_and_fullwidth_share_a_key(lex):
    got = keys(lex, "Banana banana ｂａｎａｎａ BANANA")
    assert [k for _, k in got] == ["banana"] * 4


def test_phrase_longest_match(lex):
    assert keys(lex, "a big banana here") == [("big banana", "big banana")]
    assert keys(lex, "BigBanana") == [("BigBanana", "big banana")]
    assert keys(lex, "big, banana") == [("banana", "banana")]  # punctuation breaks a phrase


def test_chinese_substring_with_allow(lex):
    hits, excluded = lex.find("香蕉皮和香蕉船")
    assert [("香蕉皮和香蕉船"[h.start:h.end]) for h in hits] == ["香蕉"]
    assert hits[0].start == 0
    assert excluded == 1


def test_levels(lex):
    hits, _ = lex.find("plum cherry")
    assert [(h.key, h.level) for h in hits] == [("plum", "suggestive"), ("cherry", "uncertain")]


def test_single_cjk_char_warns():
    lx = Lexicon([("蕉", "explicit", "t:1")])
    assert any("一個字" in w for w in lx.warnings)


def test_builtin_blocklist_is_always_loaded():
    assert Lexicon.blocklist(None).size > 10


def test_blocklist_hit_in_string(lex, block):
    sf, cands, _ = candidates('x = "kumquat pie"\n')
    res = detect_node(cands[0], sf.text, lex, block)
    assert res.blocked


def test_blocklist_ignores_allow(block):
    # the user blocklist has no allow exceptions even if allow.txt would match
    assert block.find("kumquat")[0]


def test_pattern_mixed_detected(lex, block):
    sf, cands, _ = candidates('import re\nre.compile(r"ban(ana)?")\n')
    res = detect_node(cands[0], sf.text, lex, block)
    assert res.mixed
