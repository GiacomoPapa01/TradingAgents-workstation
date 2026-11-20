"""The HTTP server: request guard, static files and path tricks, token injection, limits, errors."""

from __future__ import annotations

import contextlib
import socket
import threading

import pytest

from tests.dashboard_helpers import TOKEN, call, make_workspace, running_server
from tradingagents.dashboard import server as srv
from tradingagents.dashboard.server import make_server, resolve_static


@pytest.fixture
def ws(tmp_path):
    workspace = make_workspace(tmp_path)
    yield workspace
    workspace.close()


@pytest.fixture
def base(ws):
    with running_server(ws) as url:
        yield url


@contextlib.contextmanager
def custom_server(ws, static_dir=None):
    """A server whose router and static folder the test may change; yields (base, server)."""
    server = make_server(ws, "127.0.0.1", 0)
    if static_dir is not None:
        server.RequestHandlerClass.static_dir = static_dir
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                              daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", server
    finally:
        server.shutdown()
        server.server_close()


def _port(base):
    return int(base.rsplit(":", 1)[1])


def _raw(base, data: bytes) -> bytes:
    """Send raw bytes and return everything the server answers."""
    with socket.create_connection(("127.0.0.1", _port(base)), timeout=10) as sock:
        sock.sendall(data)
        chunks = []
        while True:
            try:
                chunk = sock.recv(65536)
            except (ConnectionResetError, ConnectionAbortedError):
                break
            if not chunk:
                break
            chunks.append(chunk)
    return b"".join(chunks)


# --------------------------------------------------------------------------- the guard


@pytest.mark.unit
def test_host_header_must_name_this_server(base):
    port = _port(base)
    for host in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}", f"LOCALHOST:{port}"):
        status, _, _ = call(base, "GET", "/api/meta", headers={"Host": host})
        assert status == 200, host
    for host in ("evil.example", f"evil.example:{port}", f"127.0.0.1:{port + 1}", "127.0.0.1",
                 f"192.168.1.10:{port}", ""):
        status, data, _ = call(base, "GET", "/api/meta", headers={"Host": host})
        assert status == 403 and data["code"] == "forbidden_host", host
    # Missing Host altogether (HTTP/1.0 without the header).
    answer = _raw(base, b"GET /api/meta HTTP/1.0\r\n\r\n")
    assert answer.startswith(b"HTTP/1.0 403")


@pytest.mark.unit
def test_origin_must_be_this_server(base):
    port = _port(base)
    for origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
        status, _, _ = call(base, "GET", "/api/meta", headers={"Origin": origin})
        assert status == 200, origin
    for origin in ("http://evil.example", "null", f"https://127.0.0.1:{port}",
                   f"http://127.0.0.1:{port + 1}", f"http://127.0.0.1:{port}.evil.example"):
        status, data, headers = call(base, "GET", "/api/meta", headers={"Origin": origin})
        assert status == 403 and data["code"] == "forbidden_origin", origin
        assert headers.get("Access-Control-Allow-Origin") is None
    status, data, _ = call(base, "DELETE", "/api/jobs/x", headers={"Origin": "http://evil.example"})
    assert status == 403 and data["code"] == "forbidden_origin"


@pytest.mark.unit
def test_writes_need_the_token_and_reads_do_not(base):
    assert call(base, "GET", "/api/meta")[0] == 200
    for method in ("POST", "PUT", "DELETE"):
        status, data, _ = call(base, method, "/api/jobs/unknown", token=None)
        assert status == 403 and data["code"] == "forbidden_token", method
        status, data, _ = call(base, method, "/api/jobs/unknown", token="wrong")
        assert status == 403 and data["code"] == "forbidden_token", method
    # With the token the request reaches the router.
    status, data, _ = call(base, "DELETE", "/api/jobs/unknown", token=TOKEN)
    assert status == 404 and data["code"] == "not_found"
    status, data, _ = call(base, "PUT", "/api/jobs/unknown", {"a": 1}, token=TOKEN)
    assert status == 405


@pytest.mark.unit
def test_bodies_must_be_json(base):
    status, data, _ = call(base, "POST", "/api/agents/analyses", b"ticker=ACME",
                           headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert status == 403 and data["code"] == "forbidden_content_type"
    status, data, _ = call(base, "POST", "/api/agents/analyses", b'{"ticker": "ACME"}',
                           headers={"Content-Type": "text/plain"})
    assert status == 403
    # A JSON content type with parameters is fine (the route then validates the body).
    status, data, _ = call(base, "POST", "/api/agents/analyses", b"{not json",
                           headers={"Content-Type": "Application/JSON; charset=utf-8"})
    assert status == 400 and data["code"] == "bad_json"


@pytest.mark.unit
def test_options_and_unknown_methods_are_405_without_cors(base):
    for method in ("OPTIONS", "PATCH", "TRACE", "FOO"):
        status, data, headers = call(base, method, "/api/meta",
                                     headers={"Access-Control-Request-Method": "POST"})
        assert status == 405, method
        assert data["code"] == "method_not_allowed"
        assert not [k for k in headers if k.lower().startswith("access-control")]
    # A static path refuses writes too.
    assert call(base, "POST", "/", {"a": 1})[0] == 405


@pytest.mark.unit
def test_body_limit_and_length_rules(base):
    port = _port(base)
    head = (f"POST /api/agents/analyses HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            f"X-TA-Token: {TOKEN}\r\nContent-Type: application/json\r\n")
    answer = _raw(base, (head + f"Content-Length: {2 * 1024 * 1024 + 1}\r\n\r\n").encode())
    assert answer.split(b"\r\n", 1)[0].endswith(b"413 Request Entity Too Large")
    assert b"2 MB" in answer
    answer = _raw(base, (head + "Content-Length: nope\r\n\r\n").encode())
    assert b" 400 " in answer.split(b"\r\n", 1)[0]
    answer = _raw(base, (head + "Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n").encode())
    assert b" 411 " in answer.split(b"\r\n", 1)[0]
    # Just under the limit is read and handed to the route.
    body = b'{"ticker": "' + b"A" * (2 * 1024 * 1024 - 20) + b'"}'
    status, data, _ = call(base, "POST", "/api/agents/analyses", body,
                           headers={"Content-Type": "application/json"})
    assert status == 400 and len(body) <= 2 * 1024 * 1024


# --------------------------------------------------------------------------- headers and errors


@pytest.mark.unit
def test_server_header_hides_versions_and_security_headers_are_set(base):
    status, _, headers = call(base, "GET", "/api/meta")
    assert status == 200 and headers["Server"] == "TradingAgents"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    assert headers["Cache-Control"] == "no-store"
    status, _, headers = call(base, "GET", "/nope")
    assert status == 404 and "Python" not in headers["Server"]


@pytest.mark.unit
def test_handler_exceptions_never_leak_a_traceback(ws):
    with custom_server(ws) as (base, server):
        def boom(req):
            raise RuntimeError("secret internals at C:/Users/someone")

        def header_injection(req):
            return srv.Response(status=200, body=b"x", content_type="text/plain",
                                headers={"X-Test": "a\r\nSet-Cookie: evil=1",
                                         "Access-Control-Allow-Origin": "*"})

        server.router.add("GET", "/api/test/boom", boom)
        server.router.add("GET", "/api/test/header", header_injection)
        status, data, _ = call(base, "GET", "/api/test/boom")
        assert status == 500 and data["code"] == "internal"
        assert "secret" not in str(data) and "Traceback" not in str(data)
        status, _, headers = call(base, "GET", "/api/test/header")
        assert status == 200 and headers.get("Set-Cookie") is None
        assert headers["X-Test"] == "a Set-Cookie: evil=1"
        assert headers.get("Access-Control-Allow-Origin") is None


# --------------------------------------------------------------------------- the page and static files


@pytest.mark.unit
def test_page_gets_the_token(base):
    for path in ("/", "/index.html", "/?x=1"):
        status, page, headers = call(base, "GET", path)
        assert status == 200 and "text/html" in headers["Content-Type"]
        assert f'<meta name="ta-token" content="{TOKEN}">' in page
        assert "{{TA_TOKEN}}" not in page and '<main id="view"' in page
        assert headers["Cache-Control"] == "no-store"
    status, page, headers = call(base, "HEAD", "/")
    assert status == 200 and page == "" and int(headers["Content-Length"]) > 100


@pytest.mark.unit
def test_static_files_are_served_with_types(tmp_path, ws):
    static = tmp_path / "static"
    (static / "js" / "pages").mkdir(parents=True)
    (static / "index.html").write_text('<meta name="ta-token" content="{{TA_TOKEN}}">',
                                       encoding="utf-8")
    (static / "js" / "app.js").write_text("export const a = 1;", encoding="utf-8")
    (static / "js" / "pages" / "x.mjs").write_text("export {};", encoding="utf-8")
    (static / "app.css").write_text("body{}", encoding="utf-8")
    (static / "data.json").write_text("{}", encoding="utf-8")
    (static / "logo.svg").write_text("<svg/>", encoding="utf-8")
    (static / "secret.py").write_text("SECRET = 1", encoding="utf-8")
    (static / "notes.txt").write_text("secret", encoding="utf-8")
    (tmp_path / "outside.js").write_text("outside secret", encoding="utf-8")
    with custom_server(ws, static_dir=static) as (base, _server):
        expected = {
            "/static/js/app.js": "text/javascript",
            "/static/js/pages/x.mjs": "text/javascript",
            "/static/app.css": "text/css",
            "/static/data.json": "application/json",
            "/static/logo.svg": "image/svg+xml",
            "/static/index.html": "text/html",
        }
        for path, ctype in expected.items():
            status, body, headers = call(base, "GET", path)
            assert status == 200 and headers["Content-Type"].startswith(ctype), path
            assert headers["Cache-Control"] in ("no-cache", "no-store")
        status, body, _ = call(base, "GET", "/static/index.html")
        assert TOKEN in body
        assert call(base, "GET", "/static/js/app.js")[2]["Cache-Control"] == "no-cache"
        for path in ("/static/secret.py", "/static/notes.txt", "/static/missing.js",
                     "/static/js", "/static/", "/static", "/static/../outside.js",
                     "/static/%2e%2e/outside.js", "/static/js/%2e%2e/%2e%2e/outside.js"):
            status, body, _ = call(base, "GET", path)
            assert status == 404 and "secret" not in str(body), path


TRAVERSALS = [
    "/static/../server.py",
    "/static/../../dashboard/server.py",
    "/static/%2e%2e/server.py",
    "/static/%2E%2E/server.py",
    "/static/.%2e/server.py",
    "/static/%2e%2e%2fserver.py",
    "/static/..%2fserver.py",
    "/static/..%2Fserver.py",
    "/static/..%5cserver.py",
    "/static/..\\server.py",
    "/static/dev/..\\..\\server.py",
    "/static/%252e%252e/server.py",
    "/static/%252e%252e%252fserver.py",
    "/static/%c0%ae%c0%ae/server.py",
    "/static//etc/passwd",
    "/static/%2fetc%2fpasswd",
    "/static/%2F..%2F..%2Fserver.py",
    "/static/C:/Windows/win.ini",
    "/static/C:%5CWindows%5Cwin.ini",
    "/static/c%3a/Windows/win.ini",
    "/static/%5c%5cserver%5cshare%5cx.js",
    "/static/\\\\server\\share\\x.js",
    "/static/index.html%00.js",
    "/static/index.html%00",
    "/static/index.html.",
    "/static/index.html%20",
    "/static/index.html::$DATA",
    "/static/index.html%3a%3a$DATA",
    "/static/NUL.js",
    "/static/con.html",
    "/static/dev/../index.html",
    "/static/./index.html",
    "/static/../../../../../../Windows/win.ini",
    "/static/%u002e%u002e/server.py",
    "/static/dev/legacy-index.html/..",
    "/static/../__init__.py",
]


@pytest.mark.unit
@pytest.mark.parametrize("path", TRAVERSALS)
def test_every_path_trick_is_refused(base, path):
    status, body, _ = call(base, "GET", path)
    assert status == 404, path
    text = str(body)
    assert "import" not in text and "[fonts]" not in text and "TA_TOKEN" not in text


@pytest.mark.unit
def test_resolve_static_unit(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "b.js").write_text("x", encoding="utf-8")
    (tmp_path / "c.woff2").write_bytes(b"\x00")
    assert resolve_static("a/b.js", tmp_path) == (tmp_path / "a" / "b.js").resolve()
    assert resolve_static("a%2Fb.js", tmp_path) == (tmp_path / "a" / "b.js").resolve()
    assert resolve_static("c.woff2", tmp_path) is not None
    for raw in ("", "a", "a/", "a//b.js", "a/./b.js", "a/../a/b.js", "/a/b.js", "a\\b.js",
                "a/b.js.", "a/b.js ", " a/b.js", "a/b.JS.", "a/b.js\x00", "a/b.js%00",
                "C:a/b.js", "a/b.js:x", "a/b.py", "a/%2e%2e/a/b.js", "a/b%252ejs", "a/\x01b.js"):
        assert resolve_static(raw, tmp_path) is None, raw


@pytest.mark.unit
def test_legacy_page_is_still_served_for_reference(base):
    status, page, headers = call(base, "GET", "/static/dev/legacy-index.html")
    assert status == 200 and "<title>TradingAgents Dashboard</title>" in page


# --------------------------------------------------------------------------- review: hardening


@pytest.mark.unit
def test_a_client_on_another_computer_never_gets_the_token_nor_writes(ws):
    """With --host 0.0.0.0 anyone on the network can send Host: 127.0.0.1; the
    Host check stops browsers, not scripts, so the token and every write stay
    with the clients on this computer."""
    with custom_server(ws) as (base, server):
        server.RequestHandlerClass.client_is_local = staticmethod(lambda address: False)
        status, page, _ = call(base, "GET", "/")
        assert status == 200 and TOKEN not in page and "{{TA_TOKEN}}" not in page
        status, page, _ = call(base, "GET", "/static/dev/legacy-index.html")
        assert TOKEN not in page
        for method in ("POST", "PUT", "DELETE"):
            status, data, _ = call(base, method, "/api/jobs/unknown", token=TOKEN)
            assert status == 403 and data["code"] == "forbidden_remote", method
        assert call(base, "GET", "/api/meta")[0] == 200       # reading stays possible


@pytest.mark.unit
def test_loopback_detection():
    assert srv._is_loopback("127.0.0.1") and srv._is_loopback("127.5.6.7")
    assert srv._is_loopback("::1") and srv._is_loopback("::ffff:127.0.0.1")
    for address in ("192.168.1.10", "10.0.0.2", "::ffff:192.168.1.10", "fe80::1%12", "", "x"):
        assert not srv._is_loopback(address), address


@pytest.mark.unit
def test_cross_site_requests_without_an_origin_are_refused(base):
    # <img src="http://127.0.0.1:port/api/..."> on another site sends no Origin header.
    for site in ("cross-site", "same-site"):
        status, data, _ = call(base, "GET", "/api/ticker/ACME/snapshot",
                               headers={"Sec-Fetch-Site": site, "Sec-Fetch-Mode": "no-cors",
                                        "Sec-Fetch-Dest": "image"})
        assert status == 403 and data["code"] == "forbidden_site", site
        status, page, _ = call(base, "GET", "/static/css/app.css",
                               headers={"Sec-Fetch-Site": site, "Sec-Fetch-Mode": "no-cors"})
        assert status == 403, site
    # A link from another site may still open the page itself.
    status, page, _ = call(base, "GET", "/", headers={"Sec-Fetch-Site": "cross-site",
                                                      "Sec-Fetch-Mode": "navigate",
                                                      "Sec-Fetch-Dest": "document"})
    assert status == 200 and TOKEN in page
    for site in ("same-origin", "none"):
        assert call(base, "GET", "/api/meta", headers={"Sec-Fetch-Site": site})[0] == 200


@pytest.mark.unit
def test_repeated_host_or_origin_headers_are_refused(base):
    port = _port(base)
    for extra in (f"Host: 127.0.0.1:{port}\r\nHost: evil.example\r\n",
                  f"Host: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
                  "Origin: http://evil.example\r\n"):
        answer = _raw(base, f"GET /api/meta HTTP/1.1\r\n{extra}Connection: close\r\n\r\n".encode())
        assert b" 403 " in answer.split(b"\r\n", 1)[0], extra


@pytest.mark.unit
def test_query_and_capture_errors_are_italian_400s(base):
    query = "&".join(f"a{i}=1" for i in range(300))
    status, data, _ = call(base, "GET", "/api/ticker/search?" + query)
    assert status == 400 and data["code"] == "bad_request"
    status, data, _ = call(base, "GET", "/api/ticker/%ff/snapshot")
    assert status == 400 and data["code"] == "bad_request"
    assert "codec" not in data["error"] and "indirizzo" in data["error"].lower()


@pytest.mark.unit
def test_method_override_headers_are_ignored(ws):
    with custom_server(ws) as (base, server):
        gate = threading.Event()
        job = ws.jobs.submit("demo", lambda progress: gate.wait(5))
        for name in ("X-HTTP-Method-Override", "X-HTTP-Method", "X-Method-Override"):
            status, data, _ = call(base, "GET", f"/api/jobs/{job['id']}", headers={name: "DELETE"})
            assert status == 200 and data["status"] in ("queued", "running")
            status, data, _ = call(base, "POST", f"/api/jobs/{job['id']}?_method=DELETE",
                                   token=None, headers={name: "GET"})
            assert status == 403
        gate.set()
