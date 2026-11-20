"""Quant metrics, each checked against an independent plain-loop or closed-form reference."""

import json
import math
import warnings

import numpy as np
import pandas as pd
import pytest

from tradingagents.quant import metrics as m
from tradingagents.quant.util import to_jsonable


def _rets(n=300, seed=1, drift=0.0004, vol=0.01, start="2021-01-04"):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(start, periods=n)
    return pd.Series(rng.normal(drift, vol, n), index=idx)


def _equity(r, start=100.0):
    vals, v = [], start
    for x in r:
        v *= 1 + x
        vals.append(v)
    return pd.Series(vals, index=r.index)


def _mean(xs):
    return sum(xs) / len(xs)


def _std(xs):
    mu = _mean(xs)
    return math.sqrt(sum((x - mu) ** 2 for x in xs) / (len(xs) - 1))


@pytest.mark.unit
def test_simple_and_log_returns_drop_first_row_and_do_not_pad():
    p = pd.Series([100.0, 110.0, np.nan, 121.0, 100.0],
                  index=pd.date_range("2024-01-01", periods=5))
    r = m.simple_returns(p)
    assert len(r) == 4
    assert r.iloc[0] == pytest.approx(0.1)
    assert math.isnan(r.iloc[1]) and math.isnan(r.iloc[2])
    assert r.iloc[3] == pytest.approx(100 / 121 - 1)
    lr = m.log_returns(p)
    assert lr.iloc[0] == pytest.approx(math.log(1.1))
    assert math.isnan(lr.iloc[1])
    frame = m.simple_returns(pd.DataFrame({"a": [1.0, 2.0, 3.0], "b": [2.0, 2.0, 1.0]}))
    assert frame.shape == (2, 2) and frame["b"].tolist() == [0.0, -0.5]


@pytest.mark.unit
def test_equity_from_returns_round_trip():
    r = _rets(50)
    e = m.equity_from_returns(r, start=200.0)
    assert e.iloc[0] == pytest.approx(200 * (1 + r.iloc[0]))
    assert e.iloc[-1] == pytest.approx(200 * np.prod(1 + r.to_numpy()))
    back = m.simple_returns(pd.concat([pd.Series([200.0], index=[r.index[0] - pd.Timedelta(days=1)]), e]))
    assert back.to_numpy() == pytest.approx(r.to_numpy())


@pytest.mark.unit
def test_constant_growth_gives_growth_rate_and_no_drawdown():
    idx = pd.date_range("2020-01-01", periods=731, freq="D")
    mu = 0.0005
    eq = pd.Series(100 * np.exp(mu * np.arange(731)), index=idx)
    assert m.cagr(eq) == pytest.approx(math.exp(mu * 365.25) - 1, rel=1e-12)
    assert m.total_return(eq) == pytest.approx(math.exp(mu * 730) - 1)
    assert m.max_drawdown(eq) == 0
    assert m.time_under_water(eq) == 0
    assert m.ulcer_index(eq) == 0
    assert (m.drawdown_series(eq) == 0).all()
    assert m.drawdown_table(eq).empty
    assert math.isnan(m.calmar(eq))
    assert math.isnan(m.sharpe(m.simple_returns(eq) * 0 + 0.001))


@pytest.mark.unit
def test_cagr_uses_calendar_time_not_observation_count():
    eq = pd.Series([100.0, 121.0], index=pd.to_datetime(["2020-01-01", "2022-01-01"]))
    days = 731
    assert m.cagr(eq) == pytest.approx(1.21 ** (365.25 / days) - 1)
    assert math.isnan(m.cagr(eq.iloc[:1]))
    assert m.cagr(pd.Series([100.0, 0.0], index=eq.index)) == -1.0


@pytest.mark.unit
def test_volatility_sharpe_sortino_match_loops():
    r = _rets(400, seed=3)
    ppy = 252
    xs = r.tolist()
    assert m.ann_volatility(r) == pytest.approx(_std(xs) * math.sqrt(ppy))
    rf = 0.03
    excess = [x - rf / ppy for x in xs]
    assert m.sharpe(r, rf) == pytest.approx(_mean(excess) / _std(xs) * math.sqrt(ppy))
    assert m.sharpe(r, rf, ppy=365) == pytest.approx(
        _mean([x - rf / 365 for x in xs]) / _std(xs) * math.sqrt(365))
    dd = math.sqrt(sum(min(x - rf / ppy, 0.0) ** 2 for x in xs) / len(xs)) * math.sqrt(ppy)
    assert m.downside_deviation(r, mar=rf) == pytest.approx(dd)
    assert m.sortino(r, rf) == pytest.approx(_mean(excess) * ppy / dd)
    assert m.downside_deviation(r.abs()) == 0
    assert math.isnan(m.sortino(r.abs()))


@pytest.mark.unit
def test_short_series_give_nan():
    r = _rets(2)
    assert math.isnan(m.sharpe(r)) and math.isnan(m.sortino(r))
    assert math.isnan(m.ann_volatility(r))
    assert math.isnan(m.var_historical(r.iloc[:1]))
    assert math.isnan(m.max_drawdown(pd.Series(dtype=float)))
    assert math.isnan(m.skewness(r)) and math.isnan(m.excess_kurtosis(r))


@pytest.mark.unit
def test_cagr_over_a_tiny_span_is_nan_not_an_overflow():
    idx = pd.to_datetime(["2024-01-01", "2024-01-02"])
    assert math.isnan(m.cagr(pd.Series([1.0, 100.0], index=idx)))
    hourly = pd.to_datetime(["2024-01-01 10:00", "2024-01-01 11:00"])
    assert math.isnan(m.cagr(pd.Series([1.0, 1.5], index=hourly)))
    assert m.cagr(pd.Series([1.0, 1.001], index=idx)) == pytest.approx(1.001 ** 365.25 - 1)


@pytest.mark.unit
def test_crypto_and_weekly_data_annualise_with_their_own_frequency():
    rng = np.random.default_rng(4)
    daily = pd.Series(rng.normal(0.001, 0.03, 120),
                      index=pd.date_range("2024-01-01", periods=120, freq="D"))
    xs = daily.tolist()
    assert m.ann_volatility(daily) == pytest.approx(_std(xs) * math.sqrt(365))
    assert m.sharpe(daily) == pytest.approx(_mean(xs) / _std(xs) * math.sqrt(365))
    week = pd.Series(rng.normal(0.001, 0.03, 7), index=pd.date_range("2024-03-01", periods=7))
    assert m.ann_volatility(week) == pytest.approx(_std(week.tolist()) * math.sqrt(365))
    weekly = pd.Series(rng.normal(0.002, 0.02, 104),
                       index=pd.date_range("2022-01-07", periods=104, freq="W-FRI"))
    assert m.ann_volatility(weekly) == pytest.approx(_std(weekly.tolist()) * math.sqrt(52))
    five_days = pd.Series([0.01, -0.02, 0.015, 0.0, 0.005],
                          index=pd.bdate_range("2024-01-01", periods=5))
    assert m.ann_volatility(five_days) == pytest.approx(_std(five_days.tolist()) * math.sqrt(252))


@pytest.mark.unit
def test_degenerate_inputs_give_nan_without_exceptions_or_warnings():
    idx = pd.bdate_range("2024-01-01", periods=8)
    with_inf = pd.Series([0.01, np.inf, -0.02, 0.03, -np.inf, 0.0, 0.01, -0.01], index=idx)
    dup = pd.Series([0.01, 0.02, -0.01, 0.0], index=idx[[0, 1, 1, 2]])
    zero_equity = pd.Series([1.0, 0.5, 0.0, 0.0, 0.1, 0.2], index=idx[:6])
    negative_equity = pd.Series([1.0, 2.0, -0.5, 1.0, 3.0], index=idx[:5])
    constant = pd.Series(0.001, index=idx)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert m.ann_volatility(with_inf) == pytest.approx(
            _std([0.01, -0.02, 0.03, 0.0, 0.01, -0.01]) * math.sqrt(252))
        assert math.isfinite(m.var_historical(with_inf))
        assert math.isfinite(m.cvar_historical(with_inf))
        assert m.beta_alpha(dup, dup)["n"] == 3
        assert math.isnan(m.sharpe(constant)) and math.isnan(m.sortino(constant))
        for curve in (zero_equity, negative_equity, pd.Series(dtype=float),
                      pd.Series([np.nan] * 5, index=idx[:5])):
            s = m.summary(curve, zero_equity)
            json.dumps(to_jsonable(s), allow_nan=False)
        assert m.drawdown_table(pd.Series([np.nan] * 3, index=idx[:3])).empty
        assert m.annual_returns(pd.Series(dtype=float)).empty


@pytest.mark.unit
def test_beta_does_not_need_a_date_index():
    r = pd.Series([0.01, -0.02, 0.03, 0.0, 0.02])
    b = pd.Series([0.005, -0.01, 0.015, 0.0, 0.01])
    out = m.beta_alpha(r, b)
    assert out["beta"] == pytest.approx(2.0)
    assert out["correlation"] == pytest.approx(1.0)
    assert math.isnan(out["alpha"])
    assert m.beta_alpha(r, b, ppy=252)["alpha"] == pytest.approx(0.0, abs=1e-12)


@pytest.mark.unit
def test_rolling_windows_must_be_positive_integers():
    r = _rets(40)
    e = _equity(r)
    for bad in (0, -5, 2.5, True):
        with pytest.raises(ValueError, match="finestra"):
            m.rolling_return(e, bad)
        with pytest.raises(ValueError, match="finestra"):
            m.rolling_volatility(r, bad)
        with pytest.raises(ValueError, match="finestra"):
            m.rolling_sharpe(r, bad)
        with pytest.raises(ValueError, match="finestra"):
            m.rolling_beta(r, r, bad)
    assert m.rolling_return(e, np.int64(5)).notna().sum() == len(e) - 5


HAND_PATH = [100, 110, 99, 105, 110, 120, 90, 95, 100]


def _hand_equity():
    return pd.Series(HAND_PATH, index=pd.date_range("2024-01-01", periods=len(HAND_PATH)),
                     dtype=float)


@pytest.mark.unit
def test_drawdown_series_and_max_drawdown_hand_path():
    e = _hand_equity()
    dd = m.drawdown_series(e)
    peak, expected = -1.0, []
    for v in HAND_PATH:
        peak = max(peak, v)
        expected.append(v / peak - 1)
    assert dd.tolist() == pytest.approx(expected)
    assert (dd <= 0).all()
    assert m.max_drawdown(e) == pytest.approx(-0.25)
    assert m.time_under_water(e) == pytest.approx(5 / 9)
    assert m.ulcer_index(e) == pytest.approx(math.sqrt(sum(x * x for x in expected) / 9))


@pytest.mark.unit
def test_drawdown_table_lists_separate_episodes_deepest_first():
    e = _hand_equity()
    t = m.drawdown_table(e)
    assert list(t.columns) == ["peak", "trough", "recovery", "depth", "days_to_trough",
                               "days_to_recover"]
    assert len(t) == 2
    first, second = t.iloc[0], t.iloc[1]
    assert first["peak"] == e.index[5] and first["trough"] == e.index[6]
    assert pd.isna(first["recovery"]) and math.isnan(first["days_to_recover"])
    assert first["depth"] == pytest.approx(-0.25) and first["days_to_trough"] == 1
    assert second["peak"] == e.index[1] and second["trough"] == e.index[2]
    assert second["recovery"] == e.index[4]
    assert second["depth"] == pytest.approx(-0.10)
    assert second["days_to_trough"] == 1 and second["days_to_recover"] == 2
    assert len(m.drawdown_table(e, top=1)) == 1
    assert m.calmar(e) == pytest.approx(m.cagr(e) / 0.25)


@pytest.mark.unit
def test_var_and_cvar_historical():
    r = pd.Series(np.arange(-10, 90) / 100.0, index=pd.bdate_range("2024-01-01", periods=100))
    xs = sorted(r.tolist())
    pos = 0.05 * (len(xs) - 1)
    lo = int(pos)
    var = xs[lo] + (xs[lo + 1] - xs[lo]) * (pos - lo)
    assert m.var_historical(r, 0.95) == pytest.approx(var)
    assert m.var_historical(r, 0.95) < 0
    tail = [x for x in xs if x <= var]
    assert m.cvar_historical(r, 0.95) == pytest.approx(_mean(tail))
    assert m.cvar_historical(r, 0.95) <= m.var_historical(r, 0.95)


@pytest.mark.unit
def test_levered_copy_has_beta_two_and_r2_one():
    b = _rets(250, seed=5)
    out = m.beta_alpha(2 * b, b)
    assert out["beta"] == pytest.approx(2.0)
    assert out["r2"] == pytest.approx(1.0)
    assert out["correlation"] == pytest.approx(1.0)
    assert out["alpha"] == pytest.approx(0.0, abs=1e-9)
    assert out["n"] == 250
    with_rf = m.beta_alpha(2 * b, b, rf=0.04)
    assert with_rf["beta"] == pytest.approx(2.0)
    assert with_rf["alpha"] == pytest.approx(0.04)


@pytest.mark.unit
def test_beta_alpha_matches_loop_ols_and_aligns_dates():
    b = _rets(260, seed=7)
    noise = _rets(260, seed=8, drift=0.0, vol=0.004)
    r = 0.0002 + 1.3 * b + noise
    xs, ys = b.tolist(), r.tolist()
    mx, my = _mean(xs), _mean(ys)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    beta = sxy / sxx
    out = m.beta_alpha(r, b)
    assert out["beta"] == pytest.approx(beta)
    assert out["alpha"] == pytest.approx((my - beta * mx) * 252)
    assert out["r2"] == pytest.approx(sxy**2 / (sxx * syy))
    assert out["correlation"] == pytest.approx(sxy / math.sqrt(sxx * syy))
    shifted = m.beta_alpha(r.iloc[:-20], b.iloc[10:])
    assert shifted["n"] == 230
    assert math.isnan(m.beta_alpha(r.iloc[:2], b.iloc[:2])["beta"])


@pytest.mark.unit
def test_tracking_error_information_ratio_and_capture():
    b = _rets(300, seed=11)
    r = b + _rets(300, seed=12, drift=0.0003, vol=0.003)
    active = [x - y for x, y in zip(r.tolist(), b.tolist(), strict=True)]
    te = _std(active) * math.sqrt(252)
    assert m.tracking_error(r, b) == pytest.approx(te)
    assert m.information_ratio(r, b) == pytest.approx(_mean(active) * 252 / te)
    up = [(x, y) for x, y in zip(r.tolist(), b.tolist(), strict=True) if y > 0]
    down = [(x, y) for x, y in zip(r.tolist(), b.tolist(), strict=True) if y < 0]
    cap = m.capture(r, b)
    assert cap["up"] == pytest.approx(_mean([x for x, _ in up]) / _mean([y for _, y in up]))
    assert cap["down"] == pytest.approx(_mean([x for x, _ in down]) / _mean([y for _, y in down]))
    assert m.capture(b, b) == {"up": pytest.approx(1.0), "down": pytest.approx(1.0)}
    assert math.isnan(m.information_ratio(b, b))


@pytest.mark.unit
def test_annual_and_monthly_tables_on_tiny_series():
    idx = pd.to_datetime(["2023-12-29", "2024-01-15", "2024-01-31", "2024-02-29", "2024-12-31",
                          "2025-01-31", "2025-03-31"])
    e = pd.Series([100.0, 105.0, 110.0, 99.0, 121.0, 133.1, 120.0], index=idx)
    ann = m.annual_returns(e)
    assert ann.index.tolist() == [2023, 2024, 2025]
    assert ann.loc[2023] == pytest.approx(0.0)
    assert ann.loc[2024] == pytest.approx(0.21)
    assert ann.loc[2025] == pytest.approx(120 / 121 - 1)
    mt = m.monthly_returns_table(e)
    assert mt.index.tolist() == [2023, 2024, 2025]
    assert mt.columns.tolist() == list(range(1, 13))
    assert mt.loc[2023, 12] == pytest.approx(0.0)
    assert mt.loc[2024, 1] == pytest.approx(0.10)
    assert mt.loc[2024, 2] == pytest.approx(99 / 110 - 1)
    assert mt.loc[2024, 12] == pytest.approx(121 / 99 - 1)
    assert mt.loc[2025, 1] == pytest.approx(133.1 / 121 - 1)
    assert mt.loc[2025, 3] == pytest.approx(120 / 133.1 - 1)
    assert mt.loc[2024].isna().sum() == 9
    assert mt.dtypes.eq(float).all()


@pytest.mark.unit
def test_first_period_is_measured_from_first_value():
    e = pd.Series([50.0, 60.0, 66.0], index=pd.to_datetime(["2024-03-10", "2024-03-20", "2024-04-05"]))
    mt = m.monthly_returns_table(e)
    assert mt.loc[2024, 3] == pytest.approx(0.2)
    assert mt.loc[2024, 4] == pytest.approx(0.1)
    assert m.annual_returns(e).loc[2024] == pytest.approx(0.32)


@pytest.mark.unit
def test_rolling_functions_match_loops():
    r = _rets(120, seed=21)
    b = _rets(120, seed=22)
    e = _equity(r)
    w = 20
    rr = m.rolling_return(e, w)
    assert rr.iloc[:w].isna().all()
    assert rr.iloc[-1] == pytest.approx(e.iloc[-1] / e.iloc[-1 - w] - 1)
    xs = r.tolist()
    vol = m.rolling_volatility(r, w)
    assert vol.iloc[w - 2] != vol.iloc[w - 2] and vol.iloc[w - 1] == pytest.approx(
        _std(xs[:w]) * math.sqrt(252))
    assert vol.iloc[-1] == pytest.approx(_std(xs[-w:]) * math.sqrt(252))
    rs = m.rolling_sharpe(r, w, rf=0.02)
    seg = xs[-w:]
    assert rs.iloc[-1] == pytest.approx(
        _mean([x - 0.02 / 252 for x in seg]) / _std(seg) * math.sqrt(252))
    rb = m.rolling_beta(r, b, w)
    sx, sy = b.tolist()[-w:], seg
    mx, my = _mean(sx), _mean(sy)
    beta = sum((x - mx) * (y - my) for x, y in zip(sx, sy, strict=True)) / sum(
        (x - mx) ** 2 for x in sx)
    assert rb.iloc[-1] == pytest.approx(beta)
    assert rb.iloc[: w - 1].isna().all()


@pytest.mark.unit
def test_skewness_and_kurtosis_closed_forms():
    r = _rets(200, seed=31, vol=0.02)
    xs = r.tolist()
    n, mu = len(xs), _mean(xs)
    s = _std(xs)
    g1 = sum(((x - mu) / s) ** 3 for x in xs) * n / ((n - 1) * (n - 2))
    k = (sum(((x - mu) / s) ** 4 for x in xs) * n * (n + 1) / ((n - 1) * (n - 2) * (n - 3))
         - 3 * (n - 1) ** 2 / ((n - 2) * (n - 3)))
    assert m.skewness(r) == pytest.approx(g1)
    assert m.excess_kurtosis(r) == pytest.approx(k)


@pytest.mark.unit
def test_correlation_matrix():
    a = _rets(100, seed=41)
    df = pd.DataFrame({"a": a, "b": -a, "c": _rets(100, seed=42)})
    c = m.correlation_matrix(df)
    assert c.loc["a", "b"] == pytest.approx(-1.0)
    assert c.loc["a", "a"] == pytest.approx(1.0)
    assert c.loc["a", "c"] == pytest.approx(c.loc["c", "a"])


@pytest.mark.unit
def test_xirr_known_cashflows():
    one_year = pd.Series([-1000.0, 1100.0], index=pd.to_datetime(["2020-01-01", "2021-01-01"]))
    assert m.xirr(one_year) == pytest.approx(1.1 ** (365.25 / 366) - 1, abs=1e-9)
    two_years = pd.Series([-1000.0, 1210.0], index=pd.to_datetime(["2019-01-01", "2021-01-01"]))
    assert m.xirr(two_years) == pytest.approx(1.21 ** (365.25 / 731) - 1, abs=1e-9)
    loss = pd.Series([-1000.0, 500.0], index=pd.to_datetime(["2020-01-01", "2021-01-01"]))
    assert m.xirr(loss) == pytest.approx(0.5 ** (365.25 / 366) - 1, abs=1e-9)


@pytest.mark.unit
def test_xirr_multiple_flows_solves_the_equation():
    cf = pd.Series([-1000.0, -500.0, -500.0, 2300.0],
                   index=pd.to_datetime(["2020-01-01", "2020-07-01", "2021-01-01", "2022-01-01"]))
    rate = m.xirr(cf)
    t0 = cf.index[0]
    npv = sum(v / (1 + rate) ** ((d - t0).days / 365.25) for d, v in cf.items())
    assert abs(npv) < 1e-6
    assert 0 < rate < 1


@pytest.mark.unit
def test_xirr_without_sign_change_is_nan():
    idx = pd.to_datetime(["2020-01-01", "2021-01-01"])
    assert math.isnan(m.xirr(pd.Series([100.0, 50.0], index=idx)))
    assert math.isnan(m.xirr(pd.Series([-100.0, -50.0], index=idx)))
    assert math.isnan(m.xirr(pd.Series([-100.0], index=idx[:1])))


@pytest.mark.unit
def test_xirr_edge_cases():
    same_day = pd.Series([-100.0, 100.0], index=pd.to_datetime(["2024-01-01", "2024-01-01"]))
    assert math.isnan(m.xirr(same_day))
    as_text = pd.Series([-1000.0, 1100.0], index=["2020-01-01", "2021-01-01"])
    assert m.xirr(as_text) == pytest.approx(1.1 ** (365.25 / 366) - 1, abs=1e-9)
    assert math.isnan(m.xirr(pd.Series([-1.0, 2.0], index=["a", "b"])))
    long = pd.Series([-100.0, 100.0, 50.0],
                     index=pd.to_datetime(["1900-01-01", "1990-01-01", "2020-01-01"]))
    rate = m.xirr(long)
    t = [(d - long.index[0]).days / 365.25 for d in long.index]
    assert abs(sum(v / (1 + rate) ** ti for v, ti in zip(long, t, strict=True))) < 1e-6
    wiped = pd.Series([-100.0, 0.0001], index=pd.to_datetime(["2020-01-01", "2021-01-01"]))
    assert m.xirr(wiped) == pytest.approx(1e-6 ** (365.25 / 366) - 1, abs=1e-9)
    with_gaps = pd.Series([-1000.0, np.nan, 0.0, 1100.0],
                          index=pd.to_datetime(["2020-01-01", "2020-06-01", "2020-07-01", "2021-01-01"]))
    assert m.xirr(with_gaps) == pytest.approx(1.1 ** (365.25 / 366) - 1, abs=1e-9)


SUMMARY_KEYS = {
    "start", "end", "years", "total_return", "cagr", "volatility", "sharpe", "sortino",
    "max_drawdown", "max_drawdown_peak", "max_drawdown_trough", "max_drawdown_recovery", "calmar",
    "ulcer", "time_under_water", "var_95", "cvar_95", "best_day", "worst_day", "best_month",
    "worst_month", "best_year", "worst_year", "positive_months", "skew", "kurtosis",
}
BENCH_KEYS = {
    "beta", "alpha", "r2", "correlation", "tracking_error", "information_ratio", "up_capture",
    "down_capture", "excess_cagr", "benchmark_cagr", "benchmark_max_drawdown",
}


@pytest.mark.unit
def test_summary_keys_values_and_json_safety():
    r = _rets(600, seed=51)
    e = _equity(r)
    s = m.summary(e)
    assert set(s) == SUMMARY_KEYS
    assert s["start"] == e.index[0].date().isoformat() and s["end"] == e.index[-1].date().isoformat()
    assert s["total_return"] == pytest.approx(e.iloc[-1] / e.iloc[0] - 1)
    assert s["cagr"] == pytest.approx(m.cagr(e))
    assert s["max_drawdown"] == pytest.approx(m.max_drawdown(e)) and s["max_drawdown"] < 0
    assert s["max_drawdown_peak"] < s["max_drawdown_trough"]
    assert s["best_day"] == pytest.approx(m.simple_returns(e).max())
    assert 0 <= s["positive_months"] <= 1
    assert s["years"] == pytest.approx((e.index[-1] - e.index[0]).days / 365.25)
    text = json.dumps(to_jsonable(s), allow_nan=False)
    assert "NaN" not in text


@pytest.mark.unit
def test_summary_with_benchmark():
    b_r = _rets(500, seed=61)
    e_b = _equity(b_r)
    e = _equity(2 * b_r)
    s = m.summary(e, e_b, rf=0.02)
    assert set(s) == SUMMARY_KEYS | BENCH_KEYS
    assert s["beta"] == pytest.approx(2.0)
    assert s["r2"] == pytest.approx(1.0)
    assert s["correlation"] == pytest.approx(1.0)
    assert s["benchmark_cagr"] == pytest.approx(m.cagr(e_b))
    assert s["excess_cagr"] == pytest.approx(m.cagr(e) - m.cagr(e_b))
    assert s["benchmark_max_drawdown"] == pytest.approx(m.max_drawdown(e_b))
    assert s["up_capture"] == pytest.approx(2.0) and s["down_capture"] == pytest.approx(2.0)
    json.dumps(to_jsonable(s), allow_nan=False)


@pytest.mark.unit
def test_summary_benchmark_on_partially_overlapping_dates():
    b_r = _rets(300, seed=71)
    e_b = _equity(b_r)
    e = _equity(b_r).iloc[50:]
    s = m.summary(e, e_b)
    assert s["beta"] == pytest.approx(1.0)
    assert s["excess_cagr"] == pytest.approx(0.0, abs=1e-9)
    assert math.isnan(m.summary(e, e_b.iloc[:2])["beta"])


@pytest.mark.unit
def test_summary_short_series_is_all_nan_but_complete():
    e = pd.Series([1.0, 1.1], index=pd.date_range("2024-01-01", periods=2))
    s = m.summary(e, e)
    assert set(s) == SUMMARY_KEYS | BENCH_KEYS
    dates = {"start", "end", "max_drawdown_peak", "max_drawdown_trough", "max_drawdown_recovery"}
    numeric = [k for k in s if k not in dates]
    assert all(isinstance(s[k], float) and math.isnan(s[k]) for k in numeric)
    assert s["start"] == "2024-01-01"
    assert s["max_drawdown_recovery"] is None
    json.dumps(to_jsonable(s), allow_nan=False)
