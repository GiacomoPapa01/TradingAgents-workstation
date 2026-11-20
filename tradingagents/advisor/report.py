"""The company report: everything the lower layers know about one instrument, in one dictionary.

Every block is computed inside its own guard: a block that fails is listed
under ``unavailable`` with the reason and the rest of the report is still
produced. Nothing here predicts a price or recommends an action.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

import pandas as pd

from tradingagents.advisor import engine
from tradingagents.advisor.profile import InvestorProfile
from tradingagents.dataflows.errors import NoMarketDataError
from tradingagents.market import fundamentals as fnd
from tradingagents.market.store import DataNotCached, MarketStore
from tradingagents.market.symbols import normalise_ticker
from tradingagents.quant import health, models, valuation
from tradingagents.quant.util import to_jsonable

logger = logging.getLogger(__name__)

COMPANY_KINDS = ("stock",)
FUND_KINDS = ("etf", "fund")


def _reason(exc: BaseException) -> str:
    if isinstance(exc, DataNotCached):
        return "dati non ancora scaricati"
    text = str(exc).strip() or type(exc).__name__
    return text[:200]


def company_report(store: MarketStore, ticker: str, *, profile: InvestorProfile | None = None,
                   offline: bool = False) -> dict:
    """One JSON-safe dictionary with every block of the report for ``ticker``."""
    t = normalise_ticker(ticker)
    prices = store.prices(t, offline=offline)          # raises when there is nothing to show
    profile = profile or InvestorProfile()
    kind = store.kind(t, offline=True)
    out: dict[str, Any] = {
        "ticker": t, "name": store.name(t, offline=True), "kind": kind,
        "currency": store.currency(t, offline=True), "unavailable": [],
    }

    def block(name: str, label: str, fn: Callable[[], Any]) -> Any:
        try:
            out[name] = fn()
        except (DataNotCached, NoMarketDataError, ValueError, KeyError, ArithmeticError,
                TypeError, IndexError) as exc:
            logger.info("report block %s unavailable for %s: %s", name, t, exc)
            out[name] = None
            out["unavailable"].append({"block": name, "label": label, "reason": _reason(exc)})
        return out[name]

    dossier = block("dossier", "Giudizio di sintesi",
                    lambda: engine.dossier(store, t, profile=profile, offline=offline))
    if kind in COMPANY_KINDS:
        def fundamentals_block() -> dict:
            f = fnd.load(store, t, offline=offline)
            if f.is_empty():
                raise ValueError("Yahoo non pubblica i bilanci di questa società")
            return {**f.to_dict(), "ratios": fnd.ratios(f), "growth": fnd.growth(f),
                    "per_share": fnd.per_share(f)}

        block("fundamentals", "Conti", fundamentals_block)
        block("health", "Salute finanziaria",
              lambda: health.analyse(store, t, offline=offline).to_dict())
        block("valuation", "Valutazione", lambda: valuation.analyse(store, t, offline=offline))

    def dividends_block() -> dict:
        history = fnd.dividend_history(prices)
        return {"history": history, "streak": fnd.dividend_streak(history)}

    if kind in (*COMPANY_KINDS, *FUND_KINDS):
        block("dividends", "Dividendi", dividends_block)
    if kind in FUND_KINDS:
        block("fund", "Composizione del fondo", lambda: store.fund(t, offline=offline) or None)

    def price_block() -> dict:
        bench = None
        if profile.benchmark and profile.benchmark != t:
            try:
                bench = store.prices(profile.benchmark, offline=True)["adj_close"]
            except (DataNotCached, NoMarketDataError, ValueError):
                bench = None
        result = models.profile(prices, benchmark=bench, rf=profile.risk_free)
        result["benchmark"] = profile.benchmark if bench is not None else None
        return result

    block("price", "Comportamento del prezzo", price_block)

    def events_block() -> dict:
        calendar = {k: v for k, v in (store.calendar(t, offline=True) or {}).items() if k != "yahoo"}
        try:
            earnings = store.earnings(t, offline=True)
            earnings = earnings.sort_index(ascending=False).head(12)
        except (DataNotCached, NoMarketDataError, ValueError):
            earnings = pd.DataFrame()
        rows = [{"date": day, **{c: row.get(c) for c in earnings.columns}}
                for day, row in earnings.iterrows()]
        return {"calendar": calendar, "earnings": rows}

    if kind in COMPANY_KINDS:
        block("events", "Eventi", events_block)

    out["summary"] = _summary(out, dossier)
    return to_jsonable(out)


def _summary(report: Mapping, dossier: Mapping | None) -> list[str]:
    """Three to five Italian paragraphs written from the numbers; no forecast, no advice."""
    paragraphs: list[str] = []
    if dossier:
        verdict = (dossier.get("verdict") or {}).get("text")
        if verdict:
            paragraphs.append(str(verdict))
        for key in dossier.get("pillar_order") or []:
            pillar = (dossier.get("pillars") or {}).get(key) or {}
            if pillar.get("summary"):
                paragraphs.append(f"{pillar.get('label', key)}: {pillar['summary']}")
    valuation_block = report.get("valuation") or {}
    implied = (valuation_block.get("implied_growth") or {}).get("text")
    if implied:
        paragraphs.append(str(implied))
    price = report.get("price") or {}
    for key in ("trend", "volatility"):
        text = (price.get(key) or {}).get("text")
        if text:
            paragraphs.append(str(text))
    if dossier and (dossier.get("alternative") or {}).get("text"):
        paragraphs.append(str(dossier["alternative"]["text"]))
    return paragraphs


def _it(value: Any, digits: int = 2, suffix: str = "") -> str:
    if value is None or isinstance(value, bool):
        return "n/d"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number != number:
        return "n/d"
    text = f"{number:,.{digits}f}".replace(",", " ").replace(".", ",").replace(" ", ".")
    return text + suffix


def _pct(value: Any, digits: int = 1) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "n/d"
    return "n/d" if number != number else _it(number * 100, digits, "%")


def render_markdown(report: Mapping) -> str:
    """A readable Italian report for the terminal or a file."""
    lines = [f"# {report.get('name') or report.get('ticker')} ({report.get('ticker')})", ""]
    for paragraph in report.get("summary") or []:
        lines += [paragraph, ""]
    dossier = report.get("dossier") or {}
    if dossier.get("pillars"):
        lines += ["## I cinque pilastri", "", "| Pilastro | Punteggio | Sintesi |", "|---|---|---|"]
        for key in dossier.get("pillar_order") or dossier["pillars"]:
            pillar = dossier["pillars"].get(key) or {}
            score = pillar.get("score")
            lines.append(f"| {pillar.get('label', key)} | {_it(score, 0) if score is not None else 'n/d'} "
                         f"| {pillar.get('summary', '')} |")
        lines.append("")
    health_block = report.get("health") or {}
    if health_block.get("applicable"):
        lines += ["## Salute finanziaria", "",
                  f"Voto {health_block.get('grade') or 'n/d'}, punteggio "
                  f"{_it(health_block.get('score'), 0)} su 100 "
                  f"(dati disponibili: {_pct(health_block.get('coverage'), 0)}).", ""]
        marks = {"ok": "✓", "warn": "!", "bad": "✗", "na": "–"}
        for pillar in (health_block.get("pillars") or {}).values():
            if pillar.get("skipped"):
                continue
            lines.append(f"**{pillar.get('label')}** ({_it(pillar.get('score'), 0)}/100)")
            for check in pillar.get("checks") or []:
                lines.append(f"- {marks.get(check.get('status'), '–')} {check.get('label')}: "
                             f"{check.get('display')}. {check.get('text')}")
            lines.append("")
        for title, key in (("Punti di forza", "strengths"), ("Segnali di allarme", "red_flags")):
            items = health_block.get(key) or []
            if items:
                lines += [f"**{title}**"] + [f"- {item}" for item in items] + [""]
    valuation_block = report.get("valuation") or {}
    scenarios = valuation_block.get("scenarios") or {}
    if scenarios:
        currency = valuation_block.get("currency") or ""
        lines += ["## Valutazione (stima, non previsione)", "",
                  f"Prezzo: {_it(valuation_block.get('price'))} {currency}.", "",
                  "| Scenario | Valore per azione | Margine sul prezzo |", "|---|---|---|"]
        for key, scenario in scenarios.items():
            lines.append(f"| {key} | {_it(scenario.get('value_per_share'))} {currency} "
                         f"| {_pct(scenario.get('margin_of_safety'))} |")
        lines.append("")
    price = report.get("price") or {}
    summary = price.get("summary") or {}
    if summary:
        lines += ["## Prezzo e rischio", "",
                  f"- Rendimento annuo composto: {_pct(summary.get('cagr'))} "
                  f"dal {summary.get('start')}",
                  f"- Volatilità annua: {_pct(summary.get('volatility'))}",
                  f"- Ribasso massimo: {_pct(summary.get('max_drawdown'))}", ""]
    missing = report.get("unavailable") or []
    if missing:
        lines += ["## Parti non disponibili", ""]
        lines += [f"- {item.get('label')}: {item.get('reason')}" for item in missing]
        lines.append("")
    for caveat in dossier.get("caveats") or []:
        lines.append(f"> {caveat}")
    return "\n".join(lines).rstrip() + "\n"
