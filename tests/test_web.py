"""The local web interface: same pipeline, guarded endpoints."""

import base64
import http.client
import json
import re
import threading

import pytest

from coderedact.pipeline import load_config
from coderedact.web import make_server


@pytest.fixture
def server(workdir):
    srv, state = make_server(load_config(None, workdir), 0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_address[1], state
    srv.shutdown()
    srv.server_close()


def call(port, method, path, body=None, token=None, host=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Host": host or f"127.0.0.1:{port}"}
    if token:
        headers["X-Coderedact-Token"] = token
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=headers)
    res = conn.getresponse()
    raw = res.read()
    conn.close()
    return res.status, raw


def b64(s):
    return base64.b64encode(s.encode()).decode()


def test_page_carries_token_and_api_needs_it(server):
    port, state = server
    status, page = call(port, "GET", "/")
    assert status == 200
    assert re.search(rb'const TOKEN = "([^"]+)"', page).group(1).decode() == state.token
    assert call(port, "GET", "/api/status")[0] == 403
    assert call(port, "GET", "/api/status", token="wrong")[0] == 403
    assert call(port, "GET", "/api/status", token=state.token)[0] == 200


def test_foreign_host_is_refused(server):
    port, state = server
    assert call(port, "GET", "/", host="attacker.example:80")[0] == 403
    assert call(port, "GET", "/api/status", token=state.token, host="attacker.example")[0] == 403


def test_redact_then_restore(server):
    port, state = server
    src = '# Banana note\nx = "banana"\n'
    status, raw = call(port, "POST", "/api/redact", {"files": [{"path": "a.py", "b64": b64(src)}], "question": "Q?"}, state.token)
    assert status == 200
    d = json.loads(raw)
    assert d["replaced"] == 2
    out = d["outputs"][0]
    assert out["text"] == '# [REDACTED_COMMENT_001]\nx = "[TEXT_001]"\n'
    assert "我的問題：Q?" in d["prompt"]
    # text mode
    status, raw = call(port, "POST", "/api/restore", {"text": "see [TEXT_001]"}, state.token)
    assert json.loads(raw)["text"] == "see banana"
    # position mode gives the original bytes back
    status, raw = call(port, "POST", "/api/restore", {"files": [{"path": "a.py", "b64": out["b64"]}]}, state.token)
    f = json.loads(raw)["files"][0]
    assert f["mode"] == "position" and base64.b64decode(f["b64"]).decode() == src
    # mapping download
    status, raw = call(port, "GET", "/api/mapping", token=state.token)
    assert status == 200 and json.loads(raw)["version"] == 2


def test_blocklist_returns_conflict_without_the_word(server):
    port, state = server
    status, raw = call(port, "POST", "/api/redact", {"files": [{"path": "a.py", "b64": b64('x = "kumquat"\n')}]}, state.token)
    assert status == 409
    assert b"kumquat" not in raw
    assert state.mapping is None


def test_path_traversal_and_unsupported_are_ignored(server, workdir):
    port, state = server
    files = [{"path": "../../evil.py", "b64": b64("x = 1\n")}, {"path": "notes.md", "b64": b64("banana")}]
    status, raw = call(port, "POST", "/api/redact", {"files": files}, state.token)
    assert status == 400
    assert not (workdir.parent / "evil.py").exists()


def test_restore_without_mapping(server):
    port, state = server
    status, _ = call(port, "POST", "/api/restore", {"text": "[TEXT_001]"}, state.token)
    assert status == 409
