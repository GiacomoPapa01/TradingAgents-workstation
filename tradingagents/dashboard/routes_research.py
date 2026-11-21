"""Routes of the AI research dashboard: what the engine can do, who the target is, and
which data providers are really connected.

Starting a research, reading it and its history reuse the existing ``/api/agents/*``
routes; this module only adds what those lack: the engine's real configuration, the
identification of a target, and the provider registry with real connectivity tests.
Testing providers never starts a research (the LLM check spends one token).
"""

from __future__ import annotations

from typing import Any

from tradingagents.dashboard.app import Workspace
from tradingagents.dashboard.http import HttpError, Request, Router
from tradingagents.dashboard.research_sources import (
    TRACER,
    describe,
    run_provider_test,
)
from tradingagents.dashboard.service import (
    NO_FUNDAMENTALS_KINDS,
    REPORT_LABELS,
    STAGES,
    settings_for,
)

PIPELINE = (
    ("Analisti", ("market", "sentiment", "news", "fundamentals")),
    ("Ricerca", ("bull", "bear", "research_manager")),
    ("Trader", ("trader",)),
    ("Rischio", ("risk_aggressive", "risk_conservative", "risk_neutral", "risk_review")),
    ("Decisione", ("final",)),
)
CRYPTO_SKIPS = ("fundamentals",)


def register(router: Router, ws: Workspace) -> None:
    """Add the research routes to ``router``."""
    TRACER.health.bind(ws.dirs["dashboard"] / "research" / "provider_health.json")

    def config(req: Request) -> dict[str, Any]:
        """Che cosa può fare il motore di ricerca: fasi, agenti, profili, fornitori configurati."""
        status = ws.agents_status()
        settings = settings_for(ws.config, ws.dirs["dashboard"])
        cfg = ws.config
        profiles = settings["profiles"]
        if str(status["provider"]).lower() != "anthropic":
            # Models change only for Anthropic; elsewhere the configured ones are used.
            # The lean profile still drops agents with every provider.
            profiles = [{**p, "description": (
                f"Modelli configurati per {status['provider']}; meno agenti: il research manager "
                "scrive anche proposta e controllo del rischio, niente fondamentali su ETF e fondi"
                if p.get("lean") else
                f"Modelli configurati per {status['provider']} (stessi agenti della Completa)")}
                for p in profiles]
        return {
            "available": status["available"], "reason": status["reason"],
            "provider": status["provider"], "key_env": status["key_env"],
            "language": cfg.get("output_language"),
            "profiles": profiles, "default_profile": settings["default_profile"],
            "stages": list(STAGES),
            "pipeline": [{"stage": stage,
                          "agents": [{"key": k, "label": REPORT_LABELS[k]} for k in keys]}
                         for stage, keys in PIPELINE],
            "crypto_skips": [REPORT_LABELS[k] for k in CRYPTO_SKIPS],
            "rounds": {"debate": cfg.get("max_debate_rounds"), "risk": cfg.get("max_risk_discuss_rounds")},
            "news": {"article_limit": cfg.get("news_article_limit"),
                     "global_limit": cfg.get("global_news_article_limit"),
                     "lookback_days": cfg.get("global_news_lookback_days")},
            "vendors": cfg.get("data_vendors", {}),
            "memory_days": settings["memory_days"],
            "data_dir": settings["data_dir"],
            "cancellation": False,
            "queue": "Una ricerca alla volta: le altre restano in coda.",
        }

    def target(req: Request) -> dict[str, Any]:
        """Identifica un titolo (nome, tipo, prezzo) con l'ultima ricerca e quella in corso."""
        service = ws.agents(require_key=False)
        ticker = service.normalise_ticker(req.arg("ticker", ""))
        try:
            snap = service.snapshot(ticker)
        except Exception as exc:
            raise HttpError(404, f"Nessun dato di mercato per {ticker}: {exc}", "no_data") from exc
        from tradingagents.backtest import asset_type_for

        asset_type = asset_type_for(ticker)
        history = service.store.list(ticker)
        last = history[0].summary() if history else None
        live = next((r.summary() for r in history
                     if r.status in ("queued", "running")), None)
        fund = snap.get("fundamentals", {}) or {}
        return {
            "ticker": ticker, "name": snap.get("name") or ticker, "kind": snap.get("kind"),
            "asset_type": asset_type, "price": (snap.get("technicals") or {}).get("price"),
            "currency": fund.get("currency") or "USD", "as_of": snap.get("as_of"),
            "sector": fund.get("sector"), "industry": fund.get("industry"),
            "analysts": [REPORT_LABELS[k] for k in PIPELINE[0][1]
                         if not (asset_type == "crypto" and k in CRYPTO_SKIPS)],
            # Analysts the lean profile leaves out for this instrument (funds have no fundamentals).
            "lean_skips": ([REPORT_LABELS["fundamentals"]]
                           if asset_type != "crypto" and snap.get("kind") in NO_FUNDAMENTALS_KINDS
                           else []),
            "last_analysis": last, "running": live, "analyses_count": len(history),
        }

    def providers(req: Request) -> dict[str, Any]:
        """Ogni fornitore noto al motore: implementato, configurato, autenticato, ultimo test."""
        return {"providers": describe(ws.config, TRACER.health, ws._environ()),
                "note": "Stato letto da codice, configurazione e dai test già eseguiti: "
                        "nessuna richiesta di rete in questa lettura."}

    def test_providers(req: Request) -> Any:
        """Esegue richieste reali verso i fornitori scelti, in background (per l'LLM costa 1 token)."""
        body = req.json()
        wanted = body.get("providers")
        known = {r["key"]: r for r in describe(ws.config, TRACER.health, ws._environ())}
        if wanted in (None, "", []):
            wanted = [k for k, r in known.items() if r["testable"]]
        if not isinstance(wanted, list) or not all(isinstance(k, str) for k in wanted):
            raise ValueError("Il campo providers deve essere un elenco di nomi.")
        unknown = [k for k in wanted if k not in known]
        if unknown:
            raise ValueError(f"Fornitore sconosciuto: {unknown[0]}.")
        ticker = ws.agents(require_key=False).normalise_ticker(str(body.get("ticker") or "AAPL"))

        def job(progress) -> dict[str, Any]:
            results = []
            for i, key in enumerate(wanted):
                progress(i, len(wanted), f"Provo {known[key]['name']}…")
                results.append(run_provider_test(key, ws.config, TRACER.health, ticker=ticker,
                                                 env=ws._environ()))
            progress(len(wanted), len(wanted), "Test completati")
            return {"results": results, "providers": describe(ws.config, TRACER.health, ws._environ())}

        return {"job_id": ws.jobs.submit("provider-test", job,
                                         label=f"Test dei fornitori ({len(wanted)})")["id"]}, 202

    router.add("GET", "/api/research/config", config)
    router.add("GET", "/api/research/target", target)
    router.add("GET", "/api/research/providers", providers)
    router.add("POST", "/api/research/providers/test", test_providers)
