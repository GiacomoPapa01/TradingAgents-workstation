"""Portfolio routes: simulate a mix, optimise, search combinations, project, saved mixes."""

from __future__ import annotations

from typing import Any

import numpy as np

from tradingagents.dashboard.app import Workspace
from tradingagents.dashboard.http import HttpError, Request, Router
from tradingagents.dashboard.routing_util import (
    costs_of,
    defaults,
    number,
    read_json,
    text,
    tickers_of,
    weights_of,
    write_json,
)
from tradingagents.market.symbols import normalise_ticker
from tradingagents.quant import montecarlo, optimize, portfolio

MAX_ASSETS = 40
METRICS = ("sharpe", "sortino", "cagr", "calmar", "max_drawdown", "volatility")


def register(router: Router, ws: Workspace) -> None:
    """Add the portfolio routes to ``router``."""
    mixes_path = ws.dirs["advisor"] / "mixes.json"

    def matrix(tickers, body, base):
        currency = text(body, "currency", base["currency"]).upper()
        frame = ws.store.matrix(tickers, currency=currency, start=body.get("start") or None,
                                end=body.get("end") or None)
        if len(frame) < 60:
            raise ValueError("Storico comune troppo breve: servono almeno 60 giorni di prezzi "
                             "in cui tutti i titoli esistono.")
        return frame, currency

    def analyse(req: Request) -> dict[str, Any]:
        """Simula un portafoglio con i pesi indicati e lo descrive: rendimento, rischio, costi, esposizioni."""
        body = req.json()
        base = defaults(ws)
        weights = weights_of(body)
        if len(weights) > MAX_ASSETS:
            raise ValueError(f"Al massimo {MAX_ASSETS} titoli per portafoglio.")
        benchmark = text(body, "benchmark", base["benchmark"])
        result = portfolio.analyse(
            ws.store, weights,
            currency=text(body, "currency", base["currency"]).upper(),
            start=body.get("start") or None, end=body.get("end") or None,
            benchmark=normalise_ticker(benchmark) if benchmark and benchmark != "nessuno" else None,
            rebalance=text(body, "rebalance", "yearly", choices=portfolio.REBALANCE),
            threshold=number(body, "threshold", 0.05, lo=0.005, hi=0.5),
            initial=number(body, "initial", base["initial"], lo=1, hi=1e9),
            monthly_contribution=number(body, "monthly_contribution", 0.0, lo=0, hi=1e7),
            costs=costs_of(body, base["costs"]),
            tax_rate=number(body, "tax_rate", 0.0, lo=0, hi=0.6), rf=base["rf"],
        )
        result["defaults_from_profile"] = base["from_profile"]
        return result

    def optimise(req: Request) -> dict[str, Any]:
        """Calcola i pesi con più metodi, la frontiera efficiente e una nuvola di portafogli casuali."""
        body = req.json()
        base = defaults(ws)
        tickers = tickers_of(ws, body.get("tickers") or body.get("spec"), limit=MAX_ASSETS)
        if len(tickers) < 2:
            raise ValueError("Servono almeno due titoli per ottimizzare.")
        max_weight = number(body, "max_weight", 1.0, lo=0.01, hi=1.0)
        if max_weight * len(tickers) < 1.0:
            raise ValueError("Il peso massimo è troppo basso per il numero di titoli scelto.")
        methods = body.get("methods") or list(optimize.METHODS)
        unknown = [m for m in methods if m not in optimize.METHODS]
        if unknown:
            raise ValueError(f"Metodo sconosciuto: {', '.join(map(str, unknown))}.")
        prices, currency = matrix(tickers, body, base)
        results = {m: optimize.optimise(prices, m, rf=base["rf"], max_weight=max_weight) for m in methods}
        returns = prices.pct_change(fill_method=None).dropna()
        mu, cov = optimize.expected_returns(returns), optimize.covariance(returns)
        frontier = optimize.efficient_frontier(mu, cov, points=30, max_weight=max_weight)
        cloud = optimize.random_portfolios(mu, cov, n=500, seed=0, max_weight=max_weight)
        assets = [{"ticker": t, "volatility": float(np.sqrt(cov.loc[t, t])),
                   "expected_return": float(mu[t])} for t in prices.columns]
        current = None
        if body.get("weights"):
            mine = weights_of(body)
            w = np.array([mine.get(t, 0.0) for t in prices.columns])
            if w.sum() > 0:
                current = {"volatility": float(np.sqrt(w @ cov.to_numpy() @ w)),
                           "expected_return": float(w @ mu.to_numpy())}
        return {
            "tickers": list(prices.columns), "currency": currency, "max_weight": max_weight,
            "methods": {k: {"label": v["label"], "description": v["description"],
                            "needs_expected_returns": v["needs_expected_returns"]}
                        for k, v in optimize.METHODS.items()},
            "results": results,
            "frontier": frontier[["volatility", "expected_return"]].to_dict("records"),
            "cloud": cloud[["volatility", "expected_return"]].to_dict("records"),
            "assets": assets, "current": current,
            "window": {"start": prices.index[0], "end": prices.index[-1], "rows": len(prices)},
        }

    def walkforward(req: Request) -> tuple[dict, int]:
        """Prova un metodo di ottimizzazione fuori campione, ribilanciando solo con i dati del passato."""
        body = req.json()
        base = defaults(ws)
        tickers = tickers_of(ws, body.get("tickers") or body.get("spec"), limit=MAX_ASSETS)
        method = text(body, "method", "min_variance", choices=tuple(optimize.METHODS))
        max_weight = number(body, "max_weight", 1.0, lo=0.01, hi=1.0)
        prices, _currency = matrix(tickers, body, base)
        kinds = portfolio.cost_kinds(ws.store, list(prices.columns))

        def run(progress) -> dict:
            progress(0, 1, "Calcolo")
            return optimize.walk_forward(prices, method, max_weight=max_weight, rf=base["rf"],
                                         initial=base["initial"], costs=costs_of(body, base["costs"]),
                                         kinds=kinds)

        job = ws.jobs.submit("walkforward", run, label=f"Prova fuori campione: {method}")
        return {"job_id": job["id"]}, 202

    def combinations(req: Request) -> tuple[dict, int]:
        """Cerca le combinazioni di k titoli e confronta il periodo di addestramento con quello di verifica."""
        body = req.json()
        base = defaults(ws)
        tickers = tickers_of(ws, body.get("tickers") or body.get("spec"), limit=MAX_ASSETS)
        k = int(number(body, "k", 3, lo=2, hi=10))
        if k >= len(tickers):
            raise ValueError("k deve essere più piccolo del numero di titoli tra cui scegliere.")
        method = text(body, "method", "equal_weight", choices=tuple(optimize.METHODS))
        metric = text(body, "metric", "sharpe", choices=METRICS)
        prices, _currency = matrix(tickers, body, base)

        def run(progress) -> dict:
            return optimize.search_combinations(
                prices, k, method=method, metric=metric,
                split=number(body, "split", 0.6, lo=0.3, hi=0.9),
                max_combos=int(number(body, "max_combos", 2000, lo=10, hi=5000)),
                max_weight=number(body, "max_weight", 1.0, lo=0.01, hi=1.0), rf=base["rf"],
                progress=lambda done, total: progress(done, total, "Combinazioni valutate"),
            )

        job = ws.jobs.submit("combinations", run, label=f"Combinazioni di {k} su {len(tickers)}")
        return {"job_id": job["id"]}, 202

    def project(req: Request) -> dict[str, Any]:
        """Proietta un portafoglio con una simulazione Monte Carlo (stima basata su ipotesi)."""
        body = req.json()
        base = defaults(ws)
        weights = weights_of(body)
        prices, currency = matrix(list(weights), body, base)
        annual_mean = number(body, "annual_mean", None, lo=-0.5, hi=0.5)
        result = montecarlo.project_portfolio(
            prices.pct_change(fill_method=None).dropna(), weights,
            years=number(body, "years", 10, lo=1, hi=50),
            initial=number(body, "initial", base["initial"], lo=0, hi=1e9),
            monthly_contribution=number(body, "monthly_contribution", base["monthly"], lo=0, hi=1e7),
            annual_mean=annual_mean, annual_fee=number(body, "annual_fee", 0.0, lo=0, hi=0.1),
            target=number(body, "target", None, lo=0, hi=1e12),
            n_paths=int(number(body, "n_paths", 2000, lo=200, hi=5000)),
        )
        result["currency"] = currency
        return result

    def mixes(_req: Request) -> dict[str, Any]:
        """I portafogli salvati."""
        return {"mixes": read_json(mixes_path, {})}

    def save_mix(req: Request) -> dict[str, Any]:
        """Salva un portafoglio con un nome."""
        name = req.params["name"].strip()
        if not name or len(name) > 60:
            raise ValueError("Il nome del portafoglio deve avere da 1 a 60 caratteri.")
        data = read_json(mixes_path, {})
        if not isinstance(data, dict):
            data = {}
        data[name] = weights_of(req.json())
        write_json(mixes_path, data)
        return {"mixes": data}

    def delete_mix(req: Request) -> dict[str, Any]:
        """Elimina un portafoglio salvato."""
        data = read_json(mixes_path, {})
        if isinstance(data, dict) and data.pop(req.params["name"], None) is not None:
            write_json(mixes_path, data)
        return {"mixes": data if isinstance(data, dict) else {}}

    def holdings(_req: Request) -> dict[str, Any]:
        """I pesi delle posizioni registrate nel consulente, da usare come portafoglio di partenza."""
        try:
            from tradingagents.advisor.holdings import value_holdings

            base = defaults(ws)
            value = value_holdings(ws.store, ws.holdings().load(), currency=base["currency"], offline=True)
        except HttpError:
            return {"weights": {}, "available": False}
        invested = sum(value["weights"].values())
        weights = {t: w / invested for t, w in value["weights"].items()} if invested > 0 else {}
        return {"weights": weights, "available": True, "cash_weight": value.get("cash_weight")}

    router.add("POST", "/api/portfolio/analyse", analyse)
    router.add("POST", "/api/portfolio/optimise", optimise)
    router.add("POST", "/api/portfolio/walkforward", walkforward)
    router.add("POST", "/api/portfolio/combinations", combinations)
    router.add("POST", "/api/portfolio/project", project)
    router.add("GET", "/api/portfolio/mixes", mixes)
    router.add("PUT", "/api/portfolio/mixes/{name}", save_mix)
    router.add("DELETE", "/api/portfolio/mixes/{name}", delete_mix)
    router.add("GET", "/api/portfolio/holdings", holdings)
