"""Strategy routes: the registry of rules, a backtest next to buy-and-hold, the parameter sweep."""

from __future__ import annotations

from typing import Any

from tradingagents.dashboard.app import Workspace
from tradingagents.dashboard.http import Request, Router
from tradingagents.dashboard.routing_util import costs_of, defaults, number, text, tickers_of
from tradingagents.market.symbols import normalise_ticker
from tradingagents.quant import portfolio, strategies
from tradingagents.quant.util import series_json

MAX_ASSETS = 30
METRICS = ("sharpe", "sortino", "cagr", "calmar", "max_drawdown")


def register(router: Router, ws: Workspace) -> None:
    """Add the strategy routes to ``router``."""

    def inputs(body: dict):
        base = defaults(ws)
        key = text(body, "key", "sma_trend", choices=tuple(strategies.STRATEGIES))
        tickers = tickers_of(ws, body.get("tickers") or body.get("spec"), limit=MAX_ASSETS)
        currency = text(body, "currency", base["currency"]).upper()
        prices = ws.store.matrix(tickers, currency=currency, start=body.get("start") or None,
                                 end=body.get("end") or None)
        if len(prices) < 260:
            raise ValueError("Storico troppo breve: servono almeno 260 giorni di prezzi comuni.")
        kinds = portfolio.cost_kinds(ws.store, list(prices.columns))
        return base, key, prices, kinds, currency

    def registry(_req: Request) -> dict[str, Any]:
        """Le strategie disponibili, con la regola in parole semplici e i parametri."""
        return {"strategies": strategies.describe()}

    def backtest(req: Request) -> dict[str, Any]:
        """Prova una strategia sul passato accanto al semplice comprare e tenere, con i costi."""
        body = req.json()
        base, key, prices, kinds, currency = inputs(body)
        params = body.get("params") or {}
        if not isinstance(params, dict):
            raise ValueError("I parametri della strategia devono essere un oggetto nome: valore.")
        bench_name = text(body, "benchmark", "")
        bench = None
        if bench_name and bench_name != "nessuno":
            bench_ticker = normalise_ticker(bench_name)
            frame = ws.store.matrix([bench_ticker], currency=currency, start=prices.index[0],
                                    end=prices.index[-1])
            bench = frame[bench_ticker] if len(frame) else None
        report = strategies.backtest(
            key, prices, params=params, costs=costs_of(body, base["costs"]), kinds=kinds,
            initial=number(body, "initial", base["initial"], lo=1, hi=1e9), benchmark=bench,
            rf=base["rf"], tax_rate=number(body, "tax_rate", 0.0, lo=0, hi=0.6),
        )
        out = report.to_dict()
        out["currency"] = currency
        out["tickers"] = list(prices.columns)
        if prices.shape[1] == 1:
            ticker = prices.columns[0]
            close = ws.store.matrix([ticker], field="close", currency=currency,
                                    start=prices.index[0], end=prices.index[-1])[ticker]
            out["price"] = series_json(close)
        return out

    def sweep(req: Request) -> tuple[dict, int]:
        """Prova molte combinazioni di parametri: periodo di addestramento contro periodo di prova."""
        body = req.json()
        base, key, prices, kinds, _currency = inputs(body)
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
        costs = costs_of(body, base["costs"])

        def run(progress) -> dict:
            return strategies.sweep(key, prices, clean, split=split, metric=metric, costs=costs,
                                    kinds=kinds, max_runs=200,
                                    progress=lambda done, total: progress(done, total, "Prove eseguite"))

        job = ws.jobs.submit("sweep", run, label=f"Prova dei parametri di {key}")
        return {"job_id": job["id"]}, 202

    router.add("GET", "/api/strategies", registry)
    router.add("POST", "/api/strategies/backtest", backtest)
    router.add("POST", "/api/strategies/sweep", sweep)
