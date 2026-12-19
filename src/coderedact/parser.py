"""① parser: load source files and extract candidate nodes with tree-sitter.

Positions inside a candidate are *character* offsets into ``SourceFile.text``.
``SourceFile`` converts them to byte offsets of the original file (its own
encoding, BOM included) for detections.json and mapping.json.
"""

from __future__ import annotations

import bisect
import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import tree_sitter as ts
import tree_sitter_language_pack as tslp

LANG_BY_EXT = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
}

# Unescaped regex metacharacters (revision 3).
META = set("[](){}.*+?|^$")

BOM_UTF8 = b"\xef\xbb\xbf"
TW_ENCODINGS = {"big5", "cp950", "big5hkscs"}


class UnsupportedFile(Exception):
    pass


def language_for(path: str | Path) -> str | None:
    return LANG_BY_EXT.get(Path(path).suffix.lower())


@lru_cache(maxsize=None)
def get_parser(lang: str) -> ts.Parser:
    return ts.Parser(tslp.get_language(lang))


@dataclass
class SourceFile:
    rel: str  # posix path relative to the input root
    lang: str
    raw: bytes
    encoding: str  # python codec name, without BOM handling
    bom: bytes
    text: str

    def __post_init__(self) -> None:
        self.utf8 = self.text.encode("utf-8")
        cum = [0]
        total = 0
        for ch in self.text:
            total += len(ch.encode("utf-8"))
            cum.append(total)
        self._cum_utf8 = cum
        if self.encoding == "utf-8":
            self._cum_orig = cum
        else:
            cum_o = [0]
            total = 0
            for ch in self.text:
                total += len(ch.encode(self.encoding))
                cum_o.append(total)
            self._cum_orig = cum_o

    def char_of(self, utf8_byte: int) -> int:
        """tree-sitter byte offset -> character offset."""
        return bisect.bisect_left(self._cum_utf8, utf8_byte)

    def orig_byte(self, char: int) -> int:
        """character offset -> byte offset in the original file."""
        return len(self.bom) + self._cum_orig[char]

    def line_of(self, char: int) -> int:
        return self.text.count("\n", 0, char) + 1


def decode_source(raw: bytes) -> tuple[str, str, bytes]:
    """Return (text, encoding, bom). Raises UnsupportedFile when the bytes
    cannot be decoded and re-encoded without change."""
    if raw.startswith(BOM_UTF8):
        body = raw[len(BOM_UTF8):]
        try:
            return body.decode("utf-8"), "utf-8", BOM_UTF8
        except UnicodeDecodeError as exc:
            raise UnsupportedFile(f"UTF-8 BOM 但內容不是 UTF-8：{exc}") from exc
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise UnsupportedFile("UTF-16 檔案 M1 不支援")
    try:
        return raw.decode("utf-8"), "utf-8", b""
    except UnicodeDecodeError:
        pass
    from charset_normalizer import from_bytes

    results = from_bytes(raw)
    found = [m.encoding for m in results]
    if not found:
        raise UnsupportedFile("無法判斷檔案編碼")
    # Short Big5 text is often guessed as Shift-JIS; when a Traditional
    # Chinese encoding is among the candidates, try cp950 (a Big5 superset) first.
    order = (["cp950"] if any(e in TW_ENCODINGS for e in found) else []) + found
    for enc in order:
        try:
            text = raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
        if text.encode(enc) == raw:
            return text, enc, b""
    raise UnsupportedFile(f"{found[0]} 編碼無法無損往返")


def load_source(path: Path, rel: str) -> SourceFile:
    lang = language_for(path)
    if lang is None:
        raise UnsupportedFile("M1 不支援這種副檔名")
    raw = path.read_bytes()
    text, enc, bom = decode_source(raw)
    return SourceFile(rel=rel, lang=lang, raw=raw, encoding=enc, bom=bom, text=text)


def parse(sf: SourceFile) -> ts.Tree:
    return get_parser(sf.lang).parse(sf.utf8)


def walk(root: ts.Node):
    """Pre-order walk over every node (named and anonymous): (index, node)."""
    idx = 0
    stack = [root]
    while stack:
        node = stack.pop()
        yield idx, node
        idx += 1
        stack.extend(reversed(node.children))


def type_sequence(root: ts.Node) -> list[str]:
    return [n.type for _, n in walk(root)]


def has_error(root: ts.Node) -> bool:
    return any(n.is_error or n.is_missing for _, n in walk(root))


def node_id(file: str, kind: str, byte_start: int, byte_end: int) -> str:
    h = hashlib.sha256(f"{file}\0{kind}\0{byte_start}\0{byte_end}".encode("utf-8"))
    return "n_" + h.hexdigest()[:12]


# ---------------------------------------------------------------------------
# Candidates


@dataclass
class Candidate:
    file: str
    kind: str  # comment | string
    context: str  # plain | pattern
    start: int  # node char range
    end: int
    preorder: int
    line: int
    byte_start: int = 0
    byte_end: int = 0
    # literal runs that may be tokenised and replaced (char offsets)
    pieces: list[tuple[int, int]] = field(default_factory=list)
    # pattern only: escape tokens + unescaped metacharacters, in order
    meta: list[str] = field(default_factory=list)
    # pattern only: literal characters with metacharacters removed, and the
    # char offset of each one (used to find words split by regex syntax)
    joined: str = ""
    joined_map: list[int] = field(default_factory=list)
    raw: bool = False
    skip: str | None = None  # reason this node is never replaced
    semantic: bool = False  # program logic depends on the text
    high_entropy: bool = False

    @property
    def id(self) -> str:
        return node_id(self.file, self.kind, self.byte_start, self.byte_end)


@dataclass
class Identifier:
    start: int
    end: int
    line: int


PRINTF = r"%(?:\([^)]*\))?[-+ #0]*(?:\*|\d+)?(?:\.(?:\*|\d+))?[hlL]?[diouxXeEfFgGcrsab%]"
BRACE_FIELD = r"\{\d*\}|\{[A-Za-z_]\w*(?:\.\w+|\[\w+\])*(?:![rsa])?(?::[^{}]*)?\}"
PROTECTED = re.compile(f"{PRINTF}|{BRACE_FIELD}")

PY_RE_FUNCS = {
    "compile", "search", "match", "fullmatch", "findall", "finditer",
    "sub", "subn", "split",
}
PY_RE_MODULES = {"re", "regex"}
PY_GLOB_MODULES = {"fnmatch", "glob"}
PY_GLOB_METHODS = {"glob", "rglob"}
PY_ATTR_FUNCS = {"getattr", "setattr", "hasattr", "delattr"}
PY_SEMANTIC_METHODS = {
    "startswith", "endswith", "find", "rfind", "index", "rindex", "replace",
    "split", "rsplit", "count", "strip", "lstrip", "rstrip", "removeprefix",
    "removesuffix", "partition", "rpartition",
}
JS_PATTERN_METHODS = {"match", "matchAll", "search"}
JS_SEMANTIC_METHODS = {
    "includes", "startsWith", "endsWith", "indexOf", "lastIndexOf", "replace",
    "replaceAll", "split", "match", "matchAll", "search", "test",
}
JS_EQ_OPS = {"==", "===", "!=", "!=="}

PY_PRAGMA = re.compile(r"^\s*(type:|noqa|pylint:|pyright:|mypy:|pragma|fmt:|isort:|-\*-|vim:|coding[:=])")
JS_PRAGMA = re.compile(
    r"^\s*\*?\s*(eslint|@ts-|istanbul|c8 |prettier-ignore|jshint|global\s|@flow|webpack|@vite|"
    r"#\s*source|@jsx|@license|@preserve)"
)


class _Ctx:
    def __init__(self, sf: SourceFile, root: ts.Node):
        self.sf = sf
        self.root = root
        self.re_aliases: set[str] = set(PY_RE_MODULES)
        self.re_names: set[str] = set()  # from re import compile -> compile
        self.glob_aliases: set[str] = set(PY_GLOB_MODULES)
        self.glob_names: set[str] = set()
        self.force_pattern: set[int] = set()

    def t(self, node: ts.Node) -> str:
        return self.sf.utf8[node.start_byte:node.end_byte].decode("utf-8")

    def c(self, b: int) -> int:
        return self.sf.char_of(b)


def extract(
    sf: SourceFile, tree: ts.Tree, force_pattern: set[int] | None = None
) -> tuple[list[Candidate], list[Identifier]]:
    """force_pattern: pre-order indices of string nodes to lay out as patterns
    (the validator uses it to read the output with the original's contexts)."""
    ctx = _Ctx(sf, tree.root_node)
    ctx.force_pattern = force_pattern or set()
    if sf.lang == "python":
        _collect_py_imports(ctx)
    cands: list[Candidate] = []
    idents: list[Identifier] = []
    for idx, node in walk(tree.root_node):
        if not node.is_named:
            continue
        typ = node.type
        if typ == "comment":
            c = _comment(ctx, node, idx)
            if c:
                cands.append(c)
        elif _is_string_node(sf.lang, node):
            c = _string(ctx, node, idx)
            if c:
                cands.append(c)
        elif node.child_count == 0 and "identifier" in typ:
            idents.append(Identifier(ctx.c(node.start_byte), ctx.c(node.end_byte), node.start_point.row + 1))
    for c in cands:
        c.byte_start = sf.orig_byte(c.start)
        c.byte_end = sf.orig_byte(c.end)
    cands.sort(key=lambda c: (c.byte_start, c.byte_end, c.kind))
    return cands, idents


def _is_string_node(lang: str, node: ts.Node) -> bool:
    if lang == "python":
        return node.type in ("string", "docstring") and any(
            ch.type == "string_start" for ch in node.children
        )
    return node.type in ("string", "template_string", "regex")


# --- comments ---------------------------------------------------------------


def _comment(ctx: _Ctx, node: ts.Node, idx: int) -> Candidate | None:
    text = ctx.t(node)
    s = ctx.c(node.start_byte)
    e = ctx.c(node.end_byte)
    if ctx.sf.lang == "python":
        bs, be = s + 1, e
        pragma = PY_PRAGMA
        if node.start_byte == 0 and text.startswith("#!"):
            return Candidate(ctx.sf.rel, "comment", "plain", s, e, idx, node.start_point.row + 1, skip="pragma")
    elif text.startswith("//"):
        bs, be = s + 2, e
        pragma = JS_PRAGMA
    else:
        lead = 3 if text.startswith("/**") and len(text) > 4 else 2
        bs, be = s + lead, e - 2
        pragma = JS_PRAGMA
    body = ctx.sf.text[bs:be]
    lstrip = len(body) - len(body.lstrip())
    rstrip = len(body) - len(body.rstrip())
    ss, se = bs + lstrip, be - rstrip
    cand = Candidate(ctx.sf.rel, "comment", "plain", s, e, idx, node.start_point.row + 1)
    if se <= ss:
        return None
    cand.pieces = [(ss, se)]
    if pragma.match(body):
        cand.skip = "pragma"
    return cand


# --- strings ----------------------------------------------------------------


def _string(ctx: _Ctx, node: ts.Node, idx: int) -> Candidate | None:
    sf = ctx.sf
    lang = sf.lang
    pieces: list[tuple[int, int]] = []
    interps: list[tuple[int, int]] = []
    escapes: list[tuple[int, int]] = []
    raw = False
    if lang == "python":
        start_tok = next(ch for ch in node.children if ch.type == "string_start")
        end_tok = next((ch for ch in node.children if ch.type == "string_end"), None)
        if end_tok is None:
            return None
        raw = "r" in ctx.t(start_tok).lower()
        cs, ce = ctx.c(start_tok.end_byte), ctx.c(end_tok.start_byte)
        for ch in node.children:
            if ch.type == "string_content":
                pieces.append((ctx.c(ch.start_byte), ctx.c(ch.end_byte)))
                for g in ch.children:
                    if g.type == "escape_sequence" and not raw:
                        escapes.append((ctx.c(g.start_byte), ctx.c(g.end_byte)))
            elif ch.type == "interpolation":
                interps.append((ctx.c(ch.start_byte), ctx.c(ch.end_byte)))
    elif node.type == "regex":
        pat = next((ch for ch in node.children if ch.type == "regex_pattern"), None)
        if pat is None:
            return None
        raw = True
        cs, ce = ctx.c(pat.start_byte), ctx.c(pat.end_byte)
        pieces.append((cs, ce))
    else:
        kids = node.children
        if len(kids) < 2:
            return None
        cs, ce = ctx.c(kids[0].end_byte), ctx.c(kids[-1].start_byte)
        for ch in kids[1:-1]:
            if ch.type == "string_fragment":
                pieces.append((ctx.c(ch.start_byte), ctx.c(ch.end_byte)))
            elif ch.type == "escape_sequence":
                escapes.append((ctx.c(ch.start_byte), ctx.c(ch.end_byte)))
            elif ch.type == "template_substitution":
                interps.append((ctx.c(ch.start_byte), ctx.c(ch.end_byte)))
    if ce <= cs:
        return None

    s, e = ctx.c(node.start_byte), ctx.c(node.end_byte)
    cand = Candidate(sf.rel, "string", "plain", s, e, idx, node.start_point.row + 1, raw=raw)
    explicit_pattern = node.type == "regex" or idx in ctx.force_pattern or _is_pattern_arg(ctx, node)
    _layout(sf.text, cand, cs, ce, pieces, interps, escapes, raw, explicit_pattern)
    # Strings with regex metacharacters may be patterns stored in a variable
    # (revision 3). Docstrings are never patterns.
    heuristic = node.type != "docstring" and not explicit_pattern
    if heuristic and any(ch in META for a, b in cand.pieces for ch in sf.text[a:b]):
        _layout(sf.text, cand, cs, ce, pieces, interps, escapes, raw, True)
    cand.skip = _skip_reason(ctx, node)
    cand.semantic = cand.context == "pattern" or _is_semantic(ctx, node)
    literal = "".join(sf.text[a:b] for a, b in cand.pieces)
    cand.high_entropy = _high_entropy(literal)
    return cand


def _layout(text, cand, cs, ce, pieces, interps, escapes, raw, pattern):
    """Label every content character and derive pieces / meta / joined."""
    n = ce - cs
    lab = ["X"] * n  # X other, L literal, E escape, I interpolation, P protected
    tok = [-1] * n
    for a, b in pieces:
        for p in range(a, b):
            lab[p - cs] = "L"
    tokens: list[list[int]] = []
    if raw:
        p = cs
        while p < ce:
            if lab[p - cs] == "L" and text[p] == "\\":
                q = min(p + 2, ce)
                tokens.append([p, q])
                p = q
            else:
                p += 1
    else:
        tokens = [[a, b] for a, b in sorted(escapes)]
        if pattern:
            # "\\b" in a cooked string is the regex escape \b: keep the
            # character after an escaped backslash with the escape.
            for t in tokens:
                if text[t[0]:t[1]] == "\\\\" and t[1] < ce and lab[t[1] - cs] == "L":
                    t[1] += 1
    for k, (a, b) in enumerate(tokens):
        for p in range(a, b):
            lab[p - cs] = "E"
            tok[p - cs] = k
    for a, b in interps:
        for p in range(a, b):
            lab[p - cs] = "I"
    # protected format specifiers inside literal runs
    for a, b in _runs(lab, cs, "L"):
        for m in PROTECTED.finditer(text, a, b):
            for p in range(m.start(), m.end()):
                lab[p - cs] = "P"

    cand.context = "pattern" if pattern else "plain"
    cand.meta = []
    cand.joined = ""
    cand.joined_map = []
    if pattern:
        last_tok = -1
        jchars = []
        for i in range(n):
            ch = text[cs + i]
            if lab[i] == "I":
                continue
            if lab[i] == "E":
                if tok[i] != last_tok:
                    a, b = tokens[tok[i]]
                    cand.meta.append(text[a:b])
                    last_tok = tok[i]
                continue
            if ch in META:
                cand.meta.append(ch)
                continue
            if lab[i] == "L":
                jchars.append(ch)
                cand.joined_map.append(cs + i)
        cand.joined = "".join(jchars)
        for i in range(n):
            if lab[i] == "L" and text[cs + i] in META:
                lab[i] = "M"
    cand.pieces = _runs(lab, cs, "L")


def _runs(lab, base, want):
    out = []
    i = 0
    n = len(lab)
    while i < n:
        if lab[i] != want:
            i += 1
            continue
        j = i
        while j < n and lab[j] == want:
            j += 1
        out.append((base + i, base + j))
        i = j
    return out


def _high_entropy(s: str) -> bool:
    if s.startswith("data:") and ";base64," in s:
        return True
    if len(s) < 24 or any(ch.isspace() for ch in s):
        return False
    if re.fullmatch(r"[0-9a-fA-F]{32,}", s):
        return True
    if not re.fullmatch(r"[A-Za-z0-9+/=_\-.]+", s):
        return False
    counts = Counter(s)
    ent = -sum(c / len(s) * math.log2(c / len(s)) for c in counts.values())
    return ent >= 4.0 and any(ch.isdigit() for ch in s)


# --- context helpers ----------------------------------------------------------


def _collect_py_imports(ctx: _Ctx) -> None:
    for _, node in walk(ctx.root):
        if node.type == "import_statement":
            for ch in node.named_children:
                if ch.type == "aliased_import":
                    name = ch.child_by_field_name("name")
                    alias = ch.child_by_field_name("alias")
                    if name is not None and alias is not None:
                        mod = ctx.t(name)
                        if mod in PY_RE_MODULES:
                            ctx.re_aliases.add(ctx.t(alias))
                        if mod in PY_GLOB_MODULES:
                            ctx.glob_aliases.add(ctx.t(alias))
        elif node.type == "import_from_statement":
            mod = node.child_by_field_name("module_name")
            if mod is None:
                continue
            modname = ctx.t(mod)
            for ch in node.children_by_field_name("name"):
                if ch.type == "aliased_import":
                    orig = ctx.t(ch.child_by_field_name("name"))
                    local = ctx.t(ch.child_by_field_name("alias"))
                else:
                    orig = local = ctx.t(ch)
                if modname in PY_RE_MODULES and orig in PY_RE_FUNCS:
                    ctx.re_names.add(local)
                if modname in PY_GLOB_MODULES:
                    ctx.glob_names.add(local)


def _arg_slot(node: ts.Node, lang: str):
    """If node is (part of) a call argument, return (call, index, keyword)."""
    cur = node
    parent = cur.parent
    if lang == "python" and parent is not None and parent.type == "concatenated_string":
        cur, parent = parent, parent.parent
    keyword = None
    if lang == "python" and parent is not None and parent.type == "keyword_argument":
        name = parent.child_by_field_name("name")
        keyword = name.text.decode("utf-8") if name is not None else None
        cur, parent = parent, parent.parent
    if parent is None or parent.type not in ("argument_list", "arguments"):
        return None
    call = parent.parent
    if call is None or call.type not in ("call", "call_expression", "new_expression"):
        return None
    args = [c for c in parent.named_children if c.type != "comment"]
    try:
        index = args.index(cur)
    except ValueError:
        return None
    return call, index, keyword


def _callee(call: ts.Node, lang: str) -> tuple[str | None, str | None]:
    """Return (object_name, function_name) of a call."""
    if lang == "python":
        fn = call.child_by_field_name("function")
    elif call.type == "new_expression":
        fn = call.child_by_field_name("constructor")
    else:
        fn = call.child_by_field_name("function")
    if fn is None:
        return None, None
    if fn.type in ("identifier", "import"):
        return None, fn.text.decode("utf-8")
    if fn.type == "attribute":
        obj = fn.child_by_field_name("object")
        attr = fn.child_by_field_name("attribute")
        return (obj.text.decode("utf-8") if obj is not None else None,
                attr.text.decode("utf-8") if attr is not None else None)
    if fn.type == "member_expression":
        obj = fn.child_by_field_name("object")
        prop = fn.child_by_field_name("property")
        return (obj.text.decode("utf-8") if obj is not None else None,
                prop.text.decode("utf-8") if prop is not None else None)
    return None, None


def _is_pattern_arg(ctx: _Ctx, node: ts.Node) -> bool:
    lang = ctx.sf.lang
    slot = _arg_slot(node, lang)
    if slot is None:
        return False
    call, index, keyword = slot
    obj, fn = _callee(call, lang)
    if lang == "python":
        if keyword is not None:
            return keyword == "pattern" and (obj in ctx.re_aliases or (obj is None and fn in ctx.re_names))
        if obj in ctx.re_aliases and fn in PY_RE_FUNCS:
            return index == 0
        if obj is None and fn in ctx.re_names:
            return index == 0
        if obj in ctx.glob_aliases or (obj is None and fn in ctx.glob_names):
            return True
        if obj is not None and fn in PY_GLOB_METHODS:
            return index == 0
        return False
    if fn == "RegExp" and obj is None:
        return index == 0
    if obj is not None and fn in JS_PATTERN_METHODS:
        return index == 0
    return False


def _skip_reason(ctx: _Ctx, node: ts.Node) -> str | None:
    lang = ctx.sf.lang
    parent = node.parent
    if parent is None:
        return None
    slot = _arg_slot(node, lang)
    if slot is not None:
        call, index, _ = slot
        obj, fn = _callee(call, lang)
        if lang == "python":
            if (obj is None and fn == "__import__") or (obj == "importlib" and fn == "import_module"):
                return "import_path"
            if obj is None and fn in PY_ATTR_FUNCS and index == 1:
                return "attribute_access"
        else:
            if obj is None and fn in ("require", "import"):
                return "import_path"
            if fn == "requireActual" or fn == "mock":
                return "import_path"
    if lang == "python":
        if parent.type == "subscript" and parent.child_by_field_name("value") != node:
            return "attribute_access"
        if parent.type == "pair" and parent.child_by_field_name("key") == node:
            return "serialization_key"
        anc = parent
        while anc is not None and anc.type in ("list", "tuple", "expression_list", "set"):
            anc = anc.parent
        if anc is not None and anc.type == "assignment":
            left = anc.child_by_field_name("left")
            if left is not None and left.text in (b"__all__", b"__slots__"):
                return "export_name"
        return None
    if parent.type in ("import_statement", "export_statement") and parent.child_by_field_name("source") == node:
        return "import_path"
    if parent.type in ("module", "internal_module", "ambient_declaration") and parent.child_by_field_name("name") == node:
        return "import_path"
    if parent.type == "pair" and parent.child_by_field_name("key") == node:
        return "serialization_key"
    if parent.type == "subscript_expression" and parent.child_by_field_name("index") == node:
        return "attribute_access"
    return None


def _is_semantic(ctx: _Ctx, node: ts.Node) -> bool:
    lang = ctx.sf.lang
    parent = node.parent
    if parent is None:
        return False
    if lang == "python":
        if parent.type == "concatenated_string":
            parent = parent.parent
        if parent is not None and parent.type == "comparison_operator":
            return True
        anc = parent
        while anc is not None and anc.type not in ("module", "block"):
            if anc.type in ("case_pattern", "case_clause"):
                return True
            anc = anc.parent
    else:
        if parent.type == "binary_expression":
            op = parent.child_by_field_name("operator")
            if op is not None and op.type in JS_EQ_OPS:
                return True
        if parent.type == "switch_case" and parent.child_by_field_name("value") == node:
            return True
    slot = _arg_slot(node, lang)
    if slot is not None:
        call, _, _ = slot
        obj, fn = _callee(call, lang)
        methods = PY_SEMANTIC_METHODS if lang == "python" else JS_SEMANTIC_METHODS
        if obj is not None and fn in methods:
            return True
    return False
