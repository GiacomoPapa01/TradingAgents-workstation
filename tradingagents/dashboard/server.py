"""The dashboard's HTTP server: standard library only, loopback only, one user.

Every request passes the request guard before anything else runs (the page
can spend money and place orders, so a web page open in another tab must
not be able to drive it):

1. the ``Host`` header names ``127.0.0.1``, ``localhost`` or ``[::1]`` with
   this server's port (or the address chosen with ``--host``), otherwise 403;
2. an ``Origin`` header, when present, is this server's own origin, otherwise 403;
3. methods other than GET and HEAD carry ``X-TA-Token`` equal to the
   workspace token and, with a body, ``Content-Type: application/json``,
   otherwise 403;
4. no CORS header is ever sent; OPTIONS and unknown methods answer 405;
5. bodies over 2 MB answer 413.

``GET /`` serves ``static/index.html`` with ``{{TA_TOKEN}}`` replaced by the
token; ``GET /static/<path>`` serves files under ``static/`` only. Everything
else goes to the :class:`~tradingagents.dashboard.http.Router`.
"""

from __future__ import annotations

import hmac
import ipaddress
import logging
import os
import socket
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote

from tradingagents.dashboard.app import Workspace, build_router
from tradingagents.dashboard.http import (
    JSON_TYPE,
    Request,
    Response,
    Router,
    error_payload,
)

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_BODY = 2 * 1024 * 1024
TOKEN_PLACEHOLDER = "{{TA_TOKEN}}"
LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]")
WRITE_METHODS = ("POST", "PUT", "DELETE")
KNOWN_METHODS = ("GET", "HEAD", *WRITE_METHODS)
STATIC_TYPES = {
    "html": "text/html; charset=utf-8",
    "css": "text/css; charset=utf-8",
    "js": "text/javascript; charset=utf-8",
    "mjs": "text/javascript; charset=utf-8",
    "json": "application/json; charset=utf-8",
    "svg": "image/svg+xml",
    "png": "image/png",
    "ico": "image/x-icon",
    "woff2": "font/woff2",
}
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)),
                   *(f"LPT{i}" for i in range(10)), "CONIN$", "CONOUT$"}
# Nothing is ever loaded from another host: the policy enforces it in the browser too.
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; "
       "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": CSP,
}


def resolve_static(raw: str, root: Path = STATIC_DIR) -> Path | None:
    """The file under ``root`` that ``raw`` (the URL path after ``/static/``) names, or None.

    Refuses anything that could leave the folder or alias another file:
    ``..``, encoded dots and slashes, backslashes, absolute and drive paths,
    NUL and control characters, trailing dots or spaces, Windows device names
    and extensions outside the allowed list.
    """
    if not raw or "\\" in raw or "\x00" in raw:
        return None
    try:
        rel = unquote(raw, errors="strict")
    except UnicodeDecodeError:
        return None
    if (not rel or "%" in rel or "\\" in rel or ":" in rel or rel.startswith("/")
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in rel)):
        return None
    parts = rel.split("/")
    for part in parts:
        if part in ("", ".", "..") or part != part.strip() or part.endswith("."):
            return None
        if part.split(".", 1)[0].upper() in _RESERVED_NAMES:
            return None
    suffix = parts[-1].rsplit(".", 1)[-1].lower() if "." in parts[-1] else ""
    if suffix not in STATIC_TYPES:
        return None
    base = root.resolve()
    try:
        target = base.joinpath(*parts).resolve()
    except (OSError, ValueError):
        return None
    if not target.is_relative_to(base) or not target.is_file():
        return None
    return target


def _clean_header(value: Any) -> str:
    return " ".join(str(value).replace("\r", " ").replace("\n", " ").split())


def _is_loopback(address: str) -> bool:
    """True when ``address`` (a client IP) is this computer: 127.0.0.0/8, ::1 or ::ffff:127.x."""
    try:
        ip = ipaddress.ip_address(str(address).split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool((mapped or ip).is_loopback)


def _is_loopback_host(host: str) -> bool:
    """True when the bind address ``host`` only listens on this computer."""
    name = host.strip().strip("[]").lower()
    return name == "localhost" or _is_loopback(name)


class DashboardHandler(BaseHTTPRequestHandler):
    """One request: guard, then the page, a static file or the router."""

    workspace: Workspace          # bound by make_server
    router: Router
    allowed_hosts: frozenset[str] = frozenset()
    allowed_origins: frozenset[str] = frozenset()
    static_dir: Path = STATIC_DIR
    # Only clients on this computer get the token and may write (see make_server's --host).
    client_is_local = staticmethod(_is_loopback)

    server_version = "TradingAgents"
    sys_version = ""
    error_content_type = "text/plain; charset=utf-8"
    error_message_format = "Errore %(code)d: richiesta non valida.\n"

    def version_string(self) -> str:   # no versions in the Server header
        return "TradingAgents"

    def log_message(self, fmt: str, *args: Any) -> None:   # keep the console quiet
        logger.debug("%s " + fmt, self.address_string(), *args)

    def __getattr__(self, name: str) -> Any:
        # http.server answers 501 for a method without do_<METHOD>; the contract says 405.
        if name.startswith("do_"):
            return self._handle_request
        raise AttributeError(name)

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        self._handle_request()

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle_request()

    def do_POST(self) -> None:  # noqa: N802
        self._handle_request()

    def do_PUT(self) -> None:  # noqa: N802
        self._handle_request()

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle_request()

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._handle_request()

    # ------------------------------------------------------------------ flow

    def _handle_request(self) -> None:
        method = (self.command or "").upper()
        try:
            response = self._process(method)
        except Exception:  # the last line of defence: never a traceback in the answer
            logger.exception("request %s %s failed", method, self.path)
            response = error_payload(500, "Errore interno del server.", "internal")
        try:
            self._write(response, head=method == "HEAD")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    def _refuse(self, status: int, message: str, code: str) -> Response:
        return error_payload(status, message, code)

    def _local(self) -> bool:
        address = self.client_address[0] if self.client_address else ""
        return bool(self.client_is_local(str(address)))

    def _guard(self, method: str) -> Response | None:
        hosts = self.headers.get_all("Host") or []
        host = hosts[0].strip().lower() if len(hosts) == 1 else ""
        if host not in self.allowed_hosts:
            return self._refuse(403, "Richiesta rifiutata: la dashboard risponde solo agli "
                                     "indirizzi locali di questo computer.", "forbidden_host")
        origins = self.headers.get_all("Origin") or []
        if origins and (len(origins) > 1
                        or origins[0].strip().lower().rstrip("/") not in self.allowed_origins):
            return self._refuse(403, "Richiesta rifiutata: arriva da un'altra pagina web.",
                                "forbidden_origin")
        # Browsers send no Origin on <img>, <script> or link loads; Sec-Fetch-Site still tells
        # them apart. Another site may only open the page itself, never call the API.
        site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if site in ("cross-site", "same-site"):
            mode = (self.headers.get("Sec-Fetch-Mode") or "").strip().lower()
            path = (self.path or "").split("?", 1)[0].split("#", 1)[0]
            if not (method in ("GET", "HEAD") and mode == "navigate"
                    and path in ("/", "/index.html")):
                return self._refuse(403, "Richiesta rifiutata: arriva da un'altra pagina web.",
                                    "forbidden_site")
        if method not in KNOWN_METHODS:
            resp = self._refuse(405, "Metodo non consentito.", "method_not_allowed")
            resp.headers["Allow"] = ", ".join(KNOWN_METHODS)
            return resp
        if method in WRITE_METHODS and not self._local():
            return self._refuse(403, "Richiesta rifiutata: le modifiche, le analisi a pagamento "
                                     "e gli ordini si fanno solo dal computer su cui gira la "
                                     "dashboard.", "forbidden_remote")
        if method in WRITE_METHODS:
            token = self.headers.get("X-TA-Token") or ""
            if not token or not hmac.compare_digest(token.encode("utf-8", "replace"),
                                                    self.workspace.token.encode("utf-8")):
                return self._refuse(403, "Richiesta rifiutata: manca il codice di sicurezza "
                                         "della pagina. Ricarica la dashboard e riprova.",
                                    "forbidden_token")
        return None

    def _read_body(self, method: str) -> bytes | Response:
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return self._refuse(411, "Il corpo della richiesta deve indicare la sua lunghezza.",
                                "length_required")
        raw = (self.headers.get("Content-Length") or "").strip()
        try:
            length = int(raw) if raw else 0
        except ValueError:
            length = -1
        if length < 0:
            self.close_connection = True
            return self._refuse(400, "Lunghezza del corpo della richiesta non valida.",
                                "bad_request")
        if length == 0:
            return b""
        if method in WRITE_METHODS:
            media = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if media != "application/json":
                self.close_connection = True
                return self._refuse(403, "Richiesta rifiutata: il corpo deve essere JSON "
                                         "(Content-Type: application/json).",
                                    "forbidden_content_type")
        if length > MAX_BODY:
            self.close_connection = True
            return self._refuse(413, "Richiesta troppo grande: il limite è 2 MB.",
                                "too_large")
        return self.rfile.read(length)

    def _process(self, method: str) -> Response:
        refused = self._guard(method)
        if refused is not None:
            if (self.headers.get("Content-Length") or "0").strip() not in ("", "0"):
                self.close_connection = True      # the unread body must not become a request
            return refused
        body = self._read_body(method)
        if isinstance(body, Response):
            return body
        target = self.path or ""
        if not target.startswith("/"):
            return self._refuse(400, "Indirizzo della richiesta non valido.", "bad_request")
        path, _, query_text = target.partition("?")
        path = path.split("#", 1)[0]
        if path in ("/", "/index.html"):
            return self._static_only(method) or self._page(self.static_dir / "index.html")
        if path == "/static" or path.startswith("/static/"):
            return self._static_only(method) or self._static(path[len("/static/"):])
        if path == "/favicon.ico":
            icon = resolve_static("favicon.ico", self.static_dir)
            return self._file(icon) if icon else Response(status=204, content_type="image/x-icon")
        try:
            fields = parse_qs(query_text, keep_blank_values=True, max_num_fields=200)
        except ValueError:
            return self._refuse(400, "Indirizzo della richiesta non valido: troppi parametri.",
                                "bad_request")
        query = {k: v[0] for k, v in fields.items()}
        request = Request(method=method, path=path, query=query, params={},
                          headers=dict(self.headers.items()), body=body)
        return self.router.dispatch(request)

    def _static_only(self, method: str) -> Response | None:
        if method in ("GET", "HEAD"):
            return None
        resp = self._refuse(405, "Metodo non consentito per un file della pagina.",
                            "method_not_allowed")
        resp.headers["Allow"] = "GET, HEAD"
        return resp

    def _page(self, path: Path) -> Response:
        if not path.is_file():
            return self._refuse(404, "Pagina non trovata.", "not_found")
        return self._file(path)

    def _static(self, raw: str) -> Response:
        target = resolve_static(raw, self.static_dir)
        if target is None:
            return self._refuse(404, "File non trovato.", "not_found")
        return self._file(target)

    def _file(self, path: Path) -> Response:
        suffix = path.suffix.lower().lstrip(".")
        data = path.read_bytes()
        cache = "no-cache"
        if suffix == "html":
            text = data.decode("utf-8")
            if TOKEN_PLACEHOLDER in text:
                # A client on another computer gets the page without the token: it can read, never write.
                token = self.workspace.token if self._local() else ""
                text = text.replace(TOKEN_PLACEHOLDER, token)
                cache = "no-store"         # the token must not be written to a disk cache
            data = text.encode("utf-8")
        return Response(status=200, body=data, content_type=STATIC_TYPES[suffix],
                        headers={"Cache-Control": cache})

    def _write(self, response: Response, *, head: bool) -> None:
        body = response.body or b""
        self.send_response(response.status)
        headers = {"Content-Type": response.content_type or JSON_TYPE,
                   "Cache-Control": "no-store", **SECURITY_HEADERS}
        for key, value in response.headers.items():
            if key.lower().startswith("access-control-"):
                continue                   # never any CORS header
            headers[_clean_header(key)] = _clean_header(value)
        headers["Content-Length"] = str(len(body))
        if self.close_connection:
            headers["Connection"] = "close"
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if not head and body:
            self.wfile.write(body)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets another program bind the same port: never use it there.
    allow_reuse_address = os.name != "nt"

    def server_bind(self) -> None:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class _Server6(_Server):
    address_family = socket.AF_INET6


def _host_label(host: str) -> str:
    host = host.strip().lower()
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def make_server(ws: Workspace, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    """A threading HTTP server for ``ws`` (port 0 picks a free one); not started."""
    router = build_router(ws)
    handler = type("BoundDashboardHandler", (DashboardHandler,),
                   {"workspace": ws, "router": router})
    server_cls = _Server6 if ":" in host else _Server
    server = server_cls((host, port), handler)
    real_port = server.server_address[1]
    names = set(LOOPBACK_NAMES)
    if host and host not in ("127.0.0.1", "localhost", "::1"):
        names.add(_host_label(host))
    hosts = frozenset(f"{name}:{real_port}" for name in names)
    handler.allowed_hosts = hosts
    handler.allowed_origins = frozenset(f"http://{h}" for h in hosts)
    server.workspace = ws          # type: ignore[attr-defined]
    server.router = router         # type: ignore[attr-defined]
    return server


def server_url(server: ThreadingHTTPServer) -> str:
    """The address to open in the browser."""
    host, port = server.server_address[0], server.server_address[1]
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    return f"http://{_host_label(str(host))}:{port}/"


def serve(ws: Workspace, host: str = "127.0.0.1", port: int = 8765,
          open_browser: bool = True) -> None:
    """Run the server until Ctrl+C, opening the page in the default browser."""
    server = make_server(ws, host, port)
    url = server_url(server)
    router: Router = server.router  # type: ignore[attr-defined]
    loaded = sorted({r["module"] for r in router.routes()})
    print(f"Dashboard su {url}  (Ctrl+C per fermare)")
    if not _is_loopback_host(host):
        print(f"Attenzione: la dashboard ascolta anche sull'indirizzo {host}, quindi altri "
              "dispositivi della rete possono leggerla. Analisi a pagamento, modifiche e ordini "
              "restano possibili solo da questo computer.")
    print(f"Sezioni attive: {', '.join(loaded) or 'nessuna'}")
    if router.skipped:
        print(f"Sezioni non ancora disponibili: {', '.join(sorted(router.skipped))}")
    sys.stdout.flush()
    if open_browser:
        threading.Timer(0.8, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard fermata.")
    finally:
        server.server_close()
        ws.close()
