"""Backtest harness: grid runner (resumable, error-tolerant) and the dollar scorer."""

from pathlib import Path

import pandas as pd
import pytest

from tradingagents import backtest as bt

NO_FEES = bt.TradingCosts.none()


class _FakeGraph:
    def __init__(self, ratings=None, fail_on=()):
        self.calls = []
        self.ratings = ratings or {}
        self.fail_on = set(fail_on)

    def propagate(self, ticker, date, asset_type="stock"):
        self.calls.append((ticker, date))
        if (ticker, date) in self.fail_on:
            raise RuntimeError("boom")
        return {}, self.ratings.get(ticker, "Hold")


def _prices(n=12, step=0.01, start="2026-07-01", ticker="AAA"):
    idx = pd.bdate_range(start, periods=n)
    return pd.DataFrame({ticker: [100 * (1 + step) ** i for i in range(n)]}, index=idx)


def _decisions(rows):
    return pd.DataFrame(
        [{"ticker": t, "date": d, "rating": r, "status": s} for t, d, r, s in rows]
    )


def _iso(ts):
    return ts.strftime("%Y-%m-%d")


# --------------------------------------------------------------------------
# Inputs
# --------------------------------------------------------------------------


@pytest.mark.unit
def test_load_portfolio_strips_comments_and_blank_lines(tmp_path):
    f = tmp_path / "p.txt"
    f.write_text("# header\nSPY etf # etf\n\n msft \nBTC-USD crypto\n", encoding="utf-8")
    assert bt.load_portfolio(f) == ["SPY", "MSFT", "BTC-USD"]
    assert bt.load_portfolio_tags(f) == {"SPY": "etf", "MSFT": "", "BTC-USD": "crypto"}


@pytest.mark.unit
def test_load_portfolio_rejects_an_empty_file_and_unknown_tags(tmp_path):
    f = tmp_path / "p.txt"
    f.write_text("# nothing here\n", encoding="utf-8")
    with pytest.raises(ValueError):
        bt.load_portfolio(f)
    f.write_text("SPY bond\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown tag"):
        bt.load_portfolio(f)


@pytest.mark.unit
def test_decision_dates_step_in_business_days():
    dates = bt.decision_dates("2026-07-01", "2026-08-31", "10B")
    assert dates[0] == "2026-07-01"
    assert all(pd.Timestamp(d).weekday() < 5 for d in dates)
    assert (pd.Timestamp(dates[1]) - pd.Timestamp(dates[0])).days == 14


@pytest.mark.unit
@pytest.mark.parametrize(
    "ticker, expected",
    [("BTC-USD", "crypto"), ("ETH-USD", "crypto"), ("SPY", "stock"), ("ENI.MI", "stock")],
)
def test_asset_type_detection(ticker, expected):
    assert bt.asset_type_for(ticker) == expected


# --------------------------------------------------------------------------
# Cost estimate
# --------------------------------------------------------------------------


@pytest.mark.unit
def test_estimate_cost_prefers_the_longest_prefix():
    cost = bt.estimate_cost_usd(
        {"claude-sonnet-5-5": (1_000_000, 0), "claude-sonnet-5": (0, 1_000_000)}
    )
    assert cost == pytest.approx(2.0 + 10.0)


@pytest.mark.unit
def test_estimate_cost_is_none_for_unknown_models():
    assert bt.estimate_cost_usd({"gpt-5.5": (10, 10)}) is None
    assert bt.estimate_cost_usd({}) == 0.0


@pytest.mark.unit
def test_usage_delta_reports_only_what_changed():
    before = {"calls": 2, "tokens": {"m1": (10, 5)}}
    after = {"calls": 5, "tokens": {"m1": (10, 5), "m2": (7, 3)}}
    assert bt.usage_delta(before, after) == {"calls": 3, "tokens": {"m2": (7, 3)}}


@pytest.mark.unit
def test_read_decisions_tolerates_a_file_without_a_header_yet(tmp_path):
    (tmp_path / bt.DECISIONS_FILE).write_text("", encoding="utf-8")
    df = bt.read_decisions(tmp_path)
    assert df.empty and list(df.columns) == bt.DECISION_COLUMNS


@pytest.mark.unit
def test_api_cost_sums_every_row_including_failures():
    df = pd.DataFrame({"status": ["ok", "error", "ok"], "cost_usd": ["1.5", "0.25", ""]})
    assert bt.api_cost_usd(df) == pytest.approx(1.75)
    assert bt.api_cost_usd(pd.DataFrame(columns=bt.DECISION_COLUMNS)) == 0.0


# --------------------------------------------------------------------------
# Grid runner
# --------------------------------------------------------------------------


@pytest.mark.unit
def test_run_grid_walks_dates_then_tickers_and_resumes(tmp_path):
    graph = _FakeGraph({"AAA": "Buy", "BBB": "Hold"})
    dates = ["2026-07-01", "2026-07-15"]

    df = bt.run_grid(["AAA", "BBB"], dates, tmp_path, {}, graph_factory=lambda *a: graph)

    assert graph.calls == [
        ("AAA", "2026-07-01"), ("BBB", "2026-07-01"),
        ("AAA", "2026-07-15"), ("BBB", "2026-07-15"),
    ]
    assert list(df["rating"]) == ["Buy", "Hold", "Buy", "Hold"]

    graph.calls.clear()
    df2 = bt.run_grid(["AAA", "BBB"], dates, tmp_path, {}, graph_factory=lambda *a: graph)
    assert graph.calls == []  # everything already decided
    assert len(df2) == 4


@pytest.mark.unit
def test_run_grid_records_an_error_and_retries_it_next_time(tmp_path):
    graph = _FakeGraph({"AAA": "Buy"}, fail_on={("AAA", "2026-07-01")})
    dates = ["2026-07-01", "2026-07-15"]

    df = bt.run_grid(["AAA"], dates, tmp_path, {}, graph_factory=lambda *a: graph)
    assert list(df["status"]) == ["error", "ok"]
    assert "boom" in df["error"].iloc[0]

    graph.fail_on.clear()
    graph.calls.clear()
    bt.run_grid(["AAA"], dates, tmp_path, {}, graph_factory=lambda *a: graph)
    assert graph.calls == [("AAA", "2026-07-01")]  # only the failed pair is retried
    assert (bt.read_decisions(tmp_path)["status"] == "ok").sum() == 2


@pytest.mark.unit
def test_run_grid_stops_after_consecutive_failures(tmp_path):
    dates = ["2026-07-01", "2026-07-15", "2026-07-29", "2026-08-12"]
    graph = _FakeGraph(fail_on={("AAA", d) for d in dates})

    with pytest.raises(RuntimeError, match="consecutive"):
        bt.run_grid(
            ["AAA"], dates, tmp_path, {}, graph_factory=lambda *a: graph,
            max_consecutive_errors=2,
        )
    assert len(bt.read_decisions(tmp_path)) == 2  # both failures were still recorded


@pytest.mark.unit
def test_run_grid_stops_when_the_api_budget_is_reached(tmp_path):
    class _BillingGraph(_FakeGraph):
        def __init__(self, usage):
            super().__init__({"AAA": "Hold"})
            self.usage = usage

        def propagate(self, ticker, date, asset_type="stock"):
            # Pretend every run bills one million Haiku 5.5 output tokens ($0.50).
            bucket = self.usage.tokens.setdefault("claude-haiku-5-5", [0, 0])
            bucket[1] += 1_000_000
            return super().propagate(ticker, date, asset_type)

    dates = ["2026-07-01", "2026-07-15", "2026-07-29", "2026-08-12"]
    with pytest.raises(RuntimeError, match="budget"):
        bt.run_grid(
            ["AAA"], dates, tmp_path, {},
            graph_factory=lambda asset_type, config, callbacks: _BillingGraph(callbacks[0]),
            max_cost_usd=1.2,
        )
    recorded = bt.read_decisions(tmp_path)
    assert len(recorded) == 3  # 0.50, 1.00, 1.50 -> stops after the row that reaches the cap
    assert bt.api_cost_usd(recorded) == pytest.approx(1.5)


@pytest.mark.unit
def test_run_grid_isolates_memory_and_logs_under_the_output_dir(tmp_path):
    captured = {}

    def factory(asset_type, config, callbacks):
        captured.update(config)
        return _FakeGraph()

    live = {"memory_log_path": "live.md", "results_dir": "live", "checkpoint_enabled": False}
    bt.run_grid(["AAA"], ["2026-07-01"], tmp_path, live, graph_factory=factory)

    assert Path(captured["memory_log_path"]).parent == tmp_path
    assert Path(captured["results_dir"]).parent == tmp_path
    assert captured["checkpoint_enabled"] is True
    assert live["memory_log_path"] == "live.md"  # the live config is left untouched


@pytest.mark.unit
def test_crypto_tickers_get_their_own_graph(tmp_path):
    seen = []

    def factory(asset_type, config, callbacks):
        seen.append(asset_type)
        return _FakeGraph()

    bt.run_grid(["BTC-USD", "AAA"], ["2026-07-01"], tmp_path, {}, graph_factory=factory)
    assert sorted(seen) == ["crypto", "stock"]


# --------------------------------------------------------------------------
# Scorer: positions and returns (no fees)
# --------------------------------------------------------------------------


@pytest.mark.unit
def test_max_drawdown():
    assert bt.max_drawdown(pd.Series([1.0, 1.2, 0.9, 1.0, 1.3])) == pytest.approx(0.9 / 1.2 - 1)
    assert bt.max_drawdown(pd.Series([1.0, 1.1, 1.2])) == 0.0


@pytest.mark.unit
def test_buy_then_sell_executes_at_the_next_close():
    prices = _prices()
    idx = prices.index
    dec = _decisions([("AAA", _iso(idx[2]), "Buy", "ok"), ("AAA", _iso(idx[6]), "Sell", "ok")])

    row = bt.simulate(prices, dec, initial_position=0, costs=NO_FEES).per_ticker.loc["AAA"]

    # In at the close of day 3, out at the close of day 7: four daily returns earned.
    assert row["strategy_return"] == pytest.approx(1.01 ** 4 - 1)
    assert row["trades"] == 2
    # Buy-and-hold is measured from the first decision date onwards.
    assert row["buy_hold_return"] == pytest.approx(1.01 ** 9 - 1)


@pytest.mark.unit
def test_hold_never_changes_the_position():
    prices = _prices()
    dec = _decisions([("AAA", _iso(prices.index[0]), "Hold", "ok")])

    cash = bt.simulate(prices, dec, 0, costs=NO_FEES).per_ticker.loc["AAA"]
    invested = bt.simulate(prices, dec, 1, costs=NO_FEES).per_ticker.loc["AAA"]

    assert cash["strategy_return"] == 0 and cash["trades"] == 0
    assert invested["strategy_return"] == pytest.approx(invested["buy_hold_return"])
    assert invested["trades"] == 1  # the initial purchase is an order too


@pytest.mark.unit
def test_overweight_and_underweight_map_to_in_and_out():
    assert bt.RATING_TO_POSITION["Overweight"] == 1
    assert bt.RATING_TO_POSITION["Underweight"] == 0
    assert bt.RATING_TO_POSITION["Hold"] is None


@pytest.mark.unit
def test_portfolio_splits_capital_equally_and_never_rebalances():
    idx = pd.bdate_range("2026-07-01", periods=6)
    prices = pd.DataFrame(
        {"UP": [100 * 1.02 ** i for i in range(6)], "FLAT": [50.0] * 6}, index=idx
    )
    dec = _decisions([("UP", _iso(idx[0]), "Buy", "ok"), ("FLAT", _iso(idx[0]), "Buy", "ok")])

    res = bt.simulate(prices, dec, 0, capital=1000, costs=NO_FEES)

    # Each sleeve starts with $500. UP earns four 2% days (in at the close of
    # day 2), FLAT earns nothing; the portfolio is the sum of the sleeves.
    assert res.portfolio["strategy_value"] == pytest.approx(500 * 1.02 ** 4 + 500, abs=0.01)
    assert res.portfolio["strategy_return"] == pytest.approx((1.02 ** 4 + 1) / 2 - 1)
    # Buy-and-hold: five 2% days on UP, nothing on FLAT.
    assert res.portfolio["buy_hold_return"] == pytest.approx((1.02 ** 5 + 1) / 2 - 1)


@pytest.mark.unit
def test_simulate_ignores_failed_rows_and_unpriced_tickers():
    prices = _prices()
    d0, d3 = _iso(prices.index[0]), _iso(prices.index[3])
    dec = _decisions([
        ("AAA", d0, "Buy", "ok"),
        ("ZZZ", d0, "Buy", "ok"),      # no price column -> skipped
        ("AAA", d3, "Sell", "error"),  # failed run -> ignored
    ])

    res = bt.simulate(prices, dec, 0, costs=NO_FEES)

    assert list(res.per_ticker.index) == ["AAA"]
    assert res.per_ticker.loc["AAA", "trades"] == 1


# --------------------------------------------------------------------------
# Scorer: broker fees and API cost
# --------------------------------------------------------------------------


def _buy_sell(prices):
    idx = prices.index
    return _decisions([("AAA", _iso(idx[2]), "Buy", "ok"), ("AAA", _iso(idx[6]), "Sell", "ok")])


@pytest.mark.unit
def test_fixed_commission_is_charged_on_every_order():
    prices = _prices()
    costs = bt.TradingCosts(stock_commission=1.0, etf_commission=0, crypto_fee_pct=0,
                            spread_pct=0, fx_fee_pct=0, withdrawal_fee=0)

    row = bt.simulate(prices, _buy_sell(prices), 0, capital=100, costs=costs).per_ticker.loc["AAA"]

    # $100 sleeve: buy costs $1 (99 invested), four 1% days, sell costs another $1.
    assert row["strategy_return"] == pytest.approx((99 * 1.01 ** 4 - 1) / 100 - 1)
    assert row["fees_usd"] == pytest.approx(2.0)
    assert row["kind"] == "stock"


@pytest.mark.unit
def test_etf_tickers_pay_the_etf_schedule():
    prices = _prices()
    costs = bt.TradingCosts(stock_commission=1.0, etf_commission=0, crypto_fee_pct=0,
                            spread_pct=0, fx_fee_pct=0, withdrawal_fee=0)

    res = bt.simulate(prices, _buy_sell(prices), 0, capital=100, costs=costs, etfs=["aaa"])

    assert res.per_ticker.loc["AAA", "kind"] == "etf"
    assert res.per_ticker.loc["AAA", "fees_usd"] == 0
    assert res.per_ticker.loc["AAA", "strategy_return"] == pytest.approx(1.01 ** 4 - 1)


@pytest.mark.unit
def test_crypto_pays_a_percentage_per_side():
    prices = _prices(ticker="BTC-USD")
    idx = prices.index
    dec = _decisions([("BTC-USD", _iso(idx[2]), "Buy", "ok"), ("BTC-USD", _iso(idx[6]), "Sell", "ok")])
    costs = bt.TradingCosts(stock_commission=1.0, etf_commission=0, crypto_fee_pct=0.01,
                            spread_pct=0, fx_fee_pct=0, withdrawal_fee=0)

    row = bt.simulate(prices, dec, 0, capital=100, costs=costs).per_ticker.loc["BTC-USD"]

    assert row["kind"] == "crypto"
    assert row["strategy_return"] == pytest.approx(0.99 * 1.01 ** 4 * 0.99 - 1)


@pytest.mark.unit
def test_spread_is_paid_per_side_on_top_of_commission():
    prices = _prices()
    costs = bt.TradingCosts(stock_commission=0, etf_commission=0, crypto_fee_pct=0,
                            spread_pct=0.001, fx_fee_pct=0, withdrawal_fee=0)

    row = bt.simulate(prices, _buy_sell(prices), 0, capital=100, costs=costs).per_ticker.loc["AAA"]

    assert row["strategy_return"] == pytest.approx(0.999 * 1.01 ** 4 * 0.999 - 1)


@pytest.mark.unit
def test_fx_fee_and_api_cost_hit_the_portfolio_bottom_line():
    prices = _prices()
    dec = _decisions([("AAA", _iso(prices.index[0]), "Hold", "ok")])
    costs = bt.TradingCosts(stock_commission=0, etf_commission=0, crypto_fee_pct=0,
                            spread_pct=0, fx_fee_pct=0.01, withdrawal_fee=5)

    p = bt.simulate(prices, dec, 0, capital=1000, costs=costs, api_cost=20).portfolio

    assert p["deposit_fee"] == pytest.approx(10.0)
    assert p["strategy_value"] == pytest.approx(990.0)   # stayed in cash
    assert p["net_value"] == pytest.approx(970.0)        # minus the API bill
    assert p["net_return"] == pytest.approx(-0.03)
    assert p["exit_costs"] == pytest.approx(5 + 990 * 0.01)


@pytest.mark.unit
def test_buy_and_hold_pays_its_single_purchase():
    prices = _prices()
    dec = _decisions([("AAA", _iso(prices.index[0]), "Hold", "ok")])
    costs = bt.TradingCosts(stock_commission=1.0, etf_commission=0, crypto_fee_pct=0,
                            spread_pct=0, fx_fee_pct=0, withdrawal_fee=0)

    p = bt.simulate(prices, dec, 1, capital=100, costs=costs).portfolio

    assert p["buy_hold_fees"] == pytest.approx(1.0)
    assert p["strategy_fees"] == pytest.approx(1.0)      # invested start buys once too
    assert p["strategy_value"] == pytest.approx(p["buy_hold_value"])


@pytest.mark.unit
def test_costs_from_overrides_keeps_defaults_for_none():
    costs = bt.costs_from_overrides(stock_commission=2.0, fx_fee_pct=None)
    assert costs.stock_commission == 2.0
    assert costs.fx_fee_pct == bt.TradingCosts().fx_fee_pct
    assert bt.TradingCosts.none().per_side("crypto") == (0.0, 0.0)


@pytest.mark.unit
def test_evaluate_writes_summary_and_curves_and_charges_the_api_bill(tmp_path):
    graph = _FakeGraph({"AAA": "Buy"})
    bt.run_grid(["AAA"], ["2026-07-01"], tmp_path, {}, graph_factory=lambda *a: graph)
    # Pretend the run cost something, as a real one would.
    csv_path = tmp_path / bt.DECISIONS_FILE
    csv_path.write_text(csv_path.read_text(encoding="utf-8").replace(",0.0000,", ",12.5000,"), encoding="utf-8")
    prices = _prices(start="2026-06-24", n=20)

    results = bt.evaluate(
        tmp_path, prices_loader=lambda tickers, start, end: prices, end="2026-07-31",
        capital=1400, etfs=["AAA"],
    )

    assert set(results) == {0, 1}
    p = results[0].portfolio
    assert p["api_cost"] == pytest.approx(12.5)
    assert p["net_value"] == pytest.approx(p["strategy_value"] - 12.5)
    assert results[0].per_ticker.loc["AAA", "kind"] == "etf"
    assert (tmp_path / "summary.csv").exists()
    assert (tmp_path / "daily_cash.csv").exists()
    assert (tmp_path / "daily_invested.csv").exists()
    report = bt.format_report(bt.read_decisions(tmp_path), results)
    assert "Decisions: 1 ok, 0 failed" in report
    assert "estimated API cost $12.50" in report
    assert "net of API cost" in report
