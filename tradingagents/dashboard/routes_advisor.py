"""Advisor routes: profile, holdings, dossier, pre-trade check, review, rebalancing, journal.

Everything the advisor says comes from ``tradingagents.advisor.engine``; these
handlers only read the inputs and pass the answers on.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from tradingagents.dashboard.app import Workspace
from tradingagents.dashboard.http import Request, Router
from tradingagents.dashboard.routing_util import number, weights_of
from tradingagents.market.symbols import normalise_ticker


def register(router: Router, ws: Workspace) -> None:
    """Add the advisor routes to ``router``."""
    from tradingagents.advisor import engine
    from tradingagents.advisor.holdings import Holding, Holdings, value_holdings
    from tradingagents.advisor.journal import JournalEntry, new_id
    from tradingagents.advisor.profile import RISK_LEVELS, InvestorProfile
    from tradingagents.quant import optimize

    def profile() -> InvestorProfile:
        return ws.profiles().load()

    def book() -> Holdings:
        return ws.holdings().load()

    def targets_of(body: dict):
        if body.get("weights"):
            return weights_of(body)
        method = str(body.get("method") or "equal_weight")
        if method not in optimize.METHODS:
            raise ValueError(f"Metodo sconosciuto: {method}.")
        return method

    def get_profile(_req: Request) -> dict[str, Any]:
        """Il profilo dell'investitore."""
        return {"profile": profile().to_dict(), "risk_levels": RISK_LEVELS}

    def put_profile(req: Request) -> dict[str, Any]:
        """Salva il profilo dell'investitore (controllando ogni campo)."""
        candidate = InvestorProfile.from_dict({**profile().to_dict(), **req.json()})
        candidate.validate()
        return {"profile": ws.profiles().save(candidate).to_dict()}

    def get_holdings(_req: Request) -> dict[str, Any]:
        """Le posizioni registrate, valutate ai prezzi più recenti nella valuta del profilo."""
        p = profile()
        holdings = book()
        return {"holdings": holdings.to_dict(),
                "value": value_holdings(ws.store, holdings, currency=p.base_currency, offline=True)}

    def put_holdings(req: Request) -> dict[str, Any]:
        """Sostituisce tutte le posizioni e la liquidità."""
        ws.holdings().save(Holdings.from_dict(req.json(), strict=True))
        return get_holdings(req)

    def post_holding(req: Request) -> dict[str, Any]:
        """Aggiunge o sostituisce una posizione."""
        ws.holdings().upsert(Holding.from_dict(req.json()).validate())
        return get_holdings(req)

    def delete_holding(req: Request) -> dict[str, Any]:
        """Elimina una posizione."""
        ws.holdings().remove(normalise_ticker(req.params["ticker"]))
        return get_holdings(req)

    def dossier(req: Request) -> dict[str, Any]:
        """Il giudizio di sintesi su un titolo: cinque pilastri, eventi, classe e cautele."""
        return engine.dossier(ws.store, normalise_ticker(req.params["ticker"]), profile=profile())

    def pretrade(req: Request) -> dict[str, Any]:
        """Il controllo prima di comprare: lista di verifiche, importo suggerito, effetto sul portafoglio."""
        body = req.json()
        ticker = normalise_ticker(str(body.get("ticker") or ""))
        amount = number(body, "amount", None, lo=0.01, hi=1e9)
        if amount is None:
            raise ValueError("Indica l'importo che vorresti investire.")
        return engine.pretrade(ws.store, ticker, amount, profile=profile(), holdings=book())

    def review(_req: Request) -> dict[str, Any]:
        """La revisione del portafoglio: azioni in ordine di importanza e diagnosi."""
        return engine.review(ws.store, profile=profile(), holdings=book())

    def rebalance(req: Request) -> dict[str, Any]:
        """Il piano di ribilanciamento verso i pesi obiettivo, con commissioni e tasse stimate."""
        return engine.rebalance_plan(ws.store, profile=profile(), holdings=book(),
                                     targets=targets_of(req.json()))

    def contribution(req: Request) -> dict[str, Any]:
        """Dove mettere il prossimo versamento per avvicinarsi ai pesi obiettivo."""
        body = req.json()
        amount = number(body, "amount", None, lo=0.01, hi=1e9)
        if amount is None:
            raise ValueError("Indica l'importo del versamento.")
        return engine.contribution_plan(ws.store, profile=profile(), holdings=book(),
                                        amount=amount, targets=targets_of(body))

    def journal(_req: Request) -> dict[str, Any]:
        """Il diario delle decisioni con l'esito di ognuna rispetto all'indice di riferimento."""
        return {"entries": ws.journal().evaluate(ws.store, benchmark=profile().benchmark, offline=True)}

    def add_entry(req: Request) -> dict[str, Any]:
        """Aggiunge una decisione al diario."""
        body = dict(req.json())
        body["id"] = new_id()
        body["created_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        body.setdefault("currency", profile().base_currency)
        entry = ws.journal().add(JournalEntry.from_dict(body))
        return {"entry": entry.to_dict()}

    def delete_entry(req: Request) -> dict[str, Any]:
        """Elimina una voce del diario."""
        ws.journal().remove(req.params["id"])
        return {"deleted": req.params["id"]}

    router.add("GET", "/api/advisor/profile", get_profile)
    router.add("PUT", "/api/advisor/profile", put_profile)
    router.add("GET", "/api/advisor/holdings", get_holdings)
    router.add("PUT", "/api/advisor/holdings", put_holdings)
    router.add("POST", "/api/advisor/holdings", post_holding)
    router.add("DELETE", "/api/advisor/holdings/{ticker}", delete_holding)
    router.add("GET", "/api/advisor/dossier/{ticker}", dossier)
    router.add("POST", "/api/advisor/pretrade", pretrade)
    router.add("GET", "/api/advisor/review", review)
    router.add("POST", "/api/advisor/rebalance", rebalance)
    router.add("POST", "/api/advisor/contribution", contribution)
    router.add("GET", "/api/advisor/journal", journal)
    router.add("POST", "/api/advisor/journal", add_entry)
    router.add("DELETE", "/api/advisor/journal/{id}", delete_entry)
