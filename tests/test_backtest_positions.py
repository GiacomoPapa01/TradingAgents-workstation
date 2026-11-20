"""Position-aware backtests: fractional target weights, the position told to the
agents, run metadata and scoring under the rule the run was told."""

import json

import pandas as pd
import pytest

from tradingagents import backtest as bt

NO_FEES = bt.TradingCosts.none()


class _AwareGraph:
    """Fake graph that records the position context it was handed."""

    def __init__(self, ratings):
        self.ratings = ratings
        self.contexts = []

    def propagate(self, ticker, date, asset_type="stock", position_context=""):
        self.contexts.append((ticker, date, position_context))
        return {}, self.ratings.get((ticker, date), "Hold")


def _flat(n=6, start="2026-07-01"):
    idx = pd.bdate_range(start, periods=n)
    return pd.Series([0.0] * n, index=idx)


def _decisions(rows):
    return pd.DataFrame(
        [{"ticker": t, "date": d, "rating": r, "status": "ok"} for t, d, r in rows]
    )


# --------------------------------------------------------------------------
# Sleeve maths with fractional weights
# --------------------------------------------------------------------------


@pytest.mark.unit
def test_sleeve_trades_to_the_target_weight_and_pays_fees_on_the_notional():
    returns = _flat()
    position = pd.Series([0.5, 0.5, 1.0, 1.0, 0.25, 0.25], index=returns.index)
    values, fees, orders = bt.sleeve_equity(100.0, returns, position, fixed_fee=1.0, pct_fee=0.01)
    # Day 0: buy 50 -> fee 1 + 0.5; sleeve 98.5, held 49.25, cash 49.25.
    assert values.iloc[0] == pytest.approx(98.5)
    # Day 2: go to 100%: trade 49.25 -> fee 1 + 0.4925.
    assert values.iloc[2] == pytest.approx(98.5 - 1.4925)
    # Day 4: cut to 25%: trade 0.75 * value.
    v3 = values.iloc[3]
    assert values.iloc[4] == pytest.approx(v3 - 1.0 - 0.01 * abs(0.25 * v3 - v3))
    assert orders == 3
    assert fees == pytest.approx(100 - values.iloc[-1])  # flat prices: only fees move the sleeve


@pytest.mark.unit
def test_half_position_earns_half_the_move_and_drifts_without_rebalancing():
    idx = pd.bdate_range("2026-07-01", periods=3)
    returns = pd.Series([0.0, 0.10, 0.10], index=idx)
    position = pd.Series([0.5, 0.5, 0.5], index=idx)
    values, fees, orders = bt.sleeve_equity(100.0, returns, position, 0.0, 0.0)
    assert values.tolist() == pytest.approx([100.0, 105.0, 110.5])  # 50 held compounding, 50 cash
    assert orders == 1 and fees == 0.0


@pytest.mark.unit
def test_binary_weights_reproduce_the_all_or_nothing_sleeve():
    returns = _flat()
    position = pd.Series([1.0, 1.0, 0.0, 0.0, 1.0, 1.0], index=returns.index)
    values, fees, orders = bt.sleeve_equity(100.0, returns, position, 1.0, 0.0)
    assert values.tolist() == pytest.approx([99, 99, 98, 98, 97, 97])
    assert orders == 3 and fees == 3.0


@pytest.mark.unit
def test_position_series_applies_the_weight_map():
    idx = pd.bdate_range("2026-07-01", periods=5)
    dec = _decisions([
        ("AAA", "2026-07-01", "Overweight"), ("AAA", "2026-07-03", "Hold"),
        ("AAA", "2026-07-06", "Underweight"),
    ])
    weights = bt.position_series(idx, dec, 0.5).tolist()
    assert weights == [0.5, 0.75, 0.75, 0.75, 0.25]
    binary = bt.position_series(idx, dec, 0, weights=bt.RATING_TO_POSITION).tolist()
    assert binary == [0.0, 1.0, 1.0, 1.0, 0.0]


@pytest.mark.unit
def test_weight_map_and_labels():
    assert bt.RATING_TO_WEIGHT == {
        "Buy": 1.0, "Overweight": 0.75, "Hold": None, "Underweight": 0.25, "Sell": 0.0,
    }
    assert bt.start_label(0) == "cash" and bt.start_label(1.0) == "invested"
    assert bt.start_label(0.5) == "w50"


# --------------------------------------------------------------------------
# What the agents are told
# --------------------------------------------------------------------------


@pytest.mark.unit
def test_position_context_describes_the_holding_and_the_execution_rule():
    text = bt.position_context("NVDA", 0.5)
    assert "50% of this sleeve's allocation in NVDA (the rest is cash)" in text
    assert "Buy = 100%, Overweight = 75%, Hold = keep the current 50%, Underweight = 25%, Sell = 0%" in text
    assert "no position in NVDA" in bt.position_context("NVDA", 0.0)
    assert "fully invested" in bt.position_context("NVDA", 1.0)


@pytest.mark.unit
def test_run_grid_tells_each_run_its_position_and_records_the_settings(tmp_path):
    graph = _AwareGraph({
        ("AAA", "2026-07-01"): "Overweight", ("AAA", "2026-07-15"): "Hold",
        ("BBB", "2026-07-01"): "Sell", ("BBB", "2026-07-15"): "Buy",
    })
    bt.run_grid(
        ["AAA", "BBB"], ["2026-07-01", "2026-07-15"], tmp_path,
        {"quick_think_llm": "q", "memory_holding_days": 10},
        graph_factory=lambda *a: graph, initial_position=0.5,
    )
    by_run = {(t, d): ctx for t, d, ctx in graph.contexts}
    assert "50% of this sleeve's allocation in AAA" in by_run[("AAA", "2026-07-01")]
    assert "75% of this sleeve's allocation in AAA" in by_run[("AAA", "2026-07-15")]  # after Overweight
    assert "no position in BBB" in by_run[("BBB", "2026-07-15")]  # after Sell
    meta = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
    assert meta["initial_position"] == 0.5 and meta["weights"]["Hold"] is None
    assert meta["memory_holding_days"] == 10 and meta["quick_think_llm"] == "q"


@pytest.mark.unit
def test_run_grid_resume_replays_positions_from_the_decisions_file(tmp_path):
    first = _AwareGraph({("AAA", "2026-07-01"): "Underweight"})
    bt.run_grid(["AAA"], ["2026-07-01"], tmp_path, {}, graph_factory=lambda *a: first,
                initial_position=1.0)
    second = _AwareGraph({})
    bt.run_grid(["AAA"], ["2026-07-01", "2026-07-15"], tmp_path, {},
                graph_factory=lambda *a: second, initial_position=1.0)
    assert [(t, d) for t, d, _ in second.contexts] == [("AAA", "2026-07-15")]
    assert "25% of this sleeve's allocation in AAA" in second.contexts[0][2]
    with pytest.raises(ValueError, match="initial_position"):
        bt.run_grid(["AAA"], ["2026-07-29"], tmp_path, {}, graph_factory=lambda *a: second,
                    initial_position=0.0)


@pytest.mark.unit
def test_legacy_run_grid_passes_no_position_and_writes_no_metadata(tmp_path):
    class _Legacy:
        def propagate(self, ticker, date, asset_type="stock"):
            return {}, "Overweight"

    bt.run_grid(["AAA"], ["2026-07-01"], tmp_path, {}, graph_factory=lambda *a: _Legacy())
    assert not (tmp_path / "run.json").exists()
    assert bt.read_run_meta(tmp_path) == {}


# --------------------------------------------------------------------------
# Scoring under the rule the run was told
# --------------------------------------------------------------------------


def _prices(tickers, n=12, start="2026-06-29"):
    idx = pd.bdate_range(start, periods=n)
    return pd.DataFrame({t: [100 * 1.01 ** i for i in range(n)] for t in tickers}, index=idx)


@pytest.mark.unit
def test_evaluate_scores_an_aware_run_once_from_its_start_weight(tmp_path):
    graph = _AwareGraph({("AAA", "2026-07-01"): "Overweight", ("AAA", "2026-07-08"): "Underweight"})
    bt.run_grid(["AAA"], ["2026-07-01", "2026-07-08"], tmp_path, {},
                graph_factory=lambda *a: graph, initial_position=0.5)
    prices = _prices(["AAA"])
    results = bt.evaluate(tmp_path, prices_loader=lambda t, s, e: prices, end="2026-07-15",
                          capital=1000, costs=NO_FEES)
    assert list(results) == [0.5]
    row = results[0.5].per_ticker.loc["AAA"]
    assert row["trades"] == 3  # initial 50%, then 75%, then 25%
    assert 0 < row["time_invested"] < 1
    assert (tmp_path / "daily_w50.csv").exists()
    summary = pd.read_csv(tmp_path / "summary.csv")
    assert set(summary["start"]) == {"w50"}


@pytest.mark.unit
def test_evaluate_scores_a_legacy_run_all_or_nothing_from_both_starts(tmp_path):
    class _Legacy:
        def propagate(self, ticker, date, asset_type="stock"):
            return {}, "Overweight"

    bt.run_grid(["AAA"], ["2026-07-01"], tmp_path, {}, graph_factory=lambda *a: _Legacy())
    prices = _prices(["AAA"])
    results = bt.evaluate(tmp_path, prices_loader=lambda t, s, e: prices, end="2026-07-15",
                          capital=1000, costs=NO_FEES)
    assert sorted(results) == [0, 1]
    assert results[0].per_ticker.loc["AAA", "trades"] == 1  # Overweight = full entry
    assert results[0].per_ticker.loc["AAA", "time_invested"] > 0.5
