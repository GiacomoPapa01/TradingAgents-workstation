"""Tests for the Bollinger rule (spec section 5-6). Synthetic data only: no network, no LLM."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from tradingagents.quant import indicators as ind
from tradingagents.quant.bb_rule import (
    BollingerRule,
    Candidate,
    RandomDipRule,
    RuleParams,
    eligible_dip_days,
    raw_signal_days,
)
from tradingagents.quant.trade_sim import OpenPosition

# --------------------------------------------------------------------------------------
# Data helpers
# --------------------------------------------------------------------------------------

N_BASE = 251  # rows 0..250; the dip is on the last row (index 250)


def _frame_from_close(close, start="2022-01-03", volume=1000.0, spread=0.3):
    close = np.asarray(close, dtype=float)
    idx = pd.bdate_range(start, periods=len(close))
    df = pd.DataFrame(
        {"Open": close, "High": close + spread, "Low": close - spread, "Close": close}, index=idx)
    if volume is not None:
        df["Volume"] = volume
    return df


def base_close(drop_to=109.5, n=N_BASE):
    """Gentle uptrend with alternating noise; the last close drops to ``drop_to``."""
    i = np.arange(n)
    c = 100.0 + 0.05 * i + np.where(i % 2 == 1, 0.3, -0.3)
    c[-1] = drop_to
    return c


def base_frame(**kw):
    return _frame_from_close(base_close(**kw))


def cut(frame, date):
    return frame.loc[:date]


def all_candidates(rule, prepared, tk="A"):
    out = []
    for d in prepared.index:
        out += rule.candidates({tk: cut(prepared, d)}, d)
    return out


def make_position(bars_held, ticker="A"):
    ts = pd.Timestamp("2024-01-02")
    return OpenPosition(
        ticker=ticker, signal_date=ts, entry_date=ts, fill=100.0, units=3.0, cost_eur=300.0,
        fee_in_eur=0.15, slippage_in_eur=0.15, sl_price=97.0, tp_price=103.0, sl_pct=0.03,
        tp_pct=0.03, bars_held=bars_held)


def wave_data(seed, n=420, tickers=3):
    """Rising random walks with sharp one-day dips, so that Bollinger dips occur above the SMA200."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2022-01-03", periods=n)
    out = {}
    for k in range(tickers):
        steps = rng.normal(0.005, 0.008, n)
        shock = rng.random(n) < 0.06
        steps[shock] -= rng.uniform(0.03, 0.06, shock.sum())
        close = 100 * np.exp(np.cumsum(steps))
        open_ = close * (1 + rng.normal(0, 0.003, n))
        high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.004, n)))
        low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.004, n)))
        out[f"T{k}"] = pd.DataFrame(
            {"Open": open_, "High": high, "Low": low, "Close": close,
             "Volume": rng.integers(1000, 5000, n).astype(float)}, index=idx)
    return out


# --------------------------------------------------------------------------------------
# RuleParams
# --------------------------------------------------------------------------------------


def test_default_params_follow_the_spec():
    p = RuleParams()
    assert (p.bb_period, p.bb_k, p.trend_sma, p.exit_sma, p.atr_period) == (20, 2.0, 200, 20, 14)
    assert (p.sl_atr, p.sl_min, p.sl_max, p.tp_min, p.tp_max) == (2.5, 0.015, 0.04, 0.01, 0.05)
    assert (p.max_hold, p.min_target, p.max_daily_move) == (15, 0.007, 0.15)


@pytest.mark.parametrize("kw", [
    {"bb_period": 0}, {"bb_period": 1.5}, {"trend_sma": -1}, {"exit_sma": 0}, {"atr_period": 0},
    {"max_hold": 0}, {"bb_k": 0.0}, {"bb_k": float("nan")}, {"sl_atr": -1.0},
    {"sl_min": 0.05, "sl_max": 0.04}, {"tp_min": 0.06, "tp_max": 0.05}, {"sl_min": 0.0},
    {"min_target": -0.001}, {"max_daily_move": 0.0}, {"max_daily_move": float("inf")},
])
def test_invalid_params_are_rejected(kw):
    with pytest.raises(ValueError):
        RuleParams(**kw)


def test_params_are_frozen():
    with pytest.raises(AttributeError):
        RuleParams().bb_k = 3.0  # type: ignore[misc]


# --------------------------------------------------------------------------------------
# prepare(): causal indicator columns
# --------------------------------------------------------------------------------------


def test_prepare_keeps_ohlc_and_volume_and_index():
    raw = base_frame()
    out = BollingerRule(RuleParams()).prepare(raw)
    for col in ("Open", "High", "Low", "Close", "Volume"):
        pd.testing.assert_series_equal(out[col], raw[col])
    assert out.index.equals(raw.index)
    for col in ("mid", "sigma", "lower", "trend", "exit_mid", "atr", "sane"):
        assert col in out.columns
    assert out["sane"].dtype == bool


def test_prepare_works_without_volume():
    out = BollingerRule(RuleParams()).prepare(_frame_from_close(base_close(), volume=None))
    assert "Volume" not in out.columns
    assert out["sane"].iloc[-1]


def test_indicator_columns_match_the_indicators_module():
    raw = base_frame()
    p = RuleParams(bb_k=1.8)
    out = BollingerRule(p).prepare(raw)
    bands = ind.bollinger(raw["Close"], p.bb_period, p.bb_k)
    pd.testing.assert_series_equal(out["mid"], bands["mid"], check_names=False)
    pd.testing.assert_series_equal(out["lower"], bands["lower"], check_names=False)
    pd.testing.assert_series_equal(out["trend"], ind.sma(raw["Close"], 200), check_names=False)
    pd.testing.assert_series_equal(out["exit_mid"], ind.sma(raw["Close"], 20), check_names=False)
    pd.testing.assert_series_equal(
        out["atr"], ind.atr(raw["High"], raw["Low"], raw["Close"], 14), check_names=False)


def test_indicator_columns_on_hand_computed_values():
    close = np.array([10, 11, 12, 11, 10, 12, 13, 12, 11, 12], dtype=float)
    raw = _frame_from_close(close, spread=0.5)
    p = RuleParams(bb_period=4, bb_k=2.0, trend_sma=5, exit_sma=3, atr_period=3, max_hold=5)
    out = BollingerRule(p).prepare(raw)
    last4 = close[-4:]
    assert out["mid"].iloc[-1] == pytest.approx(last4.mean())
    assert out["sigma"].iloc[-1] == pytest.approx(last4.std(ddof=0))  # population std, as indicators
    assert out["lower"].iloc[-1] == pytest.approx(last4.mean() - 2.0 * last4.std(ddof=0))
    assert out["trend"].iloc[-1] == pytest.approx(close[-5:].mean())
    assert out["exit_mid"].iloc[-1] == pytest.approx(close[-3:].mean())
    # Wilder ATR(3): seed = mean of the first 3 true ranges, then avg += (tr - avg) / 3
    prev = np.r_[np.nan, close[:-1]]
    tr = np.nanmax(np.vstack([np.full(10, 1.0), np.abs(close + 0.5 - prev), np.abs(close - 0.5 - prev)]),
                   axis=0)
    tr[0] = 1.0  # first bar: no previous close, the range alone
    avg = tr[:3].mean()
    for x in tr[3:]:
        avg += (x - avg) / 3
    assert out["atr"].iloc[-1] == pytest.approx(avg, rel=1e-9)


def test_indicators_are_nan_during_warm_up():
    out = BollingerRule(RuleParams()).prepare(base_frame())
    assert out["trend"].iloc[:199].isna().all()
    assert out["trend"].iloc[199:].notna().all()
    assert out["mid"].iloc[:19].isna().all()


def test_sane_flags_big_move_and_next_day_is_fine_again():
    close = base_close(drop_to=112.0).copy()
    close[230] = close[229] * 1.20  # +20% day
    out = BollingerRule(RuleParams()).prepare(_frame_from_close(close))
    assert not out["sane"].iloc[230]
    assert not out["sane"].iloc[231]  # the fall back from +20% is a -17% move too
    assert out["sane"].iloc[232]


def test_sane_boundary_is_inclusive_at_15_percent():
    close = np.full(30, 100.0)
    close[10] = 114.9  # +14.9% from 100
    close[20] = 85.1  # -14.9% from 100 (index 19 is back at 100)
    out = BollingerRule(RuleParams()).prepare(_frame_from_close(close, volume=None))
    assert out["sane"].iloc[10]  # +14.9%
    assert out["sane"].iloc[20]  # -14.9%
    close[10] = 115.5
    out = BollingerRule(RuleParams()).prepare(_frame_from_close(close, volume=None))
    assert not out["sane"].iloc[10]


def test_sane_flags_stale_zero_volume_bar_only():
    raw = base_frame()
    raw.loc[raw.index[100], "Volume"] = 0.0
    raw.loc[raw.index[100], "Close"] = raw["Close"].iloc[99]  # unchanged price, no volume
    raw.loc[raw.index[120], "Volume"] = 0.0  # no volume but the price moved: still a real bar
    out = BollingerRule(RuleParams()).prepare(raw)
    assert not out["sane"].iloc[100]
    assert out["sane"].iloc[120]
    assert out["sane"].iloc[101]


def test_sane_flags_non_finite_ohlc():
    raw = base_frame()
    raw.loc[raw.index[150], "High"] = np.nan
    out = BollingerRule(RuleParams()).prepare(raw)
    assert not out["sane"].iloc[150]


def test_first_bar_is_never_sane():
    out = BollingerRule(RuleParams()).prepare(base_frame())
    assert not out["sane"].iloc[0]


# --------------------------------------------------------------------------------------
# candidates()
# --------------------------------------------------------------------------------------


def test_exactly_one_candidate_on_the_known_date_with_known_values():
    raw = base_frame()
    rule = BollingerRule(RuleParams())
    prepared = rule.prepare(raw)
    cands = all_candidates(rule, prepared)
    assert len(cands) == 1
    c = cands[0]
    t = raw.index[-1]
    assert isinstance(c, Candidate)
    assert (c.ticker, c.date) == ("A", t)

    close = raw["Close"].to_numpy()
    window = close[-20:]
    mid, sigma = window.mean(), window.std(ddof=0)
    lower = mid - 2.0 * sigma
    assert c.close == pytest.approx(109.5)
    assert c.mid == pytest.approx(mid)
    assert c.sigma == pytest.approx(sigma)
    assert c.lower == pytest.approx(lower)
    assert close[-1] < lower and close[-1] > close[-200:].mean()
    atr = ind.atr(raw["High"], raw["Low"], raw["Close"], 14).iloc[-1]
    assert c.atr == pytest.approx(atr)
    assert c.sl_pct == pytest.approx(min(max(2.5 * atr / 109.5, 0.015), 0.04))
    assert c.tp_pct == pytest.approx(min(max((mid - 109.5) / 109.5, 0.01), 0.05))
    assert 0.015 < c.sl_pct < 0.04 and 0.01 < c.tp_pct < 0.05  # inside the clamps: raw formulas
    assert c.depth == pytest.approx((lower - 109.5) / sigma)
    assert c.depth > 0


def test_no_candidate_on_the_other_days():
    rule = BollingerRule(RuleParams())
    prepared = rule.prepare(base_frame())
    t = prepared.index[-2]
    assert rule.candidates({"A": cut(prepared, t)}, t) == []


def test_no_candidate_without_a_row_at_date():
    rule = BollingerRule(RuleParams())
    prepared = rule.prepare(base_frame())
    other = prepared.index[-1] + pd.Timedelta(days=1)
    assert rule.candidates({"A": prepared}, other) == []
    earlier = prepared.index[-3]
    assert rule.candidates({"A": prepared.loc[:earlier]}, prepared.index[-1]) == []


def test_candidates_do_not_look_past_the_date():
    """Even when handed the whole frame, rows after ``date`` must not matter."""
    rule = BollingerRule(RuleParams())
    prepared = rule.prepare(base_frame())
    t = prepared.index[-1]
    expected = rule.candidates({"A": prepared}, t)
    extended = _frame_from_close(np.r_[base_close(), [150.0, 90.0, 300.0]])
    prepared_ext = rule.prepare(extended)
    assert rule.candidates({"A": prepared_ext}, t) == expected  # full frame incl. future rows


def test_appending_future_rows_changes_nothing_up_to_t():
    rule = BollingerRule(RuleParams())
    short = base_frame()
    long = _frame_from_close(np.r_[base_close(), np.linspace(60, 200, 30)])
    ps, pl = rule.prepare(short), rule.prepare(long)
    cols = ["mid", "sigma", "lower", "trend", "exit_mid", "atr", "sane"]
    pd.testing.assert_frame_equal(ps[cols], pl.loc[ps.index, cols])
    assert all_candidates(rule, ps) == all_candidates(rule, pl.loc[ps.index])


def test_no_candidate_when_close_is_not_above_the_trend():
    # a steady downtrend: the dip crosses the lower band but the price is under the 200-day mean
    i = np.arange(N_BASE)
    close = 200.0 - 0.2 * i + np.where(i % 2 == 1, 0.3, -0.3)
    close[-1] -= 3.0
    rule = BollingerRule(RuleParams())
    prepared = rule.prepare(_frame_from_close(close))
    last = prepared.iloc[-1]
    assert last["Close"] < last["lower"] and last["Close"] < last["trend"]
    assert all_candidates(rule, prepared) == []
    assert eligible_dip_days(prepared, prepared.index[0], prepared.index[-1]) == 0


def test_no_candidate_when_close_is_inside_the_bands_even_below_the_mean():
    rule = BollingerRule(RuleParams())
    prepared = rule.prepare(base_frame(drop_to=111.5))
    last = prepared.iloc[-1]
    assert last["lower"] < last["Close"] < last["exit_mid"]
    assert all_candidates(rule, prepared) == []
    # ...but it is a dip day for the random control (this bar is 0.44% from the mean, so the
    # pool is checked with the cost filter relaxed below the 0.7% default)
    relaxed = BollingerRule(RuleParams(min_target=0.004)).prepare(base_frame(drop_to=111.5))
    assert eligible_dip_days(relaxed, relaxed.index[-1], relaxed.index[-1]) == 1
    assert raw_signal_days(prepared, prepared.index[-1], prepared.index[-1]) == 0
    assert eligible_dip_days(prepared, prepared.index[-1], prepared.index[-1]) == 0  # default filter


def test_no_candidate_when_target_distance_is_below_the_cost_filter():
    # low-volatility series: the band is crossed but the mean is only ~0.2% away
    i = np.arange(N_BASE)
    close = 100.0 + 0.004 * i + np.where(i % 2 == 1, 0.01, -0.01)
    close[-1] = close[-2] - 0.2
    frame = _frame_from_close(close, spread=0.01)
    rule = BollingerRule(RuleParams())
    prepared = rule.prepare(frame)
    last = prepared.iloc[-1]
    assert last["Close"] < last["lower"] and last["Close"] > last["trend"]
    assert 0 < (last["mid"] - last["Close"]) / last["Close"] < 0.007
    assert all_candidates(rule, prepared) == []
    relaxed = BollingerRule(RuleParams(min_target=0.001))
    assert len(all_candidates(relaxed, relaxed.prepare(frame))) == 1


def test_target_distance_threshold_is_inclusive():
    prepared = BollingerRule(RuleParams()).prepare(base_frame())
    last = prepared.iloc[-1]
    d = (last["mid"] - last["Close"]) / last["Close"]
    assert d > 0.007
    for min_target, expected in [(d * 0.999, 1), (d * 1.001, 0)]:
        rule = BollingerRule(RuleParams(min_target=min_target))
        assert len(all_candidates(rule, rule.prepare(base_frame()))) == expected


def test_no_candidate_on_a_big_move_day():
    # the dip itself is a -20% day: not sane, so no signal
    close = base_close(drop_to=112.0 * 0.80)
    rule = BollingerRule(RuleParams())
    prepared = rule.prepare(_frame_from_close(close))
    assert not prepared["sane"].iloc[-1]
    assert prepared["Close"].iloc[-1] < prepared["lower"].iloc[-1]
    assert all_candidates(rule, prepared) == []


def test_no_candidate_on_a_stale_zero_volume_day():
    close = np.r_[base_close()[:-1], [109.5, 109.5]]  # a dip, then the same price again
    rule = BollingerRule(RuleParams())
    live = rule.prepare(_frame_from_close(close))
    assert [c.date for c in all_candidates(rule, live)] == list(live.index[-2:])
    raw = _frame_from_close(close)
    raw.loc[raw.index[-1], "Volume"] = 0.0  # second day: unchanged price and no volume
    stale = rule.prepare(raw)
    assert not stale["sane"].iloc[-1]
    assert [c.date for c in all_candidates(rule, stale)] == [stale.index[-2]]


def test_no_candidate_while_indicators_are_nan():
    rule = BollingerRule(RuleParams())
    # a missing close inside the window leaves the band and the averages undefined
    raw = base_frame()
    raw.loc[raw.index[245], "Close"] = np.nan
    prepared = rule.prepare(raw)
    assert np.isnan(prepared["mid"].iloc[-1]) and np.isnan(prepared["trend"].iloc[-1])
    assert all_candidates(rule, prepared) == []
    # the first 200 rows never produce candidates because the trend average does not exist yet
    deep = _frame_from_close(np.r_[base_close(n=150)[:-1], [50.0]])
    assert all_candidates(rule, rule.prepare(deep)) == []


def test_flat_prices_give_no_candidates_and_no_error():
    rule = BollingerRule(RuleParams())
    prepared = rule.prepare(_frame_from_close(np.full(260, 100.0), spread=0.0))
    assert (prepared["sigma"].dropna() == 0).all()
    assert all_candidates(rule, prepared) == []


@pytest.mark.parametrize("kw,field,expected", [
    ({"sl_atr": 0.1}, "sl_pct", 0.015),
    ({"sl_atr": 50.0}, "sl_pct", 0.04),
    ({"tp_min": 0.03, "tp_max": 0.05}, "tp_pct", 0.03),
    ({"tp_min": 0.001, "tp_max": 0.015}, "tp_pct", 0.015),
])
def test_sl_tp_are_clamped_on_both_ends(kw, field, expected):
    rule = BollingerRule(RuleParams(**kw))
    (c,) = all_candidates(rule, rule.prepare(base_frame()))
    assert getattr(c, field) == pytest.approx(expected)


def test_candidates_for_several_instruments_are_sorted_by_ticker_input_and_independent():
    rule = BollingerRule(RuleParams())
    p = rule.prepare(base_frame())
    quiet = rule.prepare(_frame_from_close(base_close(drop_to=112.5)))  # no dip
    t = p.index[-1]
    got = rule.candidates({"B": quiet, "Z": p, "A": p}, t)
    assert [c.ticker for c in got] == ["A", "Z"]


# --------------------------------------------------------------------------------------
# exit_reason()
# --------------------------------------------------------------------------------------


def _row(close, exit_mid):
    return pd.Series({"Close": close, "exit_mid": exit_mid}, name=pd.Timestamp("2024-02-01"))


def test_exit_media_when_close_is_above_exit_mean():
    rule = BollingerRule(RuleParams())
    assert rule.exit_reason(_row(101.0, 100.0), make_position(3)) == "media"


def test_no_exit_when_close_equals_the_mean_or_is_below():
    rule = BollingerRule(RuleParams())
    assert rule.exit_reason(_row(100.0, 100.0), make_position(3)) is None
    assert rule.exit_reason(_row(99.0, 100.0), make_position(3)) is None


def test_exit_tempo_boundary_at_15_bars():
    rule = BollingerRule(RuleParams())
    assert rule.exit_reason(_row(99.0, 100.0), make_position(14)) is None
    assert rule.exit_reason(_row(99.0, 100.0), make_position(15)) == "tempo"
    assert rule.exit_reason(_row(99.0, 100.0), make_position(16)) == "tempo"


def test_media_wins_over_tempo():
    rule = BollingerRule(RuleParams())
    assert rule.exit_reason(_row(101.0, 100.0), make_position(15)) == "media"


def test_exit_with_nan_mean_only_uses_time():
    rule = BollingerRule(RuleParams())
    assert rule.exit_reason(_row(101.0, float("nan")), make_position(3)) is None
    assert rule.exit_reason(_row(101.0, float("nan")), make_position(15)) == "tempo"


def test_exit_respects_a_custom_max_hold():
    rule = BollingerRule(RuleParams(max_hold=5))
    assert rule.exit_reason(_row(99.0, 100.0), make_position(4)) is None
    assert rule.exit_reason(_row(99.0, 100.0), make_position(5)) == "tempo"


# --------------------------------------------------------------------------------------
# Helper day counters
# --------------------------------------------------------------------------------------


def test_raw_signal_days_counts_candidate_days_in_the_window():
    data = wave_data(1)
    rule = BollingerRule(RuleParams())
    for tk, raw in data.items():
        prepared = rule.prepare(raw)
        cands = all_candidates(rule, prepared, tk)
        start, end = prepared.index[0], prepared.index[-1]
        assert raw_signal_days(prepared, start, end) == len(cands)
        mid_window = (prepared.index[250], prepared.index[330])
        in_window = [c for c in cands if mid_window[0] <= c.date <= mid_window[1]]
        assert raw_signal_days(prepared, *mid_window) == len(in_window)
    assert sum(raw_signal_days(rule.prepare(r), r.index[0], r.index[-1]) for r in data.values()) > 0


def test_eligible_dip_days_is_a_superset_of_raw_signal_days():
    data = wave_data(2)
    rule = BollingerRule(RuleParams())
    for raw in data.values():
        prepared = rule.prepare(raw)
        s, e = prepared.index[0], prepared.index[-1]
        raw_n, elig_n = raw_signal_days(prepared, s, e), eligible_dip_days(prepared, s, e)
        assert elig_n >= raw_n
    assert any(eligible_dip_days(rule.prepare(r), r.index[0], r.index[-1])
               > raw_signal_days(rule.prepare(r), r.index[0], r.index[-1]) for r in data.values())


def test_day_counters_use_string_dates_and_empty_windows():
    rule = BollingerRule(RuleParams())
    prepared = rule.prepare(base_frame())
    assert raw_signal_days(prepared, "2000-01-01", "2000-12-31") == 0
    assert eligible_dip_days(prepared, "2000-01-01", "2000-12-31") == 0
    last = str(prepared.index[-1].date())
    assert raw_signal_days(prepared, last, last) == 1


# --------------------------------------------------------------------------------------
# RandomDipRule
# --------------------------------------------------------------------------------------


def _random_candidates(rule, data, order=None):
    prepared = {tk: rule.prepare(df) for tk, df in data.items()}
    tickers = list(order or prepared)
    dates = sorted(set().union(*[p.index for p in prepared.values()]))
    out = []
    for d in dates:
        frames = {tk: prepared[tk].loc[:d] for tk in tickers}
        out += [(c.ticker, c.date, c.depth) for c in rule.candidates(frames, d)]
    return sorted(out), prepared


def test_random_rule_is_deterministic_for_a_seed():
    data = wave_data(3)
    probs = dict.fromkeys(data, 0.5)
    a, _ = _random_candidates(RandomDipRule(RuleParams(), probs, seed=7), data)
    b, _ = _random_candidates(RandomDipRule(RuleParams(), probs, seed=7), data)
    c, _ = _random_candidates(RandomDipRule(RuleParams(), probs, seed=8), data)
    assert a == b and len(a) > 0
    assert a != c


def test_random_rule_does_not_depend_on_the_visiting_order():
    data = wave_data(4)
    probs = dict.fromkeys(data, 0.5)
    rule = RandomDipRule(RuleParams(), probs, seed=11)
    forward, _ = _random_candidates(rule, data, order=list(data))
    backward, _ = _random_candidates(RandomDipRule(RuleParams(), probs, seed=11), data,
                                     order=list(reversed(list(data))))
    assert forward == backward


def test_random_rule_probability_zero_gives_nothing():
    data = wave_data(5)
    got, _ = _random_candidates(RandomDipRule(RuleParams(), dict.fromkeys(data, 0.0), seed=1), data)
    assert got == []


def test_random_rule_probability_one_hits_every_eligible_dip_day():
    data = wave_data(6)
    rule = RandomDipRule(RuleParams(), dict.fromkeys(data, 1.0), seed=1)
    got, prepared = _random_candidates(rule, data)
    expected = sum(eligible_dip_days(p, p.index[0], p.index[-1]) for p in prepared.values())
    assert len(got) == expected > 0


def test_random_rule_missing_ticker_probability_is_zero():
    data = wave_data(6)
    got, _ = _random_candidates(RandomDipRule(RuleParams(), {"T0": 1.0}, seed=1), data)
    assert got and {tk for tk, _, _ in got} == {"T0"}


def test_random_rule_intermediate_probability_selects_roughly_that_share():
    data = wave_data(7, n=900, tickers=4)
    full, _ = _random_candidates(RandomDipRule(RuleParams(), dict.fromkeys(data, 1.0), seed=3), data)
    half, _ = _random_candidates(RandomDipRule(RuleParams(), dict.fromkeys(data, 0.5), seed=3), data)
    assert len(full) > 60
    assert 0.3 * len(full) < len(half) < 0.7 * len(full)
    assert set(half) <= set(full)  # same draw per (seed, ticker, date): a lower p only drops days


def test_random_candidates_are_dips_below_the_20_day_mean_above_trend_with_target_and_formulas():
    data = wave_data(8)
    p = RuleParams()
    rule = RandomDipRule(p, dict.fromkeys(data, 1.0), seed=2)
    prepared = {tk: rule.prepare(df) for tk, df in data.items()}
    n = 0
    for tk, pf in prepared.items():
        for d in pf.index:
            for c in rule.candidates({tk: pf.loc[:d]}, d):
                row = pf.loc[d]
                n += 1
                assert row["sane"] and c.close < row["exit_mid"] and c.close > row["trend"]
                assert (c.mid - c.close) / c.close >= p.min_target
                assert c.sl_pct == pytest.approx(min(max(2.5 * row["atr"] / c.close, 0.015), 0.04))
                assert c.tp_pct == pytest.approx(min(max((c.mid - c.close) / c.close, 0.01), 0.05))
                assert math.isfinite(c.depth)
    assert n > 0


def test_random_rule_shares_prepare_and_exit_with_bollinger():
    p = RuleParams()
    raw = wave_data(9)["T0"]
    b, r = BollingerRule(p), RandomDipRule(p, {"T0": 0.1}, seed=1)
    pd.testing.assert_frame_equal(b.prepare(raw), r.prepare(raw))
    row = _row(101.0, 100.0)
    assert r.exit_reason(row, make_position(3)) == b.exit_reason(row, make_position(3)) == "media"
    assert r.exit_reason(_row(99.0, 100.0), make_position(15)) == "tempo"


@pytest.mark.parametrize("probs", [{"A": -0.1}, {"A": 1.5}, {"A": float("nan")}])
def test_random_rule_rejects_invalid_probabilities(probs):
    with pytest.raises(ValueError):
        RandomDipRule(RuleParams(), probs, seed=1)
