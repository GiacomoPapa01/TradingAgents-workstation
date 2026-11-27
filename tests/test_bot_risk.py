"""Tests for the risk module: hard limits, sizing, selector, circuit breaker (spec section 7)."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from tradingagents.quant import bot_risk
from tradingagents.quant.bb_rule import BollingerRule, Candidate, RuleParams
from tradingagents.quant.bot_risk import (
    HARD_BUDGET_EUR,
    HARD_MAX_NEW_PER_DAY,
    HARD_MAX_POSITION_EUR,
    HARD_MAX_POSITIONS,
    MIN_ORDER_EUR,
    CircuitBreaker,
    RiskLimits,
    RiskSelector,
    size_eur,
)
from tradingagents.quant.trade_sim import (
    BASE_COSTS,
    BookView,
    EntryOrder,
    Limits,
    OpenPosition,
    Rejection,
    simulate,
)

DATE = pd.Timestamp("2024-06-03")
LIM = RiskLimits()


# --------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------


def cand(ticker, depth=1.0, close=100.0, sl=0.03, tp=0.02):
    return Candidate(ticker=ticker, date=DATE, close=close, lower=close + 1, mid=close * (1 + tp),
                     sigma=1.0, atr=1.0, sl_pct=sl, tp_pct=tp, depth=depth)


def series_frame(close, end=DATE):
    idx = pd.bdate_range(end=end, periods=len(close))
    close = np.asarray(close, dtype=float)
    return pd.DataFrame({"Open": close, "High": close, "Low": close, "Close": close}, index=idx)


def walk(seed, n=70, vol=0.01):
    rng = np.random.default_rng(seed)
    return 100 * np.exp(np.cumsum(rng.normal(0, vol, n)))


def pos(ticker):
    return OpenPosition(
        ticker=ticker, signal_date=DATE, entry_date=DATE, fill=100.0, units=3.0, cost_eur=300.0,
        fee_in_eur=0.15, slippage_in_eur=0.15, sl_price=97.0, tp_price=103.0, sl_pct=0.03, tp_pct=0.03)


def book(positions=(), pending_exit=(), pending_entry=(), pending_entry_eur=0.0, frames=None,
         equity=1000.0, exposure=None, limits=None):
    exposure = 300.0 * len(positions) if exposure is None else exposure
    return BookView(
        date=DATE, cash=equity - exposure, equity=equity, exposure_eur=exposure,
        positions=tuple(pos(t) for t in positions), pending_exit=frozenset(pending_exit),
        pending_entry=frozenset(pending_entry), pending_entry_eur=pending_entry_eur,
        frames=frames or {}, fx={}, limits=limits or Limits(1000.0, 3, 300.0, 100.0))


def select(cands, bk, limits=LIM):
    return RiskSelector(limits).select(cands, bk, DATE)


def uncorrelated_frames(*tickers):
    return {tk: series_frame(walk(100 + k)) for k, tk in enumerate(tickers)}


# --------------------------------------------------------------------------------------
# RiskLimits: hard limits can only be lowered
# --------------------------------------------------------------------------------------


def test_hard_constants_follow_the_spec():
    assert (HARD_BUDGET_EUR, HARD_MAX_POSITIONS, HARD_MAX_POSITION_EUR, HARD_MAX_NEW_PER_DAY,
            MIN_ORDER_EUR) == (1000.0, 3, 300.0, 3, 100.0)


def test_default_limits_equal_the_hard_limits():
    lim = RiskLimits()
    assert (lim.budget_eur, lim.max_positions, lim.max_position_eur, lim.max_new_per_day) == (
        1000.0, 3, 300.0, 3)
    assert (lim.position_fraction, lim.min_order_eur, lim.corr_window, lim.corr_max, lim.fx_margin) == (
        0.30, 100.0, 60, 0.80, 0.02)


@pytest.mark.parametrize("kw", [
    {"budget_eur": 1000.01}, {"budget_eur": 5000}, {"max_positions": 4}, {"max_position_eur": 300.01},
    {"max_position_eur": 1000}, {"max_new_per_day": 4}, {"min_order_eur": 99.99}, {"min_order_eur": 0},
])
def test_limits_above_the_hard_ones_are_refused(kw):
    with pytest.raises(ValueError):
        RiskLimits(**kw)


@pytest.mark.parametrize("kw", [
    {"budget_eur": 0}, {"budget_eur": -1}, {"budget_eur": float("nan")}, {"budget_eur": float("inf")},
    {"max_positions": 0}, {"max_positions": 2.5}, {"max_positions": True},
    {"max_position_eur": 0}, {"max_position_eur": float("nan")},
    {"max_new_per_day": 0}, {"min_order_eur": float("inf")}, {"min_order_eur": float("nan")},
    {"position_fraction": 0}, {"position_fraction": 1.01}, {"position_fraction": float("nan")},
    {"corr_max": 0}, {"corr_max": 1.1}, {"corr_window": 0}, {"corr_window": 2.5},
    {"fx_margin": -0.01}, {"fx_margin": 0.21}, {"fx_margin": float("nan")},
])
def test_non_finite_or_out_of_range_values_are_refused(kw):
    with pytest.raises(ValueError):
        RiskLimits(**kw)


def test_lower_values_are_accepted():
    lim = RiskLimits(budget_eur=500, max_positions=2, max_position_eur=150, max_new_per_day=1,
                     position_fraction=0.2, min_order_eur=120, corr_window=30, corr_max=0.5,
                     fx_margin=0.05)
    assert (lim.budget_eur, lim.max_positions, lim.max_position_eur) == (500, 2, 150)
    assert (lim.max_new_per_day, lim.min_order_eur) == (1, 120)


def test_limits_are_frozen():
    with pytest.raises(AttributeError):
        LIM.budget_eur = 5000.0  # type: ignore[misc]


def test_environment_cannot_raise_the_hard_limits(monkeypatch):
    for name in ("BUDGET_EUR", "HARD_BUDGET_EUR", "ETORO_MAX_ORDER_USD", "MAX_POSITIONS",
                 "HARD_MAX_POSITIONS", "BOT_BUDGET_EUR", "BOT_MAX_POSITIONS", "MAX_POSITION_EUR"):
        monkeypatch.setenv(name, "999999")
    assert RiskLimits().budget_eur == 1000.0
    with pytest.raises(ValueError):
        RiskLimits(budget_eur=2000)
    assert bot_risk.HARD_BUDGET_EUR == 1000.0 and bot_risk.HARD_MAX_POSITIONS == 3


def test_module_does_not_import_the_broker():
    src = Path(bot_risk.__file__).read_text(encoding="utf-8")
    assert "tradingagents.broker" not in src
    assert "os.environ" not in src and "getenv" not in src


# --------------------------------------------------------------------------------------
# size_eur
# --------------------------------------------------------------------------------------


def test_size_is_30_percent_of_capital_capped_at_300():
    assert size_eur(1000.0, 0.0, LIM) == 300.0  # 30% of 1000 = 300
    assert size_eur(5000.0, 0.0, LIM) == 300.0  # budget cap first, then the 300 cap


def test_size_shrinks_after_losses():
    assert size_eur(800.0, 0.0, LIM) == pytest.approx(240.0)
    assert size_eur(500.0, 0.0, LIM) == pytest.approx(150.0)


def test_size_uses_the_room_under_the_budget():
    assert size_eur(1000.0, 800.0, LIM) == pytest.approx(200.0)
    assert size_eur(1000.0, 900.0, LIM) == 100.0  # exactly the minimum order is allowed


def test_size_accounts_for_what_is_already_allocated_today():
    assert size_eur(1000.0, 300.0, LIM, already_allocated_eur=300.0) == 300.0
    assert size_eur(1000.0, 600.0, LIM, already_allocated_eur=150.0) == pytest.approx(250.0)
    assert size_eur(1000.0, 600.0, LIM, already_allocated_eur=300.0) == pytest.approx(100.0)


def test_size_below_the_minimum_order_is_zero():
    assert size_eur(1000.0, 901.0, LIM) == 0.0
    assert size_eur(300.0, 0.0, LIM) == 0.0  # 30% of 300 = 90
    assert size_eur(1000.0, 1000.0, LIM) == 0.0
    assert size_eur(1000.0, 1200.0, LIM) == 0.0  # over-exposed: never negative


def test_size_with_non_positive_or_non_finite_capital_is_zero():
    assert size_eur(0.0, 0.0, LIM) == 0.0
    assert size_eur(-50.0, 0.0, LIM) == 0.0
    assert size_eur(float("nan"), 0.0, LIM) == 0.0


def test_size_respects_lowered_limits():
    lim = RiskLimits(budget_eur=500, max_position_eur=150, min_order_eur=120)
    assert size_eur(1000.0, 0.0, lim) == 150.0
    assert size_eur(1000.0, 400.0, lim) == 0.0  # 100 of room is below 120


# --------------------------------------------------------------------------------------
# RiskSelector
# --------------------------------------------------------------------------------------


def test_selector_sorts_by_depth_then_ticker():
    cands = [cand("B", 1.0), cand("C", 3.0), cand("A", 1.0)]
    orders, rej = select(cands, book(frames=uncorrelated_frames("A", "B", "C")))
    assert [o.ticker for o in orders] == ["C", "A", "B"]
    assert rej == []
    assert [o.rank for o in orders] == [3.0, 1.0, 1.0]


def test_selector_returns_entry_orders_with_candidate_fields():
    orders, _ = select([cand("A", 2.0, close=50.0, sl=0.025, tp=0.015)],
                       book(frames=uncorrelated_frames("A")))
    (o,) = orders
    assert isinstance(o, EntryOrder)
    assert (o.ticker, o.signal_date, o.signal_close) == ("A", DATE, 50.0)
    assert (o.sl_pct, o.tp_pct, o.rank) == (0.025, 0.015, 2.0)
    assert o.size_eur == 300.0


def test_selector_fills_free_slots_and_rejects_the_rest_as_posti():
    cands = [cand(t, d) for t, d in [("A", 4.0), ("B", 3.0), ("C", 2.0), ("D", 1.0)]]
    frames = uncorrelated_frames("A", "B", "C", "D")
    orders, rej = select(cands, book(positions=["X"], frames=frames, exposure=300.0))
    assert [o.ticker for o in orders] == ["A", "B"]
    assert rej == [Rejection("C", "posti"), Rejection("D", "posti")]


def test_pending_exits_free_a_slot_and_pending_entries_take_one():
    frames = uncorrelated_frames("A", "B", "C", "X", "Y", "Z")
    cands = [cand("A", 3.0), cand("B", 2.0), cand("C", 1.0)]
    # three open, one leaves tomorrow morning: one free slot
    orders, rej = select(cands, book(positions=["X", "Y", "Z"], pending_exit=["Z"], frames=frames,
                                     exposure=600.0))
    assert [o.ticker for o in orders] == ["A"]
    assert [r.reason for r in rej] == ["posti", "posti"]
    # two open and one entry already queued: no free slot
    orders, rej = select(cands, book(positions=["X", "Y"], pending_entry=["Q"], pending_entry_eur=300.0,
                                     frames=frames, exposure=600.0))
    assert orders == [] and [r.reason for r in rej] == ["posti"] * 3
    # one open and one queued: one free slot
    orders, rej = select(cands, book(positions=["X"], pending_entry=["Q"], pending_entry_eur=300.0,
                                     frames=frames, exposure=300.0))
    assert [o.ticker for o in orders] == ["A"]


def test_all_slots_taken_means_no_orders():
    frames = uncorrelated_frames("A", "X", "Y", "Z")
    orders, rej = select([cand("A")], book(positions=["X", "Y", "Z"], frames=frames, exposure=900.0))
    assert orders == [] and rej == [Rejection("A", "posti")]


def test_daily_maximum_is_enforced_and_reported():
    lim = RiskLimits(max_new_per_day=2)
    frames = uncorrelated_frames("A", "B", "C")
    orders, rej = select([cand("A", 3.0), cand("B", 2.0), cand("C", 1.0)], book(frames=frames), lim)
    assert [o.ticker for o in orders] == ["A", "B"]
    assert rej == [Rejection("C", "limite giornaliero")]


def test_perfectly_correlated_candidate_is_rejected_against_an_open_position():
    base = walk(1)
    frames = {"X": series_frame(base), "A": series_frame(base * 2.0), "B": series_frame(walk(2))}
    orders, rej = select([cand("A", 2.0), cand("B", 1.0)],
                         book(positions=["X"], frames=frames, exposure=300.0))
    assert [o.ticker for o in orders] == ["B"]
    assert rej == [Rejection("A", "correlazione")]


def test_correlated_with_a_candidate_accepted_the_same_day_is_rejected():
    base = walk(1)
    frames = {"A": series_frame(base), "B": series_frame(base * 3.0), "C": series_frame(walk(3))}
    orders, rej = select([cand("A", 3.0), cand("B", 2.0), cand("C", 1.0)], book(frames=frames))
    assert [o.ticker for o in orders] == ["A", "C"]
    assert rej == [Rejection("B", "correlazione")]


def test_correlation_with_a_position_leaving_tomorrow_is_ignored():
    base = walk(1)
    frames = {"X": series_frame(base), "A": series_frame(base * 2.0)}
    orders, rej = select([cand("A")], book(positions=["X"], pending_exit=["X"], frames=frames,
                                           exposure=300.0))
    assert [o.ticker for o in orders] == ["A"] and rej == []


def test_uncorrelated_series_are_accepted():
    frames = uncorrelated_frames("A", "B", "X")
    orders, rej = select([cand("A", 2.0), cand("B", 1.0)], book(positions=["X"], frames=frames,
                                                                 exposure=300.0))
    assert len(orders) == 2 and rej == []


def test_correlation_threshold_is_configurable():
    rng = np.random.default_rng(5)
    a = rng.normal(0, 0.01, 70)
    b = 0.7 * a + 0.7 * rng.normal(0, 0.01, 70)  # corr about 0.7
    fa, fb = (series_frame(100 * np.exp(np.cumsum(x))) for x in (a, b))
    frames = {"X": fa, "A": fb}
    bk = book(positions=["X"], frames=frames, exposure=300.0)
    corr = np.corrcoef(fa["Close"].pct_change().dropna().tail(60), fb["Close"].pct_change().dropna().tail(60))[0, 1]
    assert 0.5 < corr < 0.8
    assert len(select([cand("A")], bk)[0]) == 1
    orders, rej = select([cand("A")], bk, RiskLimits(corr_max=0.5))
    assert orders == [] and rej == [Rejection("A", "correlazione")]


def test_unknown_correlation_is_treated_as_allowed():
    """Too little overlapping history, or a missing frame: unknown, so the candidate stays."""
    base = walk(1, n=70)
    short = series_frame(base[-30:] * 2.0)  # only 29 overlapping returns, fewer than 55
    frames = {"X": series_frame(base), "A": short}
    orders, rej = select([cand("A")], book(positions=["X"], frames=frames, exposure=300.0))
    assert len(orders) == 1 and rej == []
    orders, rej = select([cand("A")], book(positions=["X"], frames={"A": short}, exposure=300.0))
    assert len(orders) == 1 and rej == []


def test_correlation_ignores_rows_after_the_date():
    base = walk(1, n=90)
    a = series_frame(base[:70], end=DATE)
    future = pd.DataFrame(
        {c: np.r_[a["Close"].to_numpy(), np.full(20, 1.0)] for c in ("Open", "High", "Low", "Close")},
        index=pd.bdate_range(a.index[0], periods=90))
    frames = {"X": a, "A": series_frame(base[:70] * 2.0)}
    frames_future = {"X": future, "A": frames["A"]}
    r1 = select([cand("A")], book(positions=["X"], frames=frames, exposure=300.0))
    r2 = select([cand("A")], book(positions=["X"], frames=frames_future, exposure=300.0))
    assert r1 == r2 and r1[1] == [Rejection("A", "correlazione")]


def test_size_zero_is_rejected_as_tetto():
    orders, rej = select([cand("A")], book(frames=uncorrelated_frames("A"), exposure=950.0, equity=1000.0))
    assert orders == [] and rej == [Rejection("A", "tetto")]


def test_sizes_account_for_pending_entries_and_for_earlier_orders_of_the_same_day():
    frames = uncorrelated_frames("A", "B", "X")
    # 500 exposed + 100 queued: A gets 300, B only the 100 that is left
    orders, rej = select([cand("A", 3.0), cand("B", 2.0)],
                         book(positions=["X"], frames=frames, exposure=500.0, pending_entry_eur=100.0))
    assert [(o.ticker, o.size_eur) for o in orders] == [("A", 300.0), ("B", 100.0)]
    assert rej == []
    # 550 exposed + 100 queued: after A (300) only 50 is left for B: below the minimum
    orders, rej = select([cand("A", 3.0), cand("B", 2.0)],
                         book(positions=["X"], frames=frames, exposure=550.0, pending_entry_eur=100.0))
    assert [(o.ticker, o.size_eur) for o in orders] == [("A", 300.0)]
    assert rej == [Rejection("B", "tetto")]


def test_total_orders_never_exceed_the_budget():
    frames = uncorrelated_frames("A", "B", "C")
    orders, _ = select([cand("A", 3.0), cand("B", 2.0), cand("C", 1.0)], book(frames=frames))
    assert sum(o.size_eur for o in orders) <= 1000.0
    assert all(o.size_eur <= 300.0 for o in orders)


def test_selector_with_no_candidates():
    assert select([], book()) == ([], [])


# --------------------------------------------------------------------------------------
# End to end with the simulator
# --------------------------------------------------------------------------------------


def wave_data(seed, n=520, tickers=4):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2022-01-03", periods=n)
    out = {}
    for k in range(tickers):
        steps = rng.normal(0.005, 0.008, n)
        shock = rng.random(n) < 0.05
        steps[shock] -= rng.uniform(0.03, 0.06, shock.sum())
        close = 100 * np.exp(np.cumsum(steps))
        open_ = close * (1 + rng.normal(0, 0.003, n))
        high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.004, n)))
        low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.004, n)))
        out[f"T{k}"] = pd.DataFrame(
            {"Open": open_, "High": high, "Low": low, "Close": close,
             "Volume": rng.integers(1000, 5000, n).astype(float)}, index=idx)
    return out


class SpySelector:
    def __init__(self, inner):
        self.inner = inner
        self.orders: list[EntryOrder] = []
        self.cands: dict = {}

    def select(self, candidates, book, date):
        for c in candidates:
            self.cands[(c.ticker, date)] = c
        orders, rej = self.inner.select(candidates, book, date)
        self.orders += orders
        return orders, rej


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_end_to_end_bollinger_with_the_risk_selector(seed):
    data = wave_data(seed)
    params = RuleParams()
    rule = BollingerRule(params)
    spy = SpySelector(RiskSelector(RiskLimits()))
    res = simulate(data, rule, spy, costs=BASE_COSTS, start="2023-01-02", end="2023-12-29")
    assert len(res.trades) >= 1
    assert (res.exposure <= 1000.0 + 1e-6).all()
    assert (res.trades.cost_eur <= 300.0 + 1e-6).all()
    prepared = {tk: rule.prepare(df) for tk, df in data.items()}
    assert spy.orders
    for o in spy.orders:
        row = prepared[o.ticker].loc[o.signal_date]
        c = spy.cands[(o.ticker, o.signal_date)]
        assert o.sl_pct == pytest.approx(min(max(params.sl_atr * row["atr"] / row["Close"], 0.015), 0.04))
        assert o.tp_pct == pytest.approx(
            min(max((row["mid"] - row["Close"]) / row["Close"], 0.01), 0.05))
        assert o.signal_close == row["Close"] and o.rank == pytest.approx(c.depth)
        assert 0.015 <= o.sl_pct <= 0.04 and 0.01 <= o.tp_pct <= 0.05
        assert o.size_eur <= 300.0 and o.size_eur >= 100.0
    assert set(res.trades.reason) <= {"stop", "target", "media", "tempo", "fine periodo"}


def test_end_to_end_correlated_clones_are_never_held_together():
    base = wave_data(4, tickers=1)["T0"]
    data = {f"C{k}": base * (1 + 0.01 * k) for k in range(4)}  # four clones: perfectly correlated
    res = simulate(data, BollingerRule(RuleParams()), RiskSelector(RiskLimits()), costs=BASE_COSTS,
                   start="2023-01-02", end="2023-12-29")
    assert len(res.trades) > 0
    assert (res.rejected.reason == "correlazione").any()
    t = res.trades
    for _, a in t.iterrows():
        overlap = t[(t.ticker != a.ticker) & (t.entry_date < a.exit_date) & (t.exit_date > a.entry_date)]
        assert overlap.empty


# --------------------------------------------------------------------------------------
# CircuitBreaker
# --------------------------------------------------------------------------------------


def trade(pnl):
    return {"pnl_eur": pnl}


D = [pd.Timestamp("2024-01-01") + pd.Timedelta(days=i) for i in range(100)]


def test_breaker_starts_open():
    b = CircuitBreaker()
    assert b.halted is False and b.reason is None


def test_drawdown_trigger_is_exactly_seven_percent():
    b = CircuitBreaker()
    b.update(D[0], 1000.0, [], 0.0)
    b.update(D[1], 930.01, [], 0.0)
    assert not b.halted
    b.update(D[2], 930.0, [], 0.0)
    assert b.halted and "drawdown" in b.reason.lower()


def test_drawdown_is_measured_from_the_high_water_mark():
    b = CircuitBreaker()
    b.update(D[0], 1100.0, [], 0.0)
    b.update(D[1], 1030.0, [], 0.0)  # -6.4% from 1100
    assert not b.halted
    b.update(D[2], 1022.0, [], 0.0)  # -7.09%
    assert b.halted


def test_losing_streak_of_five_halts_and_a_winner_resets_it():
    b = CircuitBreaker()
    b.update(D[0], 1000.0, [trade(-1)] * 4, 0.0)
    assert not b.halted
    b.update(D[1], 1000.0, [trade(5.0)], 0.0)
    b.update(D[2], 1000.0, [trade(-1)] * 4, 0.0)
    assert not b.halted
    b.update(D[3], 1000.0, [trade(-1)], 0.0)
    assert b.halted and "5" in b.reason


def test_streak_inside_one_batch_respects_exit_order():
    b = CircuitBreaker()
    b.update(D[0], 1000.0, [trade(-1)] * 4 + [trade(2.0)] + [trade(-1)] * 4, 0.0)
    assert not b.halted
    b.update(D[1], 1000.0, [trade(-1)], 0.0)
    assert b.halted


def test_zero_pnl_counts_as_not_a_loss():
    b = CircuitBreaker()
    b.update(D[0], 1000.0, [trade(-1)] * 4 + [trade(0.0)] + [trade(-1)] * 4, 0.0)
    assert not b.halted


def test_exposure_at_budget_halts():
    b = CircuitBreaker()
    b.update(D[0], 1000.0, [], 999.99)
    assert not b.halted
    b.update(D[1], 1000.0, [], 1000.0)
    assert b.halted and "esposizione" in b.reason.lower()


def test_latch_persists_after_the_cause_disappears():
    b = CircuitBreaker()
    b.update(D[0], 900.0, [], 0.0)
    assert b.halted
    b.update(D[1], 1200.0, [trade(10.0)], 0.0)
    assert b.halted
    b.update(D[2], 1200.0, [], 0.0)
    assert b.halted


@pytest.mark.parametrize("typed", ["", "riattiva", "RIATTIVA ", "CONFERMO", "yes"])
def test_reset_needs_the_exact_word(typed):
    b = CircuitBreaker()
    b.update(D[0], 900.0, [], 0.0)
    with pytest.raises(ValueError):
        b.reset(typed)
    assert b.halted


def test_reset_clears_the_latch_and_restarts_hwm_and_streak():
    b = CircuitBreaker()
    b.update(D[0], 1000.0, [trade(-1)] * 3, 0.0)
    b.update(D[1], 900.0, [], 0.0)
    assert b.halted
    b.reset("RIATTIVA")
    assert not b.halted and b.reason is None
    st = b.state()
    assert st["hwm"] == 900.0 and st["streak"] == 0
    b.update(D[2], 880.0, [], 0.0)  # -2.2% from the new high-water mark: fine
    assert not b.halted
    b.update(D[3], 836.9, [], 0.0)  # -7.01% from 900
    assert b.halted


def test_reset_before_any_update_uses_the_budget():
    b = CircuitBreaker(budget_eur=1000.0)
    b.reset("RIATTIVA")
    assert b.state()["hwm"] == 1000.0


def test_auto_reset_after_n_updates_while_halted():
    b = CircuitBreaker(auto_reset_after=3)
    b.update(D[0], 900.0, [], 0.0)
    assert b.halted
    b.update(D[1], 900.0, [], 0.0)
    b.update(D[2], 900.0, [], 0.0)
    assert b.halted
    b.update(D[3], 900.0, [], 0.0)  # third update after the one that halted
    assert not b.halted
    assert b.state()["hwm"] == 900.0
    b.update(D[4], 900.0, [], 0.0)
    assert not b.halted  # the drawdown is measured from 900 now


def test_auto_reset_can_halt_again():
    b = CircuitBreaker(auto_reset_after=2)
    b.update(D[0], 900.0, [], 0.0)
    b.update(D[1], 900.0, [], 0.0)
    b.update(D[2], 900.0, [], 0.0)
    assert not b.halted
    b.update(D[3], 830.0, [], 0.0)  # -7.8% from 900
    assert b.halted


def test_without_auto_reset_it_stays_halted():
    b = CircuitBreaker()
    b.update(D[0], 900.0, [], 0.0)
    for i in range(1, 60):
        b.update(D[i], 900.0, [], 0.0)
    assert b.halted


def test_state_round_trip():
    b = CircuitBreaker(dd_halt=0.05, max_losing_streak=4)
    b.update(D[0], 1050.0, [trade(-1), trade(-2)], 100.0)
    b.update(D[1], 990.0, [trade(-3)], 100.0)
    st = b.state()
    assert set(st) >= {"halted", "reason", "hwm", "streak", "last_capital"}
    assert st["halted"] is True and st["hwm"] == 1050.0 and st["streak"] == 3
    assert st["last_capital"] == 990.0
    b2 = CircuitBreaker.from_state(st, dd_halt=0.05, max_losing_streak=4)
    assert b2.state() == st
    assert b2.halted and b2.reason == b.reason
    b2.update(D[2], 1200.0, [], 0.0)
    assert b2.halted
    b3 = CircuitBreaker.from_state(CircuitBreaker().state())
    assert not b3.halted


def test_state_is_json_serialisable():
    import json
    b = CircuitBreaker()
    b.update(D[0], 900.0, [trade(-1)], 0.0)
    assert json.loads(json.dumps(b.state()))["halted"] is True


def test_breaker_works_inside_the_simulator():
    data = wave_data(5)
    rule, sel = BollingerRule(RuleParams()), RiskSelector(RiskLimits())
    kw = {"costs": BASE_COSTS, "start": "2023-01-02", "end": "2023-12-29"}
    free = simulate(data, rule, sel, **kw)
    breaker = CircuitBreaker(dd_halt=0.001)
    halted = simulate(data, rule, sel, breaker=breaker, **kw)
    assert breaker.halted and len(halted.halts) == 1
    assert len(halted.trades) < len(free.trades)
    assert (halted.rejected.reason == "interruttore").any()


@pytest.mark.parametrize("kw", [
    {"dd_halt": 0}, {"dd_halt": 1.0}, {"max_losing_streak": 0}, {"budget_eur": 0},
    {"auto_reset_after": 0}, {"dd_halt": float("nan")},
])
def test_breaker_rejects_invalid_parameters(kw):
    with pytest.raises(ValueError):
        CircuitBreaker(**kw)


def test_non_finite_capital_halts_instead_of_being_ignored():
    b = CircuitBreaker()
    b.update(D[0], float("nan"), [], 0.0)
    assert b.halted and "capitale" in b.reason.lower()
    assert math.isfinite(b.state()["hwm"])
