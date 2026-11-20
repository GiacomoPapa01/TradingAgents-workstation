"""Chart routes: the full price history of an instrument with indicators, comparisons and events."""

from __future__ import annotations

import logging
from typing import Any

import pandas as pd

from tradingagents.dashboard.app import Workspace
from tradingagents.dashboard.http import Request, Router
from tradingagents.market.symbols import normalise_ticker
from tradingagents.quant import indicators, metrics

logger = logging.getLogger(__name__)

MAX_INDICATORS = 12
MAX_COMPARE = 6
PRICE_FIELDS = ("open", "high", "low", "close", "adj_close")


def parse_indicators(spec: str) -> list[tuple[str, dict[str, float]]]:
    """``"sma:50,bollinger:20:2,rsi"`` as (key, parameters by name), positional in registry order."""
    out: list[tuple[str, dict[str, float]]] = []
    for token in [t.strip() for t in (spec or "").split(",") if t.strip()]:
        key, *values = token.split(":")
        key = key.strip().lower()
        if key not in indicators.INDICATORS:
            raise ValueError(f"Indicatore sconosciuto: {key}.")
        params = indicators.INDICATORS[key].params
        if len(values) > len(params):
            raise ValueError(f"L'indicatore {key} accetta al massimo {len(params)} parametri.")
        named: dict[str, float] = {}
        for spec_param, raw in zip(params, values, strict=False):
            try:
                number = float(raw)
            except ValueError:
                raise ValueError(f"Parametro non numerico per {key}: {raw}.") from None
            named[spec_param.name] = int(number) if float(number).is_integer() else number
        out.append((key, named))
    if len(out) > MAX_INDICATORS:
        raise ValueError(f"Al massimo {MAX_INDICATORS} indicatori alla volta.")
    return out


def _dates(value: str | None, what: str) -> pd.Timestamp | None:
    if not value:
        return None
    try:
        return pd.Timestamp(value).normalize()
    except (ValueError, TypeError):
        raise ValueError(f"La data {what} non è valida: usa il formato AAAA-MM-GG.") from None


def _in_currency(ws: Workspace, ticker: str, frame: pd.DataFrame, currency: str | None,
                 offline: bool) -> tuple[pd.DataFrame, str]:
    """Prices of ``ticker`` in its own major unit, or converted into ``currency``."""
    own = ws.store.currency(ticker, offline=offline)
    scale = ws.store.price_scale(ticker, offline=offline)
    out = frame.copy()
    cols = [c for c in (*PRICE_FIELDS, "dividend") if c in out.columns]
    if scale != 1.0:
        out[cols] = out[cols] * scale
    if not currency or currency.upper() == own.upper():
        return out, own
    rate = ws.store.fx(own, currency.upper(), offline=offline).reindex(out.index).ffill().bfill()
    out[cols] = out[cols].mul(rate, axis=0)
    return out, currency.upper()


def register(router: Router, ws: Workspace) -> None:
    """Add the chart routes to ``router``."""

    def registry(_req: Request) -> dict[str, Any]:
        """Gli indicatori tecnici disponibili, con parametri e riquadro in cui si disegnano."""
        return {"indicators": indicators.describe()}

    def chart(req: Request) -> dict[str, Any]:
        """Lo storico completo di un ticker: prezzi, volumi, indicatori, confronti ed eventi."""
        ticker = normalise_ticker(req.params["ticker"])
        offline = req.arg("offline", False, cast=bool)
        start, end = _dates(req.arg("start"), "iniziale"), _dates(req.arg("end"), "finale")
        wanted = parse_indicators(req.arg("indicators", ""))
        compare = [normalise_ticker(t) for t in req.arg("compare", "").split(",") if t.strip()]
        if len(compare) > MAX_COMPARE:
            raise ValueError(f"Al massimo {MAX_COMPARE} titoli di confronto.")

        raw = ws.store.prices(ticker, offline=offline)
        frame, currency = _in_currency(ws, ticker, raw, req.arg("currency"), offline)
        computed = []
        for key, params in wanted:
            spec = indicators.INDICATORS[key]
            values = indicators.compute(key, frame, **params)
            used = {p.name: params.get(p.name, p.default) for p in spec.params}
            computed.append({"key": key, "label": spec.label, "pane": spec.pane, "params": used,
                             "outputs": {c: values[c] for c in values.columns}})
        view = frame
        if start is not None:
            view = view.loc[view.index >= start]
        if end is not None:
            view = view.loc[view.index <= end]
        if view.empty:
            raise ValueError("Nessun prezzo nel periodo richiesto.")
        index = view.index

        others = []
        for other in compare:
            if other == ticker:
                continue
            other_frame, _ = _in_currency(ws, other, ws.store.prices(other, offline=offline),
                                          req.arg("currency") or currency, offline)
            series = other_frame["adj_close"].reindex(index).ffill()
            others.append({"ticker": other, "name": ws.store.name(other, offline=True),
                           "values": series})

        events: dict[str, list] = {"dividends": [], "splits": [], "earnings": []}
        paid = view.loc[view["dividend"] > 0, "dividend"]
        events["dividends"] = [{"date": d, "amount": float(v)} for d, v in paid.items()]
        split = view.loc[view["split"] > 0, "split"]
        events["splits"] = [{"date": d, "ratio": float(v)} for d, v in split.items()]
        try:
            earnings = ws.store.earnings(ticker, offline=True)
            for day, row in earnings.iterrows():
                day = pd.Timestamp(day).normalize()
                if index[0] <= day <= index[-1]:
                    events["earnings"].append({"date": day, **{k: row.get(k) for k in earnings.columns}})
        except Exception as exc:   # earnings are a nicety: stocks only, often missing
            logger.debug("no earnings for %s: %s", ticker, exc)

        adj = view["adj_close"]
        return {
            "ticker": ticker, "name": ws.store.name(ticker, offline=True),
            "kind": ws.store.kind(ticker, offline=True), "currency": currency,
            "first_date": frame.index[0], "last_date": frame.index[-1],
            "dates": [d.strftime("%Y-%m-%d") for d in index],
            "ohlcv": {c: view[c].tolist() for c in (*PRICE_FIELDS, "volume")},
            "drawdown": metrics.drawdown_series(adj).tolist(),
            "indicators": [{**item, "outputs": {name: s.reindex(index).tolist()
                                                for name, s in item["outputs"].items()}}
                           for item in computed],
            "compare": [{**o, "values": o["values"].tolist()} for o in others],
            "events": events,
        }

    def stats(req: Request) -> dict[str, Any]:
        """Rendimento, volatilità e ribasso massimo di un ticker nel periodo indicato."""
        ticker = normalise_ticker(req.params["ticker"])
        offline = req.arg("offline", False, cast=bool)
        start, end = _dates(req.arg("start"), "iniziale"), _dates(req.arg("end"), "finale")
        frame, currency = _in_currency(ws, ticker, ws.store.prices(ticker, offline=offline),
                                       req.arg("currency"), offline)
        if start is not None:
            frame = frame.loc[frame.index >= start]
        if end is not None:
            frame = frame.loc[frame.index <= end]
        if len(frame) < 2:
            raise ValueError("Servono almeno due giorni di prezzi nel periodo richiesto.")
        summary = metrics.summary(frame["adj_close"])
        close = frame["close"]
        return {"ticker": ticker, "currency": currency, "rows": int(len(frame)),
                "price_change": float(close.iloc[-1] / close.iloc[0] - 1),
                "first_close": float(close.iloc[0]), "last_close": float(close.iloc[-1]),
                "summary": summary}

    router.add("GET", "/api/chart/indicators", registry)
    router.add("GET", "/api/chart/{ticker}/stats", stats)
    router.add("GET", "/api/chart/{ticker}", chart)
