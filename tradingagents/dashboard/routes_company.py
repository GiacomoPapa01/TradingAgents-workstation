"""Company routes: the detailed report of one instrument and its editable DCF."""

from __future__ import annotations

import threading
import time
from typing import Any

from tradingagents.dashboard.app import Workspace
from tradingagents.dashboard.http import Request, Router, text_response
from tradingagents.dashboard.routing_util import defaults, number
from tradingagents.market.symbols import normalise_ticker
from tradingagents.quant import valuation

CACHE_SECONDS = 300.0
DCF_FIELDS = {"base_fcf": (None, None), "growth_1": (-0.5, 1.0), "growth_2": (-0.5, 1.0),
              "terminal_growth": (-0.05, 0.08), "discount_rate": (0.01, 0.5),
              "years_1": (1, 20), "years_2": (0, 20)}


def register(router: Router, ws: Workspace) -> None:
    """Add the company routes to ``router``."""
    cache: dict[str, tuple[float, dict]] = {}
    lock = threading.Lock()

    def build(ticker: str, offline: bool) -> dict:
        from tradingagents.advisor.report import company_report

        with lock:
            hit = cache.get(ticker)
            if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
                return hit[1]
        report = company_report(ws.store, ticker, profile=defaults(ws)["profile"], offline=offline)
        with lock:
            cache[ticker] = (time.monotonic(), report)
        return report

    def report(req: Request) -> dict[str, Any]:
        """Il rapporto completo di un titolo: conti, salute, valutazione, dividendi, prezzo, eventi."""
        ticker = normalise_ticker(req.params["ticker"])
        if req.arg("refresh", False, cast=bool):
            with lock:
                cache.pop(ticker, None)
        return build(ticker, req.arg("offline", False, cast=bool))

    def dcf(req: Request) -> dict[str, Any]:
        """Ricalcola la stima a flussi di cassa con le ipotesi indicate (stima, non previsione)."""
        ticker = normalise_ticker(req.params["ticker"])
        body = req.json()
        overrides: dict[str, float] = {}
        for key, (lo, hi) in DCF_FIELDS.items():
            value = number(body, key, None, lo=lo, hi=hi)
            if value is not None:
                overrides[key] = int(value) if key.startswith("years") else value
        result = valuation.analyse(ws.store, ticker, overrides=overrides or None, offline=True)
        return {key: result.get(key) for key in
                ("ticker", "price", "currency", "applicable", "dcf", "implied_growth", "scenarios",
                 "notes", "disclaimer")}

    def markdown(req: Request):
        """Il rapporto di un titolo come file markdown da scaricare."""
        from tradingagents.advisor.report import render_markdown

        ticker = normalise_ticker(req.params["ticker"])
        body = render_markdown(build(ticker, True))
        return text_response(body, content_type="text/markdown; charset=utf-8", headers={
            "Content-Disposition": f'attachment; filename="{ticker}-rapporto.md"'})

    router.add("GET", "/api/company/{ticker}/report.md", markdown)
    router.add("POST", "/api/company/{ticker}/dcf", dcf)
    router.add("GET", "/api/company/{ticker}", report)
