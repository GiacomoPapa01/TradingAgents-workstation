"""What the investor owns: positions, cash, and their value in the base currency."""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pandas as pd

from tradingagents.advisor.profile import advisor_root, read_json, write_json_atomic
from tradingagents.dataflows.errors import NoMarketDataError
from tradingagents.market.store import DataNotCached
from tradingagents.market.symbols import normalise_ticker
from tradingagents.quant.util import to_jsonable

if TYPE_CHECKING:
    from tradingagents.market.store import MarketStore

__all__ = [
    "SOURCES",
    "Holding",
    "Holdings",
    "HoldingsStore",
    "value_holdings",
    "latest_price",
    "fx_rate",
]

SOURCES = ("manuale", "etoro")
DATA_ERRORS = (DataNotCached, NoMarketDataError, LookupError, ValueError, OSError)


def _num(x: float, digits: int = 2) -> str:
    text = f"{x:,.{digits}f}"
    return text.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def _finite(x: Any) -> bool:
    try:
        return x is not None and not isinstance(x, bool) and math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


@dataclass
class Holding:
    """One position: units held and the average price paid (trading currency, major unit).

    For a share quoted in pence (London) ``avg_price`` is in pounds, like the
    prices the store serves after ``price_scale``.
    """

    ticker: str
    units: float
    avg_price: float
    opened: str | None = None
    note: str = ""
    source: str = "manuale"

    def validate(self) -> Holding:
        """A checked copy with the ticker normalised; ``ValueError`` (Italian) otherwise."""
        ticker = normalise_ticker(self.ticker)
        if not _finite(self.units) or float(self.units) <= 0:
            raise ValueError(f"{ticker}: il numero di unità deve essere maggiore di zero.")
        if not _finite(self.avg_price) or float(self.avg_price) < 0:
            raise ValueError(f"{ticker}: il prezzo medio di carico deve essere zero o positivo.")
        opened = self.opened
        if opened not in (None, ""):
            try:
                opened = pd.Timestamp(str(opened)).date().isoformat()
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{ticker}: data di apertura non valida ({self.opened!r}); "
                                 "usa il formato AAAA-MM-GG.") from exc
        else:
            opened = None
        source = self.source if self.source in SOURCES else "manuale"
        return Holding(ticker=ticker, units=float(self.units), avg_price=float(self.avg_price),
                       opened=opened, note=str(self.note or ""), source=source)

    def to_dict(self) -> dict:
        """JSON-safe dictionary."""
        return to_jsonable(asdict(self), digits=None)

    @classmethod
    def from_dict(cls, data: Mapping) -> Holding:
        """A validated holding from a mapping; unknown keys are ignored."""
        if not isinstance(data, Mapping):
            raise ValueError("Una posizione deve essere un dizionario di campi.")
        try:
            units = float(data.get("units"))
            avg = float(data.get("avg_price", 0.0) or 0.0)
        except (TypeError, ValueError) as exc:
            raise ValueError("Unità e prezzo medio devono essere numeri.") from exc
        return cls(ticker=str(data.get("ticker") or ""), units=units, avg_price=avg,
                   opened=data.get("opened") or None, note=str(data.get("note") or ""),
                   source=str(data.get("source") or "manuale")).validate()


@dataclass
class Holdings:
    """Every position plus the cash (in the profile's base currency)."""

    positions: list[Holding] = field(default_factory=list)
    cash: float = 0.0
    updated_at: str = ""

    def get(self, ticker: str) -> Holding | None:
        """The position in ``ticker``, ``None`` when it is not held."""
        canon = normalise_ticker(ticker)
        return next((p for p in self.positions if p.ticker == canon), None)

    def tickers(self) -> list[str]:
        """Held tickers in their stored order."""
        return [p.ticker for p in self.positions]

    def to_dict(self) -> dict:
        """JSON-safe dictionary."""
        return to_jsonable({"positions": [asdict(p) for p in self.positions],
                            "cash": self.cash, "updated_at": self.updated_at}, digits=None)

    @classmethod
    def from_dict(cls, data: Mapping, *, strict: bool = False) -> Holdings:
        """Holdings from a mapping. Invalid positions raise when ``strict``, else are skipped."""
        if not isinstance(data, Mapping):
            if strict:
                raise ValueError("Le posizioni devono essere un dizionario.")
            return cls()
        positions: list[Holding] = []
        for raw in data.get("positions") or []:
            try:
                positions.append(Holding.from_dict(raw))
            except (ValueError, TypeError):
                if strict:
                    raise
        cash = data.get("cash", 0.0)
        if not _finite(cash) or float(cash) < 0:
            if strict:
                raise ValueError("La liquidità deve essere un numero zero o positivo.")
            cash = 0.0
        return cls(positions=_dedupe(positions), cash=float(cash),
                   updated_at=str(data.get("updated_at") or ""))


def _dedupe(positions: list[Holding]) -> list[Holding]:
    """One entry per ticker, the last one winning, first-seen order kept."""
    out: dict[str, Holding] = {}
    for p in positions:
        out[p.ticker] = p
    return list(out.values())


def _merge(positions: list[Holding]) -> list[Holding]:
    """One entry per ticker; units summed and the average price weighted by units."""
    out: dict[str, Holding] = {}
    for p in positions:
        q = out.get(p.ticker)
        if q is None:
            out[p.ticker] = p
            continue
        units = q.units + p.units
        avg = (q.units * q.avg_price + p.units * p.avg_price) / units if units > 0 else 0.0
        out[p.ticker] = Holding(p.ticker, units, avg, q.opened or p.opened, q.note or p.note,
                                q.source)
    return list(out.values())


class HoldingsStore:
    """``<advisor dir>/holdings.json``: positions and cash, written atomically."""

    FILENAME = "holdings.json"

    def __init__(self, root: str | os.PathLike | None = None):
        self.root = advisor_root(root)
        self.path = self.root / self.FILENAME

    def load(self) -> Holdings:
        """The saved holdings; empty when the file is missing or damaged, bad rows skipped."""
        return Holdings.from_dict(read_json(self.path) or {})

    def save(self, holdings: Holdings) -> Holdings:
        """Validate and store ``holdings``; returns what was written (with ``updated_at``)."""
        if not _finite(holdings.cash) or float(holdings.cash) < 0:
            raise ValueError("La liquidità deve essere un numero zero o positivo.")
        clean = Holdings(positions=_dedupe([p.validate() for p in holdings.positions]),
                         cash=float(holdings.cash),
                         updated_at=datetime.now(UTC).isoformat(timespec="seconds"))
        write_json_atomic(self.path, clean.to_dict())
        return clean

    def upsert(self, holding: Holding) -> Holdings:
        """Add a position or replace the one in the same ticker."""
        new = holding.validate()
        current = self.load()
        positions = [p for p in current.positions if p.ticker != new.ticker]
        index = next((i for i, p in enumerate(current.positions) if p.ticker == new.ticker),
                     len(positions))
        positions.insert(index, new)
        return self.save(Holdings(positions=positions, cash=current.cash))

    def remove(self, ticker: str) -> Holdings:
        """Drop the position in ``ticker`` (nothing happens when it is not held)."""
        canon = normalise_ticker(ticker)
        current = self.load()
        return self.save(Holdings(positions=[p for p in current.positions if p.ticker != canon],
                                  cash=current.cash))

    def set_cash(self, cash: float) -> Holdings:
        """Replace the cash amount."""
        current = self.load()
        return self.save(Holdings(positions=current.positions, cash=cash))


# --------------------------------------------------------------------------- valuation


def latest_price(store: MarketStore, ticker: str, *, offline: bool = False
                 ) -> tuple[float, pd.Timestamp]:
    """Latest close in the major unit of the trading currency, and its date."""
    close = store.prices(ticker, offline=offline)["close"].dropna()
    close = close[close > 0]
    if close.empty:
        raise LookupError(f"{ticker}: nessun prezzo disponibile.")
    scale = store.price_scale(ticker, offline=offline)
    return float(close.iloc[-1]) * float(scale), pd.Timestamp(close.index[-1])


def fx_rate(store: MarketStore, src: str, dst: str, *, on: Any = None,
            offline: bool = False) -> float:
    """Units of ``dst`` per one ``src`` on or before ``on`` (the latest rate when ``on`` is None)."""
    if src == dst:
        return 1.0
    rate = store.fx(src, dst, offline=offline).dropna()
    rate = rate[rate > 0]
    if rate.empty:
        raise LookupError(f"Cambio {src}/{dst} senza valori.")
    if on is not None:
        before = rate.loc[:pd.Timestamp(on)]
        if len(before):
            return float(before.iloc[-1])
    return float(rate.iloc[-1])


def _quiet(fn, *args, default=None, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Exception:  # noqa: BLE001 - descriptive extras never break a valuation
        return default


def value_holdings(store: MarketStore, holdings: Holdings, *, currency: str,
                   offline: bool = False) -> dict:
    """Every position valued in ``currency`` at the latest close, plus cash and weights.

    ``positions`` rows: ticker, name, kind, units, avg_price, price (trading
    currency), price_currency, price_date, fx_rate, value, cost (average price
    at today's exchange rate), profit, profit_pct, weight, priced, note.
    ``weights`` maps tickers to fractions of ``total`` (cash included in the
    total, not in the keys). A position without a price on disk is valued at
    its cost and listed in ``missing``; one that cannot be converted into
    ``currency`` at all is left out of the total and said so in ``notes``.
    """
    base = str(currency).strip().upper()
    positions = _merge([p.validate() for p in holdings.positions])
    cash = float(holdings.cash) if _finite(holdings.cash) else 0.0
    rows: list[dict] = []
    missing: list[str] = []
    notes: list[str] = []
    last_date: pd.Timestamp | None = None
    for p in positions:
        t = p.ticker
        name = _quiet(store.name, t, offline=offline, default=t) or t
        kind = _quiet(store.kind, t, offline=offline, default=None)
        price_currency = _quiet(store.currency, t, offline=offline, default=None)
        row: dict[str, Any] = {
            "ticker": t, "name": name, "kind": kind, "units": p.units, "avg_price": p.avg_price,
            "price": None, "price_currency": price_currency, "price_date": None,
            "fx_rate": None, "value": None, "cost": None, "profit": None, "profit_pct": None,
            "weight": None, "priced": False, "note": "", "opened": p.opened, "source": p.source,
        }
        price = None
        try:
            price, when = latest_price(store, t, offline=offline)
            row["price"], row["price_date"] = price, when.date().isoformat()
            last_date = when if last_date is None or when > last_date else last_date
        except DATA_ERRORS:
            pass
        try:
            rate = fx_rate(store, price_currency or base, base,
                           on=row["price_date"], offline=offline)
        except DATA_ERRORS:
            rate = None
        if rate is None:
            row["note"] = (f"Cambio {price_currency}/{base} non disponibile: la posizione è "
                           "esclusa dal totale.")
            notes.append(f"{t}: {row['note']}")
            missing.append(t)
            rows.append(row)
            continue
        row["fx_rate"] = rate
        row["cost"] = p.units * p.avg_price * rate
        if price is not None:
            row["value"] = p.units * price * rate
            row["priced"] = True
        else:
            row["value"] = row["cost"]
            row["note"] = (f"Prezzo non presente sul disco: la posizione è valutata al prezzo "
                           f"di carico ({_num(p.avg_price)} {price_currency or base}).")
            notes.append(f"{t}: {row['note']}")
            missing.append(t)
        if row["priced"]:
            row["profit"] = row["value"] - row["cost"]
            if row["cost"] > 0:
                row["profit_pct"] = row["value"] / row["cost"] - 1.0
        rows.append(row)
    invested = sum(r["value"] for r in rows if r["value"] is not None)
    total = invested + cash
    weights: dict[str, float] = {}
    for r in rows:
        if r["value"] is not None:
            r["weight"] = r["value"] / total if total > 0 else 0.0
            weights[r["ticker"]] = r["weight"]
    if any(r["priced"] and r["price_currency"] not in (None, base) for r in rows):
        notes.append(f"I valori sono convertiti in {base} al cambio dell'ultimo giorno "
                     "disponibile; il costo di carico è convertito allo stesso cambio, quindi il "
                     "guadagno mostrato non include l'effetto del cambio dal giorno dell'acquisto.")
    return to_jsonable({
        "currency": base,
        "positions": rows,
        "cash": cash,
        "invested": invested,
        "total": total,
        "cash_weight": cash / total if total > 0 else 0.0,
        "weights": weights,
        "missing": missing,
        "as_of": last_date.date().isoformat() if last_date is not None else None,
        "notes": notes,
    }, digits=None)
