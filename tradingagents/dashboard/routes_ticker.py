"""Ticker routes: the free quantitative snapshot and the ticker search."""

from __future__ import annotations

import functools
import logging
from typing import Any

from tradingagents.dashboard.app import Workspace
from tradingagents.dashboard.http import Request, Router
from tradingagents.dashboard.snapshot import load_snapshot
from tradingagents.market.symbols import normalise_ticker
from tradingagents.market.universe import builtin_universes, load_universe

logger = logging.getLogger(__name__)

MAX_RESULTS = 50


@functools.lru_cache(maxsize=1)
def _universe_index() -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    """(ticker, name, universe keys) for every ticker of the built-in universes."""
    rows: dict[str, tuple[str, list[str]]] = {}
    for universe in builtin_universes():
        key = str(universe.get("key") or "")
        try:
            members = load_universe(key)
        except (OSError, ValueError) as exc:
            logger.warning("universe %s unreadable: %s", key, exc)
            continue
        for member in members:
            ticker = str(member.get("ticker") or "").strip().upper()
            if not ticker:
                continue
            name, keys = rows.setdefault(ticker, (str(member.get("name") or ""), []))
            if key not in keys:
                keys.append(key)
    return tuple((t, name, tuple(keys)) for t, (name, keys) in sorted(rows.items()))


def _score(query: str, ticker: str, name: str) -> int | None:
    """Lower is a better match; None when it does not match at all."""
    q = query.upper()
    t = ticker.upper()
    n = name.casefold()
    if t == q:
        return 0
    if t.split(".", 1)[0].split("-", 1)[0] == q:
        return 1
    if t.startswith(q):
        return 2
    if n.startswith(query.casefold()):
        return 3
    if q in t:
        return 4
    if query.casefold() in n:
        return 5
    return None


def search(ws: Workspace, query: str, limit: int = 20) -> list[dict[str, Any]]:
    """Tickers on disk and in the built-in universes whose symbol or name matches ``query``."""
    query = " ".join(str(query or "").split())
    on_disk = {row["ticker"]: row for row in ws.store.status()}
    results: dict[str, dict[str, Any]] = {}
    for ticker, row in on_disk.items():
        results[ticker] = {"ticker": ticker, "name": row.get("name") or ticker,
                           "kind": row.get("kind"), "on_disk": True,
                           "last_date": row.get("last_date"), "universes": []}
    for ticker, name, keys in _universe_index():
        entry = results.setdefault(ticker, {"ticker": ticker, "name": name, "kind": None,
                                            "on_disk": False, "last_date": None,
                                            "universes": []})
        if entry["name"] in ("", ticker) and name:
            entry["name"] = name
        entry["universes"] = list(keys)
    if not query:
        rows = [r for r in results.values() if r["on_disk"]]
        return sorted(rows, key=lambda r: r["ticker"])[:limit]
    scored = []
    for entry in results.values():
        score = _score(query, entry["ticker"], entry["name"])
        if score is not None:
            scored.append((score, not entry["on_disk"], entry["ticker"], entry))
    scored.sort(key=lambda s: s[:3])
    out = [s[3] for s in scored[:limit]]
    # A plausible symbol nobody knows yet: offer it so the user can download it.
    try:
        typed = normalise_ticker(query)
    except ValueError:
        typed = None
    if typed and typed not in {r["ticker"] for r in out} and typed not in results:
        out.append({"ticker": typed, "name": "", "kind": None, "on_disk": False,
                    "last_date": None, "universes": [], "typed": True})
    return out


def register(router: Router, ws: Workspace) -> None:
    """Add the ticker routes to ``router``."""

    def snapshot(req: Request) -> dict[str, Any]:
        """La scheda gratuita di un ticker: prezzo, rendimenti, medie, controlli e grafico di un anno."""
        ticker = normalise_ticker(req.params["ticker"])
        offline = req.arg("offline", False, cast=bool)
        return load_snapshot(ws.store, ticker, offline=offline)

    def find(req: Request) -> dict[str, Any]:
        """Cerca un ticker per simbolo o nome tra i dati scaricati e gli universi predefiniti."""
        query = req.arg("q", "")
        if len(query) > 60:
            raise ValueError("La ricerca può contenere al massimo 60 caratteri.")
        limit = req.arg("limit", 20, cast=int)
        if not 1 <= limit <= MAX_RESULTS:
            raise ValueError(f"Il parametro limit deve essere tra 1 e {MAX_RESULTS}.")
        return {"query": query, "results": search(ws, query, limit)}

    router.add("GET", "/api/ticker/search", find)
    router.add("GET", "/api/ticker/{ticker}/snapshot", snapshot)
