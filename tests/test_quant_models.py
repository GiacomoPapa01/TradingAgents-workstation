"""Statistical models of one instrument, each checked against a hand-built or plain-loop reference."""

import json
import math
import statistics

import numpy as np
import pandas as pd
import pytest

from tradingagents.quant import models
from tradingagents.quant.util import to_jsonable


def _bdays(n, start="2020-01-01"):
    return pd.bdate_range(start, periods=n)


def _noise(n=1000, seed=3, drift=0.0004, vol=0.01, start="2018-01-01"):
    rng = np.random.default_rng(seed)
    return pd.Series(rng.normal(drift, vol, n), index=_bdays(n, start))


def _jsonable(obj):
    return json.loads(json.dumps(to_jsonable(obj), allow_nan=False))


# --- distribution -------------------------------------------------------------------------


@pytest.mark.unit
def test_distribution_histogram_counts_sum_to_observations_and_edges_are_symmetric():
    r = _noise(1500)
    d = models.distribution(r, bins=41)
    hist = d["histogram"]
    assert sum(hist["counts"]) == len(r) == d["n"]
    assert len(hist["counts"]) == 41 and len(hist["edges"]) == 42
    assert hist["edges"][0] == pytest.approx(-hist["edges"][-1])
    assert sum(hist["normal_counts"]) == pytest.approx(len(r))
    assert hist["edges"][-1] >= max(abs(d["percentiles"]["p0.5"]), abs(d["percentiles"]["p99.5"]))
    assert d["mean"] == pytest.approx(r.mean()) and d["volatility"] == pytest.approx(r.std())


@pytest.mark.unit
def test_distribution_outlier_goes_to_edge_bin_and_tail_days_match_hand_count():
    values = [0.01, -0.01] * 50 + [0.5]
    r = pd.Series(values, index=_bdays(len(values)))
    d = models.distribution(r, bins=11)
    assert d["histogram"]["counts"][-1] >= 1
    assert sum(d["histogram"]["counts"]) == 101
    mean, sd = statistics.fmean(values), statistics.stdev(values)
    obs2 = sum(abs(v - mean) > 2 * sd for v in values)
    obs3 = sum(abs(v - mean) > 3 * sd for v in values)
    assert (obs2, obs3) == (1, 1)
    assert d["tail_days"]["sigma2"]["observed"] == obs2
    assert d["tail_days"]["sigma3"]["observed"] == obs3
    assert d["tail_days"]["sigma3"]["expected_normal"] == pytest.approx(101 * 0.0026997961, rel=1e-6)
    assert d["tail_days"]["sigma2"]["expected_normal"] == pytest.approx(101 * 0.0455002639, rel=1e-6)
    assert d["best_days"][0]["return"] == 0.5 and d["worst_days"][0]["return"] == -0.01
    assert "normali" in d["text"]


@pytest.mark.unit
def test_distribution_of_normal_sample_has_few_excess_tail_days():
    d = models.distribution(pd.Series(np.random.default_rng(5).normal(0, 0.01, 20_000)))
    assert 0.9 < d["tail_days"]["sigma2"]["ratio"] < 1.1
    assert 0.6 < d["tail_days"]["sigma3"]["ratio"] < 1.5
    assert abs(d["skew"]) < 0.1 and abs(d["kurtosis"]) < 0.2


@pytest.mark.unit
def test_distribution_short_and_constant_series_do_not_raise():
    short = models.distribution(pd.Series([0.01, 0.02]))
    assert short["n"] == 2 and short["histogram"]["counts"] == []
    flat = models.distribution(pd.Series([0.0] * 30, index=_bdays(30)))
    assert sum(flat["histogram"]["counts"]) == 30
    _jsonable(short)
    _jsonable(flat)


# --- volatility_model ---------------------------------------------------------------------


@pytest.mark.unit
def test_volatility_model_follows_the_ewma_recursion():
    r = pd.Series([0.01, -0.02, 0.0, 0.03], index=_bdays(4))
    v = models.volatility_model(r, lam=0.9)
    var = [1e-4]
    for x in r.iloc[1:]:
        var.append(0.9 * var[-1] + 0.1 * x * x)
    expected = [math.sqrt(x * 252) for x in var]
    assert v["ewma"].tolist() == pytest.approx(expected)
    assert v["current"] == pytest.approx(expected[-1])
    assert v["regime"] is None  # too short to place in its own history


@pytest.mark.unit
def test_volatility_model_constant_magnitude_gives_that_volatility():
    r = pd.Series([0.01, -0.01] * 100, index=_bdays(200))
    v = models.volatility_model(r)
    assert v["current"] == pytest.approx(0.01 * math.sqrt(252))
    assert v["long_run"] == pytest.approx(r.std() * math.sqrt(252))


def _regime_series(sigmas):
    signs = np.where(np.arange(len(sigmas)) % 2 == 0, 1.0, -1.0)
    return pd.Series(signs * np.asarray(sigmas), index=_bdays(len(sigmas)))


@pytest.mark.unit
def test_volatility_regime_agitata_calma_and_normale():
    calm_then_wild = _regime_series([0.005] * 300 + [0.03] * 60)
    wild_then_calm = _regime_series([0.03] * 300 + [0.005] * 60)
    ramp = np.concatenate([np.linspace(0.005, 0.03, 200), np.linspace(0.03, 0.0175, 100)])
    middle = _regime_series(ramp)
    hot = models.volatility_model(calm_then_wild)
    cold = models.volatility_model(wild_then_calm)
    mid = models.volatility_model(middle)
    assert hot["regime"] == "agitata" and hot["percentile"] > 67
    assert cold["regime"] == "calma" and cold["percentile"] < 33
    assert mid["regime"] == "normale" and 33 <= mid["percentile"] <= 67
    assert "non una previsione" in hot["text"]


@pytest.mark.unit
def test_volatility_model_rejects_bad_decay():
    with pytest.raises(ValueError, match="decadimento"):
        models.volatility_model(_noise(50), lam=1.5)


# --- trend_state --------------------------------------------------------------------------


@pytest.mark.unit
def test_trend_state_on_a_straight_uptrend_matches_hand_values():
    close = pd.Series(np.arange(1.0, 301.0), index=_bdays(300))
    t = models.trend_state(close)
    assert t["above_sma200"] is True and t["sma50_above_sma200"] is True
    assert t["sma200"] == pytest.approx(300 - 99.5)
    assert t["sma50"] == pytest.approx(300 - 24.5)
    assert t["share_of_time_in_uptrend"] == 1.0
    assert t["current_streak_days"] == 101
    assert t["slope_200"] == pytest.approx((200.5 / 137.5) ** 4 - 1.0)


@pytest.mark.unit
def test_trend_state_streak_counts_days_on_the_current_side():
    close = pd.Series([100.0] * 250 + [110.0] * 5, index=_bdays(255))
    t = models.trend_state(close)
    assert t["above_sma200"] is True
    assert t["current_streak_days"] == 5
    assert t["share_of_time_in_uptrend"] == pytest.approx(5 / 56)


@pytest.mark.unit
def test_trend_state_needs_200_days():
    t = models.trend_state(pd.Series(np.arange(1.0, 100.0), index=_bdays(99)))
    assert t["above_sma200"] is None and math.isnan(t["slope_200"]) and t["current_streak_days"] == 0
    _jsonable(t)


# --- drawdown_profile ---------------------------------------------------------------------

_DD_PATH = [100, 120, 90, 100, 120, 130, 117, 130, 140]


@pytest.mark.unit
def test_drawdown_profile_known_path():
    idx = pd.date_range("2020-01-01", periods=len(_DD_PATH), freq="D")
    d = models.drawdown_profile(pd.Series(_DD_PATH, index=idx, dtype=float))
    assert d["n_episodes"] == 2
    assert d["episodes"]["depth"].tolist() == pytest.approx([-0.25, -0.10])
    assert d["average_depth"] == pytest.approx(-0.175)
    assert d["average_recovery_days"] == pytest.approx(1.5)
    assert d["longest_under_water_days"] == 3
    assert d["current"]["in_drawdown"] is False and d["current"]["depth"] == 0.0


@pytest.mark.unit
def test_drawdown_profile_open_episode_is_current():
    path = [*_DD_PATH, 126]
    idx = pd.date_range("2020-01-01", periods=len(path), freq="D")
    d = models.drawdown_profile(pd.Series(path, index=idx, dtype=float))
    assert d["n_episodes"] == 3
    assert d["current"]["in_drawdown"] is True
    assert d["current"]["depth"] == pytest.approx(-0.1)
    assert d["current"]["days_since_peak"] == 1 and d["current"]["peak_date"] == "2020-01-09"
    assert d["average_recovery_days"] == pytest.approx(1.5)  # the open episode has no recovery yet
    assert d["longest_under_water_days"] == 3
    _jsonable(d)


@pytest.mark.unit
def test_drawdown_profile_of_a_rising_curve_has_no_episodes():
    d = models.drawdown_profile(pd.Series([1.0, 2.0, 3.0], index=_bdays(3)))
    assert d["n_episodes"] == 0 and math.isnan(d["average_depth"])
    assert d["longest_under_water_days"] == 0 and d["current"]["in_drawdown"] is False


# --- seasonality --------------------------------------------------------------------------


def _seasonal_equity():
    base = [0.02 * math.sin(math.pi * (2 * m - 1) / 12) for m in range(1, 13)]
    year_shock = [-0.02, -0.01, 0.0, 0.01, 0.02]
    values, by_month = [100.0], {m: [] for m in range(1, 13)}
    for shock in year_shock:
        for m in range(1, 13):
            r = base[m - 1] + shock
            values.append(values[-1] * (1 + r))
            by_month[m].append(r)
    idx = pd.date_range("2014-12-31", periods=len(values), freq="ME")
    return pd.Series(values, index=idx), by_month


@pytest.mark.unit
def test_seasonality_matches_a_plain_loop_on_a_sine_like_series():
    equity, by_month = _seasonal_equity()
    s = models.seasonality(equity)
    assert list(s.index) == list(range(1, 13)) and s.index.name == "month"
    assert list(s.columns) == ["mean", "median", "hit_rate", "n", "t_stat"]
    for m, rs in by_month.items():
        row = s.loc[m]
        assert row["n"] == 5
        assert row["mean"] == pytest.approx(statistics.fmean(rs), abs=1e-9)
        assert row["median"] == pytest.approx(statistics.median(rs), abs=1e-9)
        assert row["hit_rate"] == pytest.approx(sum(x > 0 for x in rs) / 5)
        expected_t = statistics.fmean(rs) / (statistics.stdev(rs) / math.sqrt(5))
        assert row["t_stat"] == pytest.approx(expected_t, abs=1e-6)
    assert s.loc[3, "mean"] > 0.015 > -0.015 > s.loc[9, "mean"]


@pytest.mark.unit
def test_seasonality_skips_the_first_partial_month():
    # a flat first month would otherwise count as a fake 0% return for January
    idx = pd.bdate_range("2020-01-01", "2020-04-30")
    e = pd.Series(np.linspace(100, 130, len(idx)), index=idx)
    s = models.seasonality(e)
    assert s.loc[1, "n"] == 0 and math.isnan(s.loc[1, "mean"])
    assert s.loc[2, "n"] == 1 and s.loc[2, "mean"] > 0


@pytest.mark.unit
def test_seasonality_short_series_is_all_empty():
    s = models.seasonality(pd.Series([100.0], index=_bdays(1)))
    assert (s["n"] == 0).all() and s["mean"].isna().all()


# --- holding_period_returns ---------------------------------------------------------------


@pytest.mark.unit
def test_holding_periods_counted_by_hand():
    values = [100, 102, 101, 105, 107, 106, 110, 108, 112, 115, 113, 118, 120, 95]
    idx = pd.date_range("2020-01-31", periods=len(values), freq="ME")
    h = models.holding_period_returns(pd.Series(values, index=idx, dtype=float), years=(1, 2))
    assert list(h.index) == [1] and h.index.name == "years"
    row = h.loc[1]
    first, second = 120 / 100 - 1, 95 / 102 - 1
    assert row["n_windows"] == 2
    assert row["best"] == pytest.approx(first) and row["worst"] == pytest.approx(second)
    assert row["median"] == pytest.approx((first + second) / 2)
    assert row["share_positive"] == pytest.approx(0.5)


@pytest.mark.unit
def test_holding_periods_annualise_and_skip_uncovered_horizons():
    idx = pd.date_range("2018-01-31", periods=62, freq="ME")
    e = pd.Series(100 * 1.01 ** np.arange(62), index=idx)
    h = models.holding_period_returns(e, years=(1, 3, 5, 10))
    assert list(h.index) == [1, 3, 5]
    assert h["n_windows"].tolist() == [62 - 12, 62 - 36, 62 - 60]
    assert h["best"].tolist() == pytest.approx([1.01**12 - 1, 1.01**12 - 1, 1.01**12 - 1])
    assert (h["share_positive"] == 1.0).all()


@pytest.mark.unit
def test_holding_periods_use_the_last_observation_of_each_month_on_daily_data():
    idx = pd.bdate_range("2015-01-01", "2019-12-31")
    e = pd.Series(100 * 1.0003 ** np.arange(len(idx)), index=idx)
    months = idx.to_period("M").nunique()
    h = models.holding_period_returns(e, years=(1, 5))
    assert h.loc[1, "n_windows"] == months - 12
    assert 5 not in h.index  # 60 month ends hold only 59 steps of one month
    assert (h["share_positive"] == 1.0).all()


@pytest.mark.unit
def test_holding_periods_with_too_little_history_is_empty():
    h = models.holding_period_returns(pd.Series([1.0, 1.1, 1.2], index=_bdays(3)))
    assert len(h) == 0 and list(h.columns)[0] == "best"


# --- market_model -------------------------------------------------------------------------


@pytest.mark.unit
def test_market_model_of_a_levered_benchmark():
    b = _noise(500, seed=9)
    mm = models.market_model(2.0 * b, b)
    assert mm["beta"] == pytest.approx(2.0)
    assert mm["alpha"] == pytest.approx(0.0, abs=1e-9)
    assert mm["r2"] == pytest.approx(1.0) and mm["correlation"] == pytest.approx(1.0)
    assert mm["idiosyncratic_vol"] == pytest.approx(0.0, abs=1e-9)
    assert mm["up_capture"] == pytest.approx(2.0) and mm["down_capture"] == pytest.approx(2.0)
    assert len(mm["rolling_beta"]) == 500 - 126 + 1
    assert mm["rolling_beta"].tolist() == pytest.approx([2.0] * len(mm["rolling_beta"]))
    assert "Beta 2,00" in mm["text"]


@pytest.mark.unit
def test_market_model_with_noise_matches_least_squares():
    b = _noise(800, seed=11)
    eps = _noise(800, seed=12, drift=0.0, vol=0.004)
    r = 0.0002 + 1.5 * b + eps
    mm = models.market_model(r, b)
    slope, intercept = np.polyfit(b.to_numpy(), r.to_numpy(), 1)
    resid = r.to_numpy() - slope * b.to_numpy()
    assert mm["beta"] == pytest.approx(slope)
    assert mm["alpha"] == pytest.approx(intercept * 252)
    assert mm["idiosyncratic_vol"] == pytest.approx(resid.std(ddof=1) * math.sqrt(252))
    assert 0.8 < mm["r2"] < 1.0


@pytest.mark.unit
def test_market_model_aligns_on_common_dates_and_survives_short_input():
    b = _noise(300, seed=1)
    mm = models.market_model((1.2 * b).iloc[100:], b)
    assert mm["n"] == 200 and mm["beta"] == pytest.approx(1.2)
    short = models.market_model(b.iloc[:2], b.iloc[:2])
    assert math.isnan(short["beta"]) and len(short["rolling_beta"]) == 0
    _jsonable(mm)
    _jsonable(short)


# --- profile ------------------------------------------------------------------------------


def _prices(n=900, seed=21, start="2020-01-01"):
    r = _noise(n, seed=seed, start=start)
    adj = 100 * (1 + r).cumprod()
    close = adj * np.linspace(1.0, 0.8, n)  # dividends make the adjusted series run ahead
    frame = pd.DataFrame({"open": close, "high": close, "low": close, "close": close,
                          "adj_close": adj, "volume": 1000.0, "dividend": 0.0, "split": 0.0})
    frame.index.name = "date"
    return frame


@pytest.mark.unit
def test_profile_is_json_safe_and_uses_adjusted_prices_for_returns_and_close_for_trend():
    px = _prices()
    p = models.profile(px)
    json.dumps(p, allow_nan=False)
    assert p["start"] == px.index[0].date().isoformat() and p["n_obs"] == len(px)
    assert p["summary"]["total_return"] == pytest.approx(px["adj_close"].iloc[-1] /
                                                         px["adj_close"].iloc[0] - 1, abs=1e-5)
    assert p["trend"]["last_close"] == pytest.approx(px["close"].iloc[-1], abs=1e-5)
    for key in ("distribution", "volatility", "trend", "drawdowns", "seasonality",
                "holding_periods", "series", "notes"):
        assert key in p
    assert "market_model" not in p
    assert "rumore" in p["seasonality"]["note"]
    assert p["volatility"]["regime"] in ("calma", "normale", "agitata")
    assert any("non una previsione" in n for n in p["notes"])


@pytest.mark.unit
def test_profile_with_benchmark_adds_the_market_model_and_downsamples_long_series():
    px = _prices()
    bench = px["adj_close"] ** 0.5 * 10
    p = models.profile(px, benchmark=bench, max_points=100)
    assert p["market_model"]["n"] == len(px) - 1
    assert "beta" in p["summary"]
    for name in ("equity", "drawdown"):
        assert len(p["series"][name]["dates"]) <= 100
    assert len(p["volatility"]["ewma"]["dates"]) <= 100
    assert len(p["market_model"]["rolling_beta"]["dates"]) <= 100
    json.dumps(p, allow_nan=False)


@pytest.mark.unit
def test_profile_falls_back_to_close_and_survives_tiny_input():
    px = _prices(n=400).drop(columns=["adj_close"])
    assert models.profile(px)["n_obs"] == 400
    tiny = models.profile(_prices(n=5))
    json.dumps(tiny, allow_nan=False)
    assert any("un anno" in n for n in tiny["notes"])
    empty = models.profile(_prices(n=5).iloc[:0])
    json.dumps(empty, allow_nan=False)


# --- review additions ---------------------------------------------------------------------


@pytest.mark.unit
def test_profile_aligns_a_seven_day_asset_with_a_business_day_benchmark_before_returns():
    idx = pd.date_range("2020-01-01", periods=900, freq="D")
    rng = np.random.default_rng(4)
    level = pd.Series(100 * np.cumprod(1 + rng.normal(0.0005, 0.02, 900)), index=idx)
    frame = pd.DataFrame({"close": level, "adj_close": level})
    bench = level[level.index.dayofweek < 5]  # the same instrument, seen on business days only
    p = models.profile(frame, benchmark=bench)
    mm = p["market_model"]
    assert mm["beta"] == pytest.approx(1.0) and mm["r2"] == pytest.approx(1.0)
    assert mm["idiosyncratic_vol"] == pytest.approx(0.0, abs=1e-6)
    assert mm["beta"] == pytest.approx(p["summary"]["beta"])
    assert p["volatility"]["current"] > 0 and p["periods_per_year"] == 365


@pytest.mark.unit
def test_volatility_model_annualises_seven_day_data_with_365_periods():
    idx = pd.date_range("2021-01-01", periods=400, freq="D")
    r = pd.Series([0.01, -0.01] * 200, index=idx)
    v = models.volatility_model(r)
    assert v["current"] == pytest.approx(0.01 * math.sqrt(365))


@pytest.mark.unit
def test_seasonality_skips_an_unfinished_last_month():
    idx = pd.bdate_range("2020-01-01", "2020-05-12")
    s = models.seasonality(pd.Series(np.linspace(100, 130, len(idx)), index=idx))
    assert s.loc[5, "n"] == 0 and s.loc[4, "n"] == 1
    full = pd.bdate_range("2020-01-01", "2020-04-30")
    s = models.seasonality(pd.Series(np.linspace(100, 130, len(full)), index=full))
    assert s.loc[4, "n"] == 1
    days = pd.date_range("2020-01-01", "2020-05-30", freq="D")
    s = models.seasonality(pd.Series(np.linspace(100, 130, len(days)), index=days))
    assert s.loc[5, "n"] == 0  # crypto trades on the 31st too
    days = pd.date_range("2020-01-01", "2020-05-31", freq="D")
    s = models.seasonality(pd.Series(np.linspace(100, 130, len(days)), index=days))
    assert s.loc[5, "n"] == 1


@pytest.mark.unit
def test_market_model_text_is_correct_italian_for_any_beta():
    b = _noise(400, seed=2)
    low = models.market_model(0.54 * b, b)["text"]
    assert "dell'0" not in low and "0,54%" in low and "stessa direzione" in low
    neg = models.market_model(-0.8 * b, b)["text"]
    assert "-0,80%" not in neg and "direzione opposta" in neg
    two = models.market_model(2.0 * b, b)["text"]
    assert "dell'2" not in two and "2,00%" in two
