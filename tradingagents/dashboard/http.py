"""Request, response and routing primitives of the dashboard server.

Handlers receive a :class:`Request` and return a :class:`Response`, a dict or
list (answered as JSON with status 200), or a ``(payload, status)`` pair.
Every exception a handler raises becomes a JSON error
``{"error": <Italian message>, "code": <word>}`` with a fitting status; a
traceback never reaches the page.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

from tradingagents.quant.util import to_jsonable

logger = logging.getLogger(__name__)

JSON_TYPE = "application/json; charset=utf-8"
METHODS = ("GET", "POST", "PUT", "DELETE")
_TRUE = {"1", "true", "si", "sì", "yes", "on", "vero"}
_FALSE = {"0", "false", "no", "off", "falso"}


class HttpError(Exception):
    """An error with its HTTP status, Italian message and short machine code."""

    def __init__(self, status: int, message: str, code: str = "error",
                 extra: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = int(status)
        self.message = message
        self.code = code
        self.extra = dict(extra or {})


@dataclass
class Request:
    """One HTTP request as a handler sees it."""

    method: str
    path: str
    query: dict[str, str] = field(default_factory=dict)
    params: dict[str, str] = field(default_factory=dict)
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""

    def json(self) -> dict:
        """The body as a JSON object (``{}`` when empty); HttpError 400 otherwise."""
        if not self.body or not self.body.strip():
            return {}
        try:
            data = json.loads(self.body.decode("utf-8"), parse_constant=_no_constant,
                              parse_float=_finite_float)
        except (ValueError, UnicodeDecodeError, RecursionError) as exc:   # RecursionError: [[[[...
            raise HttpError(400, "Il corpo della richiesta non è un JSON valido.",
                            "bad_json") from exc
        if not isinstance(data, dict):
            raise HttpError(400, "Il corpo della richiesta deve essere un oggetto JSON.",
                            "bad_json")
        return data

    def arg(self, name: str, default: Any = None, *, cast: Callable = str) -> Any:
        """A query parameter converted with ``cast``; missing or blank gives ``default``."""
        raw = self.query.get(name)
        if raw is None or str(raw).strip() == "":
            return default
        raw = str(raw).strip()
        if cast is bool:
            low = raw.lower()
            if low in _TRUE:
                return True
            if low in _FALSE:
                return False
            raise HttpError(400, f"Il parametro {name} deve essere 1 oppure 0.", "bad_request")
        try:
            value = cast(raw)
            if isinstance(value, float) and not math.isfinite(value):
                raise HttpError(400, f"Il parametro {name} deve essere un numero finito: {raw!r}.",
                                "bad_request")
            return value
        except HttpError:
            raise
        except (TypeError, ValueError) as exc:
            detail = str(exc).strip()
            message = f"Il parametro {name} non è valido: {raw!r}."
            if detail and _looks_italian(detail):
                message = detail
            raise HttpError(400, message, "bad_request") from exc


def _no_constant(name: str) -> Any:
    """NaN and Infinity are not JSON; a browser never sends them."""
    raise ValueError(f"non-standard JSON constant {name}")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):          # 1e999
        raise ValueError("number out of range")
    return value


def _looks_italian(text: str) -> bool:
    """True for messages written by our own validators (they are in Italian)."""
    words = (" non ", "deve", "valido", "valida", "manca", "numero", "ticker")
    low = f" {text.lower()} "
    return any(w in low for w in words)


@dataclass
class Response:
    """What a handler answers."""

    status: int = 200
    body: bytes = b""
    content_type: str = JSON_TYPE
    headers: dict[str, str] = field(default_factory=dict)


def json_response(payload: Any, status: int = 200) -> Response:
    """``payload`` as JSON: NaN and infinities become null, pandas objects become lists."""
    body = json.dumps(to_jsonable(payload), ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"))
    return Response(status=status, body=body.encode("utf-8"), content_type=JSON_TYPE)


def text_response(text: str, status: int = 200, *, content_type: str = "text/plain; charset=utf-8",
                  headers: Mapping[str, str] | None = None) -> Response:
    """A plain text answer (markdown downloads, CSV exports)."""
    return Response(status=status, body=text.encode("utf-8"), content_type=content_type,
                    headers=dict(headers or {}))


def error_payload(status: int, message: str, code: str, extra: Mapping[str, Any] | None = None
                  ) -> Response:
    """The JSON error answer shared by the router and the server."""
    payload = {"error": message, "code": code}
    for key, value in (extra or {}).items():
        payload.setdefault(key, value)
    return json_response(payload, status)


def _is_instance_by_name(exc: BaseException, module: str, name: str) -> bool:
    """``isinstance`` without importing ``module`` (optional packages may be absent)."""
    return any(cls.__module__ == module and cls.__name__ == name for cls in type(exc).__mro__)


def error_response(exc: BaseException) -> Response:
    """Map any exception to the JSON error answer the contract defines."""
    from tradingagents.dataflows.errors import NoMarketDataError
    from tradingagents.market.store import DataNotCached

    if isinstance(exc, HttpError):
        return error_payload(exc.status, exc.message, exc.code, exc.extra)
    if _is_instance_by_name(exc, "tradingagents.broker.orders", "GuardError"):
        return error_payload(422, str(exc) or "Ordine bloccato da una regola di sicurezza.",
                             "guard")
    if _is_instance_by_name(exc, "tradingagents.broker.etoro", "EtoroError"):
        status = getattr(exc, "status", None)
        out = status if status in (401, 429) else 502
        message = getattr(exc, "message", "") or str(exc) or "eToro ha risposto con un errore."
        extra = {}
        if getattr(exc, "request_id", ""):
            extra["request_id"] = exc.request_id
        return error_payload(out, message, "broker", extra)
    if isinstance(exc, DataNotCached):
        return error_payload(409, str(exc) or "Dati non ancora scaricati.", "not_cached")
    if isinstance(exc, NoMarketDataError):
        detail = (exc.detail or "").strip()
        message = f"Nessun dato di mercato per {exc.symbol}"
        message += f": {detail}" if detail else "."
        return error_payload(404, message, "no_data")
    if isinstance(exc, ValueError):
        return error_payload(400, str(exc) or "Richiesta non valida.", "bad_request")
    logger.error("request failed", exc_info=(type(exc), exc, exc.__traceback__))
    return error_payload(500, "Errore interno del server. Il dettaglio è nel registro della "
                              "finestra in cui gira la dashboard.", "internal")


# --------------------------------------------------------------------------- routing

_PARAM_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::(path))?\}")


@dataclass
class _Route:
    method: str
    pattern: str
    regex: re.Pattern
    handler: Callable[[Request], Any]
    doc: str
    module: str
    literal_segments: int
    has_path: bool


def _compile(pattern: str) -> tuple[re.Pattern, int, bool]:
    if not pattern.startswith("/"):
        raise ValueError(f"route pattern must start with '/': {pattern!r}")
    parts: list[str] = []
    literal = 0
    has_path = False
    names: set[str] = set()
    for segment in pattern.strip("/").split("/") if pattern != "/" else []:
        pos = 0
        out = ""
        only_literal = True
        for match in _PARAM_RE.finditer(segment):
            only_literal = False
            out += re.escape(segment[pos:match.start()])
            name, kind = match.group(1), match.group(2)
            if name in names:
                raise ValueError(f"duplicate capture {name!r} in {pattern!r}")
            names.add(name)
            if kind == "path":
                has_path = True
                out += f"(?P<{name}>.+)"
            else:
                out += f"(?P<{name}>[^/]+)"
            pos = match.end()
        out += re.escape(segment[pos:])
        if "{" in segment[pos:] or "}" in segment[pos:]:
            raise ValueError(f"malformed capture in route pattern {pattern!r}")
        literal += int(only_literal)
        parts.append(out)
    regex = re.compile("^/" + "/".join(parts) + "$")
    return regex, literal, has_path


def _first_doc_line(handler: Callable) -> str:
    doc = (getattr(handler, "__doc__", None) or "").strip()
    return doc.splitlines()[0].strip() if doc else ""


class Router:
    """Method and path pattern to handler, with JSON error mapping."""

    def __init__(self) -> None:
        self._routes: list[_Route] = []
        self.skipped: dict[str, str] = {}      # route module -> why it was not loaded

    def add(self, method: str, pattern: str, handler: Callable[[Request], Any], *,
            doc: str = "") -> None:
        """Register ``handler`` for ``method`` on ``pattern``."""
        method = method.upper()
        regex, literal, has_path = _compile(pattern)
        for route in self._routes:
            if route.method == method and route.pattern == pattern:
                raise ValueError(f"route already registered: {method} {pattern}")
        module = str(getattr(handler, "__module__", "") or "").rsplit(".", 1)[-1]
        self._routes.append(_Route(method, pattern, regex, handler,
                                   doc or _first_doc_line(handler), module, literal, has_path))

    def _decorator(self, method: str, pattern: str, **kw: Any) -> Callable:
        def register(handler: Callable[[Request], Any]) -> Callable[[Request], Any]:
            self.add(method, pattern, handler, **kw)
            return handler
        return register

    def get(self, pattern: str, **kw: Any) -> Callable:
        return self._decorator("GET", pattern, **kw)

    def post(self, pattern: str, **kw: Any) -> Callable:
        return self._decorator("POST", pattern, **kw)

    def put(self, pattern: str, **kw: Any) -> Callable:
        return self._decorator("PUT", pattern, **kw)

    def delete(self, pattern: str, **kw: Any) -> Callable:
        return self._decorator("DELETE", pattern, **kw)

    def match(self, method: str, path: str) -> tuple[_Route | None, dict[str, str], list[str]]:
        """The best route for ``method`` and ``path``, its captures and the methods the path allows."""
        method = "GET" if method.upper() == "HEAD" else method.upper()
        candidates: list[tuple[_Route, dict[str, str]]] = []
        for route in self._routes:
            found = route.regex.match(path)
            if found:
                candidates.append((route, found.groupdict()))
        allowed = sorted({r.method for r, _ in candidates})
        same = [(r, g) for r, g in candidates if r.method == method]
        if not same:
            return None, {}, allowed
        # Most literal segments wins, a path capture loses, then registration order.
        same.sort(key=lambda rg: (-rg[0].literal_segments, rg[0].has_path))
        route, groups = same[0]
        try:
            params = {k: unquote(v, errors="strict") for k, v in groups.items()}
        except UnicodeDecodeError as exc:
            raise HttpError(400, "Indirizzo non valido: contiene caratteri codificati in modo "
                                 "errato.", "bad_request") from exc
        return route, params, allowed

    def dispatch(self, request: Request) -> Response:
        """Run the matching handler and turn its result (or its exception) into a Response."""
        try:
            route, params, allowed = self.match(request.method, request.path)
            if route is None:
                if allowed:
                    resp = error_payload(405, "Metodo non consentito per questo indirizzo.",
                                         "method_not_allowed")
                    resp.headers["Allow"] = ", ".join(allowed)
                    return resp
                return error_payload(404, "Indirizzo non trovato.", "not_found")
            request.params = params
            return self._to_response(route.handler(request))
        except Exception as exc:  # every failure becomes a JSON error
            return error_response(exc)

    @staticmethod
    def _to_response(result: Any) -> Response:
        if isinstance(result, Response):
            return result
        if (isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], int)
                and not isinstance(result[1], bool)):
            payload, status = result
            if isinstance(payload, Response):
                payload.status = status
                return payload
            return json_response(payload, status)
        if result is None:
            return json_response({"ok": True})
        return json_response(result)

    def routes(self) -> list[dict]:
        """Every registered route: method, pattern, doc and the module that owns it."""
        return [{"method": r.method, "pattern": r.pattern, "doc": r.doc, "module": r.module}
                for r in self._routes]
