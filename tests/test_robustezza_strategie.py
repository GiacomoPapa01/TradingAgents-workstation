"""Tests of the strategy-robustness research script (research/robustezza_strategie.py).

Only pure computations on synthetic prices: no network, no broker, no LLM.
The script lives outside the package, so it is loaded from its file path.
"""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_PATH = Path(__file__).resolve().parents[1] / "research" / "robustezza_strategie.py"
_SPEC = importlib.util.spec_from_file_location("robustezza_strategie", _PATH)
rs = importlib.util.module_from_spec(_SPEC)
sys.modules["robustezza_strategie"] = rs
_SPEC.loader.exec_module(rs)


# --------------------------------------------------------------------------- helpers


def _monthly_px(us, intl, bond, tbill, start="2001-01-01") -> pd.DataFrame:
    """Daily business-day prices that move only at month starts, with the given month-end levels."""
    n = len(us)
    month_ends = pd.date_range(start, periods=n, freq="BME")
    days = pd.bdate_range(month_ends[0] - pd.offsets.BMonthBegin(1), month_ends[-1] + pd.offsets.BDay(3))
    frame = pd.DataFrame({"US": us, "INTL": intl, "BOND": bond, "TBILL": tbill}, index=month_ends, dtype=float)
    return frame.reindex(days).bfill().ffill()


def _geometric(rate, n, start=100.0):
    return [start * (1 + rate) ** k for k in range(n)]


# --------------------------------------------------------------------------- T-bill index


def test_tbill_index_accrues_previous_yield_on_calendar_days():
    days = pd.DatetimeIndex(["2020-01-02", "2020-01-03", "2020-01-06"])  # Thu, Fri, Mon
    irx = pd.Series([3.6, 3.6, 3.6], index=days)
    idx = rs.tbill_index(irx)
    assert idx.iloc[0] == pytest.approx(1.0)
    assert idx.iloc[1] / idx.iloc[0] - 1 == pytest.approx(0.036 / 360)
    assert idx.iloc[2] / idx.iloc[1] - 1 == pytest.approx(0.036 * 3 / 360)


def test_tbill_index_uses_yesterdays_yield_not_todays():
    days = pd.bdate_range("2020-01-06", periods=3)
    irx = pd.Series([0.0, 10.0, 10.0], index=days)
    idx = rs.tbill_index(irx)
    assert idx.iloc[1] == pytest.approx(1.0)          # yesterday's yield was 0
    assert idx.iloc[2] > idx.iloc[1]


# --------------------------------------------------------------------------- monthly rules


def _last_choice(targets: pd.DataFrame) -> str:
    row = targets.iloc[-1]
    return str(row.idxmax())


def test_gem_holds_us_when_us_beats_intl_and_tbills():
    n = 16
    px = _monthly_px(_geometric(0.02, n), _geometric(0.01, n), [100.0] * n, _geometric(0.001, n))
    t = rs.gem_targets(px, lookback=12, fallback="BOND")
    assert _last_choice(t) == "US"
    assert t.iloc[-1].sum() == pytest.approx(1.0)


def test_gem_holds_intl_when_intl_is_stronger_and_us_beats_tbills():
    n = 16
    px = _monthly_px(_geometric(0.01, n), _geometric(0.02, n), [100.0] * n, _geometric(0.001, n))
    assert _last_choice(rs.gem_targets(px, lookback=12, fallback="BOND")) == "INTL"


def test_gem_absolute_filter_is_on_us_even_if_intl_is_rising():
    """Antonacci's book: the T-bill test is on the S&P 500; if it fails, bonds, whatever INTL does."""
    n = 16
    px = _monthly_px(_geometric(-0.01, n), _geometric(0.03, n), [100.0] * n, _geometric(0.001, n))
    assert _last_choice(rs.gem_targets(px, lookback=12, fallback="BOND")) == "BOND"
    assert _last_choice(rs.gem_targets(px, lookback=12, fallback="TBILL")) == "TBILL"


def test_gem_needs_lookback_months_before_first_decision():
    n = 16
    px = _monthly_px(_geometric(0.02, n), _geometric(0.01, n), [100.0] * n, _geometric(0.001, n))
    t = rs.gem_targets(px, lookback=12, fallback="BOND")
    month_ends = px.index[rs.month_end_rows(px.index)]
    assert t.index[0] == month_ends[12]


def test_monthly_rules_do_not_look_ahead():
    """Changing prices after a date never changes the decisions dated on or before it."""
    n = 30
    rng = np.random.default_rng(3)
    us = list(100 * np.cumprod(1 + rng.normal(0.005, 0.04, n)))
    intl = list(100 * np.cumprod(1 + rng.normal(0.004, 0.05, n)))
    px = _monthly_px(us, intl, _geometric(0.003, n), _geometric(0.001, n))
    cut = px.index[len(px) // 2]
    shocked = px.copy()
    shocked.loc[shocked.index > cut, ["US", "INTL"]] *= 0.3
    for build in (lambda p: rs.gem_targets(p, 12, "BOND"), lambda p: rs.faber_targets(p, 10),
                  lambda p: rs.tsmom_targets(p, 12, 1)):
        a, b = build(px), build(shocked)
        pd.testing.assert_frame_equal(a.loc[:cut], b.loc[:cut])


def test_faber_is_invested_above_the_monthly_average_and_in_tbills_below():
    n = 14
    up = _monthly_px(_geometric(0.02, n), [100.0] * n, [100.0] * n, _geometric(0.001, n))
    assert _last_choice(rs.faber_targets(up, months=10)) == "US"
    down = _monthly_px(_geometric(-0.02, n), [100.0] * n, [100.0] * n, _geometric(0.001, n))
    assert _last_choice(rs.faber_targets(down, months=10)) == "TBILL"


def test_tsmom_skip_ignores_the_last_month():
    n = 15
    us = _geometric(0.03, n)
    us[-1] = us[-2] * 0.80                      # crash in the most recent month only
    px = _monthly_px(us, [100.0] * n, [100.0] * n, _geometric(0.001, n))
    assert _last_choice(rs.tsmom_targets(px, lookback=12, skip=1)) == "US"
    assert _last_choice(rs.tsmom_targets(px, lookback=12, skip=0)) == "US"  # +3%/month still wins
    us2 = _geometric(0.005, n)
    us2[-1] = us2[-2] * 0.80
    px2 = _monthly_px(us2, [100.0] * n, [100.0] * n, _geometric(0.001, n))
    assert _last_choice(rs.tsmom_targets(px2, lookback=12, skip=1)) == "US"
    assert _last_choice(rs.tsmom_targets(px2, lookback=12, skip=0)) == "TBILL"


# --------------------------------------------------------------------------- targets plumbing


def test_complete_puts_the_unused_share_in_tbills():
    t = pd.DataFrame({"US": [0.0, 1.0, 0.25]}, index=pd.bdate_range("2020-01-01", periods=3))
    out = rs.complete(t)
    assert list(out.columns) == rs.ASSETS
    assert out["TBILL"].tolist() == pytest.approx([1.0, 0.0, 0.75])
    assert out[["INTL", "BOND"]].to_numpy().sum() == 0.0


def test_window_targets_carries_the_position_in_force_at_the_start():
    days = pd.bdate_range("2020-01-01", periods=10)
    t = rs.complete(pd.DataFrame({"US": [1.0, 0.0]}, index=[days[1], days[7]]))
    w = rs.window_targets(t, days[4])
    assert w.index.tolist() == [days[4], days[7]]
    assert w.iloc[0]["US"] == 1.0


def test_ensemble_is_half_and_half_and_rebalances_each_month_end():
    days = pd.bdate_range("2020-01-01", "2020-04-30")
    ta = rs.complete(pd.DataFrame({"US": [1.0]}, index=[days[0]]))
    tb = rs.complete(pd.DataFrame({"US": [0.0, 1.0]}, index=[days[0], days[30]]))
    e = rs.ensemble_targets(ta, tb, days)
    assert np.allclose(e.sum(axis=1), 1.0)
    assert e.loc[days[0], "US"] == pytest.approx(0.5)
    assert e.loc[days[30], "US"] == pytest.approx(1.0)
    month_ends = days[rs.month_end_rows(days)]
    assert set(month_ends).issubset(set(e.index))


# --------------------------------------------------------------------------- engine wiring and costs


def _flat_px(n=60, growth=0.001):
    days = pd.bdate_range("2020-01-01", periods=n)
    g = (1 + growth) ** np.arange(n)
    return pd.DataFrame({"US": 100 * g, "INTL": 100.0, "BOND": 100.0, "TBILL": 1.0 + 0 * g}, index=days)


def test_buy_and_hold_pays_the_cost_once_and_tbills_are_free():
    px = _flat_px()
    bh = rs.complete(pd.DataFrame({"US": [1.0]}, index=[px.index[0]]))
    res = rs.simulate(px, bh, cost=0.0015, start=px.index[0])
    # bought at the close of day 2 (one-row lag), held to the end
    expected = (1 - 0.0015) * px["US"].iloc[-1] / px["US"].iloc[1]
    assert res.twr.iloc[-1] / res.twr.iloc[0] == pytest.approx(expected, rel=1e-5)
    cash = rs.complete(pd.DataFrame({"TBILL": [1.0]}, index=[px.index[0]]))
    assert rs.simulate(px, cash, cost=0.0015, start=px.index[0]).fees == pytest.approx(0.0)


def test_round_trip_costs_two_sides():
    px = _flat_px(growth=0.0)
    t = rs.complete(pd.DataFrame({"US": [1.0, 0.0]}, index=[px.index[0], px.index[10]]))
    res = rs.simulate(px, t, cost=0.003, start=px.index[0])
    assert res.twr.iloc[-1] / res.twr.iloc[0] == pytest.approx((1 - 0.003) ** 2, rel=2e-5)


# --------------------------------------------------------------------------- statistics


def test_excess_sharpe_is_zero_for_the_risk_free_itself():
    days = pd.bdate_range("2020-01-01", periods=300)
    rf = pd.Series(0.0001, index=days)
    noise = pd.Series(np.random.default_rng(1).normal(0, 0.01, 300), index=days)
    assert math.isnan(rs.excess_sharpe(rf, rf))
    assert rs.excess_sharpe(rf + 0.001 + 0.1 * noise, rf) > 0
    assert rs.excess_sharpe(rf - 0.001 + 0.1 * noise, rf) < 0


def test_year_shares_flag_a_single_dominant_year():
    days = pd.DatetimeIndex(["2019-12-31", "2020-12-31", "2021-12-31", "2022-12-30"])
    even = pd.Series([1.0, 1.1, 1.21, 1.331], index=days)
    shares = rs.year_shares(even)
    assert shares.loc[2020:2022].tolist() == pytest.approx([1 / 3] * 3)
    lumpy = pd.Series([1.0, 1.01, 1.5, 1.51], index=days)
    assert rs.year_shares(lumpy).max() > 0.5


def test_drawdown_episodes_find_peak_trough_and_recovery():
    days = pd.bdate_range("2020-01-01", periods=9)
    s = pd.Series([100, 130, 120, 90, 100, 131, 125, 120, 140], index=days, dtype=float)
    eps = rs.drawdown_episodes(s, threshold=0.20)
    assert len(eps) == 1
    ep = eps[0]
    assert ep["peak"] == days[1] and ep["trough"] == days[3] and ep["recovery"] == days[5]
    assert ep["depth"] == pytest.approx(90 / 130 - 1)


def test_drawdown_episode_without_recovery_stays_open():
    days = pd.bdate_range("2020-01-01", periods=4)
    eps = rs.drawdown_episodes(pd.Series([100.0, 70.0, 75.0, 72.0], index=days), threshold=0.20)
    assert eps[0]["recovery"] is None and eps[0]["trough"] == days[1]


def test_walk_forward_picks_on_past_data_only_and_charges_switches():
    days = pd.bdate_range("2001-01-01", "2004-12-31")
    rng = np.random.default_rng(5)
    noise = rng.normal(0, 0.002, len(days))
    early = days.year <= 2002
    a = pd.Series(np.where(early, 0.002, -0.002) + noise, index=days)    # good until 2002
    b = pd.Series(np.where(early, -0.002, 0.002) + noise, index=days)    # good from 2003
    rf = pd.Series(0.0, index=days)
    w_a = pd.DataFrame({"US": 1.0, "INTL": 0.0, "BOND": 0.0, "TBILL": 0.0}, index=days)
    w_b = pd.DataFrame({"US": 0.0, "INTL": 0.0, "BOND": 1.0, "TBILL": 0.0}, index=days)
    oos, picks = rs.walk_forward({"a": a, "b": b}, {"a": w_a, "b": w_b}, rf, 2003, 2004, cost=0.0015)
    assert picks[2003] == "a"                      # trained on 2001-2002 only
    y2003 = days.year == 2003
    assert np.allclose(oos.loc[days[y2003]].to_numpy(), a[y2003].to_numpy())
    assert picks[2004] == "a"                       # 2001-2003: a still ahead on Sharpe


def test_walk_forward_switch_charges_turnover_on_first_day():
    days = pd.bdate_range("2001-01-01", "2003-12-31")
    jitter = np.tile([0.0, 1e-5, 2e-5], len(days) // 3 + 1)[: len(days)]
    a = pd.Series(np.where(days.year == 2001, 0.001, -0.002) + jitter, index=days)
    b = pd.Series(np.where(days.year == 2001, -0.0005, 0.002) + jitter, index=days)
    rf = pd.Series(0.0, index=days)
    w_a = pd.DataFrame({"US": 1.0, "INTL": 0.0, "BOND": 0.0, "TBILL": 0.0}, index=days)
    w_b = pd.DataFrame({"US": 0.0, "INTL": 0.0, "BOND": 1.0, "TBILL": 0.0}, index=days)
    oos, picks = rs.walk_forward({"a": a, "b": b}, {"a": w_a, "b": w_b}, rf, 2002, 2003, cost=0.01)
    assert picks[2002] == "a" and picks[2003] == "b"
    first_2003 = days[days.year == 2003][0]
    assert oos.loc[first_2003] == pytest.approx(b.loc[first_2003] - 0.01 * 2.0)


def test_vector_returns_and_shift_test():
    days = pd.bdate_range("2020-01-01", periods=400)
    r_us = pd.Series(np.random.default_rng(2).normal(0, 0.01, 400), index=days)
    rets = pd.DataFrame({"US": r_us, "INTL": 0.0, "BOND": 0.0, "TBILL": 0.0}, index=days)
    held = pd.DataFrame({"US": 1.0, "INTL": 0.0, "BOND": 0.0, "TBILL": 0.0}, index=days)
    held.iloc[:200, 0], held.iloc[:200, 3] = 0.0, 1.0
    out = rs.vector_returns(held, rets, cost=0.001)
    assert out.iloc[199] == pytest.approx(0.0)
    assert out.iloc[200] == pytest.approx(r_us.iloc[200] - 0.001)
    # perfect foresight timing must look rare among random shifts of itself
    oracle = held.copy()
    oracle["US"] = (r_us > 0).astype(float)
    oracle["TBILL"] = 1.0 - oracle["US"]
    rf = pd.Series(0.0, index=days)
    sharpe, p = rs.shift_pvalue(oracle, rets, rf, cost=0.0, n=200, seed=1, min_shift=20)
    assert sharpe > 3 and p < 0.05


def test_criteria_literal_and_relative_readings_of_the_regime_rule():
    names = ["a", "b", "c", "d"]
    strat = {n: {"ret": r} for n, r in zip(names, [-0.01, -0.02, -0.03, 0.01], strict=True)}
    bench = {n: {"ret": r} for n, r in zip(names, [-0.30, -0.20, -0.10, 0.05], strict=True)}
    c = rs._criteria(0.60, 0.57, 0.08, strat, True, 0.2, bench)
    assert c["positives"] == 1 and not c["c3"]            # literal: return above zero
    assert c["better"] == 3 and c["c3_rel"]               # relative: above the benchmark
    assert c["verdict"] == "candidato"
    assert c["verdict_rel"] == "promossa a demo"
    worse = rs._criteria(0.50, 0.57, 0.08, strat, True, 0.2, bench)
    assert worse["verdict"] == "scartata" and worse["verdict_rel"] == "scartata"


def test_block_bootstrap_reports_share_of_resamples_below_zero():
    idx = pd.date_range("2000-01-31", periods=120, freq="ME")
    rng = np.random.default_rng(4)
    bench = pd.Series(rng.normal(0.005, 0.04, 120), index=idx)
    rf = pd.Series(0.001, index=idx)
    better = bench + 0.01
    out = rs.block_bootstrap_sharpe_diff(better, bench, rf, n=300, seed=2)
    assert out["obs"] > 0 and out["p_le0"] < 0.05
    same = rs.block_bootstrap_sharpe_diff(bench, bench, rf, n=300, seed=2)
    assert same["obs"] == pytest.approx(0.0) and same["p_le0"] == pytest.approx(1.0)
