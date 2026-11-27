"""Everything between a click and an eToro order: preview, guards, confirmation, submission, audit.

The flow is always the same. ``preview`` reads the instrument, its trading
configuration, the live price, eToro's own cost estimate and the available
cash, applies every guard and returns a summary plus a single-use confirm
token valid for two minutes. ``submit`` accepts that token only once,
re-checks every guard, sends exactly one request and then follows the order
by its reference id. Nothing is ever retried automatically. Every step is
appended to ``<broker dir>/audit-YYYY-MM.jsonl`` without the keys.

Only one kind of order exists here: buy, at market, leverage 1, optionally with
a fixed stop loss and a take profit (see ``OrderTicket``). Short selling,
leverage, trailing stops and limit orders are deliberately not offered.

Stop loss and take profit are given as percentages of the live ask. ``preview``
turns them into absolute rates, puts them in the order body (so they are part of
the confirm-token fingerprint) and ``submit`` sends exactly those rates: it never
recomputes them, and it refuses if the price has already crossed one of them.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import math
import os
import secrets
import threading
import time
import uuid
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from tradingagents import paths
from tradingagents.broker.etoro import (
    CLOSE_INSTRUMENT_FIELD,
    EtoroClient,
    EtoroConfig,
    EtoroError,
    Transport,
    builtin_yahoo_symbol,
    check_open_order,
    instrument_field,
    load_symbol_overrides,
    yahoo_symbol,
)
from tradingagents.quant.util import to_jsonable

DEFAULT_MAX_ORDER_USD = 500.0
# eToro's own EUR/USD instrument (Forex, symbol "EURUSD"), found read only with the instruments and
# search endpoints on the demo account: used only to cross-check the exchange rate of another source.
EURUSD_INSTRUMENT_ID = 1
# Allowed distance of the protection levels from the ask, as fractions (BOT_SPEC 9.4).
STOP_LOSS_PCT_RANGE = (0.005, 0.10)
TAKE_PROFIT_PCT_RANGE = (0.005, 0.20)
TOKEN_TTL_SECONDS = 120.0
POLL_INTERVAL_SECONDS = 1.0
POLL_TIMEOUT_SECONDS = 20.0

# Status ids of GET .../orders:lookup (create-an-order and order-information pages).
STATUS_LABELS = {
    1: "ricevuto",
    2: "inviato al mercato",
    3: "eseguito",
    4: "rifiutato",
    5: "eseguito in parte",
    6: "annullamento in corso",
    7: "annullato",
    8: "scaduto",
    9: "annullato dopo un'esecuzione parziale",
    10: "rifiutato dopo un'esecuzione parziale",
    11: "in attesa dell'apertura del mercato",
    12: "in attesa del prezzo di attivazione",
}
OPEN_FINAL_STATUS_IDS = frozenset({3, 4, 5, 7, 8, 9, 10})
# Close orders: the close-orders page lists 5 (partially filled) as still pending.
CLOSE_FINAL_STATUS_IDS = frozenset({3, 4, 7, 8, 9, 10})
_OUTCOMES = {3: "filled", 4: "rejected", 5: "partially_filled", 7: "canceled", 8: "expired",
             9: "canceled", 10: "rejected"}

SETTLEMENT_TYPE_IDS = {0: "cfd", 1: "real", 2: "swap", 3: "marginTrade", 4: "realFutures"}
SETTLEMENT_LABELS = {
    "real": "strumento reale: possiedi davvero l'azione, l'ETF o la cripto",
    "cfd": "CFD: un contratto sul prezzo, non possiedi lo strumento e paghi costi notturni",
}
_COST_LABELS = {
    "markup": "ricarico di eToro sul prezzo o sul cambio",
    "marketSpread": "spread di mercato (già nel prezzo)",
    "transactionFee": "commissione di esecuzione",
    "overnightFee": "costo per ogni notte di apertura",
    "overWeekendFee": "costo per il fine settimana",
    "sdrt": "imposta di bollo britannica (SDRT)",
}
_RECURRING_COSTS = frozenset({"overnightFee", "overWeekendFee"})
_ON_TOP_COSTS = frozenset({"transactionFee", "sdrt"})
_SENSITIVE_PARTS = ("key", "secret", "password", "authorization", "cookie", "token")
_EPS = 1e-9


class GuardError(Exception):
    """An order stopped by a safety rule; the message explains the rule in Italian."""

    def __init__(self, message: str, *, rule: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.rule = rule


@dataclass
class OrderTicket:
    """A buy order as the user asked for it: one instrument, a size in USD or in units.

    Always action "open", transaction "buy", orderType "mkt", leverage 1. Optionally a fixed
    stop loss and/or a take profit, as fractions of the ask at preview time (0.026 = 2.6%):
    stop loss 0.5%..10% below, take profit 0.5%..20% above. Without them the ticket, its
    dict, its order body and its fingerprint are exactly those of a plain market order.
    """

    symbol: str
    instrument_id: int
    amount_usd: float | None = None
    units: float | None = None
    note: str = ""
    stop_loss_pct: float | None = None
    take_profit_pct: float | None = None

    def validate(self) -> None:
        if not isinstance(self.symbol, str) or not self.symbol.strip():
            raise GuardError("Manca il simbolo dello strumento.", rule="ticket")
        iid = self.instrument_id
        if isinstance(iid, bool) or not isinstance(iid, int) or iid <= 0:
            raise GuardError("L'identificativo eToro dello strumento deve essere un intero positivo.",
                             rule="ticket")
        if (self.amount_usd is None) == (self.units is None):
            raise GuardError("Indica l'importo in dollari oppure il numero di unità: uno solo dei due.",
                             rule="ticket")
        size = self.amount_usd if self.amount_usd is not None else self.units
        if isinstance(size, bool) or not isinstance(size, (int, float)) or not math.isfinite(size) or size <= 0:
            raise GuardError("La dimensione dell'ordine deve essere un numero maggiore di zero.", rule="ticket")
        if not isinstance(self.note, str):
            raise GuardError("La nota deve essere un testo.", rule="ticket")
        for label, value, (low, high) in (("lo stop loss", self.stop_loss_pct, STOP_LOSS_PCT_RANGE),
                                          ("il take profit", self.take_profit_pct, TAKE_PROFIT_PCT_RANGE)):
            if value is None:
                continue
            if (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                    or not low <= value <= high):
                raise GuardError(f"Per {label} indica una percentuale tra {low:.1%} e {high:.0%} del prezzo "
                                 f"(come frazione, per esempio {low:g}).", rule="ticket")

    def to_dict(self) -> dict:
        out = {
            "symbol": str(self.symbol).strip().upper(),
            "instrument_id": self.instrument_id,
            "amount_usd": None if self.amount_usd is None else float(self.amount_usd),
            "units": None if self.units is None else float(self.units),
            "note": self.note,
        }
        # Only when set, so that a plain ticket keeps its old dict, fingerprint and audit lines.
        if self.stop_loss_pct is not None:
            out["stop_loss_pct"] = float(self.stop_loss_pct)
        if self.take_profit_pct is not None:
            out["take_profit_pct"] = float(self.take_profit_pct)
        return out


def build_order_body(ticket: OrderTicket, *, settlement_type: str | None = None,
                     stop_loss_rate: float | None = None, take_profit_rate: float | None = None) -> dict:
    """The JSON body of the create-order request, with only the documented fields this desk uses.

    The rates are absolute prices and must be given exactly when the ticket asks for the
    matching percentage: ``stopLossRate`` (with ``stopLossType`` "fixed") and ``takeProfitRate``.
    """
    ticket.validate()
    if ((ticket.stop_loss_pct is None) != (stop_loss_rate is None)
            or (ticket.take_profit_pct is None) != (take_profit_rate is None)):
        raise GuardError("I livelli di stop loss e take profit non corrispondono alle percentuali "
                         "dell'ordine.", rule="ticket")
    body: dict[str, Any] = {
        "action": "open",
        "transaction": "buy",
        "instrumentId": int(ticket.instrument_id),
        "orderType": "mkt",
        "leverage": 1,
    }
    if ticket.amount_usd is not None:
        body["amount"] = float(ticket.amount_usd)
        body["orderCurrency"] = "usd"
    else:
        body["units"] = float(ticket.units)
    if settlement_type is not None:
        if settlement_type not in ("real", "cfd"):
            raise GuardError("Tipo di regolamento non ammesso.", rule="settlement")
        body["settlementType"] = settlement_type
    if stop_loss_rate is not None:
        body["stopLossRate"] = float(stop_loss_rate)
        body["stopLossType"] = "fixed"
    if take_profit_rate is not None:
        body["takeProfitRate"] = float(take_profit_rate)
    check_open_order(body)
    return body


def _round_rate(value: float, instrument: Mapping, reference: float) -> float:
    """Round a protection level to the instrument's price precision.

    When the instrument metadata carries ``precision`` (and ``aboveDollarPrecision`` for prices of
    one dollar or more) that many decimals are kept; otherwise 6 significant digits.
    """
    decimals = None
    names = ("aboveDollarPrecision", "AboveDollarPrecision") if reference >= 1 else ()
    for name in (*names, "precision", "Precision"):
        candidate = _int(instrument.get(name)) if isinstance(instrument, Mapping) else None
        if candidate is not None and 0 <= candidate <= 10:
            decimals = candidate
            break
    if decimals is not None:
        return round(value, decimals)
    return float(f"{value:.6g}")


# ---------------------------------------------------------------------------
# reading eToro answers
# ---------------------------------------------------------------------------


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _int(value: Any) -> int | None:
    number = _num(value)
    return int(number) if number is not None and number == int(number) else None


def _get(row: Mapping, *names: str) -> Any:
    return instrument_field(row, *names) if isinstance(row, Mapping) else None


def _portfolio_root(pnl: Mapping) -> Mapping:
    root = pnl.get("clientPortfolio") if isinstance(pnl, Mapping) else None
    return root if isinstance(root, Mapping) else (pnl if isinstance(pnl, Mapping) else {})


def _rows(root: Mapping, name: str) -> list[Mapping]:
    value = root.get(name)
    return [r for r in value if isinstance(r, Mapping)] if isinstance(value, list) else []


def available_cash(pnl: Mapping) -> dict:
    """Credit minus pending orders, with the formula of the official 'Calculate Available Cash' guide.

    ``ordersForOpen`` counts only manual orders (mirror id 0); an order without a mirror id is
    counted too, which can only make the result smaller. ``orders`` counts every row.
    """
    root = _portfolio_root(pnl)
    credit = _num(_get(root, "credit", "credits"))
    pending_open = 0.0
    for order in _rows(root, "ordersForOpen"):
        mirror = _int(_get(order, "mirrorId", "mirrorID"))
        if mirror in (0, None):
            pending_open += _num(order.get("amount")) or 0.0
    pending_mit = sum(_num(o.get("amount")) or 0.0 for o in _rows(root, "orders"))
    available = None if credit is None else credit - (pending_open + pending_mit)
    return {"credit": credit, "pending_open_orders": pending_open, "pending_mit_orders": pending_mit,
            "available": available, "currency": "USD"}


def _summarize_costs(response: Mapping | None) -> dict:
    items = []
    entry_usd = 0.0
    on_top_usd = 0.0
    overnight = weekend = None
    other_currency = False
    for row in (response or {}).get("costs") or []:
        if not isinstance(row, Mapping):
            continue
        kind = str(row.get("costType") or "")
        value = _num(row.get("value"))
        if value is None:
            value = _num(row.get("amount"))  # older documentation name of the same field
        currency = str(row.get("currency") or "").upper()
        items.append({"type": kind, "label": _COST_LABELS.get(kind, kind), "value": value,
                      "currency": currency, "recurring": kind in _RECURRING_COSTS})
        if value is None:
            continue
        if currency != "USD":
            other_currency = True
            continue
        if kind == "overnightFee":
            overnight = value
        elif kind == "overWeekendFee":
            weekend = value
        else:
            entry_usd += value
            if kind in _ON_TOP_COSTS:
                on_top_usd += value
    return {"items": items, "entry_cost_usd": entry_usd, "on_top_usd": on_top_usd,
            "overnight_fee_usd": overnight, "over_weekend_fee_usd": weekend,
            "other_currency": other_currency, "last_updated": (response or {}).get("lastUpdated")}


def settlement_choice(entry: Mapping) -> dict:
    """Which settlement a long, leverage-1 order would use, from the eligibility answer.

    Only "real" available: it is used and settlementType is not sent. Several available and
    "real" among them: "real" is sent explicitly. Only "cfd": it would be a CFD (guarded by
    ``allow_cfd``). Configurations flagged ``isPotential`` (need a questionnaire) do not count.
    """
    available: dict[str, Mapping] = {}
    potential: list[str] = []
    for config in entry.get("leverageConfigs") or []:
        if not isinstance(config, Mapping):
            continue
        if str(config.get("direction") or "").strip().lower() != "long":
            continue
        levels = {_int(v) for v in (config.get("leverageValues") or [])}
        if 1 not in levels:
            continue
        settlement = str(config.get("settlementType") or "").strip().lower()
        if config.get("isPotential"):
            potential.append(settlement)
            continue
        available.setdefault(settlement, config)
    names = set(available)
    chosen: str | None = None
    send = False
    if "real" in names:
        chosen, send = "real", names != {"real"}
    elif "cfd" in names:
        chosen, send = "cfd", names != {"cfd"}
    return {"available": sorted(names), "potential": sorted(set(potential)), "chosen": chosen,
            "send": send, "config": available.get(chosen) if chosen else None}


def _quantity_kind(entry: Mapping) -> str:
    text = str(entry.get("unitsQuantityType") or "").lower()
    if "fraction" in text:
        return "fractional"
    if "whole" in text:
        return "whole"
    return "unknown"


def _order_sizing(entry: Mapping) -> str:
    text = str(entry.get("allowedOrderQuantityType") or "").lower().replace("_", "")
    if text == "unitsonly":
        return "units"
    if text == "amountonly":
        return "amount"
    return "all"


def _executions(info: Mapping) -> list[dict]:
    out = []
    for row in info.get("positionExecutions") or []:
        if not isinstance(row, Mapping):
            continue
        opening = row.get("openingData") if isinstance(row.get("openingData"), Mapping) else {}
        out.append({
            "position_id": row.get("positionId"),
            "state": row.get("state"),
            "units": _num(opening.get("units")) if opening.get("units") is not None else _num(row.get("remainingUnits")),
            "avg_price": _num(opening.get("avgPrice")),
            "invested_usd": _num(row.get("investedAmountCurrency")),
            "fees": _num(opening.get("fees")),
            "taxes": _num(opening.get("taxes")),
            "executed_at": opening.get("executionTime"),
        })
    return out


def _status_of(info: Mapping | None) -> tuple[int | None, dict]:
    status = info.get("status") if isinstance(info, Mapping) else None
    status = status if isinstance(status, Mapping) else {}
    return _int(status.get("id")), status


# ---------------------------------------------------------------------------
# audit log
# ---------------------------------------------------------------------------


def _scrub(value: Any, secret_values: tuple[str, ...]) -> Any:
    if isinstance(value, Mapping):
        out = {}
        for key, item in value.items():
            name = str(key).lower()
            if any(part in name for part in _SENSITIVE_PARTS):
                continue
            out[str(key)] = _scrub(item, secret_values)
        return out
    if isinstance(value, (list, tuple)):
        return [_scrub(v, secret_values) for v in value]
    if isinstance(value, str):
        for secret in secret_values:
            if secret:
                value = value.replace(secret, "***")
        return value
    return value


class AuditLog:
    """Append-only JSON lines under ``<dir>/audit-YYYY-MM.jsonl``, keys removed."""

    def __init__(self, directory: str | os.PathLike, *, now: Callable[[], datetime],
                 secret_values: tuple[str, ...] = ()) -> None:
        self.directory = Path(directory)
        self._now = now
        self._secrets = tuple(s for s in secret_values if s)
        self._lock = threading.Lock()

    def path_for(self, when: datetime) -> Path:
        return self.directory / f"audit-{when:%Y-%m}.jsonl"

    def write(self, event: str, **fields: Any) -> None:
        when = self._now()
        line = {"ts": when.isoformat(), "event": event, **fields}
        text = json.dumps(to_jsonable(_scrub(line, self._secrets), digits=None), ensure_ascii=False)
        for secret in self._secrets:
            text = text.replace(secret, "***")
        with self._lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            with open(self.path_for(when), "a", encoding="utf-8", newline="\n") as handle:
                handle.write(text + "\n")


# ---------------------------------------------------------------------------
# the desk
# ---------------------------------------------------------------------------


@dataclass
class _Pending:
    kind: str
    environment: str
    ticket: dict
    body: dict
    fingerprint: str
    created: datetime
    expires: datetime
    extra: dict = field(default_factory=dict)
    used: bool = False


_PNL_OPEN_SLACK_SECONDS = 120.0


def _parse_time(value: Any) -> datetime | None:
    """An ISO timestamp as an aware UTC datetime; ``None`` when it is missing or unreadable."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    return when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when.astimezone(timezone.utc)


def position_ids_on(pnl: Mapping, instrument_id: int) -> list[int]:
    """Ids of every position of the P&L on ``instrument_id`` (whatever their kind)."""
    out = []
    for row in _rows(_portfolio_root(pnl), "positions"):
        if _int(_get(row, "instrumentID", "instrumentId")) != instrument_id:
            continue
        pid = _int(_get(row, "positionID", "positionId"))
        if pid is not None:
            out.append(pid)
    return out


def positions_of_order(pnl: Mapping, order_id: int | None, instrument_id: int, *,
                       exclude: Collection[int] = (), not_before: datetime | None = None,
                       order_type: int | None = None) -> list[dict]:
    """The open long manual positions of the P&L that were opened by ``order_id`` on ``instrument_id``.

    A P&L position carries ``orderID`` (and ``orderType``) of the order that opened it. An id of 0
    or a missing one (positions without an order) never matches, and neither does a position of
    another instrument, a short one or a CopyTrader one. Besides:

    * ``exclude``: ids of positions that were already open before the order was sent never match
      (an old position of another order type can carry the same number);
    * ``not_before``: the position must have been opened at or after ``not_before`` minus 120
      seconds; a position without a readable ``openDateTime`` does not match;
    * ``order_type``: when given (the create answer carried it) the position must have it too.
    """
    if isinstance(order_id, bool) or not isinstance(order_id, int) or order_id <= 0:
        return []
    skip = set(exclude)
    earliest = None if not_before is None else not_before - timedelta(seconds=_PNL_OPEN_SLACK_SECONDS)
    out = []
    for row in _rows(_portfolio_root(pnl), "positions"):
        if _int(_get(row, "orderID", "orderId")) != order_id:
            continue
        if _int(_get(row, "instrumentID", "instrumentId")) != instrument_id:
            continue
        if _int(_get(row, "mirrorID", "mirrorId")) not in (0, None) or row.get("isBuy") is False:
            continue
        position_id = _int(_get(row, "positionID", "positionId"))
        if position_id is not None and position_id in skip:
            continue
        if earliest is not None:
            opened = _parse_time(row.get("openDateTime"))
            if opened is None or opened < earliest:
                continue
        if order_type is not None and _int(_get(row, "orderType", "orderTYPE")) != order_type:
            continue
        rate = _num(row.get("openRate"))
        out.append({"position_id": position_id, "state": "open",
                    "units": _num(row.get("units")), "avg_price": rate, "open_rate": rate,
                    "invested_usd": _num(row.get("amount")), "fees": None, "taxes": None,
                    "executed_at": row.get("openDateTime"), "opened": row.get("openDateTime")})
    return out


class _OpenFollowUp:
    """Follows one sent open order: by reference id, then by order id, then in the account P&L.

    eToro's ``orders:lookup`` by ``referenceId`` can answer 404 ("No external operation was found")
    for an order that was executed, while the lookup by ``orderId`` finds it. So after a 404, and
    only when the create-order answer gave the order id, the order id is looked up, and when that
    answers 404 too the P&L is searched for a position opened by that order id (BOT_SPEC 9.6).
    Everything here is read only: nothing is ever sent again. Without an order id (lost answer)
    only the reference id is used and the P&L is never used to guess.
    """

    def __init__(self, desk: OrderDesk, client: EtoroClient, *, ticket: Mapping, request_id: str,
                 order_id: int | None, existing_ids: Collection[int] = (), sent_at: datetime | None = None,
                 order_type: int | None = None) -> None:
        self._desk = desk
        self._client = client
        self._ticket = ticket
        self._request_id = request_id
        self._order_id = order_id
        self._existing_ids = tuple(existing_ids)
        self._sent_at = sent_at
        self._order_type = order_type
        self._by_order_id = False
        self.pnl_checks = 0
        self.positions: list[dict] = []

    def fetch(self) -> Mapping:
        try:
            if self._by_order_id and self._order_id:
                return self._client.order(order_id=self._order_id)
            return self._client.order(reference_id=self._request_id)
        except EtoroError as exc:
            if exc.status != 404 or not self._order_id:
                raise
            error = exc
        if not self._by_order_id:
            self._by_order_id = True
            self._desk._safe_audit("response", stage="lookup_by_order_id", ticket=self._ticket,
                                   request_id=self._request_id, order_id=self._order_id,
                                   note="la verifica con il riferimento ha risposto 404: provo con il numero ordine")
            try:
                return self._client.order(order_id=self._order_id)
            except EtoroError as exc:
                if exc.status != 404:
                    raise
                error = exc
        found = self._search_pnl()
        if found:
            self.positions = found
            return {"orderId": self._order_id, "status": {"id": 3, "name": "Filled", "errorCode": 0},
                    "positionExecutions": [], "reconciledFromPnl": True}
        raise error

    def _search_pnl(self) -> list[dict]:
        self.pnl_checks += 1
        desk = self._desk
        try:
            found = positions_of_order(self._client.pnl(), self._order_id, int(self._ticket["instrument_id"]),
                                       exclude=self._existing_ids, not_before=self._sent_at or self._desk._now(),
                                       order_type=self._order_type)
        except Exception as exc:  # read only and best effort: a failure here must not hide the outcome
            reason = exc.message if isinstance(exc, EtoroError) else type(exc).__name__
            desk._safe_audit("response", stage="reconcile", ticket=self._ticket, request_id=self._request_id,
                             order_id=self._order_id, check=self.pnl_checks, found=False,
                             error=f"P&L non leggibile: {reason}")
            return []
        desk._safe_audit("response", stage="reconcile", ticket=self._ticket, request_id=self._request_id,
                         order_id=self._order_id, check=self.pnl_checks, found=bool(found),
                         position_ids=[p["position_id"] for p in found])
        return found

    def amend(self, result: dict) -> None:
        """Say in the result that the P&L was used, with the positions it showed."""
        if self.positions:
            ids = ", ".join(str(p["position_id"]) for p in self.positions)
            result.update(ok=True, outcome="filled", final=True, uncertain=False, status_id=3,
                          status=STATUS_LABELS[3], positions=self.positions, reconciled_from_pnl=True,
                          message=(f"Ordine {self._order_id} eseguito: lo stato dell'ordine non era leggibile da "
                                   f"eToro (HTTP 404), ma il P&L del conto mostra la posizione aperta da questo "
                                   f"ordine (posizioni: {ids})."))
        elif self.pnl_checks:
            result["pnl_checks"] = self.pnl_checks
            result["message"] += (f" Ho cercato anche nel P&L del conto ({self.pnl_checks} controlli): nessuna "
                                  "posizione aperta da questo ordine, per ora.")


def _fingerprint(kind: str, environment: str, ticket: Mapping, body: Mapping) -> str:
    payload = json.dumps({"kind": kind, "environment": environment, "ticket": ticket, "body": body},
                         sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _flag(value: str | None) -> bool:
    return str(value or "").strip() == "1"


def _switch(explicit: Any, raw: str | None) -> bool:
    """An explicit bool wins; anything else that is not None must read exactly "1" (so "0" stays off)."""
    if explicit is None:
        return _flag(raw)
    if isinstance(explicit, bool):
        return explicit
    return _flag(str(explicit))


class OrderDesk:
    """Previews, guards and sends eToro orders for one configured client."""

    def __init__(self, client: EtoroClient | None, *, max_order_usd: float | None = None,
                 allow_real: bool | None = None, allow_cfd: bool | None = None,
                 audit_dir: str | os.PathLike | None = None,
                 now: Callable[[], datetime] | None = None,
                 sleep: Callable[[float], None] | None = None,
                 environ: Mapping[str, str] | None = None,
                 token_ttl: float = TOKEN_TTL_SECONDS,
                 poll_interval: float = POLL_INTERVAL_SECONDS,
                 poll_timeout: float = POLL_TIMEOUT_SECONDS,
                 config_error: str = "") -> None:
        env = os.environ if environ is None else environ
        self._warnings: list[str] = []
        self.client = client
        self.config_error = config_error
        if max_order_usd is None:
            raw = env.get("ETORO_MAX_ORDER_USD")
            max_order_usd = DEFAULT_MAX_ORDER_USD
            if raw not in (None, ""):
                parsed = _num(raw)
                if parsed is not None and parsed > 0:
                    max_order_usd = parsed
                else:
                    self._warnings.append(
                        f"ETORO_MAX_ORDER_USD={raw!r} non è un importo valido: uso {DEFAULT_MAX_ORDER_USD:g} USD.")
        cap = _num(max_order_usd)
        if cap is None or cap <= 0:
            raise ValueError("Il tetto per ordine deve essere un importo positivo in dollari.")
        self.max_order_usd = cap
        self.allow_real = _switch(allow_real, env.get("ETORO_ALLOW_REAL_TRADING"))
        self.allow_cfd = _switch(allow_cfd, env.get("ETORO_ALLOW_CFD"))
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._sleep = sleep or time.sleep
        self._ttl = float(token_ttl)
        self._poll_interval = float(poll_interval)
        self._poll_timeout = float(poll_timeout)
        secret_values = client.secret_values() if client is not None else ()
        self._audit_log = AuditLog(audit_dir if audit_dir is not None else paths.broker_dir(),
                                   now=self._now, secret_values=secret_values)
        self._pending: dict[str, _Pending] = {}
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        env = self.client.environment if self.client is not None else None
        return f"OrderDesk(environment={env!r}, max_order_usd={self.max_order_usd:g})"

    # -- helpers -------------------------------------------------------------

    @property
    def environment(self) -> str | None:
        return self.client.environment if self.client is not None else None

    @property
    def audit_dir(self) -> Path:
        return self._audit_log.directory

    def _require_client(self) -> EtoroClient:
        if self.client is None:
            reason = f" ({self.config_error})" if self.config_error else ""
            raise GuardError(
                "eToro non è configurato: aggiungi ETORO_API_KEY e ETORO_USER_KEY al file .env" + reason + ".",
                rule="not_configured")
        return self.client

    def _check_real(self) -> None:
        if self.environment == "real" and not self.allow_real:
            raise GuardError(
                "Il conto reale è bloccato: gli ordini veri partono solo se nel file .env c'è "
                "ETORO_ALLOW_REAL_TRADING=1. Prova prima con il conto demo (ETORO_ENV=demo).",
                rule="real_not_allowed")

    def _audit(self, event: str, **fields: Any) -> None:
        self._audit_log.write(event, environment=self.environment, **fields)

    def _audit_or_refuse(self, event: str, **fields: Any) -> None:
        try:
            self._audit(event, **fields)
        except OSError as exc:
            raise GuardError(
                f"Non riesco a scrivere il registro degli ordini in {self.audit_dir} ({type(exc).__name__}): "
                "senza registro l'ordine non parte.", rule="audit") from None

    def _safe_audit(self, event: str, **fields: Any) -> None:
        with contextlib.suppress(OSError):
            self._audit(event, **fields)

    def exchange_name(self, instrument: Mapping) -> str | None:
        """The eToro exchange description of an instrument, ``None`` when unknown."""
        return self._exchange_name(instrument)

    def _exchange_name(self, instrument: Mapping) -> str | None:
        exchange_id = _int(_get(instrument, "exchangeId", "exchangeID"))
        if exchange_id is None or self.client is None:
            return None
        try:
            return self.client.exchanges().get(exchange_id)
        except EtoroError:
            return None

    def _issue_token(self, kind: str, ticket: dict, body: dict, extra: dict) -> _Pending:
        now = self._now()
        environment = self.environment or ""
        pending = _Pending(kind=kind, environment=environment, ticket=copy.deepcopy(ticket),
                           body=copy.deepcopy(body), fingerprint=_fingerprint(kind, environment, ticket, body),
                           created=now, expires=now + timedelta(seconds=self._ttl), extra=dict(extra))
        token = secrets.token_urlsafe(32)
        with self._lock:
            horizon = now - timedelta(days=1)
            for old in [t for t, p in self._pending.items() if p.expires < horizon]:
                del self._pending[old]
            self._pending[token] = pending
        pending.extra["token"] = token
        return pending

    def _consume(self, token: str, kind: str, ticket: OrderTicket | Mapping | None) -> _Pending:
        if not isinstance(token, str) or not token:
            raise GuardError("Manca il codice di conferma: rifai l'anteprima.", rule="token_unknown")
        with self._lock:
            pending = self._pending.get(token)
            if pending is None or pending.kind != kind:
                raise GuardError("Codice di conferma sconosciuto: rifai l'anteprima dell'ordine.",
                                 rule="token_unknown")
            if pending.used:
                raise GuardError("Questo codice di conferma è già stato usato: ogni anteprima vale per un "
                                 "solo invio. Rifai l'anteprima se vuoi un altro ordine.", rule="token_used")
            pending.used = True
            if self._now() >= pending.expires:
                raise GuardError(f"Il codice di conferma è scaduto (vale {self._ttl:g} secondi): "
                                 "rifai l'anteprima, i prezzi nel frattempo possono essere cambiati.",
                                 rule="token_expired")
            if pending.environment != (self.environment or ""):
                raise GuardError("Il codice di conferma è stato creato per un altro ambiente.",
                                 rule="token_mismatch")
            stored = _fingerprint(pending.kind, pending.environment, pending.ticket, pending.body)
            if stored != pending.fingerprint:
                raise GuardError("L'ordine confermato non corrisponde all'anteprima.", rule="token_mismatch")
            if ticket is not None:
                given = ticket.to_dict() if isinstance(ticket, OrderTicket) else dict(ticket)
                if given != pending.ticket:
                    raise GuardError("Il codice di conferma è stato creato per un ordine diverso da "
                                     "questo: rifai l'anteprima.", rule="token_mismatch")
        return pending

    def _poll(self, fetch: Callable[[], Mapping], is_final: Callable[[Mapping], bool]
              ) -> tuple[Mapping | None, EtoroError | None, int]:
        deadline = self._now() + timedelta(seconds=self._poll_timeout)
        last: Mapping | None = None
        last_error: EtoroError | None = None
        lookups = 0
        while True:
            lookups += 1
            try:
                last = fetch()
                last_error = None
            except EtoroError as exc:
                last_error = exc
                if exc.status is not None and 400 <= exc.status < 500 and exc.status not in (404, 429):
                    break
            if last is not None and is_final(last):
                break
            if self._now() >= deadline:
                break
            self._sleep(self._poll_interval)
        return last, last_error, lookups

    # -- read only -----------------------------------------------------------

    def status(self) -> dict:
        """Configuration and identity of the eToro connection (never the keys)."""
        out: dict[str, Any] = {
            "configured": self.client is not None,
            "environment": self.environment,
            "real_trading_allowed": self.allow_real,
            "cfd_allowed": self.allow_cfd,
            "max_order_usd": self.max_order_usd,
            "username": None,
            "scopes": [],
            "error": self.config_error or None,
            "warnings": list(self._warnings),
            "audit_dir": str(self.audit_dir),
        }
        if self.client is None:
            out["notes"] = ["Per collegare eToro crea le chiavi (vedi docs/ETORO_API.md) e mettile nel file .env."]
            return to_jsonable(out)
        try:
            me = self.client.me()
            out["username"] = me.get("username")
            out["scopes"] = [str(s) for s in (me.get("scopes") or [])]
        except EtoroError as exc:
            out["error"] = exc.message
        notes = []
        if self.environment == "demo":
            notes.append("Ambiente demo: gli ordini usano denaro virtuale.")
        elif self.allow_real:
            notes.append("Ambiente reale con ordini abilitati: ogni ordine usa denaro vero.")
        else:
            notes.append("Ambiente reale in sola lettura: gli ordini sono bloccati (ETORO_ALLOW_REAL_TRADING non è 1).")
        out["notes"] = notes
        return to_jsonable(out)

    def eurusd_quote(self) -> dict:
        """eToro's own EUR/USD quote (read only): bid, ask and mid, from the rates of the EURUSD instrument.

        Raises ``GuardError`` (rule ``no_price``) when eToro gives no usable bid and ask.
        """
        client = self._require_client()
        row = client.rates([EURUSD_INSTRUMENT_ID]).get(EURUSD_INSTRUMENT_ID) or {}
        bid, ask = _num(row.get("bid")), _num(row.get("ask"))
        if bid is None or ask is None or bid <= 0 or ask <= 0 or bid > ask * 1.01:
            raise GuardError("eToro non fornisce ora una quotazione EUR/USD utilizzabile.", rule="no_price")
        return to_jsonable({"instrument_id": EURUSD_INSTRUMENT_ID, "bid": bid, "ask": ask, "mid": (bid + ask) / 2.0,
                            "date": row.get("date"), "quote_type": row.get("quoteType")})

    def positions(self) -> dict:
        """Open manual positions with names, live bid, value, profit and weight, plus available cash."""
        client = self._require_client()
        pnl = client.pnl()
        root = _portfolio_root(pnl)
        warnings: list[str] = []
        notes = [
            "Valore e profitto vengono dai campi ufficiali del P&L di eToro (importo investito più "
            "profitto non realizzato, in dollari). eToro non documenta come convertire unità × prezzo "
            "in dollari per gli strumenti quotati in altre valute, quindi questo calcolo non viene fatto qui.",
            "Il prezzo 'bid' è quello attuale di eToro nella valuta dello strumento; può essere ritardato.",
            "Liquidità disponibile = credito meno gli ordini in attesa (formula della guida ufficiale eToro).",
        ]
        raw_positions = root.get("positions")
        readable = isinstance(raw_positions, list) and all(isinstance(r, Mapping) for r in raw_positions)
        if not readable:
            warnings.append("eToro non ha dato un elenco di posizioni leggibile: l'elenco può essere incompleto.")
        rows = [p for p in _rows(root, "positions") if _int(_get(p, "mirrorID", "mirrorId")) in (0, None)]
        ids = sorted({i for i in (_int(_get(p, "instrumentID", "instrumentId")) for p in rows) if i})
        instruments: dict[int, Mapping] = {}
        rates: dict[int, dict] = {}
        if ids:
            try:
                for item in client.instruments(ids=ids):
                    iid = _int(item.get("instrumentId"))
                    if iid:
                        instruments[iid] = item
            except EtoroError as exc:
                warnings.append(f"Nomi degli strumenti non disponibili: {exc.message}")
            try:
                rates = client.rates(ids)
            except EtoroError as exc:
                warnings.append(f"Prezzi attuali non disponibili: {exc.message}")
        try:
            overrides = load_symbol_overrides()
        except ValueError as exc:
            overrides = {}
            warnings.append(str(exc))
        account_currency = _int(root.get("accountCurrencyId"))
        if account_currency not in (None, 1):
            warnings.append(f"La valuta del conto ha codice {account_currency}, non 1 (USD): i valori "
                            "sono nella valuta del conto.")
        positions = []
        for p in rows:
            iid = _int(_get(p, "instrumentID", "instrumentId"))
            item = instruments.get(iid or -1, {})
            rate = rates.get(iid or -1, {})
            amount = _num(p.get("amount"))
            unreal = p.get("unrealizedPnL") if isinstance(p.get("unrealizedPnL"), Mapping) else None
            profit = _num(unreal.get("pnL")) if unreal else _num(p.get("pnL"))
            value = amount + profit if amount is not None and profit is not None else None
            settlement_id = _int(_get(p, "settlementTypeID", "settlementTypeId"))
            symbol = item.get("symbol")
            yahoo = yahoo_symbol(item, exchange_name=self._exchange_name(item), overrides=overrides) if item else None
            positions.append({
                "position_id": _int(_get(p, "positionID", "positionId")),
                "order_id": _int(_get(p, "orderID", "orderId")),
                "order_type": _int(_get(p, "orderType", "orderTYPE")),
                "instrument_id": iid,
                "symbol": symbol,
                "name": item.get("displayName"),
                "type": item.get("type"),
                "yahoo": yahoo,
                "units": _num(p.get("units")),
                "open_rate": _num(p.get("openRate")),
                "opened": p.get("openDateTime"),
                "is_buy": p.get("isBuy"),
                "leverage": _num(p.get("leverage")),
                "settlement": SETTLEMENT_TYPE_IDS.get(settlement_id) if settlement_id is not None else None,
                "invested": amount,
                "bid": _num(rate.get("bid")),
                "rate_time": rate.get("date"),
                "quote_type": rate.get("quoteType"),
                "value": value,
                "exposure": _num(unreal.get("exposureInAccountCurrency")) if unreal else None,
                "profit": profit,
                "profit_pct": profit / amount if profit is not None and amount else None,
                "fees": _num(p.get("totalFees")),
                "weight": None,
            })
        cash = available_cash(pnl)
        values = [p["value"] for p in positions]
        known = all(v is not None for v in values)
        value_total = sum(v for v in values if v is not None)
        total = value_total + (cash["available"] or 0.0) if known else None
        for p in positions:
            if total and p["value"] is not None:
                p["weight"] = p["value"] / total
        if not known:
            warnings.append("Per alcune posizioni eToro non ha fornito il profitto non realizzato: "
                            "valore e peso non sono calcolabili.")
        mirrors = _rows(root, "mirrors")
        if mirrors:
            notes.append(f"Hai {len(mirrors)} CopyTrader attivi: le loro posizioni non sono elencate qui.")
        unmapped = sorted({str(p["symbol"]) for p in positions if p["symbol"] and not p["yahoo"]})
        if unmapped:
            notes.append("Simboli senza corrispondenza Yahoo certa: " + ", ".join(unmapped) + ". Puoi "
                         "aggiungerli nel file symbol_map.json della cartella broker.")
        return to_jsonable({
            "environment": self.environment,
            "currency": "USD",
            "as_of": self._now(),
            "positions": positions,
            "positions_readable": readable,
            "cash": cash,
            "invested": sum(p["invested"] or 0.0 for p in positions),
            "value": value_total if known else None,
            "profit": sum(p["profit"] or 0.0 for p in positions) if known else None,
            "total": total,
            "mirrors": len(mirrors),
            "unmapped": unmapped,
            "warnings": warnings,
            "notes": notes,
        })

    # -- opening ---------------------------------------------------------------

    def _open_plan(self, ticket: OrderTicket, *, with_costs: bool,
                   locked_rates: tuple[float | None, float | None] | None = None) -> dict:
        """Run every guard and build the order body.

        With a stop loss and/or take profit on the ticket the rates are computed from the live ask
        (``ask * (1 - stop_loss_pct)``, ``ask * (1 + take_profit_pct)``, rounded by ``_round_rate``)
        unless ``locked_rates`` (stop, take profit) is given: ``submit`` passes the rates stored at
        preview time, which are never recomputed and are checked against the current bid and ask.
        """
        client = self._require_client()
        self._check_real()
        ticket.validate()
        warnings: list[str] = []
        if ticket.amount_usd is not None and ticket.amount_usd > self.max_order_usd + _EPS:
            raise GuardError(f"L'importo di {ticket.amount_usd:,.2f} USD supera il tetto per ordine di "
                             f"{self.max_order_usd:,.2f} USD (ETORO_MAX_ORDER_USD).", rule="cap")
        iid = ticket.instrument_id
        found = [i for i in client.instruments(ids=[iid]) if _int(i.get("instrumentId")) == iid]
        if not found:
            raise GuardError(f"eToro non conosce lo strumento con identificativo {iid}.", rule="instrument")
        instrument = found[0]
        etoro_symbol = str(instrument.get("symbol") or "").strip().upper()
        if etoro_symbol != ticket.to_dict()["symbol"]:
            raise GuardError(f"Il simbolo {ticket.symbol!r} non corrisponde allo strumento {iid} "
                             f"({etoro_symbol or 'senza simbolo'}): controlla l'ordine.", rule="instrument")
        answer = client.eligibility(ids=[iid])
        entries = [e for e in answer.get("eligibilities") or []
                   if isinstance(e, Mapping) and _int(e.get("instrumentId")) == iid]
        if not entries:
            raise GuardError(f"eToro non dà la configurazione di trading per {etoro_symbol}: "
                             "lo strumento non è negoziabile da questo conto.", rule="not_tradable")
        entry = entries[0]
        if entry.get("allowOpenPosition") is not True:
            raise GuardError(f"Su {etoro_symbol} in questo momento eToro non permette di aprire posizioni.",
                             rule="not_tradable")
        choice = settlement_choice(entry)
        if choice["chosen"] is None:
            extra = " (servirebbe prima un questionario eToro)" if choice["potential"] else ""
            raise GuardError(f"{etoro_symbol} non si può comprare senza leva da questo conto{extra}.",
                             rule="not_tradable")
        if choice["chosen"] == "cfd" and not self.allow_cfd:
            raise GuardError(f"Per {etoro_symbol} eToro offre solo un CFD (non possiedi lo strumento, paghi "
                             "costi notturni). È bloccato: per permetterlo serve ETORO_ALLOW_CFD=1.",
                             rule="cfd_not_allowed")
        sizing = _order_sizing(entry)
        if sizing == "units" and ticket.amount_usd is not None:
            raise GuardError(f"{etoro_symbol} si compra solo indicando le unità, non l'importo.", rule="sizing")
        if sizing == "amount" and ticket.units is not None:
            raise GuardError(f"{etoro_symbol} si compra solo indicando l'importo in dollari.", rule="sizing")
        rate = client.rates([iid]).get(iid) or {}
        bid, ask = _num(rate.get("bid")), _num(rate.get("ask"))
        if ask is None or ask <= 0:
            raise GuardError(f"eToro non fornisce ora un prezzo per {etoro_symbol}: riprova più tardi.",
                             rule="no_price")
        if str(rate.get("quoteType") or "").lower() == "delayed":
            warnings.append("Il prezzo mostrato è ritardato: quello di esecuzione può essere diverso.")
        exchange_name = self._exchange_name(instrument)
        usd_quoted = builtin_yahoo_symbol(instrument, exchange_name=exchange_name) is not None
        buffer_pct = _num(entry.get("additionalBufferPercent")) or 0.0
        quantity = _quantity_kind(entry)
        minimums = [m for m in (_num(entry.get("minPositionExposure")),
                                _num((choice["config"] or {}).get("minPositionAmount"))) if m is not None]
        min_amount = max(minimums) if minimums else None
        if ticket.amount_usd is not None:
            amount = float(ticket.amount_usd)
            est_units = amount / ask if usd_quoted else None
        else:
            if not usd_quoted:
                raise GuardError(f"Per {etoro_symbol} non è certo che il prezzo sia in dollari: indica "
                                 "l'importo in USD invece delle unità.", rule="sizing")
            est_units = float(ticket.units)
            amount = est_units * ask
            if quantity != "fractional" and abs(est_units - round(est_units)) > _EPS:
                raise GuardError(f"{etoro_symbol} si compra solo a unità intere.", rule="fractional")
            if amount * (1 + buffer_pct / 100) > self.max_order_usd + _EPS:
                raise GuardError(f"{est_units:g} unità costano circa {amount:,.2f} USD: l'ordine supera il "
                                 f"tetto per ordine di {self.max_order_usd:,.2f} USD.", rule="cap")
        if min_amount is not None and amount < min_amount - _EPS:
            raise GuardError(f"L'importo minimo per {etoro_symbol} è {min_amount:,.2f} USD.", rule="minimum")
        if quantity == "whole" and est_units is not None and est_units < 1 - _EPS:
            raise GuardError(f"{etoro_symbol} si compra solo a unità intere e {amount:,.2f} USD non bastano "
                             "per una.", rule="fractional")
        if quantity == "unknown":
            warnings.append("eToro non indica se lo strumento si compra a frazioni di unità.")
        max_units = _num(entry.get("maxUnitsPerOrder"))
        if max_units is not None and est_units is not None and est_units > max_units + _EPS:
            raise GuardError(f"L'ordine supera il massimo di {max_units:g} unità per ordine.", rule="maximum")
        if entry.get("allowEntryOrders") is False:
            warnings.append("A mercato chiuso eToro non accetta ordini su questo strumento: se ora è chiuso "
                            "l'ordine verrà rifiutato.")
        if entry.get("requiresW8Ben"):
            warnings.append("Per questo strumento eToro richiede il modulo fiscale W-8BEN compilato.")
        if choice["chosen"] == "cfd":
            warnings.append("Attenzione: è un CFD, non possiedi lo strumento e paghi un costo ogni notte.")
        if choice["potential"] and "real" in choice["potential"] and choice["chosen"] != "real":
            warnings.append("Lo strumento reale sarebbe disponibile dopo un questionario eToro.")
        stop_rate = target_rate = None
        protection = None
        if ticket.stop_loss_pct is not None or ticket.take_profit_pct is not None:
            if locked_rates is not None:
                stop_rate, target_rate = locked_rates
            else:
                if ticket.stop_loss_pct is not None:
                    stop_rate = _round_rate(ask * (1 - ticket.stop_loss_pct), instrument, ask)
                if ticket.take_profit_pct is not None:
                    target_rate = _round_rate(ask * (1 + ticket.take_profit_pct), instrument, ask)
                # The instrument's price precision can move a level far from the requested percentage:
                # the distances that will really be sent must still be inside the allowed ranges.
                if stop_rate is not None:
                    low, high = STOP_LOSS_PCT_RANGE
                    actual = (ask - stop_rate) / ask
                    if not low - _EPS <= actual <= high + _EPS:
                        raise GuardError(
                            f"Dopo l'arrotondamento alla precisione dello strumento lo stop loss ({stop_rate:g}) "
                            f"dista {actual:.2%} dal prezzo 'ask' ({ask:g}), fuori dai limiti {low:.1%}-{high:.0%}: "
                            "ordine non inviato.", rule="protection")
                if target_rate is not None:
                    low, high = TAKE_PROFIT_PCT_RANGE
                    actual = (target_rate - ask) / ask
                    if not low - _EPS <= actual <= high + _EPS:
                        raise GuardError(
                            f"Dopo l'arrotondamento alla precisione dello strumento il take profit "
                            f"({target_rate:g}) dista {actual:.2%} dal prezzo 'ask' ({ask:g}), fuori dai limiti "
                            f"{low:.1%}-{high:.0%}: ordine non inviato.", rule="protection")
            if stop_rate is not None:
                if bid is None or bid <= 0:
                    raise GuardError(f"eToro non fornisce ora il prezzo 'bid' di {etoro_symbol}: senza "
                                     "non si può controllare lo stop loss.", rule="no_price")
                if stop_rate <= 0 or bid <= stop_rate:
                    raise self._protection_error(locked_rates, f"lo stop loss ({stop_rate:g}) non è sotto il "
                                                 f"prezzo 'bid' attuale ({bid:g})")
            if target_rate is not None and ask >= target_rate:
                raise self._protection_error(locked_rates, f"il take profit ({target_rate:g}) non è sopra "
                                             f"il prezzo 'ask' attuale ({ask:g})")
            protection = {"stop_loss_pct": ticket.stop_loss_pct, "take_profit_pct": ticket.take_profit_pct,
                          "stop_loss_rate": stop_rate, "take_profit_rate": target_rate}
        body = build_order_body(ticket, settlement_type=choice["chosen"] if choice["send"] else None,
                                stop_loss_rate=stop_rate, take_profit_rate=target_rate)
        costs = None
        if with_costs:
            try:
                costs = _summarize_costs(client.costs(body))
            except EtoroError as exc:
                warnings.append(f"Stima dei costi di eToro non disponibile: {exc.message}")
        if costs and costs["other_currency"]:
            warnings.append("Alcuni costi sono in una valuta diversa dal dollaro e non sono sommati.")
        pnl = client.pnl()
        cash = available_cash(pnl)
        if cash["available"] is None:
            raise GuardError("Non riesco a leggere la liquidità del conto: ordine non inviato.", rule="cash")
        root = _portfolio_root(pnl)
        waiting = [o for o in _rows(root, "ordersForOpen") + _rows(root, "orders")
                   if _int(_get(o, "instrumentId", "instrumentID")) == iid
                   and _int(_get(o, "mirrorId", "mirrorID")) in (0, None)]
        if waiting:
            count = "c'è già un ordine" if len(waiting) == 1 else f"ci sono già {len(waiting)} ordini"
            warnings.append(f"Su {etoro_symbol} {count} in attesa di esecuzione: se credevi che un ordine "
                            "precedente non fosse partito, questo sarebbe un secondo acquisto.")
        existing_ids = position_ids_on(pnl, iid)
        on_top = costs["on_top_usd"] if costs else 0.0
        required = amount * (1 + buffer_pct / 100) + on_top
        if required > cash["available"] + _EPS:
            raise GuardError(f"Servono circa {required:,.2f} USD ma la liquidità disponibile è "
                             f"{cash['available']:,.2f} USD.", rule="cash")
        return {"instrument": instrument, "entry": entry, "choice": choice, "rate": rate, "bid": bid,
                "ask": ask, "usd_quoted": usd_quoted, "exchange_name": exchange_name, "amount": amount,
                "est_units": est_units, "min_amount": min_amount, "buffer_pct": buffer_pct,
                "quantity": quantity, "body": body, "costs": costs, "cash": cash, "required": required,
                "warnings": warnings, "protection": protection, "waiting_orders": len(waiting),
                "existing_position_ids": existing_ids}

    @staticmethod
    def _protection_error(locked_rates: tuple | None, detail: str) -> GuardError:
        if locked_rates is not None:
            return GuardError(f"Il prezzo si è mosso dopo l'anteprima: {detail}. L'ordine non parte: rifai "
                              "l'anteprima.", rule="price_moved")
        return GuardError(f"Livelli di protezione non validi: {detail}.", rule="protection")

    def preview(self, ticket: OrderTicket) -> dict:
        """Check a buy order without sending it; returns the summary and a single-use confirm token."""
        if not isinstance(ticket, OrderTicket):
            raise GuardError("L'anteprima richiede un OrderTicket.", rule="ticket")
        snapshot = ticket.to_dict()
        try:
            plan = self._open_plan(ticket, with_costs=True)
        except GuardError as exc:
            self._safe_audit("error", stage="preview", ticket=snapshot, rule=exc.rule, message=exc.message)
            raise
        except EtoroError as exc:
            self._safe_audit("error", stage="preview", ticket=snapshot, http_status=exc.status,
                             body=exc.body, message=exc.message, request_id=exc.request_id)
            raise
        instrument = plan["instrument"]
        pending = self._issue_token("open", snapshot, plan["body"], {})
        costs = plan["costs"]
        amount = plan["amount"]
        cash_after = plan["cash"]["available"] - plan["required"]
        notes = [
            "Tutti i numeri sono stime al momento dell'anteprima: il prezzo di esecuzione, le unità e i "
            "costi finali li decide eToro quando esegue l'ordine.",
            "Ordine a mercato, solo acquisto, leva 1, senza stop loss e senza take profit.",
        ]
        protection = plan["protection"]
        if protection:
            notes[1] = self._protection_note(protection)
        if plan["est_units"] is None:
            notes.append("Le unità non sono stimate: non è certo che il prezzo dello strumento sia in dollari.")
        else:
            notes.append("Unità stimate = importo / prezzo 'ask' attuale.")
        if costs:
            notes.append("I costi sono la stima 'what-if' di eToro; spread e ricarico sono già nel prezzo, "
                         "commissione e imposte sono considerate in aggiunta all'importo per prudenza.")
        result = {
            "kind": "open",
            "confirm_token": pending.extra["token"],
            "confirm_word": "COMPRA",
            "expires_at": pending.expires,
            "expires_in_seconds": self._ttl,
            "environment": self.environment,
            "ticket": snapshot,
            "instrument": {
                "instrument_id": ticket.instrument_id,
                "symbol": instrument.get("symbol"),
                "name": instrument.get("displayName"),
                "type": instrument.get("type"),
                "exchange_id": instrument.get("exchangeId"),
                "exchange": plan["exchange_name"],
                "yahoo": yahoo_symbol(instrument, exchange_name=plan["exchange_name"]),
            },
            "settlement": plan["choice"]["chosen"],
            "settlement_label": SETTLEMENT_LABELS.get(plan["choice"]["chosen"], ""),
            "settlement_sent": plan["choice"]["send"],
            "order": plan["body"],
            "price": {"bid": plan["bid"], "ask": plan["ask"], "date": plan["rate"].get("date"),
                      "quote_type": plan["rate"].get("quoteType")},
            "amount_usd": amount if plan["usd_quoted"] or ticket.amount_usd is not None else None,
            "estimated_units": plan["est_units"],
            "min_amount_usd": plan["min_amount"],
            "costs": costs,
            "entry_cost_pct": (costs["entry_cost_usd"] / amount) if costs and amount else None,
            "cash": {**plan["cash"], "required": plan["required"], "after": cash_after},
            "max_order_usd": self.max_order_usd,
            "waiting_orders": plan["waiting_orders"],
            "existing_position_ids": plan["existing_position_ids"],
            "warnings": plan["warnings"],
            "notes": notes,
        }
        if protection:
            stop = protection["stop_loss_rate"]
            result["protection"] = {
                **protection,
                "stop_loss_type": "fixed" if stop is not None else None,
                "max_loss_usd": amount * (plan["ask"] - stop) / plan["ask"] if stop is not None else None,
                "max_loss_note": "Perdita massima stimata allo stop, prima dei costi: importo x (ask - stop) / "
                                 "ask. Se il prezzo salta oltre lo stop (per esempio dopo la chiusura del "
                                 "mercato) eToro chiude al primo prezzo disponibile e la perdita può essere "
                                 "maggiore.",
            }
        self._safe_audit("preview", kind="open", ticket=snapshot, order=plan["body"],
                         settlement=plan["choice"]["chosen"], price=result["price"], costs=costs,
                         cash=result["cash"], warnings=plan["warnings"])
        return to_jsonable(result)

    @staticmethod
    def _protection_note(protection: Mapping) -> str:
        parts = []
        if protection["stop_loss_rate"] is not None:
            parts.append(f"stop loss fisso a {protection['stop_loss_rate']:g} "
                         f"({protection['stop_loss_pct']:.2%} sotto il prezzo 'ask')")
        else:
            parts.append("senza stop loss")
        if protection["take_profit_rate"] is not None:
            parts.append(f"take profit a {protection['take_profit_rate']:g} "
                         f"({protection['take_profit_pct']:.2%} sopra il prezzo 'ask')")
        else:
            parts.append("senza take profit")
        return ("Ordine a mercato, solo acquisto, leva 1, " + " e ".join(parts) + ". I livelli sono calcolati "
                "ora e inviati così come sono: all'invio non vengono ricalcolati e, se il prezzo li ha già "
                "superati, l'ordine non parte.")

    def submit(self, confirm_token: str, *, ticket: OrderTicket | Mapping | None = None) -> dict:
        """Send the previewed order once, then follow it for up to 20 seconds. Never resends."""
        try:
            pending = self._consume(confirm_token, "open", ticket)
            saved = OrderTicket(symbol=pending.ticket["symbol"], instrument_id=pending.ticket["instrument_id"],
                                amount_usd=pending.ticket["amount_usd"], units=pending.ticket["units"],
                                note=pending.ticket["note"],
                                stop_loss_pct=pending.ticket.get("stop_loss_pct"),
                                take_profit_pct=pending.ticket.get("take_profit_pct"))
            # The rates stored in the previewed body are used as they are, never recomputed.
            plan = self._open_plan(saved, with_costs=False, locked_rates=(
                pending.body.get("stopLossRate"), pending.body.get("takeProfitRate")))
            if plan["body"] != pending.body:
                raise GuardError("Le condizioni dello strumento sono cambiate dopo l'anteprima: rifai "
                                 "l'anteprima.", rule="changed")
        except GuardError as exc:
            self._safe_audit("error", stage="submit", rule=exc.rule, message=exc.message)
            raise
        except EtoroError as exc:
            self._safe_audit("error", stage="submit", http_status=exc.status, body=exc.body,
                             message=exc.message, request_id=exc.request_id)
            raise
        client = self._require_client()
        request_id = str(uuid.uuid4())
        self._audit_or_refuse("submit", ticket=pending.ticket, request_id=request_id, order=pending.body)
        sent_at = self._now()
        uncertain = False
        order_id = None
        order_type = None
        try:
            response = client.create_order(pending.body, request_id=request_id)
        except EtoroError as exc:
            self._safe_audit("error", stage="send", ticket=pending.ticket, request_id=request_id,
                             http_status=exc.status, body=exc.body, message=exc.message)
            if not exc.outcome_unknown:
                return to_jsonable({
                    "ok": False, "sent": True, "outcome": "rejected", "final": True,
                    "environment": self.environment, "request_id": request_id, "order_id": None,
                    "status_id": None, "status": "rifiutato", "http_status": exc.status,
                    "error_code": exc.code, "error_message": exc.message, "positions": [],
                    "message": f"eToro ha rifiutato l'ordine prima di eseguirlo: {exc.message}",
                    "uncertain": False,
                })
            uncertain = True
        else:
            order_id = _int(response.get("orderId"))
            order_type = _int(_get(response, "orderType", "orderTYPE"))
            self._safe_audit("response", stage="send", ticket=pending.ticket, request_id=request_id,
                             http_status=200, body=response)

        # The P&L fallback only credits positions that did not exist before the order was sent,
        # opened no earlier than the send time (minus a small slack) and, when eToro told it, of
        # the same order type.
        follow = _OpenFollowUp(self, client, ticket=pending.ticket, request_id=request_id, order_id=order_id,
                               existing_ids=plan["existing_position_ids"], sent_at=sent_at, order_type=order_type)
        info, error, lookups = self._poll(follow.fetch, lambda d: _status_of(d)[0] in OPEN_FINAL_STATUS_IDS)
        result = self._open_result(info, request_id=request_id, order_id=order_id, uncertain_send=uncertain,
                                   lookup_error=error, expected_settlement=pending.body.get("settlementType"))
        follow.amend(result)
        result["lookups"] = lookups
        self._safe_audit("response", stage="lookup", ticket=pending.ticket, request_id=request_id,
                         http_status=200 if info is not None else (error.status if error else None),
                         body=info, outcome=result["outcome"], message=result["message"])
        return to_jsonable(result)

    def _open_result(self, info: Mapping | None, *, request_id: str | None, order_id: int | None,
                     uncertain_send: bool, lookup_error: EtoroError | None,
                     expected_settlement: str | None = None) -> dict:
        out: dict[str, Any] = {
            "environment": self.environment, "request_id": request_id, "order_id": order_id,
            "status_id": None, "status": None, "final": False, "positions": [], "error_code": None,
            "error_message": None, "settlement": None, "uncertain": False, "sent": True,
        }
        if info is None:
            reason = f" (ultimo errore: {lookup_error.message})" if lookup_error else ""
            if uncertain_send:
                out.update(ok=False, outcome="unknown", uncertain=True, sent=None, message=(
                    "Non è arrivata la conferma dell'invio e la verifica con il riferimento "
                    f"{request_id} non ha trovato l'ordine{reason}. L'ordine potrebbe non essere partito "
                    "oppure non essere ancora visibile. NON reinviarlo: controlla su eToro nella sezione "
                    "Portafoglio e Ordini, oppure ripeti la verifica tra qualche minuto."))
            else:
                out.update(ok=True, outcome="pending", uncertain=True, message=(
                    f"eToro ha accettato l'ordine (numero {order_id}) ma non riesco a leggerne lo stato"
                    f"{reason}. Non reinviarlo: controlla lo stato più tardi."))
            return out
        status_id, status = _status_of(info)
        asset = info.get("asset") if isinstance(info.get("asset"), Mapping) else {}
        executions = _executions(info)
        out.update(
            order_id=_int(info.get("orderId")) or order_id, status_id=status_id,
            status=STATUS_LABELS.get(status_id, str(status.get("name") or "sconosciuto")),
            final=status_id in OPEN_FINAL_STATUS_IDS, positions=executions,
            error_code=status.get("errorCode") or None, error_message=status.get("errorMessage"),
            settlement=asset.get("settlementType"), total_costs=_num(info.get("totalCosts")),
            uncertain=False,
        )
        prefix = ("La risposta all'invio è andata persa, ma la verifica con il riferimento conferma che "
                  "l'ordine è arrivato. " if uncertain_send else "")
        number = out["order_id"]
        if status_id == 3:
            out.update(ok=True, outcome="filled",
                       message=prefix + f"Ordine {number} eseguito (posizioni aperte: {len(executions)}).")
        elif status_id == 5:
            out.update(ok=True, outcome="partially_filled",
                       message=prefix + f"Ordine {number} eseguito solo in parte.")
        elif status_id in (4, 10):
            detail = status.get("errorMessage") or "nessun motivo indicato"
            out.update(ok=False, outcome="rejected",
                       message=prefix + f"eToro ha rifiutato l'ordine {number}: {detail} "
                                        f"(codice {status.get('errorCode')}).")
        elif status_id in (7, 9):
            out.update(ok=False, outcome="canceled", message=prefix + f"L'ordine {number} è stato annullato.")
        elif status_id == 8:
            out.update(ok=False, outcome="expired", message=prefix + f"L'ordine {number} è scaduto.")
        elif status_id == 11:
            out.update(ok=True, outcome="pending", message=prefix + (
                f"L'ordine {number} è accettato ma in attesa dell'apertura del mercato: eToro proverà a "
                "eseguirlo all'apertura, al prezzo di quel momento (può anche rifiutarlo). Non reinviarlo; "
                "puoi controllarne lo stato più tardi."))
        else:
            label = STATUS_LABELS.get(status_id, "sconosciuto")
            out.update(ok=True, outcome="pending", message=prefix + (
                f"L'ordine {number} è ancora in lavorazione (stato: {label}) dopo "
                f"{self._poll_timeout:g} secondi. Non reinviarlo: controlla lo stato più tardi."))
        if expected_settlement and out["settlement"] and str(out["settlement"]).lower() != expected_settlement:
            out["message"] += (f" Attenzione: eToro indica il regolamento {out['settlement']}, "
                               f"diverso da quello previsto ({expected_settlement}).")
        return out

    def order_status(self, order_id: int | None = None, *, reference_id: str | None = None) -> dict:
        """Current status of an order by its eToro number, or by the request id shown after a lost answer."""
        client = self._require_client()
        if (order_id is None) == (reference_id is None):
            raise ValueError("Indica il numero dell'ordine oppure il riferimento della richiesta, uno solo.")
        try:
            if order_id is not None:
                info = client.order(order_id=order_id)
            else:
                info = client.order(reference_id=reference_id)
        except EtoroError as exc:
            if exc.status == 404:
                what = f"l'ordine {order_id}" if order_id is not None else f"un ordine con riferimento {reference_id}"
                return to_jsonable({"ok": False, "outcome": "unknown", "order_id": order_id,
                                    "request_id": reference_id, "environment": self.environment,
                                    "final": False, "message": f"eToro non trova {what} in questo ambiente."})
            raise
        result = self._open_result(info, request_id=reference_id, order_id=order_id, uncertain_send=False,
                                   lookup_error=None)
        return to_jsonable(result)

    # -- closing ---------------------------------------------------------------

    def _close_plan(self, position_id: int, units: float | None) -> dict:
        client = self._require_client()
        self._check_real()
        if isinstance(position_id, bool) or not isinstance(position_id, int) or position_id <= 0:
            raise GuardError("Il numero della posizione deve essere un intero positivo.", rule="ticket")
        if units is not None:
            size = _num(units)
            if size is None or size <= 0:
                raise GuardError("Le unità da chiudere devono essere un numero maggiore di zero.", rule="ticket")
            units = size
        pnl = client.pnl()
        root = _portfolio_root(pnl)
        position = None
        for row in _rows(root, "positions"):
            if _int(_get(row, "positionID", "positionId")) == position_id:
                position = row
                break
        if position is None:
            raise GuardError(f"La posizione {position_id} non è tra le posizioni aperte di questo conto "
                             f"({self.environment}).", rule="position")
        if _int(_get(position, "mirrorID", "mirrorId")) not in (0, None):
            raise GuardError("È una posizione di un CopyTrader: chiudila dalla piattaforma eToro.",
                             rule="position")
        for waiting in _rows(root, "ordersForClose"):
            if _int(_get(waiting, "positionId", "positionID")) == position_id:
                order_no = _int(_get(waiting, "orderId", "orderID"))
                raise GuardError(f"Per la posizione {position_id} c'è già un ordine di chiusura in attesa "
                                 f"(numero {order_no if order_no else 'sconosciuto'}): aspetta il suo esito "
                                 "prima di chiuderla di nuovo.", rule="position")
        pos_units = _num(position.get("units"))
        if pos_units is None or pos_units <= 0:
            raise GuardError("eToro non indica le unità della posizione.", rule="position")
        full = units is None or abs(units - pos_units) <= _EPS * max(1.0, pos_units)
        if not full and units > pos_units:
            raise GuardError(f"La posizione ha {pos_units:g} unità: non puoi chiuderne {units:g}.",
                             rule="position")
        iid = _int(_get(position, "instrumentID", "instrumentId"))
        if not iid:
            raise GuardError("eToro non indica lo strumento della posizione.", rule="position")
        answer = client.eligibility(ids=[iid])
        entries = [e for e in answer.get("eligibilities") or []
                   if isinstance(e, Mapping) and _int(e.get("instrumentId")) == iid]
        if not entries:
            raise GuardError("eToro non dà la configurazione di trading dello strumento: chiusura non "
                             "verificabile, usa la piattaforma.", rule="not_tradable")
        entry = entries[0]
        if entry.get("allowClosePosition") is not True:
            raise GuardError("In questo momento eToro non permette di chiudere posizioni su questo strumento.",
                             rule="not_tradable")
        warnings: list[str] = []
        if not full:
            if entry.get("allowPartialClosePosition") is not True:
                raise GuardError("Su questo strumento eToro non permette chiusure parziali: chiudi tutta la "
                                 "posizione oppure niente.", rule="not_tradable")
            if _quantity_kind(entry) != "fractional" and abs(units - round(units)) > _EPS:
                raise GuardError("Su questo strumento si chiudono solo unità intere.", rule="fractional")
        if entry.get("allowExitOrders") is False:
            warnings.append("A mercato chiuso eToro non accetta ordini di chiusura su questo strumento.")
        rate = client.rates([iid]).get(iid) or {}
        instruments = [i for i in client.instruments(ids=[iid]) if _int(i.get("instrumentId")) == iid]
        instrument = instruments[0] if instruments else {}
        close_units = None if full else units
        body: dict[str, Any] = {CLOSE_INSTRUMENT_FIELD[self.environment]: iid}
        if close_units is not None:
            body["UnitsToDeduct"] = close_units
        amount = _num(position.get("amount"))
        unreal = position.get("unrealizedPnL") if isinstance(position.get("unrealizedPnL"), Mapping) else None
        profit = _num(unreal.get("pnL")) if unreal else _num(position.get("pnL"))
        share = 1.0 if full else close_units / pos_units
        value = (amount + profit) * share if amount is not None and profit is not None else None
        return {"position": position, "position_id": position_id, "instrument_id": iid,
                "instrument": instrument, "pos_units": pos_units, "close_units": close_units, "full": full,
                "rate": rate, "value": value, "profit": profit * share if profit is not None else None,
                "body": body, "warnings": warnings}

    def preview_close(self, position_id: int, *, units: float | None = None) -> dict:
        """Check the closing of a whole position (``units=None``) or part of it; returns a confirm token."""
        request = {"position_id": position_id, "units": units}
        try:
            plan = self._close_plan(position_id, units)
        except GuardError as exc:
            self._safe_audit("error", stage="preview_close", ticket=request, rule=exc.rule, message=exc.message)
            raise
        except EtoroError as exc:
            self._safe_audit("error", stage="preview_close", ticket=request, http_status=exc.status,
                             body=exc.body, message=exc.message, request_id=exc.request_id)
            raise
        ticket = {"position_id": position_id, "instrument_id": plan["instrument_id"],
                  "units": plan["close_units"]}
        pending = self._issue_token("close", ticket, plan["body"], {})
        result = {
            "kind": "close",
            "confirm_token": pending.extra["token"],
            "confirm_word": "CHIUDI",
            "expires_at": pending.expires,
            "expires_in_seconds": self._ttl,
            "environment": self.environment,
            "position_id": position_id,
            "instrument": {"instrument_id": plan["instrument_id"], "symbol": plan["instrument"].get("symbol"),
                           "name": plan["instrument"].get("displayName")},
            "full_close": plan["full"],
            "position_units": plan["pos_units"],
            "units_to_close": plan["pos_units"] if plan["full"] else plan["close_units"],
            "order": plan["body"],
            "price": {"bid": _num(plan["rate"].get("bid")), "ask": _num(plan["rate"].get("ask")),
                      "date": plan["rate"].get("date"), "quote_type": plan["rate"].get("quoteType")},
            "estimated_value_usd": plan["value"],
            "estimated_profit_usd": plan["profit"],
            "warnings": plan["warnings"],
            "notes": ["Stima dai dati P&L di eToro al momento dell'anteprima: l'incasso reale dipende dal "
                      "prezzo di esecuzione.", "Chiusura a mercato: non si può impostare un prezzo."],
        }
        self._safe_audit("preview", kind="close", ticket=ticket, order=plan["body"], price=result["price"],
                         estimated_value_usd=plan["value"], warnings=plan["warnings"])
        return to_jsonable(result)

    def submit_close(self, confirm_token: str) -> dict:
        """Send the previewed close once, then follow the close order for up to 20 seconds."""
        try:
            pending = self._consume(confirm_token, "close", None)
            plan = self._close_plan(pending.ticket["position_id"], pending.ticket["units"])
            if plan["body"] != pending.body:
                raise GuardError("La posizione è cambiata dopo l'anteprima: rifai l'anteprima.", rule="changed")
        except GuardError as exc:
            self._safe_audit("error", stage="submit_close", rule=exc.rule, message=exc.message)
            raise
        except EtoroError as exc:
            self._safe_audit("error", stage="submit_close", http_status=exc.status, body=exc.body,
                             message=exc.message, request_id=exc.request_id)
            raise
        client = self._require_client()
        ticket = pending.ticket
        request_id = str(uuid.uuid4())
        self._audit_or_refuse("close", ticket=ticket, request_id=request_id, order=pending.body)
        try:
            response = client.close_position(ticket["position_id"], ticket["instrument_id"],
                                             units=ticket["units"], request_id=request_id)
        except EtoroError as exc:
            self._safe_audit("error", stage="send_close", ticket=ticket, request_id=request_id,
                             http_status=exc.status, body=exc.body, message=exc.message)
            if not exc.outcome_unknown:
                return to_jsonable({
                    "ok": False, "sent": True, "outcome": "rejected", "final": True,
                    "environment": self.environment, "request_id": request_id, "order_id": None,
                    "position_id": ticket["position_id"], "http_status": exc.status,
                    "message": f"eToro ha rifiutato la chiusura: {exc.message}", "uncertain": False,
                })
            return to_jsonable(self._close_unknown(ticket, request_id))
        self._safe_audit("response", stage="send_close", ticket=ticket, request_id=request_id,
                         http_status=200, body=response)
        order = response.get("orderForClose") if isinstance(response.get("orderForClose"), Mapping) else {}
        order_id = _int(_get(order, "orderID", "orderId"))
        if not order_id:
            result = {"ok": True, "sent": True, "outcome": "pending", "final": False, "uncertain": True,
                      "environment": self.environment, "request_id": request_id, "order_id": None,
                      "position_id": ticket["position_id"],
                      "message": "eToro ha accettato la chiusura ma non ha indicato il numero dell'ordine: "
                                 "controlla le posizioni prima di fare altro."}
            return to_jsonable(result)
        info, error, lookups = self._poll(lambda: client.close_order(order_id),
                                          lambda d: _int(_get(d, "statusID", "statusId")) in CLOSE_FINAL_STATUS_IDS)
        result = self._close_result(info, order_id=order_id, request_id=request_id, ticket=ticket,
                                    lookup_error=error)
        result["lookups"] = lookups
        self._safe_audit("response", stage="close_lookup", ticket=ticket, request_id=request_id,
                         http_status=200 if info is not None else (error.status if error else None),
                         body=info, outcome=result["outcome"], message=result["message"])
        return to_jsonable(result)

    def _close_result(self, info: Mapping | None, *, order_id: int, request_id: str, ticket: Mapping,
                      lookup_error: EtoroError | None) -> dict:
        out: dict[str, Any] = {"sent": True, "environment": self.environment, "request_id": request_id,
                               "order_id": order_id, "position_id": ticket["position_id"], "uncertain": False}
        if info is None:
            reason = f" ({lookup_error.message})" if lookup_error else ""
            out.update(ok=True, outcome="pending", final=False, uncertain=True, message=(
                f"Chiusura accettata (ordine {order_id}) ma non riesco a leggerne lo stato{reason}. "
                "Non reinviarla: controlla le posizioni più tardi."))
            return out
        status_id = _int(_get(info, "statusID", "statusId"))
        closed = []
        for row in info.get("positions") or []:
            if isinstance(row, Mapping):
                closed.append({"position_id": _get(row, "positionID", "positionId"), "units": _num(row.get("units")),
                               "rate": _num(row.get("rate")), "amount": _num(row.get("amount")),
                               "occurred": row.get("occurred")})
        out.update(status_id=status_id, status=STATUS_LABELS.get(status_id, "sconosciuto"),
                   final=status_id in CLOSE_FINAL_STATUS_IDS, closed=closed,
                   proceeds=_num(info.get("proceeds")), error_code=info.get("errorCode"),
                   error_message=info.get("errorMessage"))
        if status_id == 3:
            out.update(ok=True, outcome="filled", message=f"Chiusura eseguita (ordine {order_id}).")
        elif status_id in (4, 10):
            out.update(ok=False, outcome="rejected", message=(
                f"eToro ha rifiutato la chiusura (ordine {order_id}): "
                f"{info.get('errorMessage') or 'nessun motivo indicato'}."))
        elif status_id in (7, 9):
            out.update(ok=False, outcome="canceled", message=f"La chiusura {order_id} è stata annullata.")
        elif status_id == 8:
            out.update(ok=False, outcome="expired", message=f"La chiusura {order_id} è scaduta.")
        elif status_id == 11:
            out.update(ok=True, outcome="pending", message=(
                f"Chiusura {order_id} in attesa dell'apertura del mercato: eToro proverà a eseguirla "
                "all'apertura, al prezzo di quel momento. Non reinviarla."))
        else:
            out.update(ok=True, outcome="pending", message=(
                f"La chiusura {order_id} è ancora in lavorazione (stato: "
                f"{STATUS_LABELS.get(status_id, 'sconosciuto')}). Non reinviarla: controlla più tardi."))
        return out

    def _close_unknown(self, ticket: Mapping, request_id: str) -> dict:
        """After a lost close response: read the account instead of resending."""
        client = self._require_client()
        out: dict[str, Any] = {"ok": False, "sent": None, "outcome": "unknown", "final": False,
                               "uncertain": True, "environment": self.environment, "request_id": request_id,
                               "order_id": None, "position_id": ticket["position_id"]}
        try:
            root = _portfolio_root(client.pnl())
        except EtoroError as exc:
            out["message"] = (f"Non è arrivata la conferma della chiusura e non riesco a leggere il conto "
                              f"({exc.message}). NON reinviarla: controlla su eToro.")
            self._safe_audit("error", stage="close_check", ticket=ticket, request_id=request_id,
                             http_status=exc.status, message=exc.message)
            return out
        pid = ticket["position_id"]
        pending = [o for o in _rows(root, "ordersForClose") if _int(_get(o, "positionId", "positionID")) == pid]
        still = [p for p in _rows(root, "positions") if _int(_get(p, "positionID", "positionId")) == pid]
        if pending:
            out.update(order_id=_int(_get(pending[0], "orderId", "orderID")), outcome="pending", ok=True,
                       message="La risposta è andata persa ma eToro mostra un ordine di chiusura in attesa "
                               "per questa posizione: non reinviarlo.")
        elif not still:
            out.update(outcome="filled", ok=True,
                       message="La risposta è andata persa ma la posizione non risulta più aperta: "
                               "la chiusura sembra avvenuta. Verifica su eToro.")
        else:
            units_now = _num(still[0].get("units"))
            out["message"] = (f"Non è arrivata la conferma della chiusura: la posizione risulta ancora aperta "
                              f"con {units_now if units_now is not None else '?'} unità e non c'è un ordine di "
                              "chiusura in attesa. Probabilmente non è partita, ma NON reinviarla subito: "
                              "controlla su eToro e poi rifai l'anteprima.")
        self._safe_audit("response", stage="close_check", ticket=ticket, request_id=request_id,
                         outcome=out["outcome"], message=out["message"])
        return out


def desk_from_env(environ: Mapping[str, str] | None = None, *, transport: Transport | None = None,
                  audit_dir: str | os.PathLike | None = None, now: Callable[[], datetime] | None = None,
                  sleep: Callable[[float], None] | None = None) -> OrderDesk:
    """An OrderDesk configured from the environment; unconfigured (``client=None``) when keys are missing."""
    error = ""
    try:
        config = EtoroConfig.from_env(environ)
    except ValueError as exc:
        config, error = None, str(exc)
    client = EtoroClient(config, transport=transport, sleep=sleep) if config is not None else None
    return OrderDesk(client, audit_dir=audit_dir, now=now, sleep=sleep, environ=environ, config_error=error)
