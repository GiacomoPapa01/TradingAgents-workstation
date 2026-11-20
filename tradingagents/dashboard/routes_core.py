"""Core routes: what this installation can do, the route list and the background jobs."""

from __future__ import annotations

from importlib import metadata
from typing import Any

from tradingagents.dashboard.app import Workspace
from tradingagents.dashboard.http import HttpError, Request, Router


def _version() -> str:
    try:
        return metadata.version("tradingagents")
    except metadata.PackageNotFoundError:
        return "sviluppo"


def _base_currency(ws: Workspace) -> str:
    try:
        profile = ws.profiles().load()
    except HttpError:
        return "EUR"
    return str(getattr(profile, "base_currency", "") or "EUR")


def register(router: Router, ws: Workspace) -> None:
    """Add the core routes to ``router``."""

    def meta(req: Request) -> dict[str, Any]:
        """Versione, funzioni disponibili, cartelle dei dati e valuta di base del profilo."""
        modules = sorted({r["module"] for r in router.routes()})
        return {
            "app": "TradingAgents",
            "version": _version(),
            "features": ws.features(),
            "directories": {key: str(path) for key, path in ws.dirs.items()},
            "base_currency": _base_currency(ws),
            "modules": modules,
            "missing_modules": dict(sorted(router.skipped.items())),
        }

    def routes(req: Request) -> dict[str, Any]:
        """Elenco di tutti gli indirizzi dell'API con la loro descrizione."""
        return {"routes": router.routes()}

    def jobs(req: Request) -> dict[str, Any]:
        """I calcoli in background, dal più recente, senza i risultati."""
        return {"jobs": ws.jobs.list()}

    def job(req: Request) -> dict[str, Any]:
        """Un calcolo in background con avanzamento e, quando è finito, il risultato."""
        found = ws.jobs.get(req.params["id"])
        if found is None:
            raise HttpError(404, "Calcolo non trovato: forse è finito da più di mezz'ora ed è "
                                 "stato rimosso.", "not_found")
        return found

    def cancel(req: Request) -> dict[str, Any]:
        """Annulla un calcolo in coda o in corso."""
        job_id = req.params["id"]
        if ws.jobs.get(job_id) is None:
            raise HttpError(404, "Calcolo non trovato.", "not_found")
        cancelled = ws.jobs.cancel(job_id)
        return {"cancelled": cancelled, "job": ws.jobs.get(job_id)}

    router.add("GET", "/api/meta", meta)
    router.add("GET", "/api/meta/routes", routes)
    router.add("GET", "/api/jobs", jobs)
    router.add("GET", "/api/jobs/{id}", job)
    router.add("DELETE", "/api/jobs/{id}", cancel)
