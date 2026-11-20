"""Broker routes: the eToro connection, positions, and orders that need a preview and a confirmation.

Every safeguard lives in ``tradingagents.broker.orders.OrderDesk``; nothing
here weakens it. An order is never one request away: a preview returns a
single-use token, and only that token can be submitted. On the real
environment the confirmation word must be typed as well.
"""

from __future__ import annotations

import json
from typing import Any

from tradingagents.dashboard.app import Workspace
from tradingagents.dashboard.http import HttpError, Request, Router
from tradingagents.dashboard.routing_util import number

HOW_TO = [
    "Entra nel tuo conto eToro, apri Impostazioni e poi la sezione Trading.",
    "Nella parte \"API Key Management\" premi \"Create New Key\".",
    "Scegli un nome, l'ambiente Demo (per iniziare) e il permesso Write se vuoi inviare ordini.",
    "Conferma con il codice ricevuto sul telefono e copia la chiave generata.",
    "Nel file .env del progetto scrivi ETORO_API_KEY, ETORO_USER_KEY ed ETORO_ENV=demo, poi riavvia la dashboard.",
    "Gli ordini sul conto reale restano spenti finché non aggiungi ETORO_ALLOW_REAL_TRADING=1.",
]
CONFIRM_WORDS = {"open": "COMPRA", "close": "CHIUDI"}


def register(router: Router, ws: Workspace) -> None:
    """Add the broker routes to ``router``."""
    from tradingagents.broker.orders import OrderTicket

    def desk():
        current = ws.desk()
        if current is None:
            raise HttpError(409, "eToro non è configurato: aggiungi le chiavi al file .env "
                                 "(la pagina eToro spiega come crearle).", "not_configured")
        return current

    def confirm(body: dict, current, kind: str) -> str:
        token = str(body.get("confirm_token") or "")
        if not token:
            raise ValueError("Manca il codice di conferma: chiedi prima l'anteprima dell'ordine.")
        if current.environment == "real" and body.get("confirm_text") != CONFIRM_WORDS[kind]:
            raise HttpError(422, f"Sul conto reale devi scrivere {CONFIRM_WORDS[kind]} per confermare.",
                            "confirm_text")
        return token

    def status(_req: Request) -> dict[str, Any]:
        """Stato del collegamento a eToro: ambiente, limiti e, se manca, come configurarlo."""
        current = ws.desk()
        if current is None:
            return {"configured": False, "how_to": HOW_TO, "doc": "docs/ETORO_API.md"}
        return current.status()

    def positions(_req: Request) -> dict[str, Any]:
        """Le posizioni aperte su eToro con valore, risultato e liquidità disponibile."""
        return desk().positions()

    def search(req: Request) -> dict[str, Any]:
        """Cerca uno strumento su eToro per nome o simbolo."""
        query = req.arg("q", "").strip()
        if not 1 <= len(query) <= 60:
            raise ValueError("Scrivi da 1 a 60 caratteri per cercare uno strumento.")
        return {"query": query, "results": desk().client.search(query, 10)}

    def preview(req: Request) -> dict[str, Any]:
        """Anteprima di un acquisto: costi, liquidità, avvisi e codice di conferma (nulla viene inviato)."""
        body = req.json()
        instrument_id = number(body, "instrument_id", None, lo=1, hi=1e12)
        if instrument_id is None:
            raise ValueError("Scegli lo strumento dall'elenco della ricerca.")
        ticket = OrderTicket(symbol=str(body.get("symbol") or ""), instrument_id=int(instrument_id),
                             amount_usd=number(body, "amount_usd", None, lo=0, hi=1e9),
                             units=number(body, "units", None, lo=0, hi=1e12),
                             note=str(body.get("note") or "")[:200])
        return desk().preview(ticket)

    def submit(req: Request) -> dict[str, Any]:
        """Invia l'ordine già visto in anteprima (una sola volta, mai ripetuto)."""
        body = req.json()
        current = desk()
        return current.submit(confirm(body, current, "open"))

    def order(req: Request) -> dict[str, Any]:
        """Stato di un ordine per numero."""
        try:
            order_id = int(req.params["id"])
        except ValueError:
            raise ValueError("Il numero dell'ordine non è valido.") from None
        return desk().order_status(order_id)

    def lookup(req: Request) -> dict[str, Any]:
        """Stato di un ordine a partire dal riferimento della richiesta (dopo una risposta persa)."""
        reference = req.arg("reference_id", "").strip()
        if not reference:
            raise ValueError("Indica il riferimento della richiesta.")
        return desk().order_status(reference_id=reference)

    def preview_close(req: Request) -> dict[str, Any]:
        """Anteprima della chiusura di una posizione (tutta o in parte)."""
        body = req.json()
        position_id = number(body, "position_id", None, lo=1, hi=1e15)
        if position_id is None:
            raise ValueError("Indica la posizione da chiudere.")
        return desk().preview_close(int(position_id), units=number(body, "units", None, lo=0, hi=1e12))

    def submit_close(req: Request) -> dict[str, Any]:
        """Invia la chiusura già vista in anteprima."""
        body = req.json()
        current = desk()
        return current.submit_close(confirm(body, current, "close"))

    def audit(req: Request) -> dict[str, Any]:
        """Le ultime righe del registro degli ordini (senza chiavi)."""
        limit = req.arg("limit", 100, cast=int)
        if not 1 <= limit <= 1000:
            raise ValueError("Il parametro limit deve essere tra 1 e 1000.")
        folder = ws.dirs["broker"]
        rows: list[dict] = []
        files = sorted(folder.glob("audit-*.jsonl"), reverse=True) if folder.exists() else []
        for path in files:
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for line in reversed(lines):
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
                if len(rows) >= limit:
                    break
            if len(rows) >= limit:
                break
        return {"rows": rows, "folder": str(folder)}

    def sync(_req: Request) -> dict[str, Any]:
        """Copia le posizioni di eToro tra le posizioni del consulente (solo quelle con un ticker certo)."""
        from tradingagents.advisor.holdings import Holding, Holdings

        data = desk().positions()
        merged: dict[str, list[float]] = {}
        unmapped = []
        for row in data.get("positions") or []:
            ticker, units, rate = row.get("yahoo"), row.get("units"), row.get("open_rate")
            if not ticker or not units or not rate or row.get("is_buy") is False:
                unmapped.append({"symbol": row.get("symbol"), "name": row.get("name"),
                                 "reason": "nessun ticker Yahoo certo per questo strumento"
                                 if not ticker else "dati della posizione incompleti"})
                continue
            total = merged.setdefault(ticker, [0.0, 0.0])
            total[0] += float(units)
            total[1] += float(units) * float(rate)
        current = ws.holdings().load()
        kept = [h for h in current.positions if h.source != "etoro"]
        added = [Holding(ticker=t, units=u, avg_price=cost / u, source="etoro").validate()
                 for t, (u, cost) in merged.items() if u > 0]
        manual = {h.ticker for h in kept}
        ws.holdings().save(Holdings(positions=kept + [h for h in added if h.ticker not in manual],
                                    cash=current.cash))
        return {"imported": [h.to_dict() for h in added if h.ticker not in manual],
                "skipped_manual": sorted(h.ticker for h in added if h.ticker in manual),
                "unmapped": unmapped,
                "note": "La liquidità di eToro è in dollari e non viene copiata: aggiornala a mano "
                        "nella valuta del tuo profilo."}

    router.add("GET", "/api/broker/status", status)
    router.add("GET", "/api/broker/positions", positions)
    router.add("GET", "/api/broker/search", search)
    router.add("POST", "/api/broker/preview", preview)
    router.add("POST", "/api/broker/orders", submit)
    router.add("GET", "/api/broker/orders/lookup", lookup)
    router.add("GET", "/api/broker/orders/{id}", order)
    router.add("POST", "/api/broker/close/preview", preview_close)
    router.add("POST", "/api/broker/close", submit_close)
    router.add("GET", "/api/broker/audit", audit)
    router.add("POST", "/api/broker/sync-holdings", sync)
