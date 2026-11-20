"""Router, request helpers, JSON answers and the mapping of exceptions to HTTP errors."""

from __future__ import annotations

import json
import logging
import math

import numpy as np
import pandas as pd
import pytest

from tradingagents.dashboard.http import (
    HttpError,
    Request,
    Response,
    Router,
    error_response,
    json_response,
)
from tradingagents.dataflows.errors import NoMarketDataError
from tradingagents.market.store import DataNotCached


def _req(method, path, query=None, body=b""):
    return Request(method=method, path=path, query=query or {}, params={}, headers={}, body=body)


def _body(resp: Response):
    return json.loads(resp.body.decode("utf-8"))


def _fake_exc(module: str, name: str, **attrs):
    cls = type(name, (Exception,), {"__module__": module})
    exc = cls(attrs.pop("message", "messaggio"))
    for key, value in attrs.items():
        setattr(exc, key, value)
    return exc


# --------------------------------------------------------------------------- router


@pytest.mark.unit
def test_patterns_captures_and_path_capture():
    router = Router()
    seen = {}

    def company(req):
        """Scheda di un'azienda."""
        seen["company"] = dict(req.params)
        return {"ticker": req.params["ticker"]}

    def chart(req):
        seen["chart"] = dict(req.params)
        return {"rest": req.params["rest"]}

    def search(req):
        return {"literal": True}

    router.add("GET", "/api/company/{ticker}", company)
    router.add("GET", "/api/files/{kind}/{rest:path}", chart)
    router.add("GET", "/api/company/search", search)

    resp = router.dispatch(_req("GET", "/api/company/ENI.MI"))
    assert resp.status == 200 and _body(resp) == {"ticker": "ENI.MI"}
    # Captures are URL-decoded.
    resp = router.dispatch(_req("GET", "/api/company/%5EGSPC"))
    assert _body(resp) == {"ticker": "^GSPC"}
    # A literal segment beats a capture regardless of registration order.
    assert _body(router.dispatch(_req("GET", "/api/company/search"))) == {"literal": True}
    # The path capture takes the rest, slashes included.
    resp = router.dispatch(_req("GET", "/api/files/csv/a/b/c.csv"))
    assert _body(resp) == {"rest": "a/b/c.csv"} and seen["chart"]["kind"] == "csv"
    # A one-segment capture never spans a slash.
    assert router.dispatch(_req("GET", "/api/company/A/B")).status == 404
    # HEAD is answered by the GET handler.
    assert router.dispatch(_req("HEAD", "/api/company/X")).status == 200


@pytest.mark.unit
def test_method_mismatch_is_405_with_allow_and_unknown_is_404():
    router = Router()
    router.add("GET", "/api/items/{id}", lambda req: {"id": req.params["id"]})
    router.add("DELETE", "/api/items/{id}", lambda req: None)
    resp = router.dispatch(_req("POST", "/api/items/1"))
    assert resp.status == 405 and _body(resp)["code"] == "method_not_allowed"
    assert resp.headers["Allow"] == "DELETE, GET"
    resp = router.dispatch(_req("GET", "/api/nothing"))
    assert resp.status == 404 and _body(resp) == {"error": "Indirizzo non trovato.",
                                                  "code": "not_found"}


@pytest.mark.unit
def test_three_return_shapes_and_none():
    router = Router()

    @router.get("/a")
    def as_dict(req):
        return {"a": 1}

    @router.get("/b")
    def as_list(req):
        return [1, 2]

    @router.post("/c")
    def as_tuple(req):
        return {"job_id": "x"}, 202

    @router.put("/d")
    def as_response(req):
        return Response(status=201, body=b"ok", content_type="text/plain")

    @router.delete("/e")
    def as_none(req):
        return None

    assert _body(router.dispatch(_req("GET", "/a"))) == {"a": 1}
    assert _body(router.dispatch(_req("GET", "/b"))) == [1, 2]
    resp = router.dispatch(_req("POST", "/c"))
    assert resp.status == 202 and _body(resp) == {"job_id": "x"}
    resp = router.dispatch(_req("PUT", "/d"))
    assert resp.status == 201 and resp.body == b"ok" and resp.content_type == "text/plain"
    assert _body(router.dispatch(_req("DELETE", "/e"))) == {"ok": True}


@pytest.mark.unit
def test_route_list_reports_method_pattern_doc_and_module():
    router = Router()

    def documented(req):
        """Prima riga della descrizione.

        Il resto non compare.
        """

    router.add("GET", "/api/x", documented)
    router.add("POST", "/api/y", lambda req: None, doc="Descrizione esplicita")
    routes = router.routes()
    assert routes[0] == {"method": "GET", "pattern": "/api/x", "doc": "Prima riga della descrizione.",
                         "module": "test_dashboard_http"}
    assert routes[1]["doc"] == "Descrizione esplicita" and routes[1]["method"] == "POST"
    with pytest.raises(ValueError):
        router.add("GET", "/api/x", documented)
    with pytest.raises(ValueError):
        router.add("GET", "no-slash", documented)
    with pytest.raises(ValueError):
        router.add("GET", "/api/{a}/{a}", documented)


# --------------------------------------------------------------------------- request


@pytest.mark.unit
def test_request_json_and_arg():
    assert _req("POST", "/", body=b"").json() == {}
    assert _req("POST", "/", body=b'{"a": 1}').json() == {"a": 1}
    for bad in (b"[1, 2]", b"{oops", b"\xff\xfe"):
        with pytest.raises(HttpError) as info:
            _req("POST", "/", body=bad).json()
        assert info.value.status == 400 and info.value.code == "bad_json"

    req = _req("GET", "/", {"n": "5", "x": "abc", "blank": " ", "flag": "si", "off": "0"})
    assert req.arg("n", cast=int) == 5
    assert req.arg("missing", 7, cast=int) == 7
    assert req.arg("blank", "def") == "def"
    assert req.arg("flag", cast=bool) is True and req.arg("off", cast=bool) is False
    with pytest.raises(HttpError) as info:
        req.arg("x", cast=int)
    assert info.value.status == 400 and "x" in info.value.message
    with pytest.raises(HttpError):
        req.arg("x", cast=bool)

    def italian(value):
        raise ValueError("Il valore deve essere positivo.")

    with pytest.raises(HttpError) as info:
        req.arg("n", cast=italian)
    assert info.value.message == "Il valore deve essere positivo."


# --------------------------------------------------------------------------- JSON


@pytest.mark.unit
def test_json_response_never_emits_nan_or_infinity():
    payload = {
        "nan": float("nan"), "inf": math.inf, "ninf": -math.inf, "np": np.float64("nan"),
        "series": pd.Series([1.0, np.nan], index=pd.to_datetime(["2026-01-02", "2026-01-05"])),
        "nested": [{"x": np.inf}], "ok": 1.5, "when": pd.Timestamp("2026-01-02"),
    }
    resp = json_response(payload, 201)
    text = resp.body.decode("utf-8")
    assert "NaN" not in text and "Infinity" not in text
    data = json.loads(text)
    assert resp.status == 201 and resp.content_type.startswith("application/json")
    assert data["nan"] is None and data["inf"] is None and data["ninf"] is None
    assert data["np"] is None and data["nested"] == [{"x": None}] and data["ok"] == 1.5
    assert data["series"] == {"dates": ["2026-01-02", "2026-01-05"], "values": [1.0, None]}
    assert data["when"] == "2026-01-02"
    assert json.loads(json_response({"t": "perché"}).body.decode("utf-8")) == {"t": "perché"}


# --------------------------------------------------------------------------- error mapping


@pytest.mark.unit
def test_every_exception_type_maps_to_its_status_and_code(caplog):
    cases = [
        (HttpError(418, "Sono una teiera.", "teapot", {"hint": "x"}), 418, "teapot"),
        (ValueError("Ticker non valido."), 400, "bad_request"),
        (DataNotCached("ACME: prezzi non ancora scaricati."), 409, "not_cached"),
        (NoMarketDataError("ZZZZ", "ZZZZ", "nessun prezzo"), 404, "no_data"),
        (_fake_exc("tradingagents.broker.orders", "GuardError",
                   message="Importo oltre il massimo."), 422, "guard"),
        (_fake_exc("tradingagents.broker.etoro", "EtoroError", message="eToro non risponde",
                   status=503, request_id="r-1"), 502, "broker"),
        (_fake_exc("tradingagents.broker.etoro", "EtoroError", message="Chiavi non valide",
                   status=401), 401, "broker"),
        (_fake_exc("tradingagents.broker.etoro", "EtoroError", message="Troppe richieste",
                   status=429), 429, "broker"),
        (_fake_exc("tradingagents.broker.etoro", "EtoroError", message="Rete assente",
                   status=None), 502, "broker"),
    ]
    for exc, status, code in cases:
        resp = error_response(exc)
        data = _body(resp)
        assert (resp.status, data["code"]) == (status, code), exc
        assert data["error"]
    assert _body(error_response(cases[0][0]))["hint"] == "x"
    assert _body(error_response(cases[3][0]))["error"] == "Nessun dato di mercato per ZZZZ: nessun prezzo"
    assert _body(error_response(cases[5][0]))["request_id"] == "r-1"
    assert _body(error_response(cases[4][0]))["error"] == "Importo oltre il massimo."

    # A GuardError that also subclasses ValueError is still a guard error.
    guard_cls = type("GuardError", (ValueError,), {"__module__": "tradingagents.broker.orders"})
    assert error_response(guard_cls("stop")).status == 422

    with caplog.at_level(logging.ERROR, logger="tradingagents.dashboard.http"):
        resp = error_response(KeyError("secret internals"))
    data = _body(resp)
    assert resp.status == 500 and data["code"] == "internal"
    assert "secret" not in data["error"] and "Traceback" not in resp.body.decode("utf-8")
    assert any(rec.exc_info for rec in caplog.records)


@pytest.mark.unit
def test_dispatch_turns_handler_exceptions_into_json_errors():
    router = Router()

    @router.get("/boom")
    def boom(req):
        raise RuntimeError("internal detail")

    @router.get("/bad")
    def bad(req):
        raise ValueError("Valore non valido.")

    resp = router.dispatch(_req("GET", "/boom"))
    assert resp.status == 500 and "internal detail" not in resp.body.decode("utf-8")
    resp = router.dispatch(_req("GET", "/bad"))
    assert resp.status == 400 and _body(resp)["error"] == "Valore non valido."
    # A capture that is not valid UTF-8 once decoded is a bad request, not a crash.
    router.add("GET", "/t/{x}", lambda req: {"x": req.params["x"]})
    assert router.dispatch(_req("GET", "/t/%ff")).status == 400


@pytest.mark.unit
def test_deeply_nested_json_is_a_400_not_a_crash():
    body = b"[" * 200_000 + b"]" * 200_000
    with pytest.raises(HttpError) as info:
        _req("POST", "/x", body=body).json()
    assert info.value.status == 400 and info.value.code == "bad_json"
    nested = b'{"a":' * 200_000 + b"1" + b"}" * 200_000
    with pytest.raises(HttpError):
        _req("POST", "/x", body=nested).json()


@pytest.mark.unit
def test_a_capture_that_is_not_utf8_is_an_italian_400():
    router = Router()
    router.add("GET", "/api/ticker/{ticker}", lambda req: {"t": req.params["ticker"]})
    resp = router.dispatch(_req("GET", "/api/ticker/%ff%fe"))
    assert resp.status == 400 and _body(resp)["code"] == "bad_request"
    assert "codec" not in _body(resp)["error"]
    assert _body(router.dispatch(_req("GET", "/api/ticker/%5EGSPC")))["t"] == "^GSPC"


@pytest.mark.unit
def test_arg_refuses_numbers_that_are_not_finite():
    for raw in ("nan", "NaN", "inf", "-Infinity", "1e999"):
        with pytest.raises(HttpError) as info:
            _req("GET", "/x", {"w": raw}).arg("w", cast=float)
        assert info.value.status == 400 and info.value.code == "bad_request", raw
        assert "w" in info.value.message
    assert _req("GET", "/x", {"w": "0.25"}).arg("w", cast=float) == 0.25


@pytest.mark.unit
def test_json_bodies_refuse_nan_and_infinity():
    for body in (b'{"w": NaN}', b'{"w": Infinity}', b'{"w": [-Infinity]}'):
        with pytest.raises(HttpError) as info:
            _req("POST", "/x", body=body).json()
        assert info.value.status == 400 and info.value.code == "bad_json", body
    assert _req("POST", "/x", body=b'{"w": 1e3}').json() == {"w": 1000.0}
