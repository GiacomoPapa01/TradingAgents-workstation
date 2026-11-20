"""Data routes: built-in universes, personal lists, downloads and the state of the store."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

from tradingagents.dashboard.app import Workspace
from tradingagents.dashboard.http import HttpError, Request, Router
from tradingagents.dashboard.routing_util import number, tickers_of
from tradingagents.market.store import PARTS
from tradingagents.market.symbols import normalise_ticker
from tradingagents.market.universe import builtin_universes, load_universe

MAX_DOWNLOAD = 600
STALE_HOURS = 36.0


def _freshness(row: dict, now: datetime) -> str:
    if row.get("error") and not row.get("rows"):
        return "errore"
    if not row.get("rows"):
        return "mai scaricato"
    fetched = row.get("prices_fetched_at")
    try:
        when = datetime.fromisoformat(str(fetched).replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return "da aggiornare"
    return "aggiornato" if (now - when).total_seconds() < STALE_HOURS * 3600 else "da aggiornare"


def _folder_size(path) -> int:
    total = 0
    try:
        for item in path.rglob("*"):
            if item.is_file():
                total += item.stat().st_size
    except OSError:
        pass
    return total


def register(router: Router, ws: Workspace) -> None:
    """Add the data routes to ``router``."""

    def on_disk() -> set[str]:
        return set(ws.store.tickers())

    def universes(_req: Request) -> dict[str, Any]:
        """Gli universi predefiniti, con quanti dei loro ticker sono già sul disco."""
        have = on_disk()
        out = []
        for item in builtin_universes():
            members = [m["ticker"] for m in load_universe(item["key"])]
            out.append({**item, "on_disk": sum(1 for t in members if t in have)})
        return {"universes": out}

    def universe(req: Request) -> dict[str, Any]:
        """I ticker di un universo predefinito, con nome, settore e presenza sul disco."""
        key = req.params["key"]
        try:
            members = load_universe(key)
        except (KeyError, ValueError, OSError):
            raise HttpError(404, f"Universo sconosciuto: {key}.", "not_found") from None
        have = on_disk()
        return {"key": key, "members": [{**m, "on_disk": m["ticker"] in have} for m in members]}

    def lists(_req: Request) -> dict[str, Any]:
        """Le liste personali con i loro ticker."""
        have = on_disk()
        out = []
        for name in ws.watchlists.names():
            tickers = ws.watchlists.get(name)
            out.append({"name": name, "tickers": tickers,
                        "on_disk": sum(1 for t in tickers if t in have)})
        return {"watchlists": out}

    def save_list(req: Request) -> dict[str, Any]:
        """Crea o sostituisce una lista personale."""
        body = req.json()
        tickers = tickers_of(ws, body.get("tickers") or body.get("spec"), required=False)
        return {"name": req.params["name"], "tickers": ws.watchlists.save(req.params["name"], tickers)}

    def add_item(req: Request) -> dict[str, Any]:
        """Aggiunge un ticker a una lista personale."""
        ticker = normalise_ticker(str(req.json().get("ticker") or ""))
        return {"name": req.params["name"], "tickers": ws.watchlists.add(req.params["name"], ticker)}

    def remove_item(req: Request) -> dict[str, Any]:
        """Toglie un ticker da una lista personale."""
        ticker = normalise_ticker(req.params["ticker"])
        return {"name": req.params["name"], "tickers": ws.watchlists.remove(req.params["name"], ticker)}

    def delete_list(req: Request) -> dict[str, Any]:
        """Elimina una lista personale."""
        ws.watchlists.delete(req.params["name"])
        return {"deleted": req.params["name"]}

    def download(req: Request) -> tuple[dict, int]:
        """Scarica da Yahoo Finance i dati dei ticker indicati (in background, con avanzamento)."""
        body = req.json()
        tickers = tickers_of(ws, body.get("tickers") or body.get("spec"), limit=MAX_DOWNLOAD)
        what = body.get("what") or ["prices", "info", "statements", "calendar", "earnings", "fund"]
        if not isinstance(what, list) or any(part not in PARTS for part in what):
            raise ValueError(f"Le parti scaricabili sono: {', '.join(PARTS)}.")
        if "prices" not in what:
            what = ["prices", *what]
        max_age = number(body, "max_age_hours", 18.0, lo=0, hi=24 * 365)

        def run(progress) -> dict:
            progress(0, len(tickers), "Avvio")
            results = ws.store.download(
                tickers, what=tuple(what), max_age_hours=max_age,
                on_progress=lambda done, total, res: progress(done, total, res.ticker),
            )
            rows = [asdict(r) for r in results]
            rows.sort(key=lambda r: (r["ok"], r["ticker"]))
            fetched = sum(1 for r in rows if r["ok"] and "fetched" in r["parts"].values())
            failed = sum(1 for r in rows if not r["ok"])
            return {"results": rows, "summary": {"total": len(rows), "fetched": fetched,
                                                 "fresh": len(rows) - fetched - failed,
                                                 "failed": failed}}

        job = ws.jobs.submit("download", run, label=f"Scarico dati di {len(tickers)} ticker")
        return {"job_id": job["id"], "tickers": len(tickers)}, 202

    def status(req: Request) -> dict[str, Any]:
        """Che cosa c'è sul disco: copertura, freschezza ed errori di ogni ticker."""
        spec = req.arg("spec", "")
        wanted = tickers_of(ws, spec, required=False) if spec else None
        rows = ws.store.status(wanted)
        query = req.arg("q", "").strip().upper()
        now = datetime.now(timezone.utc)
        out = []
        for row in rows:
            if query and query not in str(row.get("ticker", "")).upper() \
                    and query not in str(row.get("name", "")).upper():
                continue
            out.append({**row, "freshness": _freshness(row, now)})
        return {"rows": out, "total": len(out), "folder": str(ws.dirs["market"]),
                "bytes": _folder_size(ws.dirs["market"]) if wanted is None else None}

    def delete_ticker(req: Request) -> dict[str, Any]:
        """Elimina dal disco tutti i dati di un ticker."""
        ticker = normalise_ticker(req.params["ticker"])
        ws.store.delete(ticker)
        return {"deleted": ticker}

    router.add("GET", "/api/data/universes", universes)
    router.add("GET", "/api/data/universes/{key}", universe)
    router.add("GET", "/api/data/watchlists", lists)
    router.add("PUT", "/api/data/watchlists/{name}", save_list)
    router.add("POST", "/api/data/watchlists/{name}/items", add_item)
    router.add("DELETE", "/api/data/watchlists/{name}/items/{ticker}", remove_item)
    router.add("DELETE", "/api/data/watchlists/{name}", delete_list)
    router.add("POST", "/api/data/download", download)
    router.add("GET", "/api/data/status", status)
    router.add("DELETE", "/api/data/tickers/{ticker}", delete_ticker)
