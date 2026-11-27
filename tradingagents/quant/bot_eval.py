"""Acceptance criteria of the demo bot (docs/BOT_SPEC.md section 12) and backtest helpers.

Pure computation: no network, no LLM, nothing about brokers.

``evaluate_criteria`` takes the ``TradeSimResult.metrics()`` dicts of the chosen
parameters and returns, for each criterion, the measured values, the threshold
and the outcome, plus the verdict:

* ``PASS``: criteria 1-9 all passed;
* ``NON PRONTO PER IL REALE``: 1-8 passed, 9 (stress costs) not;
* ``FAIL``: at least one of 1-8 not passed.

A missing or NaN measurement never passes. Also here, so they can be tested
alone: the percentile of the bot among the random controls, the probabilities
of the random control, and the VIX filter wrapper.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
import pandas as pd

VERDICT_PASS = "PASS"
VERDICT_NOT_READY = "NON PRONTO PER IL REALE"
VERDICT_FAIL = "FAIL"

# Thresholds of the spec (section 12).
MIN_TRADES = 100
MAX_DRAWDOWN = 0.10
MIN_PROFIT_FACTOR = 1.3
MIN_RANDOM_PERCENTILE = 75.0
MIN_POSITIVE_YEARS = 6
WORST_YEAR_FRACTION = 0.06  # of the budget: -60 EUR on 1000
MIN_INSTRUMENT_TRADES = 5
MIN_BREADTH = 0.60
MIN_POSITIVE_GRID_POINTS = 6
VIX_LIMIT = 30.0


def _num(x: Any) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return math.nan
    return v


def _ge(x: Any, thr: float) -> bool:
    v = _num(x)
    return v == v and v >= thr


def _gt(x: Any, thr: float) -> bool:
    v = _num(x)
    return v == v and v > thr


def _le(x: Any, thr: float) -> bool:
    v = _num(x)
    return v == v and v <= thr


def _count(x: Any) -> int:
    v = _num(x)
    return int(v) if v == v else 0


def _criterion(cid: str, description: str, values: dict, threshold: str, passed: bool) -> dict:
    return {"id": cid, "description": description, "values": values,
            "threshold": threshold, "passed": bool(passed)}


def percentile_of(value: float, samples: Sequence[float]) -> float:
    """Percentile rank (0-100) of ``value`` among ``samples``: ties count half.

    ``100 * (#samples below + 0.5 * #samples equal) / n``. NaN if there are no
    samples or the value is not a number.
    """
    v = _num(value)
    arr = np.asarray([_num(s) for s in samples], dtype=float)
    arr = arr[np.isfinite(arr)]
    if len(arr) == 0 or v != v:
        return math.nan
    return float(100.0 * ((arr < v).sum() + 0.5 * (arr == v).sum()) / len(arr))


def _by_instrument_breadth(by_instrument: Mapping[str, Mapping]) -> dict:
    eligible = {tk: v for tk, v in (by_instrument or {}).items()
                if _num(v.get("n_trades")) >= MIN_INSTRUMENT_TRADES}
    positive = [tk for tk, v in eligible.items() if _gt(v.get("pnl_eur"), 0.0)]
    share = len(positive) / len(eligible) if eligible else math.nan
    return {"n_eligible": len(eligible), "n_positive": len(positive), "share": share}


def _yearly_summary(yearly_pnl: Sequence[float], budget_eur: float) -> dict:
    pnl = [_num(v) for v in yearly_pnl]
    valid = [v for v in pnl if v == v]
    if not valid:
        return {"n_years": 0, "positive_years": 0, "worst": math.nan, "sum_without_best": math.nan}
    best = max(range(len(pnl)), key=lambda i: pnl[i] if pnl[i] == pnl[i] else -math.inf)
    rest = [v for i, v in enumerate(pnl) if i != best and v == v]
    return {
        "n_years": len(pnl),
        "positive_years": sum(1 for v in valid if v > 0),
        "worst": min(valid),
        "sum_without_best": float(sum(rest)),
    }


def evaluate_criteria(
    *,
    train: Mapping,
    test: Mapping,
    stress_train: Mapping,
    stress_test: Mapping,
    yearly_pnl: Sequence[float],
    random_percentile: float,
    grid_pnl: Sequence[float],
    budget_eur: float = 1000.0,
) -> dict:
    """Apply the nine criteria of the spec to measured results.

    ``train`` / ``test``: ``metrics()`` of the chosen parameters in the scenario being judged
    (with ``market_cagr_matched``). ``stress_train`` / ``stress_test``: the same under
    STRESS costs (criterion 9 only). ``yearly_pnl``: net EUR of each out-of-sample year.
    ``random_percentile``: percentile of the test P&L among the random controls.
    ``grid_pnl``: train net EUR of each of the grid points.
    """
    c: list[dict] = []

    c.append(_criterion(
        "1a", "Sopra il mercato, per trade: rendimento netto meno stesso ETF per gli stessi giorni",
        {"train": _num(train.get("excess_pct")), "test": _num(test.get("excess_pct"))},
        "> 0 in addestramento e in test",
        _gt(train.get("excess_pct"), 0.0) and _gt(test.get("excess_pct"), 0.0)))

    def cagr_ok(m: Mapping) -> bool:
        a, b = _num(m.get("cagr")), _num(m.get("market_cagr_matched"))
        return a == a and b == b and a > b

    c.append(_criterion(
        "1b", "Sopra il mercato, portafoglio: CAGR netto del bot contro mercato a pari esposizione",
        {"train_bot": _num(train.get("cagr")), "train_market_matched": _num(train.get("market_cagr_matched")),
         "test_bot": _num(test.get("cagr")), "test_market_matched": _num(test.get("market_cagr_matched"))},
        "bot > mercato a pari esposizione in addestramento e in test",
        cagr_ok(train) and cagr_ok(test)))

    y = _yearly_summary(yearly_pnl, budget_eur)
    worst_limit = -WORST_YEAR_FRACTION * budget_eur
    c.append(_criterion(
        "2", "Stabilità anno per anno (walk-forward): anni positivi, anno peggiore, somma senza il migliore",
        y,
        f"anni positivi >= {MIN_POSITIVE_YEARS}; anno peggiore >= {worst_limit:.0f} EUR; "
        "somma senza l'anno migliore > 0",
        y["positive_years"] >= MIN_POSITIVE_YEARS and _ge(y["worst"], worst_limit - 1e-9)
        and _gt(y["sum_without_best"], 0.0)))

    c.append(_criterion(
        "3", "Drawdown massimo",
        {"train": _num(train.get("max_drawdown")), "test": _num(test.get("max_drawdown"))},
        f"<= {MAX_DRAWDOWN:.0%} in addestramento e in test",
        _le(train.get("max_drawdown"), MAX_DRAWDOWN) and _le(test.get("max_drawdown"), MAX_DRAWDOWN)))

    c.append(_criterion(
        "4", "Numero minimo di trade",
        {"train": _count(train.get("n_trades")), "test": _count(test.get("n_trades"))},
        f">= {MIN_TRADES} in addestramento e in test",
        _ge(train.get("n_trades"), MIN_TRADES) and _ge(test.get("n_trades"), MIN_TRADES)))

    c.append(_criterion(
        "5", "Profit factor in test",
        {"test": _num(test.get("profit_factor"))}, f">= {MIN_PROFIT_FACTOR}",
        _ge(test.get("profit_factor"), MIN_PROFIT_FACTOR)))

    c.append(_criterion(
        "6", "Batte il caso: percentile del risultato di test tra i bot casuali",
        {"percentile": _num(random_percentile)}, f">= {MIN_RANDOM_PERCENTILE:.0f}",
        _ge(random_percentile, MIN_RANDOM_PERCENTILE)))

    b = _by_instrument_breadth(test.get("by_instrument") or {})
    c.append(_criterion(
        "7", "Ampiezza: strumenti con almeno 5 trade in test e risultato netto positivo",
        b, f">= {MIN_BREADTH:.0%} positivi",
        b["n_eligible"] > 0 and _ge(b["share"], MIN_BREADTH)))

    gp = [_num(v) for v in grid_pnl]
    n_pos = sum(1 for v in gp if v == v and v > 0)
    c.append(_criterion(
        "8", "Robustezza dei parametri: combinazioni della griglia positive in addestramento",
        {"n_positive": n_pos, "n_points": len(gp)}, f">= {MIN_POSITIVE_GRID_POINTS} positive",
        n_pos >= MIN_POSITIVE_GRID_POINTS))

    c.append(_criterion(
        "9", "Tenuta allo stress: risultato netto in EUR con i costi di stress (0,40% a giro)",
        {"train": _num(stress_train.get("pnl_eur")), "test": _num(stress_test.get("pnl_eur"))},
        "> 0 in addestramento e in test",
        _gt(stress_train.get("pnl_eur"), 0.0) and _gt(stress_test.get("pnl_eur"), 0.0)))

    return {"criteria": c, "verdict": verdict_of(c),
            "failed": [x["id"] for x in c if not x["passed"]]}


def verdict_of(criteria: Sequence[Mapping]) -> str:
    """Verdict from the list of criteria (ids ``1a``, ``1b``, ``2`` ... ``9``)."""
    first = [x for x in criteria if str(x["id"]) != "9"]
    nine = [x for x in criteria if str(x["id"]) == "9"]
    if not all(x["passed"] for x in first):
        return VERDICT_FAIL
    if nine and all(x["passed"] for x in nine):
        return VERDICT_PASS
    return VERDICT_NOT_READY


# --------------------------------------------------------------------------------------
# Random control
# --------------------------------------------------------------------------------------


def random_probabilities(prepared: Mapping[str, pd.DataFrame], start, end) -> dict[str, float]:
    """Per instrument ``raw_signal_days / eligible_dip_days`` on ``[start, end]``, in [0, 1].

    ``prepared`` holds the frames returned by ``rule.prepare``. Instruments with no
    eligible dip day get 0.
    """
    from tradingagents.quant.bb_rule import eligible_dip_days, raw_signal_days

    out: dict[str, float] = {}
    for tk, df in prepared.items():
        elig = eligible_dip_days(df, start, end)
        raw = raw_signal_days(df, start, end)
        out[tk] = min(1.0, raw / elig) if elig > 0 else 0.0
    return out


def random_summary(pnls: Sequence[float]) -> dict:
    """Distribution of the random controls' P&L."""
    a = np.asarray([_num(v) for v in pnls], dtype=float)
    a = a[np.isfinite(a)]
    if len(a) == 0:
        return {"n": 0, "min": math.nan, "median": math.nan, "p75": math.nan, "p90": math.nan,
                "max": math.nan}
    return {"n": int(len(a)), "min": float(a.min()), "median": float(np.median(a)),
            "p75": float(np.percentile(a, 75)), "p90": float(np.percentile(a, 90)),
            "max": float(a.max())}


# --------------------------------------------------------------------------------------
# VIX filter
# --------------------------------------------------------------------------------------


def vix_before(vix: pd.Series, date) -> float:
    """Last ^VIX close on a date strictly before ``date`` (NaN if there is none).

    The VIX closes after the European decision, so the level of the decision day
    itself is not known yet.
    """
    s = vix.dropna().sort_index()
    n = s.index.searchsorted(pd.Timestamp(date), side="left")  # rows strictly before ``date``
    return float(s.iloc[n - 1]) if n > 0 else math.nan


class VixFilterRule:
    """Wraps a ``Rule``: no candidates on a day when the previous available VIX close is above the limit.

    Exits and preparation are delegated unchanged. When the VIX is unknown
    (no earlier value) the candidates pass.
    """

    def __init__(self, rule, vix: pd.Series, limit: float = VIX_LIMIT) -> None:
        self.rule = rule
        self.vix = vix.dropna().sort_index()
        self.limit = float(limit)
        self.blocked_days: set[pd.Timestamp] = set()

    def prepare(self, ohlcv: pd.DataFrame) -> pd.DataFrame:
        return self.rule.prepare(ohlcv)

    def exit_reason(self, row, position):
        return self.rule.exit_reason(row, position)

    def candidates(self, frames, date):
        cands = self.rule.candidates(frames, date)
        if not cands:
            return cands
        level = vix_before(self.vix, date)
        if level == level and level > self.limit:
            self.blocked_days.add(pd.Timestamp(date))
            return []
        return cands


__all__ = [
    "MAX_DRAWDOWN", "MIN_TRADES", "VERDICT_FAIL", "VERDICT_NOT_READY", "VERDICT_PASS", "VIX_LIMIT",
    "VixFilterRule", "evaluate_criteria", "percentile_of", "random_probabilities", "random_summary",
    "verdict_of", "vix_before",
]
