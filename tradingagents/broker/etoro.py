"""Client for the eToro Public API.

Built only from the official OpenAPI document (version 1.415.0) and the
guides saved under ``~/.tradingagents/dev/etoro_docs``; ``docs/ETORO_API.md``
records which page every request comes from. The client knows nothing about
money management: guards, previews and confirmations live in
:mod:`tradingagents.broker.orders`.

Keys are read from the environment only, never written to disk, never logged
and never placed in an exception message or a ``repr``.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tradingagents import paths

BASE_URL = "https://public-api.etoro.com"
ENVIRONMENTS = ("demo", "real")

Transport = Callable[[str, str, dict, dict | None, dict | None, float], tuple[int, dict, str]]
"""(method, url, headers, query, json_body, timeout) -> (status, response headers, body text).

A transport raises ``TimeoutError`` when the request timed out and any other
exception when the network failed; the client turns both into ``EtoroError``.
"""

MAX_TRIES = 3
_INSTRUMENT_CHUNK = 100
_RATES_CHUNK = 1000
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


# ---------------------------------------------------------------------------
# operations table: one row per operation, the real and the demo path side by side
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Operation:
    """One documented eToro operation with its path in each environment."""

    key: str
    method: str
    real: str
    demo: str
    rate_limit: str
    doc: str

    @property
    def environment_specific(self) -> bool:
        return self.real != self.demo

    def path(self, environment: str) -> str:
        return self.real if environment == "real" else self.demo


_RL_DEFAULT = "60 richieste / 60 s (quota predefinita condivisa)"
_RL_ACCOUNT = "60 richieste / 60 s (quota condivisa tra portfolio, pnl e instrument-breakdown)"
_RL_MARKET = "120 richieste / 60 s (quota condivisa dei dati di mercato)"
_RL_PRETRADE = "20 richieste / 60 s (limite dedicato)"
_RL_EXECUTION = "20 richieste / 60 s (quota condivisa di esecuzione ordini)"
_RL_ORDER_INFO = "60 richieste / 60 s (quota condivisa delle informazioni sugli ordini)"

OPERATIONS: dict[str, Operation] = {
    op.key: op
    for op in (
        Operation("me", "GET", "/api/v1/me", "/api/v1/me", _RL_DEFAULT,
                  "api-reference__identity__get-authenticated-user-profile.md"),
        Operation("portfolio", "GET", "/api/v1/trading/info/portfolio",
                  "/api/v1/trading/info/demo/portfolio", _RL_ACCOUNT,
                  "api-reference__trading--real__get-portfolio-breakdown.md, "
                  "api-reference__trading--demo__get-demo-portfolio-breakdown.md"),
        Operation("pnl", "GET", "/api/v1/trading/info/real/pnl", "/api/v1/trading/info/demo/pnl",
                  _RL_ACCOUNT, "api-reference__trading--{real,demo}__get-account-pnl-and-portfolio-details.md, "
                  "core__guides__calculate-available-cash.md"),
        Operation("instruments", "GET", "/api/v2/market-data/instruments",
                  "/api/v2/market-data/instruments", _RL_MARKET,
                  "api-reference__market-data__search-for-securities-instruments-by-id-or-symbol.md"),
        Operation("search", "GET", "/api/v2/market-data/instruments/search",
                  "/api/v2/market-data/instruments/search", _RL_MARKET,
                  "api-reference__market-data__search-instruments-by-free-text-query.md"),
        Operation("rates", "GET", "/api/v2/market-data/rates", "/api/v2/market-data/rates", _RL_MARKET,
                  "api-reference__market-data__retrieve-bidask-rates-for-one-or-more-instruments.md"),
        Operation("exchanges", "GET", "/api/v1/market-data/exchanges", "/api/v1/market-data/exchanges",
                  _RL_MARKET, "api-reference__market-data__list-supported-exchanges.md"),
        Operation("eligibility", "POST", "/api/v2/trading/info/eligibility",
                  "/api/v2/trading/info/demo/eligibility", _RL_PRETRADE,
                  "api-reference__trading--{real,demo}__check-instrument-trading-eligibility.md"),
        Operation("costs", "POST", "/api/v2/trading/info/costs", "/api/v2/trading/info/demo/costs",
                  _RL_PRETRADE, "api-reference__trading--{real,demo}__get-what-if-trading-cost-breakdown.md"),
        Operation("create_order", "POST", "/api/v2/trading/execution/orders",
                  "/api/v2/trading/execution/demo/orders", _RL_EXECUTION,
                  "api-reference__trading--{real,demo}__create-an-order.md, core__guides__market-orders.md"),
        Operation("order_lookup", "GET", "/api/v2/trading/info/orders:lookup",
                  "/api/v2/trading/info/demo/orders:lookup", _RL_ORDER_INFO,
                  "api-reference__trading--{real,demo}__get-order-information-and-position-details.md"),
        Operation("close_position", "POST",
                  "/api/v1/trading/execution/market-close-orders/positions/{positionId}",
                  "/api/v1/trading/execution/demo/market-close-orders/positions/{positionId}",
                  _RL_EXECUTION, "api-reference__trading--real__close-position-by-units.md, "
                  "api-reference__trading--demo__close-demo-position-by-units.md"),
        Operation("close_order", "GET", "/api/v1/trading/info/real/close-orders/{orderId}",
                  "/api/v1/trading/info/demo/close-orders/{orderId}", _RL_ORDER_INFO,
                  "api-reference__trading--{real,demo}__get-close-order-information-and-closed-position-details.md"),
        Operation("cancel_order", "DELETE", "/api/v2/trading/execution/orders/{orderId}",
                  "/api/v2/trading/execution/demo/orders/{orderId}", _RL_EXECUTION,
                  "api-reference__trading--{real,demo}__cancels-an-order-before-it-is-executed.md"),
    )
}

# The close-position body spells the instrument field differently in the two environments.
CLOSE_INSTRUMENT_FIELD = {"real": "InstrumentId", "demo": "InstrumentID"}

# The only body fields this integration ever sends when opening a position. The last three are
# optional protection levels (create-an-order and what-if-cost pages): a fixed stop loss and a
# take profit, as absolute rates. A trailing stop is deliberately not accepted.
OPEN_ORDER_FIELDS = frozenset(
    {"action", "transaction", "instrumentId", "orderType", "leverage", "amount", "orderCurrency",
     "units", "settlementType", "stopLossRate", "takeProfitRate", "stopLossType"}
)


def _template_regex(template: str) -> re.Pattern:
    pattern = re.sub(r"\\\{[A-Za-z]+\\\}", r"[^/]+", re.escape(template))
    return re.compile("^" + pattern + "$")


_REAL_ONLY = tuple(_template_regex(op.real) for op in OPERATIONS.values() if op.environment_specific)
_DEMO_ONLY = tuple(_template_regex(op.demo) for op in OPERATIONS.values() if op.environment_specific)


def check_environment(path: str, environment: str) -> None:
    """Refuse a path that belongs to the other environment (raises ``EtoroError``).

    Besides the table, a demo client refuses every trading path without a ``/demo/``
    segment (every demo trading operation has one) and a real client every ``/demo/`` path.
    """
    if environment not in ENVIRONMENTS:
        raise EtoroError(f"Ambiente eToro sconosciuto: {environment!r}.", kind="config")
    forbidden = _REAL_ONLY if environment == "demo" else _DEMO_ONLY
    wrong = any(rx.match(path) for rx in forbidden)
    if environment == "real" and "/demo/" in path:
        wrong = True
    if environment == "demo" and "/trading/" in path and "/demo/" not in path:
        wrong = True
    if wrong:
        raise EtoroError(
            f"Bloccato: il percorso {path} appartiene all'altro ambiente (configurazione: {environment}).",
            kind="environment",
        )


def path_for(key: str, environment: str, **params: int) -> str:
    """The path of an operation in one environment, with its path parameters filled in."""
    op = OPERATIONS[key]
    template = op.path(environment)
    for name, value in params.items():
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"Identificativo non valido per {name}: deve essere un intero positivo.")
        template = template.replace("{" + name + "}", str(value))
    if "{" in template:
        raise ValueError(f"Parametro mancante nel percorso {template}.")
    check_environment(template, environment)
    return template


# ---------------------------------------------------------------------------
# errors and configuration
# ---------------------------------------------------------------------------

_STATUS_TEXT = {
    400: "eToro ha rifiutato la richiesta perché non valida",
    401: "chiavi eToro non valide, scadute o dell'ambiente sbagliato "
         "(una chiave Demo non funziona sul conto reale e viceversa)",
    403: "permesso negato: la chiave non ha il permesso necessario (per gli ordini serve 'Write')",
    404: "risorsa non trovata su eToro",
    422: "richiesta incompleta: manca l'identificativo x-request-id",
    429: "troppe richieste a eToro in poco tempo: aspetta un minuto e riprova",
}


class EtoroError(Exception):
    """A failed eToro request, explained in Italian. Never contains a key.

    ``kind`` is ``"http"`` (eToro answered with an error status), ``"timeout"``,
    ``"network"``, ``"invalid_response"``, ``"environment"`` or ``"config"``.
    """

    def __init__(self, message: str, *, status: int | None = None, code: str = "",
                 request_id: str = "", kind: str = "http", body: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.request_id = request_id
        self.kind = kind
        self.body = body

    @property
    def outcome_unknown(self) -> bool:
        """True when a write may or may not have reached eToro.

        Timeout, network failure, unreadable answer, 429, 5xx and any status that is
        neither a success nor a client error (a redirect is never followed).
        """
        if self.kind in ("timeout", "network", "invalid_response"):
            return True
        if self.status is None:
            return False
        return self.status == 429 or self.status >= 500 or self.status < 400

    def to_dict(self) -> dict:
        return {"status": self.status, "code": self.code, "message": self.message,
                "request_id": self.request_id, "kind": self.kind}


def _clean_key(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} mancante.")
    value = value.strip()
    if any(ch.isspace() or ord(ch) < 32 for ch in value):
        raise ValueError(f"{name} contiene spazi o caratteri di controllo: copiala di nuovo dal sito eToro.")
    return value


@dataclass(frozen=True, repr=False)
class EtoroConfig:
    """Credentials and endpoint for one environment ("demo" or "real")."""

    api_key: str
    user_key: str
    environment: str = "demo"
    base_url: str = BASE_URL
    timeout: float = 15.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "api_key", _clean_key(self.api_key, "ETORO_API_KEY"))
        object.__setattr__(self, "user_key", _clean_key(self.user_key, "ETORO_USER_KEY"))
        env = str(self.environment).strip().lower()
        if env not in ENVIRONMENTS:
            raise ValueError(f"ETORO_ENV deve essere 'demo' oppure 'real', non {self.environment!r}.")
        object.__setattr__(self, "environment", env)
        base = str(self.base_url).rstrip("/")
        if not base.startswith("https://"):
            raise ValueError("L'indirizzo dell'API eToro deve iniziare con https://.")
        object.__setattr__(self, "base_url", base)
        if not (isinstance(self.timeout, (int, float)) and math.isfinite(self.timeout) and self.timeout > 0):
            raise ValueError("Il timeout deve essere un numero di secondi positivo.")

    def __repr__(self) -> str:
        return (f"EtoroConfig(api_key='***', user_key='***', environment={self.environment!r}, "
                f"base_url={self.base_url!r}, timeout={self.timeout!r})")

    __str__ = __repr__

    def __reduce__(self):
        raise TypeError("EtoroConfig contiene le chiavi e non può essere serializzata.")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> EtoroConfig | None:
        """Read ETORO_API_KEY, ETORO_USER_KEY and ETORO_ENV (default "demo"); None when a key is missing."""
        source = os.environ if env is None else env
        api_key = (source.get("ETORO_API_KEY") or "").strip()
        user_key = (source.get("ETORO_USER_KEY") or "").strip()
        if not api_key or not user_key:
            return None
        environment = (source.get("ETORO_ENV") or "demo").strip().lower() or "demo"
        return cls(api_key=api_key, user_key=user_key, environment=environment)


# ---------------------------------------------------------------------------
# transport
# ---------------------------------------------------------------------------


def requests_transport(method: str, url: str, headers: dict, query: dict | None,
                       json_body: dict | None, timeout: float) -> tuple[int, dict, str]:
    """The default transport (``requests``); redirects are never followed so the keys stay put."""
    import requests

    try:
        resp = requests.request(method, url, headers=headers, params=query, json=json_body,
                                timeout=timeout, allow_redirects=False)
    except requests.Timeout:
        raise TimeoutError("timeout") from None
    except requests.RequestException as exc:
        raise ConnectionError(type(exc).__name__) from None
    return resp.status_code, dict(resp.headers), resp.text


def _encode_query(query: Mapping[str, Any] | None) -> dict | None:
    if not query:
        return None
    out: dict[str, str] = {}
    for name, value in query.items():
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            # style=form, explode=false in the OpenAPI document: one comma-separated value
            out[name] = ",".join(str(v) for v in value)
        else:
            out[name] = str(value)
    return out or None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def check_open_order(body: Mapping[str, Any]) -> None:
    """Refuse any open-order body outside the narrow subset this integration allows (``ValueError``)."""
    extra = set(body) - OPEN_ORDER_FIELDS
    if extra:
        raise ValueError(f"Campi non ammessi nell'ordine: {', '.join(sorted(extra))}.")
    if body.get("action") != "open" or body.get("transaction") != "buy":
        raise ValueError("Sono ammessi solo ordini di acquisto che aprono una posizione.")
    if body.get("orderType") != "mkt":
        raise ValueError("È ammesso solo l'ordine a mercato (mkt).")
    leverage = body.get("leverage")
    if isinstance(leverage, bool) or not isinstance(leverage, int) or leverage != 1:
        raise ValueError("La leva deve essere 1.")
    iid = body.get("instrumentId")
    if isinstance(iid, bool) or not isinstance(iid, int) or iid <= 0:
        raise ValueError("instrumentId deve essere un intero positivo.")
    has_amount = body.get("amount") is not None
    has_units = body.get("units") is not None
    if has_amount == has_units:
        raise ValueError("Serve esattamente uno tra importo e unità.")
    raw_size = body.get("amount") if has_amount else body.get("units")
    size = _num(raw_size) if isinstance(raw_size, (int, float)) else None
    if size is None or size <= 0:
        raise ValueError("La dimensione dell'ordine deve essere un numero positivo.")
    if has_amount and body.get("orderCurrency") != "usd":
        raise ValueError("Un ordine per importo deve avere orderCurrency 'usd'.")
    if has_units and "orderCurrency" in body:
        raise ValueError("orderCurrency si usa solo con l'importo.")
    if "settlementType" in body and body["settlementType"] not in ("real", "cfd"):
        raise ValueError("settlementType ammesso solo come 'real' o 'cfd'.")
    rates: dict[str, float] = {}
    for name in ("stopLossRate", "takeProfitRate"):
        if name not in body:
            continue
        raw = body[name]
        value = _num(raw) if isinstance(raw, (int, float)) else None
        if value is None or value <= 0:
            raise ValueError(f"{name} deve essere un numero finito maggiore di zero.")
        rates[name] = value
    if len(rates) == 2 and rates["stopLossRate"] >= rates["takeProfitRate"]:
        raise ValueError("Lo stop loss deve stare sotto il take profit.")
    if "stopLossType" in body:
        if body["stopLossType"] != "fixed":
            raise ValueError("È ammesso solo lo stop loss fisso (stopLossType 'fixed'), non quello mobile.")
        if "stopLossRate" not in rates:
            raise ValueError("stopLossType richiede stopLossRate.")


# ---------------------------------------------------------------------------
# client
# ---------------------------------------------------------------------------


class EtoroClient:
    """Thin, typed access to the eToro operations listed in ``OPERATIONS``."""

    def __init__(self, config: EtoroConfig, *, transport: Transport | None = None,
                 sleep: Callable[[float], None] | None = None, max_tries: int = MAX_TRIES,
                 backoff: float = 1.0) -> None:
        if not isinstance(config, EtoroConfig):
            raise TypeError("Serve una EtoroConfig.")
        self._config = config
        self._transport = transport or requests_transport
        self._sleep = sleep or time.sleep
        self._max_tries = max(1, int(max_tries))
        self._backoff = float(backoff)
        self._exchange_names: dict[int, str] | None = None

    def __repr__(self) -> str:
        return f"EtoroClient(environment={self._config.environment!r})"

    @property
    def config(self) -> EtoroConfig:
        return self._config

    @property
    def environment(self) -> str:
        return self._config.environment

    def secret_values(self) -> tuple[str, str]:
        """The two key strings, so that logs and messages can be scrubbed of them."""
        return (self._config.api_key, self._config.user_key)

    def scrub(self, text: str) -> str:
        for secret in self.secret_values():
            if secret:
                text = text.replace(secret, "***")
        return text

    def _scrub_data(self, value: Any) -> Any:
        """A copy of parsed JSON with every key string replaced, in keys and values."""
        if isinstance(value, dict):
            return {self.scrub(str(k)): self._scrub_data(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._scrub_data(v) for v in value]
        if isinstance(value, str):
            return self.scrub(value)
        return value

    # -- plumbing ----------------------------------------------------------

    def _headers(self, request_id: str, with_body: bool) -> dict:
        headers = {
            "x-api-key": self._config.api_key,
            "x-user-key": self._config.user_key,
            "x-request-id": request_id,
            "Accept": "application/json",
        }
        if with_body:
            headers["Content-Type"] = "application/json"
        return headers

    def _call(self, key: str, *, path_params: Mapping[str, int] | None = None,
              query: Mapping[str, Any] | None = None, body: Mapping[str, Any] | None = None,
              request_id: str | None = None, accept: Sequence[int] = ()) -> Any:
        op = OPERATIONS[key]
        environment = self._config.environment
        path = path_for(key, environment, **dict(path_params or {}))
        url = self._config.base_url + path
        params = _encode_query(query)
        json_body = dict(body) if body is not None else None
        tries = self._max_tries if op.method == "GET" else 1
        if request_id is not None and not _UUID_RE.match(str(request_id)):
            raise ValueError("L'identificativo della richiesta deve essere un UUID.")
        for attempt in range(1, tries + 1):
            rid = request_id if (request_id and attempt == 1) else str(uuid.uuid4())
            check_environment(path, environment)
            headers = self._headers(rid, json_body is not None)
            failure: EtoroError | None = None
            try:
                status, resp_headers, text = self._transport(
                    op.method, url, headers, params, json_body, self._config.timeout)
            except EtoroError:
                raise
            except TimeoutError:
                failure = EtoroError(
                    f"Nessuna risposta da eToro entro {self._config.timeout:g} secondi ({op.method} {path}).",
                    kind="timeout", request_id=rid)
            except Exception as exc:  # any transport failure becomes an EtoroError
                failure = EtoroError(
                    f"Errore di rete verso eToro ({op.method} {path}): {self.scrub(type(exc).__name__)}.",
                    kind="network", request_id=rid)
            if failure is not None:
                # raised outside the handler so that no reference to the original exception
                # (whose text could contain anything) survives in __context__
                raise failure
            status = int(status)
            retryable = status == 429 or status >= 500
            if retryable and attempt < tries:
                self._sleep(self._retry_delay(attempt, resp_headers))
                continue
            if 200 <= status < 300 or status in accept:
                return self._parse_object(text, status, rid, op, path)
            raise self._error(status, text, rid, op, path)
        raise AssertionError("unreachable")

    def _parse_object(self, text: str, status: int, request_id: str, op: Operation, path: str) -> dict:
        """The JSON object of a success answer; anything else is an ``invalid_response``."""
        if not text or not text.strip():
            return {}
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict):
            return data
        raise EtoroError(f"eToro ha risposto in un formato inatteso ({op.method} {path}).",
                         status=status, kind="invalid_response", request_id=request_id)

    def _retry_delay(self, attempt: int, headers: Mapping[str, Any] | None) -> float:
        for name, value in (headers or {}).items():
            if str(name).lower() == "retry-after":
                seconds = _num(value)
                if seconds is not None and 0 <= seconds <= 60:
                    return seconds
        return self._backoff * (2 ** (attempt - 1))

    def _error(self, status: int, text: str, request_id: str, op: Operation, path: str) -> EtoroError:
        data: Any = None
        try:
            data = json.loads(text) if text else None
        except ValueError:
            data = None
        code, server_message = "", ""
        if isinstance(data, dict):
            if isinstance(data.get("error"), dict):  # apiErrorEnvelope / StandardErrorResponse
                code = str(data["error"].get("code") or "")
                server_message = str(data["error"].get("message") or "")
            elif "errorCode" in data or "errorMessage" in data:  # gatewayErrorEnvelope
                code = str(data.get("errorCode") or "")
                server_message = str(data.get("errorMessage") or "")
            elif "title" in data or "detail" in data:  # ProblemDetails
                code = str(data.get("title") or "")
                server_message = str(data.get("detail") or data.get("title") or "")
        explanation = _STATUS_TEXT.get(status) or (
            "errore interno di eToro" if status >= 500 else "eToro ha risposto con un errore")
        message = f"{explanation[0].upper()}{explanation[1:]} (HTTP {status}"
        message += f", codice {code})" if code else ")"
        if server_message:
            message += f": {server_message[:300]}"
        message = self.scrub(f"{message} [{op.method} {path}]")
        body = (self._scrub_data(data) if isinstance(data, (dict, list))
                else (self.scrub(text[:500]) if text else None))
        return EtoroError(message, status=status, code=self.scrub(code), request_id=request_id,
                          kind="http", body=body)

    # -- account -----------------------------------------------------------

    def me(self) -> dict:
        """The authenticated user: username, account ids and the scopes of the key."""
        return self._call("me")

    def portfolio(self) -> dict:
        """Positions, pending orders, mirrors and credit of the configured environment."""
        return self._call("portfolio")

    def pnl(self) -> dict:
        """Like ``portfolio`` plus unrealised profit and loss per position."""
        return self._call("pnl")

    # -- market data -------------------------------------------------------

    def instruments(self, *, symbols: Sequence[str] | None = None, ids: Sequence[int] | None = None,
                    max_pages: int = 50) -> list[dict]:
        """Instrument metadata by eToro symbol or by instrument id (all pages)."""
        if symbols and ids:
            raise ValueError("Indica i simboli oppure gli identificativi, non entrambi.")
        if symbols:
            values = [str(s).strip() for s in symbols if str(s).strip()]
            chunks = [("symbols", values[i:i + _INSTRUMENT_CHUNK])
                      for i in range(0, len(values), _INSTRUMENT_CHUNK)]
        elif ids:
            values_i = [_positive_int(i, "instrumentId") for i in ids]
            chunks = [("instrumentsIds", values_i[i:i + _INSTRUMENT_CHUNK])
                      for i in range(0, len(values_i), _INSTRUMENT_CHUNK)]
        else:
            chunks = [("", [])]
        results: list[dict] = []
        for name, chunk in chunks:
            token: str | None = None
            for _ in range(max_pages):
                query: dict[str, Any] = {"pageSize": _INSTRUMENT_CHUNK}
                if name:
                    query[name] = chunk
                if token:
                    query["pageToken"] = token
                try:
                    data = self._call("instruments", query=query)
                except EtoroError as exc:
                    if exc.status == 404:  # documented: no instrument matches the criteria
                        break
                    raise
                results.extend(r for r in (data.get("results") or []) if isinstance(r, dict))
                pagination = data.get("pagination") or {}
                token = pagination.get("nextPageToken")
                if not pagination.get("hasNext") or not token:
                    break
        return results

    def search(self, query: str, limit: int = 10) -> list[dict]:
        """Free-text instrument search (name or symbol), most relevant first."""
        text = str(query or "").strip()
        if not 1 <= len(text) <= 100:
            raise ValueError("Il testo da cercare deve avere da 1 a 100 caratteri.")
        limit = min(50, max(1, int(limit)))
        data = self._call("search", query={"query": text, "limit": limit})
        return [r for r in (data.get("results") or []) if isinstance(r, dict)]

    def rates(self, ids: Sequence[int]) -> dict[int, dict]:
        """Current bid and ask by instrument id; instruments without a rate are absent."""
        values = [_positive_int(i, "instrumentId") for i in ids]
        out: dict[int, dict] = {}
        for i in range(0, len(values), _RATES_CHUNK):
            try:
                data = self._call("rates", query={"instrumentIds": values[i:i + _RATES_CHUNK]})
            except EtoroError as exc:
                if exc.status == 404:  # documented: no data for any of the requested ids
                    continue
                raise
            for row in data.get("results") or []:
                if isinstance(row, dict) and row.get("instrumentId") is not None:
                    out[int(row["instrumentId"])] = row
        return out

    def exchanges(self) -> dict[int, str]:
        """Exchange id -> description, read once per client (it practically never changes)."""
        if self._exchange_names is None:
            data = self._call("exchanges")
            names: dict[int, str] = {}
            for row in data.get("exchangeInfo") or []:
                if isinstance(row, dict) and row.get("exchangeID") is not None:
                    names[int(row["exchangeID"])] = str(row.get("exchangeDescription") or "")
            self._exchange_names = names
        return dict(self._exchange_names)

    # -- pre-trade ---------------------------------------------------------

    def eligibility(self, *, symbols: Sequence[str] | None = None,
                    ids: Sequence[int] | None = None) -> dict:
        """Trading configuration of up to 100 instruments for this account."""
        id_list = [_positive_int(i, "instrumentId") for i in (ids or [])]
        sym_list = [str(s).strip() for s in (symbols or []) if str(s).strip()]
        if not id_list and not sym_list:
            raise ValueError("Serve almeno un simbolo o un identificativo.")
        if len(id_list) + len(sym_list) > 100:
            raise ValueError("Al massimo 100 strumenti per richiesta.")
        body: dict[str, Any] = {"currency": "USD"}
        if id_list:
            body["instrumentIds"] = id_list
        if sym_list:
            body["symbols"] = sym_list
        return self._call("eligibility", body=body)

    def costs(self, order: Mapping) -> dict:
        """What-if cost breakdown of an open order (same body as ``create_order``).

        The costs request schema is the same unified order request as create-an-order and lists
        ``stopLossRate``, ``takeProfitRate`` and ``stopLossType``, so the body is sent unchanged.
        """
        check_open_order(order)
        return self._call("costs", body=dict(order))

    # -- execution ---------------------------------------------------------

    def create_order(self, order: Mapping, *, request_id: str) -> dict:
        """Send one market order. Never retried: on a timeout look it up by ``reference_id``."""
        check_open_order(order)
        if not request_id:
            raise ValueError("Serve un identificativo della richiesta (UUID).")
        return self._call("create_order", body=dict(order), request_id=request_id)

    def order(self, *, order_id: int | None = None, reference_id: str | None = None) -> dict:
        """Status and executions of an order, by order id or by the request id used to send it."""
        if (order_id is None) == (reference_id is None):
            raise ValueError("Indica l'identificativo dell'ordine oppure il riferimento, uno solo.")
        if order_id is not None:
            query: dict[str, Any] = {"orderId": _positive_int(order_id, "orderId")}
        else:
            if not _UUID_RE.match(str(reference_id)):
                raise ValueError("Il riferimento deve essere l'UUID usato all'invio.")
            query = {"referenceId": str(reference_id)}
        return self._call("order_lookup", query=query)

    def close_position(self, position_id: int, instrument_id: int, *, units: float | None = None,
                       request_id: str) -> dict:
        """Close a whole position (``units=None``) or part of it. Never retried."""
        if not request_id:
            raise ValueError("Serve un identificativo della richiesta (UUID).")
        body: dict[str, Any] = {
            CLOSE_INSTRUMENT_FIELD[self.environment]: _positive_int(instrument_id, "instrumentId")}
        if units is not None:
            size = _num(units)
            if size is None or size <= 0:
                raise ValueError("Le unità da chiudere devono essere un numero positivo.")
            body["UnitsToDeduct"] = size
        return self._call("close_position", path_params={"positionId": _positive_int(position_id, "positionId")},
                          body=body, request_id=request_id)

    def close_order(self, order_id: int) -> dict:
        """Status of a close order and the units actually closed."""
        return self._call("close_order", path_params={"orderId": _positive_int(order_id, "orderId")})

    def cancel_order(self, order_id: int, *, request_id: str) -> dict:
        """Ask eToro to cancel an order that has not been executed yet. Never retried."""
        if not request_id:
            raise ValueError("Serve un identificativo della richiesta (UUID).")
        return self._call("cancel_order", path_params={"orderId": _positive_int(order_id, "orderId")},
                          request_id=request_id)


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} deve essere un intero positivo.")
    try:
        out = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} deve essere un intero positivo.") from None
    if out <= 0 or (isinstance(value, float) and value != out):
        raise ValueError(f"{name} deve essere un intero positivo.")
    return out


# ---------------------------------------------------------------------------
# eToro instrument -> Yahoo ticker
# ---------------------------------------------------------------------------

SYMBOL_MAP_FILE = "symbol_map.json"
_US_EXCHANGE_PREFIXES = ("NASDAQ", "NYSE")
_US_TICKER = re.compile(r"^[A-Z]{1,5}$")
_CRYPTO_CODE = re.compile(r"^[A-Z0-9]{2,6}$")


def load_symbol_overrides(path: str | os.PathLike | None = None) -> dict[str, str]:
    """User fixes in ``<broker dir>/symbol_map.json``: {"<eToro symbol or instrumentId>": "<Yahoo ticker>"}.

    A missing file is an empty map; a broken one raises ``ValueError`` with an Italian message.
    """
    from tradingagents.market.symbols import normalise_ticker

    file = Path(path) if path is not None else paths.broker_dir() / SYMBOL_MAP_FILE
    if not file.exists():
        return {}
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Il file {file} non è un JSON leggibile: {exc}.") from None
    if not isinstance(data, dict):
        raise ValueError(f"Il file {file} deve contenere un oggetto {{\"simbolo eToro\": \"ticker Yahoo\"}}.")
    out: dict[str, str] = {}
    for key, value in data.items():
        out[str(key).strip().upper()] = normalise_ticker(str(value))
    return out


def instrument_field(instrument: Mapping, *names: str) -> Any:
    for name in names:
        if instrument.get(name) is not None:
            return instrument[name]
    return None


def builtin_yahoo_symbol(instrument: Mapping, *, exchange_name: str | None = None) -> str | None:
    """The Yahoo ticker when the mapping is certain without user help, else None.

    US stocks and ETFs (listed on an exchange whose eToro description starts with
    NASDAQ or NYSE and is not a Euronext market, plain 1-5 letter symbol) keep their
    symbol. Crypto coins become ``<COIN>-USD`` only for the coins the rest of the
    workstation already maps that way (``dataflows.symbol_utils``): Yahoo lists many
    other coins under suffixed tickers, so a plain ``<COIN>-USD`` could be another
    coin. Everything else needs an entry in the overrides file.
    """
    from tradingagents.dataflows.symbol_utils import crypto_base

    symbol = str(instrument_field(instrument, "symbol", "Symbol") or "").strip().upper()
    kind = str(instrument_field(instrument, "type", "Type") or "").strip().lower()
    if not symbol:
        return None
    if kind == "crypto":
        if _CRYPTO_CODE.match(symbol) and crypto_base(f"{symbol}-USD") == symbol:
            return f"{symbol}-USD"
        return None
    if kind in ("stocks", "etf") and exchange_name and _US_TICKER.match(symbol):
        name = exchange_name.strip().upper()
        if name.startswith(_US_EXCHANGE_PREFIXES) and "EURONEXT" not in name:
            return symbol
    return None


def yahoo_symbol(instrument: Mapping, *, exchange_name: str | None = None,
                 overrides: Mapping[str, str] | None = None) -> str | None:
    """Map an eToro instrument (symbol, type, exchangeId) to the workstation's Yahoo ticker, or None."""
    if overrides is None:
        try:
            overrides = load_symbol_overrides()
        except ValueError:
            overrides = {}
    iid = instrument_field(instrument, "instrumentId", "instrumentID", "InstrumentID")
    symbol = str(instrument_field(instrument, "symbol", "Symbol") or "").strip().upper()
    for key in (str(iid) if iid is not None else "", symbol):
        if key and key in overrides:
            return overrides[key]
    return builtin_yahoo_symbol(instrument, exchange_name=exchange_name)
