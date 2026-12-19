"""coderedact serve: a web interface that only listens on this computer.

The page posts files to the local server, which runs the same pipeline as
the CLI in a temporary folder. The mapping (which holds the originals)
stays in this process's memory unless you download it.

Protections, because other web pages can also reach localhost:
- binds to 127.0.0.1 only;
- rejects requests whose Host header is not this server (DNS rebinding);
- every API call needs a random token sent in a custom header, which a
  page on another origin cannot send without a CORS preflight we never
  approve.
"""

from __future__ import annotations

import base64
import json
import secrets
import shutil
import tempfile
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path, PurePosixPath

from . import mapping as mp
from .parser import language_for
from .pipeline import BlockedError, CodeRedactError, Config, ValidationFailed, build_prompt, redact
from .report import redact_report
from .restorer import RestoreError, fill_only_count, restore_bytes, restore_text

MAX_BODY = 50 * 1024 * 1024
TOKEN_HEADER = "X-Coderedact-Token"


class State:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.token = secrets.token_urlsafe(24)
        self.mapping: dict | None = None
        self.lock = threading.Lock()


def _safe_rel(path: str) -> str | None:
    """Normalise a browser-supplied path; refuse anything that climbs out."""
    p = PurePosixPath(path.replace("\\", "/"))
    parts = [x for x in p.parts if x not in ("", ".", "/")]
    if not parts or any(x == ".." or ":" in x for x in parts):
        return None
    return "/".join(parts)


def _page(token: str) -> bytes:
    html = resources.files("coderedact").joinpath("web/index.html").read_text(encoding="utf-8")
    return html.replace("__TOKEN__", token).encode("utf-8")


def make_handler(state: State, port_ref: dict):
    class Handler(BaseHTTPRequestHandler):
        server_version = "coderedact"

        def log_message(self, fmt, *args):  # keep the terminal quiet
            pass

        # -- helpers -----------------------------------------------------

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").lower()
            port = port_ref["port"]
            return host in (f"127.0.0.1:{port}", f"localhost:{port}")

        def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'",
            )
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, obj: dict):
            self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _guard(self) -> bool:
            if not self._host_ok():
                self._json(HTTPStatus.FORBIDDEN, {"error": "Host 不符"})
                return False
            if self.path.startswith("/api/") and not secrets.compare_digest(
                self.headers.get(TOKEN_HEADER, ""), state.token
            ):
                self._json(HTTPStatus.FORBIDDEN, {"error": "token 不符，請重新整理頁面"})
                return False
            return True

        def _body(self) -> dict | None:
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = 0
            if n <= 0 or n > MAX_BODY:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "內容是空的或太大（上限 50 MB）"})
                return None
            try:
                return json.loads(self.rfile.read(n))
            except (ValueError, UnicodeDecodeError):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "格式錯誤"})
                return None

        # -- routes ------------------------------------------------------

        def do_GET(self):
            if not self._guard():
                return
            if self.path.split("?")[0] in ("/", "/index.html"):
                self._send(HTTPStatus.OK, _page(state.token), "text/html; charset=utf-8")
            elif self.path == "/api/mapping":
                with state.lock:
                    m = state.mapping
                if m is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "還沒有對照表"})
                    return
                body = (json.dumps(m, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                self._send(HTTPStatus.OK, body, "application/json; charset=utf-8",
                           {"Content-Disposition": 'attachment; filename="mapping.json"'})
            elif self.path == "/api/status":
                cfg = state.cfg
                self._json(HTTPStatus.OK, {
                    "config": str(cfg.source) if cfg.source else None,
                    "lexicon": [str(p) for p in cfg.lexicon if p.exists()],
                    "missing": [str(p) for p in cfg.lexicon if not p.exists()],
                    "level": cfg.level,
                    "keep_length": cfg.keep_length,
                    "has_mapping": state.mapping is not None,
                })
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "找不到"})

        def do_POST(self):
            if not self._guard():
                return
            body = self._body()
            if body is None:
                return
            routes = {"/api/redact": self._redact, "/api/restore": self._restore, "/api/mapping": self._load_mapping}
            fn = routes.get(self.path)
            if fn is None:
                self._json(HTTPStatus.NOT_FOUND, {"error": "找不到"})
                return
            fn(body)

        def _redact(self, body: dict):
            files = body.get("files") or []
            level = str(body.get("level") or state.cfg.level).upper()
            keep = bool(body.get("keep_length", state.cfg.keep_length))
            question = (body.get("question") or "").strip() or None
            tmp = Path(tempfile.mkdtemp(prefix="coderedact-web-"))
            try:
                root = tmp / "input"
                root.mkdir()
                skipped = []
                for f in files:
                    rel = _safe_rel(str(f.get("path", "")))
                    if rel is None:
                        continue
                    if language_for(rel) is None:
                        skipped.append(rel)
                        continue
                    dest = root / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(base64.b64decode(f.get("b64", "")))
                if not any(root.rglob("*")):
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "沒有支援的檔案（.py、.js、.ts…）", "skipped": skipped})
                    return
                try:
                    res = redact(root, state.cfg, level, keep)
                except BlockedError as exc:
                    self._json(HTTPStatus.CONFLICT, {
                        "error": "命中 blocklist（涉及未成年人的內容），已中止，沒有產生任何結果。",
                        "locations": exc.locations,
                    })
                    return
                except ValidationFailed as exc:
                    self._json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": "驗證沒通過，沒有產生任何結果。", "details": exc.errors})
                    return
                except CodeRedactError as exc:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                with state.lock:
                    state.mapping = res.mapping
                outputs = []
                for rel in sorted(res.outputs):
                    info = res.mapping["files"][rel]
                    data = res.outputs[rel]
                    outputs.append({
                        "path": rel,
                        "b64": base64.b64encode(data).decode("ascii"),
                        "text": (data[3:] if info["bom"] else data).decode(info["encoding"]),
                        "count": sum(1 for o in res.mapping["occurrences"] if o["file"] == rel),
                    })
                self._json(HTTPStatus.OK, {
                    "level": res.level,
                    "downgraded_from": res.downgraded_from,
                    "replaced": len(res.mapping["occurrences"]),
                    "codes": len(res.mapping["entries"]),
                    "outputs": outputs,
                    "prompt": build_prompt(res, question),
                    "report": redact_report(res),
                    "skipped": skipped + res.analysis.unsupported,
                })
            finally:
                shutil.rmtree(tmp, ignore_errors=True)

        def _restore(self, body: dict):
            with state.lock:
                m = state.mapping
            if m is None:
                self._json(HTTPStatus.CONFLICT, {"error": "還沒有對照表：先去識別化一次，或載入 mapping.json"})
                return
            if "text" in body:
                text, rep = restore_text(str(body["text"]), m)
                self._json(HTTPStatus.OK, {
                    "text": text, "restored": rep.restored,
                    "uncertain": rep.uncertain, "unknown": rep.unknown,
                    "fill_only": fill_only_count(m),
                })
                return
            results = []
            for f in body.get("files") or []:
                rel = _safe_rel(str(f.get("path", ""))) or "file"
                try:
                    data, mode, source, rep = restore_bytes(base64.b64decode(f.get("b64", "")), m, rel)
                except RestoreError as exc:
                    results.append({"path": rel, "error": str(exc)})
                    continue
                results.append({
                    "path": source or rel,
                    "mode": mode,
                    "b64": base64.b64encode(data).decode("ascii"),
                    "uncertain": len(rep.uncertain) if rep else 0,
                    "unknown": len(rep.unknown) if rep else 0,
                })
            self._json(HTTPStatus.OK, {"files": results})

        def _load_mapping(self, body: dict):
            m = body.get("mapping")
            if not isinstance(m, dict) or m.get("version") != mp.VERSION or "entries" not in m:
                self._json(HTTPStatus.BAD_REQUEST, {"error": f"不是第 {mp.VERSION} 版的 mapping.json"})
                return
            with state.lock:
                state.mapping = m
            self._json(HTTPStatus.OK, {"codes": len(m["entries"]), "files": len(m.get("files", {}))})

    return Handler


def make_server(cfg: Config, port: int = 0) -> tuple[ThreadingHTTPServer, State]:
    state = State(cfg)
    port_ref = {"port": port}
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state, port_ref))
    port_ref["port"] = server.server_address[1]
    return server, state


def serve(cfg: Config, port: int, open_browser: bool) -> None:
    server, state = make_server(cfg, port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"coderedact 網頁介面：{url}")
    print("只在這台電腦上可以開；按 Ctrl+C 結束。對照表只存在這個程式的記憶體裡，結束就消失。")
    if open_browser:
        import webbrowser

        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
