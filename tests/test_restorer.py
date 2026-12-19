from coderedact.restorer import restore_positions, restore_text

MAPPING = {
    "version": 2,
    "files": {},
    "entries": {
        "TEXT_001": {"kind": "string", "key": "banana", "variants": {"V1": "Banana", "V2": "banana"}},
        "TEXT_002": {"kind": "string", "key": "plum", "variants": {"V1": "plum"}},
        "REDACTED_COMMENT_001": {"kind": "comment", "key": "c", "variants": {"V1": "a comment"}},
    },
    "occurrences": [],
    "renames": [],
}


def test_text_mode_forms():
    text = "[TEXT_001_V2] / RX_TEXT_001_V1 / [TEXT_002] / RX_TEXT_002 / [REDACTED_COMMENT_001]"
    out, rep = restore_text(text, MAPPING)
    assert out == "banana / Banana / plum / plum / a comment"
    assert rep.restored == 5 and not rep.uncertain and not rep.unknown


def test_text_mode_missing_variant_uses_v1_and_reports():
    out, rep = restore_text("[TEXT_001]", MAPPING)
    assert out == "Banana" and rep.uncertain == ["[TEXT_001]"]


def test_text_mode_unknown_and_lookalikes():
    out, rep = restore_text("[TEXT_099] MY_TEXT_002 TEXT_002", MAPPING)
    assert out == "[TEXT_099] MY_TEXT_002 plum"
    assert rep.unknown == ["[TEXT_099]"]


def test_text_mode_trailing_digits():
    out, _ = restore_text("RX_TEXT_0022", MAPPING)
    assert out == "plum2"


def test_position_mode_is_exact():
    data = b'x = "[TEXT_001_V2]"\n'
    occs = [{"file": "x.py", "out_start": 5, "out_end": 18, "code": "TEXT_001", "variant": "V2", "written": "[TEXT_001_V2]"}]
    assert restore_positions(data, occs, MAPPING["entries"], "utf-8") == b'x = "banana"\n'
