"""Backtest routes: fetch the price series a rule needs, run it, test its parameters.

The page sends the rule, the tickers and the period; the job downloads what is missing
or stale (prices only), builds the common price table and returns the report together
with a description of the data actually used (coverage, window, what limited it).
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from tradingagents.dashboard.app import Workspace
from tradingagents.dashboard.http import Request, Router
from tradingagents.dashboard.routing_util import costs_of, defaults, number, text, tickers_of
from tradingagents.market.symbols import normalise_ticker
from tradingagents.quant import portfolio, strategies
from tradingagents.quant.util import series_json

MAX_ASSETS = 30
MIN_DAYS = 260
FRESH_HOURS = 24
SKEW_DAYS = 10            # a ticker starting this much later than the others is "the limit"
METRICS = ("sharpe", "sortino", "cagr", "calmar", "max_drawdown")


def _date(body: dict, key: str) -> str | None:
    value = body.get(key)
    if value is None or value == "":
        return None
    try:
        return str(pd.Timestamp(str(value)).date())
    except (ValueError, TypeError):
        raise ValueError(f"La data «{value}» non è valida: usa il formato AAAA-MM-GG.") from None


def parse(ws: Workspace, body: dict) -> dict[str, Any]:
    """Validate a request body (raises ``ValueError`` with an Italian message) before any job starts."""
    base = defaults(ws)
    key = text(body, "key", "sma_trend", choices=tuple(strategies.STRATEGIES))
    tickers = tickers_of(ws, body.get("tickers") or body.get("spec"), limit=MAX_ASSETS)
    params = body.get("params") or {}
    if not isinstance(params, dict):
        raise ValueError("I parametri della strategia devono essere un oggetto nome: valore.")
    params = strategies.resolve_params(key, params)
    start, end = _date(body, "start"), _date(body, "end")
    if start and end and start >= end:
        raise ValueError("La data di inizio deve venire prima di quella di fine.")
    bench = text(body, "benchmark", "")
    return {
        "base": base, "key": key, "tickers": tickers, "params": params, "start": start, "end": end,
        "currency": text(body, "currency", base["currency"]).upper(),
        "benchmark": None if not bench or bench == "nessuno" else normalise_ticker(bench),
        "costs": costs_of(body, base["costs"]),
        "initial": number(body, "initial", base["initial"], lo=1, hi=1e9),
        "tax_rate": number(body, "tax_rate", 0.0, lo=0, hi=0.6),
    }


def _status(result) -> str:
    state = str(result.parts.get("prices", ""))
    if state.startswith("error"):
        return "già sul disco (aggiornamento non riuscito)" if result.rows else "non riuscito"
    return "scaricato ora" if state == "fetched" else "già sul disco"


def prepare(ws: Workspace, req: dict[str, Any], progress) -> tuple[pd.DataFrame, dict]:
    """Download what is missing or stale, then build the common price table and describe it."""
    tickers = req["tickers"]
    wanted = list(dict.fromkeys([*tickers, *([req["benchmark"]] if req["benchmark"] else [])]))
    progress(0, len(wanted), "Controllo i prezzi")
    results = ws.store.download(
        wanted, what=("prices",), max_age_hours=FRESH_HOURS,
        on_progress=lambda done, total, res: progress(done, total, f"Prezzi di {res.ticker}"))
    by = {r.ticker: r for r in results}
    missing = [t for t in wanted if t not in by or not by[t].rows]
    if missing:
        why = "; ".join(f"{t}: {by[t].error}" for t in missing if t in by and by[t].error)
        raise ValueError(f"Non trovo i prezzi di {', '.join(missing)}."
                         + (f" Motivo: {why}" if why else " Controlla che il ticker sia scritto come su Yahoo Finance."))
    progress(len(wanted), len(wanted), "Preparo la serie storica comune")
    prices = ws.store.matrix(tickers, currency=req["currency"], start=req["start"], end=req["end"])
    cols = list(prices.columns)
    rows = [{"ticker": t, "status": _status(by[t]), "first": by[t].first_date, "last": by[t].last_date,
             "rows": by[t].rows, "error": by[t].error} for t in cols]
    notes: list[str] = []
    if len(prices) < MIN_DAYS:
        limit = _limiting(rows, prices)
        raise ValueError(f"Storico comune troppo breve: {len(prices)} giorni di prezzi in comune, "
                         f"ne servono almeno {MIN_DAYS}."
                         + (f" {limit}" if limit else " Allarga il periodo o togli un titolo."))
    notes.extend(_limit_notes(rows, prices))
    firsts = [pd.Timestamp(r["first"]) for r in rows if r["first"]]
    if not req["start"] and firsts and (prices.index[0] - max(firsts)).days > SKEW_DAYS:
        notes.append(f"Il periodo parte dal {prices.index[0].date()}, più tardi dei prezzi dei titoli: "
                     f"prima mancano i tassi di cambio per convertire in {req['currency']} "
                     "(titoli in altre valute) o i giorni in comune.")
    window = {"start": str(prices.index[0].date()), "end": str(prices.index[-1].date()),
              "days": int(len(prices))}
    return prices, {"rows": rows, "window": window, "notes": notes, "currency": req["currency"]}


def _limiting(rows: list[dict], prices: pd.DataFrame) -> str:
    """The ticker whose short history trims the common window, as a sentence ('' when none)."""
    lines = _limit_notes(rows, prices, always=True)
    return lines[0] if lines else ""


def _limit_notes(rows: list[dict], prices: pd.DataFrame, *, always: bool = False) -> list[str]:
    """Name the ticker that starts last (or ends first) when it shortens the shared window."""
    out: list[str] = []
    if len(rows) < 2:
        return out
    firsts = {r["ticker"]: pd.Timestamp(r["first"]) for r in rows if r["first"]}
    lasts = {r["ticker"]: pd.Timestamp(r["last"]) for r in rows if r["last"]}
    if firsts:
        late = max(firsts, key=firsts.get)
        gap = (firsts[late] - min(firsts.values())).days
        if gap > SKEW_DAYS and (always or abs((prices.index[0] - firsts[late]).days) <= SKEW_DAYS):
            out.append(f"Il periodo comune parte da {firsts[late].date()} perché {late} ha prezzi solo da "
                       f"quella data (gli altri titoli partono prima, fino a {gap} giorni).")
    if lasts:
        early = min(lasts, key=lasts.get)
        gap = (max(lasts.values()) - lasts[early]).days
        if gap > SKEW_DAYS and (always or abs((prices.index[-1] - lasts[early]).days) <= SKEW_DAYS):
            out.append(f"Il periodo comune finisce il {lasts[early].date()} perché {early} non ha prezzi più recenti.")
    return out


def register(router: Router, ws: Workspace) -> None:
    """Add the backtest routes to ``router``."""

    def report(req: dict[str, Any], prices: pd.DataFrame, data: dict, progress=None) -> dict:
        kinds = portfolio.cost_kinds(ws.store, list(prices.columns))
        bench = None
        if req["benchmark"]:
            frame = ws.store.matrix([req["benchmark"]], currency=req["currency"], start=prices.index[0],
                                    end=prices.index[-1])
            bench = frame[frame.columns[0]] if len(frame) else None
        out = strategies.backtest(
            req["key"], prices, params=req["params"], costs=req["costs"], kinds=kinds,
            initial=req["initial"], benchmark=bench, rf=req["base"]["rf"], tax_rate=req["tax_rate"],
        ).to_dict()
        out["currency"] = req["currency"]
        out["tickers"] = list(prices.columns)
        out["data"] = data
        if prices.shape[1] == 1:
            ticker = prices.columns[0]
            close = ws.store.matrix([ticker], field="close", currency=req["currency"],
                                    start=prices.index[0], end=prices.index[-1])[ticker]
            out["price"] = series_json(close)
        return out

    def run(req: Request) -> tuple[dict, int]:
        """Scarica i prezzi che mancano e prova la regola sul passato, con costi e confronto."""
        parsed = parse(ws, req.json())

        def job(progress) -> dict:
            prices, data = prepare(ws, parsed, progress)
            progress(1, 1, "Provo la regola")
            return report(parsed, prices, data)

        label = f"Backtest di {strategies.STRATEGIES[parsed['key']].label}"
        return {"job_id": ws.jobs.submit("backtest", job, label=label)["id"]}, 202

    def sweep(req: Request) -> tuple[dict, int]:
        """Scarica i prezzi e prova molte combinazioni di parametri: addestramento contro prova."""
        body = req.json()
        parsed = parse(ws, body)
        grid = body.get("grid") or {}
        if not isinstance(grid, dict) or not grid:
            raise ValueError("Indica almeno un parametro con i valori da provare.")
        clean: dict[str, list] = {}
        for name, values in grid.items():
            if not isinstance(values, list) or not values:
                raise ValueError(f"Il parametro {name} deve avere almeno un valore.")
            clean[str(name)] = values[:30]
        metric = text(body, "metric", "sharpe", choices=METRICS)
        split = number(body, "split", 0.7, lo=0.3, hi=0.9)

        def job(progress) -> dict:
            prices, _data = prepare(ws, parsed, progress)
            kinds = portfolio.cost_kinds(ws.store, list(prices.columns))
            return strategies.sweep(
                parsed["key"], prices, clean, split=split, metric=metric, costs=parsed["costs"],
                kinds=kinds, max_runs=200,
                progress=lambda done, total: progress(done, total, "Prove eseguite"))

        label = f"Prova dei parametri di {parsed['key']}"
        return {"job_id": ws.jobs.submit("sweep", job, label=label)["id"]}, 202

    router.add("POST", "/api/backtest/run", run)
    router.add("POST", "/api/backtest/sweep", sweep)
