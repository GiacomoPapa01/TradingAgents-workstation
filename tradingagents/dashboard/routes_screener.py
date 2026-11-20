"""Screener routes: rank a universe or a list by measurable characteristics."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from tradingagents.dashboard.app import Workspace
from tradingagents.dashboard.http import Request, Router
from tradingagents.dashboard.routing_util import number, tickers_of
from tradingagents.market.universe import builtin_universes, load_universe
from tradingagents.quant import screener

MAX_SCREEN = 600


def register(router: Router, ws: Workspace) -> None:
    """Add the screener routes to ``router``."""

    def meta(_req: Request) -> dict[str, Any]:
        """Fattori, criteri pronti e gli elenchi tra cui scegliere."""
        have = set(ws.store.tickers())
        universes = []
        for item in builtin_universes():
            members = [m["ticker"] for m in load_universe(item["key"])]
            universes.append({"key": item["key"], "label": item.get("label"),
                              "count": len(members), "on_disk": sum(1 for t in members if t in have)})
        lists = [{"name": name, "count": len(ws.watchlists.get(name))} for name in ws.watchlists.names()]
        return {
            "factors": [asdict(f) for f in screener.FACTORS.values()],
            "groups": getattr(screener, "GROUP_LABELS", {}),
            "presets": {k: {"label": v.get("label"), "description": v.get("description"),
                            "weights": v.get("weights"), "filters": v.get("filters")}
                        for k, v in screener.PRESETS.items()},
            "default_preset": getattr(screener, "DEFAULT_PRESET", "qualita_prezzo"),
            "universes": universes, "watchlists": lists, "on_disk": len(have),
        }

    def run(req: Request) -> tuple[dict, int]:
        """Classifica i ticker indicati con un criterio pronto o con pesi personalizzati."""
        body = req.json()
        tickers = tickers_of(ws, body.get("tickers") or body.get("spec"), limit=MAX_SCREEN)
        preset = body.get("preset") or None
        if preset is not None and preset not in screener.PRESETS:
            raise ValueError(f"Criterio sconosciuto: {preset}.")
        weights = body.get("weights") or None
        if weights is not None and not isinstance(weights, dict):
            raise ValueError("I pesi dei fattori devono essere un oggetto fattore: peso.")
        filters = body.get("filters") or None
        if filters is not None and not isinstance(filters, dict):
            raise ValueError("I filtri devono essere un oggetto.")
        top = int(number(body, "top", 100, lo=1, hi=MAX_SCREEN))

        def work(progress) -> dict:
            progress(0, len(tickers), "Lettura dei dati")
            return screener.screen(ws.store, tickers, preset=None if weights else preset,
                                   weights=weights, filters=filters, top=top, offline=True)

        job = ws.jobs.submit("screener", work, label=f"Classifica di {len(tickers)} titoli")
        return {"job_id": job["id"], "tickers": len(tickers)}, 202

    router.add("GET", "/api/screener/meta", meta)
    router.add("POST", "/api/screener/run", run)
