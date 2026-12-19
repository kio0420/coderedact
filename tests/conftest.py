from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from coderedact.detector import Lexicon
from coderedact.parser import SourceFile, extract, parse

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    """A copy of the fixtures (fake lexicon + sample project) as cwd."""
    for item in FIXTURES.iterdir():
        dest = tmp_path / item.name
        if item.is_dir():
            shutil.copytree(item, dest)
        else:
            shutil.copy(item, dest)
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def lex():
    d = FIXTURES / "lexicon"
    return Lexicon.load([d / "en.txt", d / "zh.txt"], d / "allow.txt")


@pytest.fixture
def block():
    return Lexicon.blocklist(FIXTURES / "lexicon" / "blocklist.txt")


def make_sf(text: str, lang: str = "python", rel: str = "x.py") -> SourceFile:
    return SourceFile(rel=rel, lang=lang, raw=text.encode("utf-8"), encoding="utf-8", bom=b"", text=text)


def candidates(text: str, lang: str = "python"):
    rel = {"python": "x.py", "javascript": "x.js", "typescript": "x.ts"}[lang]
    sf = make_sf(text, lang, rel)
    cands, idents = extract(sf, parse(sf))
    return sf, cands, idents
