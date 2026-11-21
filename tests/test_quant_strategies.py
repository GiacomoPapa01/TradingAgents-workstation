"""Rule-based strategies: targets derived by hand, causality, sleeves, backtest and sweep."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from tradingagents.quant import optimize, strategies as st
from tradingagents.quant.costs import TradingCosts
from tradingagents.quant.engine import simulate

pytestmark = pytest.mark.unit

FREE = TradingCosts.none()


def _px(rows: dict, start="2024-01-01") -> pd.DataFrame:
    n = len(next(iter(rows.values())))
    return pd.DataFrame(rows, index=pd.date_range(start, periods=n, freq="B"), dtype=float)


def _rows(targets: pd.DataFrame, prices: pd.DataFrame) -> list[int]:
    """Row positions (in the price index) of the target rows."""
    return [int(prices.index.get_loc(d)) for d in targets.index]


def _walk(seed: int, n: int, m: int, drift=0.0004, vol=0.012, start="2020-01-01") -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rets = rng.normal(drift, vol, size=(n, m))
    px = 100.0 * np.exp(np.cumsum(rets, axis=0))
    return pd.DataFrame(px, index=pd.date_range(start, periods=n, freq="B"),
                        columns=[f"A{j}" for j in range(m)])


def _phases(daily: dict[str, tuple[float, float]], n: int, switch: int) -> pd.DataFrame:
    """Prices growing at one daily rate before ``switch`` and another from it on."""
    cols = {}
    for name, (r1, r2) in daily.items():
        rates = np.where(np.arange(n) < switch, r1, r2)
        rates[0] = 0.0
        cols[name] = 100.0 * np.cumprod(1.0 + rates)
    return _px(cols)


# --------------------------------------------------------------------------- single rules by hand


def test_buy_hold_single_row_equal_weights():
    px = _px({"A": [10, 11, 12], "B": [5, 5, 5]})
    t = st.build_targets("buy_hold", px)
    assert list(t.index) == [px.index[0]]
    assert t.iloc[0].tolist() == [0.5, 0.5]


def test_sma_trend_targets_by_hand():
    # sma(3) of the closes: -, -, 10, 10.33, 11, 10.67, 9.67, 8.67, 9, 10.67 -> state 0001100111
    px = _px({"A": [10, 10, 10, 11, 12, 9, 8, 9, 10, 13]})
    t = st.build_targets("sma_trend", px, n=3)
    assert _rows(t, px) == [0, 3, 5, 7]
    assert t["A"].tolist() == [0.0, 1.0, 0.0, 1.0]


def test_sma_cross_targets_by_hand():
    # fast(2) above slow(3): off off off on on off off off on on
    px = _px({"A": [10, 10, 10, 11, 12, 9, 8, 9, 10, 13]})
    t = st.build_targets("sma_cross", px, fast=2, slow=3)
    assert _rows(t, px) == [0, 3, 5, 8]
    assert t["A"].tolist() == [0.0, 1.0, 0.0, 1.0]


def test_rsi_reversion_targets_by_hand():
    # Wilder rsi(2) of 10,9,8,9,10,11,10,9: -, -, 0, 50, 75, 87.5, 43.75, 21.9
    px = _px({"A": [10, 9, 8, 9, 10, 11, 10, 9]})
    t = st.build_targets("rsi_reversion", px, n=2, buy_below=30, sell_above=55)
    assert _rows(t, px) == [0, 2, 4, 7]
    assert t["A"].tolist() == [0.0, 1.0, 0.0, 1.0]


def test_donchian_targets_by_hand():
    # enter on a close above the previous 3-day high, leave below the previous 2-day low
    px = _px({"A": [10, 11, 12, 11, 13, 12, 10, 9, 10, 12, 14, 15]})
    t = st.build_targets("donchian", px, entry=3, exit=2)
    assert _rows(t, px) == [0, 4, 6, 9]
    assert t["A"].tolist() == [0.0, 1.0, 0.0, 1.0]


def test_vol_target_scales_exposure_and_emits_only_on_band_change():
    n = 12
    sign = np.where(np.arange(n) % 2 == 1, 1.0, -1.0)
    sign[0] = 0.0
    calm = 100 * np.exp(np.cumsum(0.01 * sign))
    wild = 100 * np.exp(np.cumsum(0.02 * sign))
    px = _px({"CALM": calm, "WILD": wild})
    vol_calm = 0.01 * np.sqrt(4 / 3) * np.sqrt(252)
    target = 0.5 * vol_calm
    t = st.build_targets("vol_target", px, target=target, window=4, band=0.1)
    # the first full window ends at row 4; the constant volatility never moves the exposure again
    assert _rows(t, px) == [0, 4]
    np.testing.assert_allclose(t.iloc[1].to_numpy(), [0.5 / 2, 0.25 / 2], rtol=1e-9)
    assert t.iloc[0].tolist() == [0.0, 0.0]


def test_vol_target_caps_exposure_at_one_sleeve():
    px = _px({"A": 100 * np.exp(np.cumsum(0.0001 * np.ones(30)))})
    t = st.build_targets("vol_target", px, target=0.6, window=5)
    assert t["A"].iloc[-1] == pytest.approx(1.0)


def test_vol_target_band_filters_small_moves():
    rng = np.random.default_rng(3)
    px = _px({"A": 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 300)))})
    tight = st.build_targets("vol_target", px, target=0.1, window=10, band=0.01)
    loose = st.build_targets("vol_target", px, target=0.1, window=10, band=0.3)
    assert len(loose) < len(tight)
    steps = loose["A"].diff().abs().dropna()
    assert (steps >= 0.3 - 1e-9).all()


# --------------------------------------------------------------------------- sleeves


def test_single_strategy_on_two_assets_gives_each_a_sleeve():
    up = 100 * np.cumprod(np.full(30, 1.01))
    down = 100 * np.cumprod(np.full(30, 0.99))
    px = _px({"UP": up, "DOWN": down})
    t = st.build_targets("sma_trend", px, n=5)
    last = t.iloc[-1]
    assert last["UP"] == pytest.approx(0.5)
    assert last["DOWN"] == 0.0
    assert last.sum() == pytest.approx(0.5)  # the idle sleeve stays in cash


def test_single_strategy_on_three_assets_uses_one_third_sleeves():
    px = _px({c: 100 * np.cumprod(np.full(30, 1.01)) for c in "ABC"})
    t = st.build_targets("sma_trend", px, n=5)
    assert t.iloc[-1].tolist() == pytest.approx([1 / 3] * 3)


# --------------------------------------------------------------------------- multi-asset rules


def test_fixed_mix_rebalances_on_last_trading_day_of_each_period():
    px = _px({c: np.linspace(10, 20, 150) for c in "ABC"})
    t = st.build_targets("fixed_mix", px, rebalance="quarterly")
    assert list(t.index) == [pd.Timestamp(d) for d in ("2024-01-01", "2024-03-29", "2024-06-28")]
    assert (t.to_numpy() == 1 / 3).all()
    assert len(st.build_targets("fixed_mix", px, rebalance="none")) == 1
    monthly = st.build_targets("fixed_mix", px, rebalance="monthly")
    assert pd.Timestamp("2024-01-31") in monthly.index and pd.Timestamp("2024-02-29") in monthly.index


def test_momentum_rotation_picks_the_strongest_assets():
    px = _phases({"A": (0.01, -0.01), "B": (0.005, 0.0), "C": (0.0, 0.005), "D": (-0.005, 0.01)},
                 n=80, switch=40)
    t = st.build_targets("momentum_rotation", px, top_n=2, lookback=3, skip=0, rebalance="monthly")
    # Jan-31 ranks A, B on top; Feb-29 (after the switch) ranks D, C; Mar-29 repeats D, C: no new row
    assert list(t.index) == [pd.Timestamp(d) for d in ("2024-01-01", "2024-01-31", "2024-02-29")]
    assert t.loc["2024-01-31"].tolist() == [0.5, 0.5, 0.0, 0.0]
    assert t.loc["2024-02-29"].tolist() == [0.0, 0.0, 0.5, 0.5]
    assert t.iloc[0].sum() == 0.0


def test_momentum_rotation_skip_ignores_the_most_recent_days():
    # A leads until the last 3 days, when it collapses: with skip=3 it is still ranked first
    a = np.concatenate([np.linspace(100, 140, 20), np.linspace(140, 100, 4)])
    b = np.linspace(100, 110, 24)
    px = _px({"A": a, "B": b}, start="2024-01-08")
    # decide on the last row of the month explicitly: monthly period end is 2024-01-31 (row 17)
    t_skip = st.build_targets("momentum_rotation", px, top_n=1, lookback=10, skip=3,
                              rebalance="monthly")
    assert t_skip.loc["2024-01-31"].tolist() == [1.0, 0.0]


def test_dual_momentum_goes_to_safe_asset_when_best_return_is_negative():
    px = _phases({"R1": (0.01, -0.01), "R2": (0.005, -0.005), "BOND": (0.0001, 0.0001)},
                 n=80, switch=40)
    t = st.build_targets("dual_momentum", px, lookback=5, rebalance="monthly", safe_asset="BOND")
    assert list(t.index) == [pd.Timestamp(d) for d in ("2024-01-01", "2024-01-31", "2024-02-29")]
    assert t.loc["2024-01-31"].tolist() == [1.0, 0.0, 0.0]
    assert t.loc["2024-02-29"].tolist() == [0.0, 0.0, 1.0]


def test_dual_momentum_without_safe_asset_holds_cash():
    px = _phases({"R1": (0.01, -0.01), "R2": (0.005, -0.005)}, n=80, switch=40)
    t = st.build_targets("dual_momentum", px, lookback=5, rebalance="monthly")
    assert t.loc["2024-01-31"].tolist() == [1.0, 0.0]
    assert t.loc["2024-02-29"].tolist() == [0.0, 0.0]


def test_inverse_vol_weights_follow_inverse_volatility():
    n = 150
    sign = np.where(np.arange(n) % 2 == 1, 1.0, -1.0)
    sign[0] = 0.0
    px = _px({"CALM": 100 * np.cumprod(1 + 0.01 * sign), "WILD": 100 * np.cumprod(1 + 0.02 * sign)})
    t = st.build_targets("inverse_vol", px, window=10, rebalance="quarterly")
    assert list(t.index) == [pd.Timestamp(d) for d in ("2024-01-01", "2024-03-29", "2024-06-28")]
    np.testing.assert_allclose(t.iloc[1].to_numpy(), [2 / 3, 1 / 3], rtol=1e-9)
    np.testing.assert_allclose(t.iloc[2].to_numpy(), [2 / 3, 1 / 3], rtol=1e-9)
    assert t.iloc[0].sum() == 0.0


def test_min_variance_roll_prefers_the_calm_asset():
    rng = np.random.default_rng(11)
    n = 300
    rets = np.column_stack([rng.normal(0.0003, 0.005, n), rng.normal(0.0003, 0.02, n)])
    px = _px({"CALM": 100 * np.cumprod(1 + rets[:, 0]), "WILD": 100 * np.cumprod(1 + rets[:, 1])},
             start="2022-01-03")
    t = st.build_targets("min_variance_roll", px, lookback=60, rebalance="monthly")
    assert len(t) > 5
    last = t.iloc[-1]
    assert last.sum() == pytest.approx(1.0, abs=1e-6)
    assert last["CALM"] > 0.8 > last["WILD"]
    when = t.index[-1]
    pos = px.index.get_loc(when)
    window = px.pct_change(fill_method=None).iloc[pos - 59: pos + 1]
    expected = optimize.min_variance(optimize.covariance(window, method="ledoit_wolf"))
    np.testing.assert_allclose(last.to_numpy(), expected.reindex(px.columns).to_numpy(), atol=1e-9)
    bounded = st.build_targets("min_variance_roll", px, lookback=60, rebalance="monthly",
                               max_weight=0.6)
    assert bounded.max().max() <= 0.6 + 1e-9


# --------------------------------------------------------------------------- general properties

_SINGLE_CASES = {
    "buy_hold": {},
    "sma_trend": {"n": 10},
    "sma_cross": {"fast": 5, "slow": 20},
    "rsi_reversion": {"n": 5, "buy_below": 35, "sell_above": 55},
    "donchian": {"entry": 10, "exit": 5},
    "vol_target": {"target": 0.12, "window": 10, "band": 0.05},
}
_MULTI_CASES = {
    "fixed_mix": {"rebalance": "monthly"},
    "momentum_rotation": {"top_n": 2, "lookback": 20, "skip": 3, "rebalance": "monthly"},
    "dual_momentum": {"lookback": 20, "rebalance": "monthly", "safe_asset": "A2"},
    "inverse_vol": {"window": 20, "rebalance": "monthly"},
}
_ALWAYS_EMIT = {"fixed_mix", "inverse_vol", "min_variance_roll"}


def _all_cases():
    return {**_SINGLE_CASES, **_MULTI_CASES,
            "min_variance_roll": {"lookback": 30, "rebalance": "monthly", "max_weight": 0.8}}


@pytest.mark.parametrize("key", sorted(_all_cases()))
def test_no_look_ahead(key):
    params = _all_cases()[key]
    px = _walk(5, 320, 3)
    cut = 200
    base = st.build_targets(key, px, **params)
    shocked = px.copy()
    rng = np.random.default_rng(99)
    shocked.iloc[cut + 1:] = shocked.iloc[cut + 1:].to_numpy() * rng.uniform(0.5, 2.0, (len(px) - cut - 1, 3))
    other = st.build_targets(key, shocked, **params)
    stamp = px.index[cut]
    a, b = base.loc[:stamp], other.loc[:stamp]
    pd.testing.assert_frame_equal(a, b)
    # the same holds for a history that simply stops at the cut
    short = st.build_targets(key, px.iloc[: cut + 1], **params)
    pd.testing.assert_frame_equal(base.loc[: px.index[cut - 1]], short.loc[: px.index[cut - 1]])


@pytest.mark.parametrize("key", sorted(_all_cases()))
def test_targets_are_valid_and_emitted_only_on_change(key):
    px = _walk(8, 400, 3)
    t = st.build_targets(key, px, **_all_cases()[key])
    assert t.index[0] == px.index[0]
    assert t.index.is_monotonic_increasing and t.index.is_unique
    assert set(t.columns) == set(px.columns)
    assert not t.isna().any().any()
    assert ((t >= 0) & (t <= 1)).all().all()
    assert (t.sum(axis=1) <= 1.0 + 1e-9).all()
    if key not in _ALWAYS_EMIT and len(t) > 1:
        assert (t.diff().abs().iloc[1:].max(axis=1) > 0).all()
    simulate(px, t, costs=FREE, lag=1)  # the engine accepts it


@pytest.mark.parametrize("key", sorted(st.STRATEGIES))
def test_registry_entries_are_complete(key):
    s = st.STRATEGIES[key]
    assert s.key == key and s.label and s.description and s.scope in ("single", "multi")
    for p in s.params:
        assert p.label
        if not p.choices and not isinstance(p.default, str):
            assert p.min <= p.default <= p.max


def test_required_strategies_are_registered():
    required = {"buy_hold", "sma_trend", "sma_cross", "rsi_reversion", "donchian", "vol_target",
                "fixed_mix", "momentum_rotation", "dual_momentum", "inverse_vol", "min_variance_roll"}
    assert required <= set(st.STRATEGIES)
    scopes = {k: st.STRATEGIES[k].scope for k in required}
    assert {k for k, v in scopes.items() if v == "single"} == {
        "buy_hold", "sma_trend", "sma_cross", "rsi_reversion", "donchian", "vol_target"}


# --------------------------------------------------------------------------- validation


def test_parameter_validation_errors_are_italian_value_errors():
    px = _walk(1, 120, 3)
    with pytest.raises(ValueError, match="Strategia sconosciuta"):
        st.build_targets("nope", px)
    with pytest.raises(ValueError, match="Parametro sconosciuto"):
        st.build_targets("sma_trend", px, periodo=10)
    with pytest.raises(ValueError, match="deve essere tra"):
        st.build_targets("sma_trend", px, n=1)
    with pytest.raises(ValueError, match="deve essere tra"):
        st.build_targets("sma_trend", px, n=5000)
    with pytest.raises(ValueError, match="numero intero"):
        st.build_targets("sma_trend", px, n=10.5)
    with pytest.raises(ValueError, match="numero"):
        st.build_targets("sma_trend", px, n=True)
    with pytest.raises(ValueError, match="numero"):
        st.build_targets("sma_trend", px, n="10")
    with pytest.raises(ValueError, match="più corta"):
        st.build_targets("sma_cross", px, fast=50, slow=50)
    with pytest.raises(ValueError, match="più corta"):
        st.build_targets("sma_cross", px, fast=60, slow=20)
    with pytest.raises(ValueError, match="buy_below"):
        st.build_targets("rsi_reversion", px, buy_below=50, sell_above=45)
    with pytest.raises(ValueError, match="top_n"):
        st.build_targets("momentum_rotation", px, top_n=4, lookback=20)
    with pytest.raises(ValueError, match="skip"):
        st.build_targets("momentum_rotation", px, top_n=1, lookback=10, skip=10)
    with pytest.raises(ValueError, match="rifugio"):
        st.build_targets("dual_momentum", px, lookback=20, safe_asset="XYZ")
    with pytest.raises(ValueError, match="uno tra"):
        st.build_targets("fixed_mix", px, rebalance="weekly")
    with pytest.raises(ValueError, match="peso massimo"):
        st.build_targets("min_variance_roll", px, max_weight=0.2)


def test_bad_prices_are_rejected():
    with pytest.raises(ValueError, match="Prezzi mancanti"):
        st.build_targets("buy_hold", pd.DataFrame())
    px = _walk(1, 20, 1)
    px.iloc[3, 0] = np.nan
    with pytest.raises(ValueError, match="positivi"):
        st.build_targets("buy_hold", px)
    with pytest.raises(ValueError, match="date"):
        st.build_targets("buy_hold", pd.DataFrame({"A": [1.0, 2.0]}))


def test_defaults_are_used_for_missing_parameters():
    px = _walk(2, 400, 1)
    a = st.build_targets("sma_trend", px)
    b = st.build_targets("sma_trend", px, n=200)
    pd.testing.assert_frame_equal(a, b)


# --------------------------------------------------------------------------- backtest


def test_backtest_hand_computed_equity_without_costs():
    px = _px({"A": [10, 10, 10, 11, 12, 9, 8, 9, 10, 13]})
    rep = st.backtest("sma_trend", px, params={"n": 3}, costs=FREE, initial=1000.0)
    # buy at row 4 (12), sell at row 6 (8), buy at row 8 (10), mark at 13
    assert rep.result.equity.iloc[-1] == pytest.approx(1000 / 12 * 8 / 10 * 13)
    assert rep.metrics["trades"] == 3
    assert rep.metrics["fees"] == 0.0
    assert rep.metrics["final_value"] == pytest.approx(866.6666667)
    assert rep.baseline_metrics["final_value"] == pytest.approx(1300.0)  # bought at row 1 (10)
    assert rep.beat_baseline is False
    assert any("non ha battuto" in n for n in rep.notes)
    assert rep.exposure == pytest.approx(rep.result.weights.sum(axis=1).mean())
    assert rep.params == {"n": 3}
    assert list(rep.signals.index) == list(px.index[[0, 3, 5, 7]])


def test_backtest_trending_series_beats_cash_and_reports_fees():
    rng = np.random.default_rng(4)
    close = 50 * np.exp(np.cumsum(rng.normal(0.0012, 0.006, 700)))
    px = _px({"A": close})
    rep = st.backtest("sma_trend", px, params={"n": 20})
    assert rep.metrics["total_return"] > 0
    assert rep.metrics["final_value"] > 10_000.0
    assert rep.metrics["fees"] > 0
    assert rep.metrics["trades"] >= 2
    assert 0.5 < rep.exposure <= 1.0
    text = " ".join(rep.notes)
    assert f"Ordini eseguiti: {rep.metrics['trades']}" in text
    assert "Costi di negoziazione totali" in text
    free = st.backtest("sma_trend", px, params={"n": 20}, costs=FREE)
    assert free.metrics["fees"] == 0.0
    assert free.metrics["final_value"] > rep.metrics["final_value"]


def test_backtest_baseline_equals_hand_built_buy_and_hold():
    px = _walk(6, 300, 3)
    costs = TradingCosts()
    kinds = {"A0": "etf", "A1": "stock", "A2": "crypto"}
    rep = st.backtest("sma_trend", px, params={"n": 30}, costs=costs, kinds=kinds, initial=5000.0)
    row = pd.DataFrame([[1 / 3] * 3], index=px.index[:1], columns=px.columns)
    hand = simulate(px, row, initial=5000.0, costs=costs, kinds=kinds, lag=1)
    np.testing.assert_allclose(rep.baseline.equity.to_numpy(), hand.equity.to_numpy())
    assert rep.baseline_metrics["final_value"] == pytest.approx(hand.equity.iloc[-1])
    assert rep.baseline_metrics["fees"] == pytest.approx(hand.fees)


def test_buy_hold_backtest_matches_its_baseline():
    px = _walk(7, 200, 2)
    rep = st.backtest("buy_hold", px)
    assert rep.metrics["final_value"] == pytest.approx(rep.baseline_metrics["final_value"])
    assert rep.metrics["trades"] == rep.baseline_metrics["trades"] == 2
    assert rep.exposure > 0.95


def test_buy_hold_and_equal_results_never_claim_to_beat_the_baseline():
    px = _walk(7, 200, 2)
    rep = st.backtest("buy_hold", px)
    assert rep.beat_baseline is None
    assert not any("battuto" in n for n in rep.notes)
    assert any("riferimento" in n for n in rep.notes)
    mix = st.backtest("fixed_mix", px, params={"rebalance": "none"})
    assert mix.beat_baseline is None
    assert any("coincide" in n for n in mix.notes)


def test_backtest_says_when_strategy_beats_baseline():
    close = np.concatenate([np.linspace(100, 160, 120), np.linspace(160, 60, 120),
                            np.full(60, 60.0)])
    px = _px({"A": close})
    rep = st.backtest("sma_trend", px, params={"n": 20}, costs=FREE)
    assert rep.beat_baseline is True
    assert any("ha battuto" in n and "non ha battuto" not in n for n in rep.notes)
    assert rep.metrics["max_drawdown"] > rep.baseline_metrics["max_drawdown"]


def test_backtest_never_invested_is_explained():
    px = _walk(2, 60, 1)
    rep = st.backtest("sma_trend", px, params={"n": 200 - 100}, costs=FREE)
    assert rep.metrics["trades"] == 0
    assert any("mai comprato" in n for n in rep.notes)


def test_backtest_benchmark_is_bought_and_held_with_the_same_costs():
    px = _walk(9, 250, 1)
    bench = _walk(10, 250, 1)["A0"].rename("INDEX")
    rep = st.backtest("sma_trend", px, params={"n": 20}, benchmark=bench)
    assert rep.benchmark_metrics is not None
    row = pd.DataFrame([[1.0]], index=px.index[:1], columns=["INDEX"])
    hand = simulate(bench.to_frame(), row, kinds={"INDEX": "etf"}, lag=1)
    assert rep.benchmark_metrics["final_value"] == pytest.approx(hand.equity.iloc[-1])
    assert "beta" in rep.metrics and "excess_cagr" in rep.metrics
    assert st.backtest("sma_trend", px, params={"n": 20}).benchmark_metrics is None


def test_backtest_report_to_dict_is_json_safe():
    px = _walk(12, 400, 2)
    rep = st.backtest("momentum_rotation", px, params={"top_n": 1, "lookback": 30, "skip": 2},
                      benchmark=px["A0"].rename("IDX"))
    d = rep.to_dict(max_points=100)
    text = json.dumps(d, allow_nan=False)
    assert d["key"] == "momentum_rotation" and d["label"]
    assert len(d["twr"]["dates"]) <= 100
    assert d["trades_total"] == rep.metrics["trades"]
    assert isinstance(d["notes"], list) and "baseline_metrics" in d
    assert "NaN" not in text


def test_backtest_rejects_bad_input():
    px = _walk(1, 100, 2)
    with pytest.raises(ValueError, match="Strategia sconosciuta"):
        st.backtest("nope", px)
    with pytest.raises(ValueError, match="Parametro sconosciuto"):
        st.backtest("sma_trend", px, params={"x": 1})


# --------------------------------------------------------------------------- sweep


def _sweep_prices(seed=21, n=700) -> pd.DataFrame:
    return _walk(seed, n, 1, drift=0.0005, vol=0.01)


def test_sweep_structure_and_verdict():
    px = _sweep_prices()
    calls: list[tuple[int, int]] = []
    out = st.sweep("sma_trend", px, {"n": [5, 10, 20, 50]}, progress=lambda d, t: calls.append((d, t)))
    json.dumps(out, allow_nan=False)
    assert out["n_trials"] == 4 and len(out["rows"]) == 4
    assert calls == [(1, 4), (2, 4), (3, 4), (4, 4)]
    assert sorted(r["rank_train"] for r in out["rows"]) == [1, 2, 3, 4]
    best = out["best_train"]
    assert best["rank_train"] == 1 and 1 <= best["rank_test"] <= 4
    top = max(out["rows"], key=lambda r: r["train"]["sharpe"])
    assert best["params"] == top["params"]
    assert best["test"] == top["test"]
    assert set(out["baseline"]) == {"train", "test"}
    v = out["verdict"]
    assert isinstance(v, str) and "4" in v and "gonfiata" in v
    assert "tenere" in v
    assert out["windows"]["train_end"] < out["windows"]["test_start"]
    assert -1.0 <= out["rank_correlation"] <= 1.0


def test_sweep_ranking_uses_only_train_data():
    px = _sweep_prices()
    cut = int(round(len(px) * 0.7))
    base = st.sweep("sma_trend", px, {"n": [5, 10, 20, 50]})
    shocked = px.copy()
    rng = np.random.default_rng(5)
    shocked.iloc[cut:] = shocked.iloc[cut:].to_numpy() * rng.uniform(0.6, 1.6, (len(px) - cut, 1))
    other = st.sweep("sma_trend", shocked, {"n": [5, 10, 20, 50]})
    for a, b in zip(base["rows"], other["rows"], strict=True):
        assert a["params"] == b["params"]
        assert a["train"] == b["train"]
        assert a["rank_train"] == b["rank_train"]
    assert base["best_train"]["params"] == other["best_train"]["params"]
    assert base["baseline"]["train"] == other["baseline"]["train"]
    assert base["rows"][0]["test"] != other["rows"][0]["test"]


def test_sweep_test_run_keeps_indicator_warm_up():
    # a steadily rising price is above its 200-day average from row 200 on; the test window starts
    # at row 300, so a test run that restarted its indicators would sit in cash for 200 more rows
    rng = np.random.default_rng(1)
    close = 100 * np.exp(np.cumsum(0.002 + rng.normal(0, 0.0005, 600)))
    px = _px({"A": close})
    out = st.sweep("sma_trend", px, {"n": [200]}, split=0.5, costs=FREE)
    row = out["rows"][0]
    assert row["test"]["trades"] == 1
    assert row["test"]["total_return"] > 0.5
    assert row["train"]["trades"] == 1


def test_sweep_respects_max_runs_and_reports_truncation():
    px = _sweep_prices()
    out = st.sweep("sma_trend", px, {"n": list(range(5, 34))}, max_runs=5)
    assert out["n_trials"] == 5 and len(out["rows"]) == 5
    assert out["n_combinations"] == 29 and out["truncated"] is True
    ns = [r["params"]["n"] for r in out["rows"]]
    assert ns[0] == 5 and ns[-1] == 33 and ns == sorted(ns)
    full = st.sweep("sma_trend", px, {"n": [5, 10]}, max_runs=5)
    assert full["truncated"] is False


def test_sweep_skips_impossible_combinations():
    px = _sweep_prices()
    out = st.sweep("sma_cross", px, {"fast": [5, 30], "slow": [10, 20]})
    assert out["skipped_invalid"] == 2  # fast=30 is never shorter than slow=10 or slow=20
    assert out["n_trials"] == 2
    with pytest.raises(ValueError, match="Nessuna combinazione"):
        st.sweep("sma_cross", px, {"fast": [30, 40], "slow": [10, 20]})


def test_sweep_single_trial_and_other_metrics():
    px = _sweep_prices()
    one = st.sweep("sma_trend", px, {"n": [20]})
    assert one["n_trials"] == 1 and one["rank_correlation"] is None
    assert "una sola combinazione" in one["verdict"]
    for metric in ("cagr", "total_return", "max_drawdown", "calmar", "sortino"):
        out = st.sweep("sma_trend", px, {"n": [10, 20, 40]}, metric=metric)
        assert out["metric"] == metric and out["best_train"]["rank_train"] == 1


def test_sweep_multi_asset_strategy():
    px = _walk(31, 600, 3, drift=0.0004)
    out = st.sweep("momentum_rotation", px, {"top_n": [1, 2], "lookback": [20, 60]})
    assert out["n_trials"] == 4
    json.dumps(out, allow_nan=False)


def test_sweep_validation():
    px = _sweep_prices()
    with pytest.raises(ValueError, match="Metrica sconosciuta"):
        st.sweep("sma_trend", px, {"n": [10]}, metric="fortuna")
    with pytest.raises(ValueError, match="split"):
        st.sweep("sma_trend", px, {"n": [10]}, split=0.99)
    with pytest.raises(ValueError, match="Parametro sconosciuto"):
        st.sweep("sma_trend", px, {"periodo": [10]})
    with pytest.raises(ValueError, match="deve essere tra"):
        st.sweep("sma_trend", px, {"n": [10, 9999]})
    with pytest.raises(ValueError, match="vuota"):
        st.sweep("sma_trend", px, {"n": []})
    with pytest.raises(ValueError, match="troppo corto"):
        st.sweep("sma_trend", px.iloc[:40], {"n": [10]})
    with pytest.raises(ValueError, match="Strategia sconosciuta"):
        st.sweep("nope", px, {})


def test_sweep_verdict_reports_failure_to_beat_buy_and_hold():
    # a steady uptrend: trend following lags the buy-and-hold it is compared with
    rng = np.random.default_rng(2)
    px = _px({"A": 100 * np.exp(np.cumsum(0.0015 + rng.normal(0, 0.004, 600)))})
    out = st.sweep("sma_trend", px, {"n": [10, 20, 40]})
    assert out["best_train"]["beat_baseline_test"] is False
    assert "non ha battuto il comprare e tenere" in out["verdict"]


# --------------------------------------------------------------------------- window helper


def test_window_targets_carry_the_position_held_at_the_start():
    px = _px({"A": range(1, 11)})
    t = pd.DataFrame({"A": [0.0, 1.0, 0.0]}, index=px.index[[0, 2, 7]])
    out = st._window_targets(t, px.iloc[5:])
    assert list(out.index) == [px.index[5], px.index[7]]
    assert out["A"].tolist() == [1.0, 0.0]
    exact = st._window_targets(t, px.iloc[2:])
    assert list(exact.index) == [px.index[2], px.index[7]]


# --------------------------------------------------------------------------- describe


def test_describe_is_json_safe_and_complete():
    d = st.describe()
    json.dumps(d, allow_nan=False)
    assert [x["key"] for x in d] == list(st.STRATEGIES)
    by_key = {x["key"]: x for x in d}
    sma = by_key["sma_trend"]
    assert set(sma) == {"key", "label", "description", "scope", "source", "params"}
    p = sma["params"][0]
    assert p == {"name": "n", "label": p["label"], "default": 200, "min": 2, "max": 400,
                 "step": 1, "choices": []}
    mix = by_key["fixed_mix"]["params"][0]
    assert mix["choices"] == ["none", "monthly", "quarterly", "yearly"] and mix["min"] is None
    assert by_key["momentum_rotation"]["scope"] == "multi"


# --------------------------------------------------------------------------- review additions


@pytest.mark.parametrize("key", sorted(_all_cases()))
def test_backtest_up_to_a_day_ignores_every_later_price(key):
    # end to end: builder + engine; nothing up to the close of `cut` may move
    px = _walk(15, 300, 3)
    cut = 180
    shocked = px.copy()
    rng = np.random.default_rng(7)
    shocked.iloc[cut + 1:] = (shocked.iloc[cut + 1:].to_numpy()
                              * rng.uniform(0.5, 2.0, (len(px) - cut - 1, 3)))
    a = st.backtest(key, px, params=_all_cases()[key]).result
    b = st.backtest(key, shocked, params=_all_cases()[key]).result
    stamp = px.index[cut]
    pd.testing.assert_series_equal(a.equity.loc[:stamp], b.equity.loc[:stamp])
    pd.testing.assert_frame_equal(a.weights.loc[:stamp], b.weights.loc[:stamp])


def test_backtest_and_sweep_always_execute_with_a_one_day_lag(monkeypatch):
    seen: list = []
    real = st.simulate

    def spy(*args, **kwargs):
        seen.append(kwargs.get("lag"))
        return real(*args, **kwargs)

    monkeypatch.setattr(st, "simulate", spy)
    px = _walk(3, 200, 2)
    st.backtest("sma_trend", px, params={"n": 10}, benchmark=px["A0"].rename("B"))
    st.sweep("momentum_rotation", px, {"top_n": [1], "lookback": [10, 20]})
    assert len(seen) >= 8 and all(lag == 1 for lag in seen)


def test_a_signal_seen_at_a_close_is_traded_at_the_next_close():
    # the close of row 3 (11) is the first above sma(3): the buy must happen at row 4 (12)
    px = _px({"A": [10, 10, 10, 11, 12, 9, 8, 9, 10, 13]})
    rep = st.backtest("sma_trend", px, params={"n": 3}, costs=FREE)
    first = rep.result.trades.iloc[0]
    assert first["date"] == px.index[4] and first["price"] == 12.0


def _best(rank_test: int, train: float, test: float) -> dict:
    return {"params": {"n": 10},
            "train": {"cagr": train, "sharpe": 1.0, "max_drawdown": train},
            "test": {"cagr": test, "sharpe": 0.5, "max_drawdown": test},
            "rank_train": 1, "rank_test": rank_test}


def test_verdict_says_the_best_stayed_first_when_it_did():
    v = st._verdict(2, "sharpe", _best(1, 0.1, 0.1), float("nan"), None, 0.1, 0.05)
    assert "solo in parte" not in v and "non ha mantenuto" not in v
    assert "prima" in v
    v3 = st._verdict(3, "sharpe", _best(1, 0.1, 0.1), 1.0, None, 0.1, 0.05)
    assert "solo in parte" not in v3


def test_verdict_names_the_lost_edge_and_shows_returns_as_percentages():
    v = st._verdict(5, "cagr", _best(5, 0.08, -0.03), -0.5, False, -0.1, 0.2)
    assert "+8,0%" in v and "-3,0%" in v
    assert "non ha mantenuto il suo vantaggio" in v
    middle = st._verdict(4, "max_drawdown", _best(2, -0.2, -0.25), 0.3, None, 0.0, 0.0)
    assert "-20,0%" in middle and "-25,0%" in middle
    assert "solo in parte" in middle and "vantaggio" in middle


def test_backtest_note_describes_exposure_as_a_share_of_capital():
    px = _walk(4, 300, 1)
    rep = st.backtest("vol_target", px, params={"target": 0.05, "window": 10})
    assert rep.exposure < 0.5
    text = " ".join(rep.notes)
    assert "del capitale" in text and "del tempo" not in text


def test_descriptions_do_not_suggest_that_a_rule_works():
    for s in st.STRATEGIES.values():
        assert "tende" not in s.description, s.key
