"""Strategy routes: the registry of rules, a backtest next to buy-and-hold, the parameter sweep."""

from __future__ import annotations

from typing import Any

from tradingagents.broker import rebalance
from tradingagents.dashboard.app import Workspace
from tradingagents.dashboard.http import HttpError, Request, Router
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
        """Le strategie disponibili (regole pronte e file tuoi), con parametri e cartella."""
        report = ws.strategy_report or {}
        return {"strategies": strategies.describe(), "folder": str(ws.dirs["strategies"]),
                "errors": report.get("errors", [])}

    def reload(_req: Request) -> dict[str, Any]:
        """Rilegge i file della cartella delle strategie (dopo aver salvato una modifica)."""
        report = ws.reload_strategies()
        return {"strategies": strategies.describe(), "folder": report["folder"],
                "loaded": report["loaded"], "errors": report["errors"]}

    # ------------------------------------------------------------ saved strategies

    def saved_row(sid: str) -> dict:
        try:
            return ws.saved_strategies().get(sid)
        except KeyError:
            raise HttpError(404, "Strategia non trovata: forse è stata eliminata.", "not_found") from None

    def saved_list(_req: Request) -> dict[str, Any]:
        rows = ws.saved_strategies().list()
        labels = {k: v.label for k, v in strategies.STRATEGIES.items()}
        for row in rows:
            row["label"] = labels.get(row["key"], row["key"])
            row["available"] = row["key"] in labels
        return {"strategies": rows}

    def saved_save(req: Request) -> dict[str, Any]:
        """Salva (o aggiorna) una strategia con titoli, parametri e budget."""
        body = req.json()
        key = text(body, "key", "", choices=tuple(strategies.STRATEGIES))
        spec = strategies.STRATEGIES[key]
        tickers = tickers_of(ws, body.get("tickers"), limit=MAX_ASSETS)
        if spec.scope == "single" and len(tickers) != 1:
            raise ValueError("Questa regola lavora su un solo titolo.")
        params = body.get("params") or {}
        if not isinstance(params, dict):
            raise ValueError("I parametri della strategia devono essere un oggetto nome: valore.")
        params = strategies.resolve_params(key, params)
        budget = number(body, "budget_usd", None, lo=1, hi=1e9)
        if budget is None:
            raise ValueError("Indica il budget in dollari di questa strategia.")
        sid = body.get("id") or None
        if sid:
            saved_row(str(sid))
        return ws.saved_strategies().save(name=text(body, "name"), key=key, tickers=tickers,
                                          params=params, budget_usd=budget,
                                          note=text(body, "note"), sid=sid)

    def saved_delete(req: Request) -> dict[str, Any]:
        try:
            ws.saved_strategies().delete(req.params["id"])
        except KeyError:
            raise HttpError(404, "Strategia non trovata: forse è già stata eliminata.", "not_found") from None
        return {"deleted": req.params["id"]}

    def held_by_ticker(desk, tickers: list[str], warnings: list[str]):
        """What the eToro account holds in ``tickers`` (long positions the workstation can map)."""
        data = desk.positions()
        held: dict[str, dict] = {}
        for p in data.get("positions") or []:
            t = p.get("yahoo")
            if t not in tickers or p.get("is_buy") is False:
                continue
            h = held.setdefault(t, {"value": 0.0, "units": 0.0, "positions": [],
                                    "instrument_id": p.get("instrument_id"), "symbol": p.get("symbol")})
            if p.get("value") is None:
                warnings.append(f"eToro non ha dato il valore di una posizione in {t}: il piano potrebbe essere impreciso.")
            h["value"] += p.get("value") or 0.0
            h["units"] += p.get("units") or 0.0
            h["positions"].append({"position_id": p.get("position_id"), "units": p.get("units")})
        warnings.extend(data.get("warnings") or [])
        return held, (data.get("cash") or {}).get("available")

    def resolve_buys(desk, plan: dict) -> None:
        """Find the eToro instrument of every new purchase; say why when it cannot be found for sure."""
        from tradingagents.broker.etoro import load_symbol_overrides

        try:
            overrides = load_symbol_overrides()
        except ValueError:
            overrides = {}
        for line in plan["lines"]:
            if line["action"] != "buy" or line.get("instrument_id"):
                continue
            found = None
            try:
                found = rebalance.resolve_instrument(desk.client, line["ticker"], overrides=overrides,
                                                     exchange_name=desk.exchange_name)
            except Exception as exc:                  # network or API trouble: say so, never guess
                line["blocked"] = f"eToro non risponde: {exc}"
            if found:
                line.update(found)
            elif not line.get("blocked"):
                line["blocked"] = ("Non trovo con certezza questo titolo su eToro: aggiungilo al file "
                                   "symbol_map.json della cartella broker (simbolo eToro: ticker Yahoo).")

    def proposal(req: Request) -> tuple[dict, int]:
        """Gli ordini che portano il conto eToro sulle posizioni volute oggi dalla strategia (nulla viene inviato)."""
        row = saved_row(req.params["id"])
        if row["key"] not in strategies.STRATEGIES:
            raise HttpError(409, f"La regola «{row['key']}» non esiste più: ricontrolla il file nella cartella "
                                 "delle strategie.", "strategy_missing")
        base = defaults(ws)
        others = [r for r in ws.saved_strategies().list() if r["id"] != row["id"]]

        def run(progress) -> dict:
            tickers = list(row["tickers"])
            progress(0, 3, "Aggiorno i prezzi")
            ws.store.download(tickers, what=("prices",), max_age_hours=12)
            prices = ws.store.matrix(tickers, currency=base["currency"])
            if len(prices) < 60:
                raise ValueError("Storico troppo breve per calcolare la strategia.")
            progress(1, 3, "Calcolo le posizioni volute")
            targets = strategies.build_targets(row["key"], prices, **row["params"])
            asof, weights = rebalance.latest_weights(targets)
            warnings: list[str] = []
            for other in others:
                shared = sorted(set(other["tickers"]) & set(tickers))
                if shared:
                    warnings.append(f"«{other['name']}» usa anche {', '.join(shared)}: le due strategie "
                                    "vedono le stesse posizioni sul conto e si contraddirebbero.")
            progress(2, 3, "Leggo il conto eToro")
            desk = ws.desk()
            held: dict[str, dict] = {}
            cash = None
            if desk is not None:
                held, cash = held_by_ticker(desk, tickers, warnings)
            else:
                warnings.append("eToro non è collegato: il piano parte da un conto vuoto e serve solo da "
                                "simulazione, non puoi inviare ordini. Per inviarli aggiungi le chiavi "
                                "(Portafoglio > Conto eToro).")
            plan = rebalance.plan_orders(weights, tickers, float(row["budget_usd"]), held)
            if desk is not None:
                resolve_buys(desk, plan)
                available = (cash or 0.0) + plan["sell_total_usd"]
                if cash is not None and plan["buy_total_usd"] > available:
                    warnings.append(f"Servono {plan['buy_total_usd']:.0f} $ per gli acquisti ma la liquidità "
                                    f"disponibile più le vendite è {available:.0f} $.")
            return {"strategy": row, "label": strategies.STRATEGIES[row["key"]].label,
                    "as_of": str(asof.date()), "last_price_date": str(prices.index[-1].date()),
                    "weights": weights, "plan": plan, "connected": desk is not None,
                    "environment": desk.environment if desk is not None else None,
                    "cash_usd": cash, "warnings": warnings}

        job = ws.jobs.submit("proposal", run, label=f"Ordini proposti da «{row['name']}»")
        return {"job_id": job["id"]}, 202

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
    router.add("POST", "/api/strategies/reload", reload)
    router.add("GET", "/api/strategies/saved", saved_list)
    router.add("POST", "/api/strategies/saved", saved_save)
    router.add("DELETE", "/api/strategies/saved/{id}", saved_delete)
    router.add("POST", "/api/strategies/saved/{id}/proposal", proposal)
    router.add("POST", "/api/strategies/backtest", backtest)
    router.add("POST", "/api/strategies/sweep", sweep)
