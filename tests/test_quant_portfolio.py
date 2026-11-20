"""Fixed-mix simulation, contributions, benchmark, risk split, exposures, stress and the one-call analysis."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from tradingagents.market.store import DataNotCached, MarketStore
from tradingagents.quant import metrics as qm, portfolio as pf
from tradingagents.quant.costs import TradingCosts
from tradingagents.quant.engine import simulate

pytestmark = pytest.mark.unit

FREE = TradingCosts.none()


def _walk(seed: int, n: int, cols: list[str], start="2015-01-01", freq="B") -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    r = rng.normal(0.0003, 0.012, size=(n, len(cols)))
    px = 100.0 * np.exp(np.cumsum(r, axis=0))
    return pd.DataFrame(px, index=pd.date_range(start, periods=n, freq=freq), columns=cols)


# --------------------------------------------------------------------------- calendar


def test_rebalance_dates_are_period_ends_without_the_last_row():
    idx = pd.date_range("2024-01-01", "2024-07-10", freq="B")
    monthly = pf.rebalance_dates(idx, "monthly")
    assert list(monthly.strftime("%Y-%m-%d")) == [
        "2024-01-31", "2024-02-29", "2024-03-29", "2024-04-30", "2024-05-31", "2024-06-28"]
    assert list(pf.rebalance_dates(idx, "quarterly").strftime("%Y-%m-%d")) == [
        "2024-03-29", "2024-06-28"]
    assert len(pf.rebalance_dates(idx, "yearly")) == 0
    assert len(pf.rebalance_dates(idx, "none")) == 0
    with pytest.raises(ValueError, match="sconosciuta"):
        pf.rebalance_dates(idx, "weekly")


def test_mix_targets_rows_and_normalisation():
    px = _walk(0, 300, ["A", "B"])
    t = pf.mix_targets(px, {"A": 3.0, "B": 1.0}, rebalance="quarterly",
                       contribution_dates=["2015-02-01", "2030-01-01"])
    assert t.index[0] == px.index[0]
    np.testing.assert_allclose(t.to_numpy(), np.tile([0.75, 0.25], (len(t), 1)))
    assert pd.Timestamp("2015-02-02") in t.index
    assert set(pf.rebalance_dates(px.index, "quarterly")) <= set(t.index)
    assert len(pf.mix_targets(px, {"A": 0.5}, rebalance="none")) == 1
    with pytest.raises(ValueError, match="negativo"):
        pf.mix_targets(px, {"A": -0.1})
    with pytest.raises(ValueError, match="Mancano i prezzi"):
        pf.mix_targets(px, {"C": 1.0})


# --------------------------------------------------------------------------- simulate_mix


@pytest.mark.parametrize("mode", ["monthly", "quarterly", "yearly"])
def test_calendar_rebalancing_trades_only_on_period_ends(mode):
    px = _walk(1, 600, ["A", "B", "C"])
    rep = pf.simulate_mix(px, {"A": 0.5, "B": 0.3, "C": 0.2}, rebalance=mode, costs=FREE)
    days = set(pd.DatetimeIndex(rep.result.trades["date"]))
    allowed = {px.index[0]} | set(pf.rebalance_dates(px.index, mode))
    assert days <= allowed and px.index[0] in days
    end_weights = rep.result.weights.loc[pf.rebalance_dates(px.index, mode)]
    np.testing.assert_allclose(end_weights.to_numpy(), np.tile([0.5, 0.3, 0.2], (len(end_weights), 1)),
                               atol=1e-12)


def test_no_rebalancing_is_buy_and_hold():
    px = _walk(2, 400, ["A", "B"])
    rep = pf.simulate_mix(px, {"A": 0.7, "B": 0.3}, rebalance="none", costs=FREE)
    assert len(rep.result.trades) == 2
    expected = 0.7 * px["A"] / px["A"].iloc[0] + 0.3 * px["B"] / px["B"].iloc[0]
    np.testing.assert_allclose(rep.result.twr.to_numpy(), expected.to_numpy(), rtol=1e-12)


def test_threshold_rebalances_the_day_after_the_drift():
    idx = pd.date_range("2024-01-01", periods=30, freq="B")
    a = np.full(30, 100.0)
    a[10:] = 130.0
    px = pd.DataFrame({"A": a, "B": 100.0}, index=idx)
    rep = pf.simulate_mix(px, {"A": 0.5, "B": 0.5}, rebalance="threshold", threshold=0.05,
                          costs=FREE)
    days = sorted(set(pd.DatetimeIndex(rep.result.trades["date"])))
    assert days == [idx[0], idx[11]]
    assert rep.result.weights["A"].iloc[10] == pytest.approx(65 / 115)
    assert rep.result.weights["A"].iloc[11] == pytest.approx(0.5)
    small = pf.simulate_mix(px, {"A": 0.5, "B": 0.5}, rebalance="threshold", threshold=0.1,
                            costs=FREE)
    assert len(small.result.trades) == 2
    with pytest.raises(ValueError, match="soglia"):
        pf.simulate_mix(px, {"A": 0.5, "B": 0.5}, rebalance="threshold", threshold=0.0)


def test_rule_path_matches_the_target_table_path():
    px = _walk(3, 500, ["A", "B", "C"])
    w = pd.Series({"A": 0.4, "B": 0.4, "C": 0.1})
    table = simulate(px, pf.mix_targets(px, w, rebalance="monthly"), costs=TradingCosts(), lag=0)
    rule = pf._mix_rule(list(px.columns), w.to_numpy(), rebalance="monthly", threshold=0.05,
                        index=px.index, contributions=None)
    called = simulate(px, rule, costs=TradingCosts(), lag=0)
    np.testing.assert_allclose(called.equity.to_numpy(), table.equity.to_numpy(), rtol=1e-12)
    assert len(called.trades) == len(table.trades)


def test_contributions_are_invested_without_selling():
    px = _walk(4, 520, ["A", "B"])
    rep = pf.simulate_mix(px, {"A": 0.6, "B": 0.4}, rebalance="none", initial=1000.0,
                          monthly_contribution=100.0)
    months = px.index.to_period("M").nunique()
    assert rep.result.invested.iloc[-1] == pytest.approx(1000.0 + 100.0 * (months - 1))
    assert set(rep.result.trades["side"]) == {"buy"}
    month_start = px.index[np.r_[False, px.index.month[1:] != px.index.month[:-1]]]
    assert set(pd.DatetimeIndex(rep.result.trades["date"])) == {px.index[0]} | set(month_start)
    assert rep.result.cash.max() < 1.0 + 1e-9
    assert any("totale versato" in n for n in rep.notes)
    assert np.isfinite(rep.metrics["money_weighted_return"])
    yearly = pf.simulate_mix(px, {"A": 0.6, "B": 0.4}, rebalance="yearly", monthly_contribution=50.0,
                             costs=FREE)
    assert "sell" in set(yearly.result.trades["side"])


def test_negative_monthly_contribution_is_refused_instead_of_silently_ignored():
    px = _walk(15, 300, ["A", "B"])
    with pytest.raises(ValueError, match="prelievi"):
        pf.simulate_mix(px, {"A": 0.6, "B": 0.4}, monthly_contribution=-100.0)


def test_benchmark_is_like_for_like():
    px = _walk(5, 600, ["A", "B"])
    bench = px["A"].rename("IDX")
    rep = pf.simulate_mix(px[["A"]], {"A": 1.0}, rebalance="none", initial=2000.0,
                          monthly_contribution=150.0, kinds={"A": "etf"}, benchmark=bench,
                          deposit_fee_pct=0.01)
    b = rep.benchmark_result
    np.testing.assert_allclose(rep.result.equity.to_numpy(), b.equity.to_numpy(), rtol=1e-10)
    np.testing.assert_allclose(rep.result.invested.to_numpy(), b.invested.to_numpy())
    assert rep.benchmark_metrics["fees"] == pytest.approx(rep.metrics["fees"])
    assert rep.benchmark_metrics["deposit_fees"] == pytest.approx(rep.metrics["deposit_fees"])
    assert rep.metrics["excess_cagr"] == pytest.approx(0.0, abs=1e-10)
    assert list(rep.annual.columns) == ["portfolio", "benchmark"]
    assert rep.benchmark_name == "IDX"
    assert any("IDX" in n and "stesso capitale" in n for n in rep.notes)


def test_benchmark_starting_later_trims_the_window():
    px = _walk(6, 300, ["A", "B"])
    bench = px["A"].iloc[100:].rename("IDX")
    rep = pf.simulate_mix(px, {"A": 0.5, "B": 0.5}, benchmark=bench)
    assert rep.result.equity.index[0] == px.index[100]
    assert rep.window["start"] == px.index[100].date().isoformat()
    assert any("benchmark" in n for n in rep.notes)


def test_by_asset_contributions_sum_to_the_total_return_without_costs():
    px = _walk(7, 700, ["A", "B", "C"])
    rep = pf.simulate_mix(px, {"A": 0.5, "B": 0.25, "C": 0.25}, rebalance="quarterly", costs=FREE)
    total = qm.total_return(rep.result.twr)
    assert rep.by_asset["contribution"].sum() == pytest.approx(total, rel=1e-10)
    assert list(rep.by_asset.columns) == ["weight_target", "weight_final", "return",
                                          "contribution", "volatility", "max_drawdown"]
    assert rep.by_asset.loc["A", "return"] == pytest.approx(px["A"].iloc[-1] / px["A"].iloc[0] - 1)
    assert (rep.by_asset["max_drawdown"] <= 0).all()


def test_weights_below_one_leave_cash_and_window_reports_the_limiting_asset():
    px = _walk(8, 300, ["A", "B"])
    px.loc[px.index[:50], "B"] = np.nan
    rep = pf.simulate_mix(px, {"A": 0.3, "B": 0.3}, rebalance="none", costs=FREE)
    assert rep.window["limiting_asset"] == "B"
    assert rep.result.equity.index[0] == px.index[50]
    assert rep.result.cash.iloc[-1] == pytest.approx(0.4 * 10_000.0)
    assert any("liquidità" in n for n in rep.notes)
    assert any("storia più corta" in n for n in rep.notes)


def test_an_asset_whose_prices_stop_early_ends_the_window_instead_of_staying_flat():
    px = _walk(12, 400, ["A", "B"])
    px.loc[px.index[300:], "B"] = np.nan
    rep = pf.simulate_mix(px, {"A": 0.5, "B": 0.5}, rebalance="monthly", costs=FREE)
    assert rep.result.equity.index[-1] == px.index[299]
    assert rep.window["end"] == px.index[299].date().isoformat()
    assert any("B" in n and "finisce" in n for n in rep.notes)
    gap = _walk(12, 400, ["A", "B"])
    gap.loc[gap.index[100:103], "B"] = np.nan
    rep_gap = pf.simulate_mix(gap, {"A": 0.5, "B": 0.5}, costs=FREE)
    assert rep_gap.result.equity.index[-1] == px.index[-1]


def _hand_mix(px: pd.DataFrame, w: np.ndarray, *, initial: float, contrib: pd.Series | None,
              calendar: set, threshold: float | None) -> np.ndarray:
    """Frictionless reference: the rules of simulate_mix written out day by day."""
    units = np.zeros(px.shape[1])
    cash = 0.0
    out = []
    drifted = False
    for i, (d, p) in enumerate(zip(px.index, px.to_numpy(), strict=True)):
        cash += initial if i == 0 else 0.0
        if contrib is not None and d in contrib.index:
            cash += float(contrib[d])
        total = cash + float(units @ p)
        if i == 0 or d in calendar or (threshold is not None and drifted):
            units = w * total / p
            cash = total - float(units @ p)
        elif contrib is not None and d in contrib.index:
            spare = cash / total - (1.0 - w.sum())
            if spare > 1e-9:
                units = units + spare * total * (w / w.sum()) / p
                cash = total - float(units @ p)
        if threshold is not None:
            now = units * p / (cash + float(units @ p))
            drifted = bool(np.max(np.abs(now - w)) > threshold + 1e-12)
        out.append(cash + float(units @ p))
    return np.array(out)


@pytest.mark.parametrize("mode", ["none", "monthly", "quarterly", "yearly", "threshold"])
@pytest.mark.parametrize("monthly", [0.0, 250.0])
def test_simulate_mix_matches_a_hand_simulation(mode, monthly):
    px = _walk(13, 800, ["A", "B", "C"])
    px["C"] = px["C"] ** 1.6 / 100.0 ** 0.6
    w = np.array([0.5, 0.3, 0.15])
    rep = pf.simulate_mix(px, dict(zip(px.columns, w, strict=True)), rebalance=mode, threshold=0.04,
                          initial=5000.0, monthly_contribution=monthly, costs=FREE)
    contrib = pf._monthly_contributions(px.index, monthly)
    calendar = set(pf.rebalance_dates(px.index, mode)) if mode in pf.CALENDAR else set()
    hand = _hand_mix(px, w, initial=5000.0, contrib=contrib, calendar=calendar,
                     threshold=0.04 if mode == "threshold" else None)
    np.testing.assert_allclose(rep.result.equity.to_numpy(), hand, rtol=1e-10)


def test_fees_taxes_and_kinds_are_passed_through_to_the_engine():
    px = _walk(14, 600, ["A", "B"])
    costs = TradingCosts(stock_commission=2.0, etf_commission=0.0, crypto_fee_pct=0.01,
                         spread_pct=0.001, fx_fee_pct=0.0, withdrawal_fee=0.0)
    rep = pf.simulate_mix(px, {"A": 0.6, "B": 0.4}, rebalance="quarterly", costs=costs,
                          kinds={"A": "etf", "B": "crypto"}, tax_rate=0.26, deposit_fee_pct=0.01,
                          monthly_contribution=100.0)
    rule = pf._mix_rule(list(px.columns), np.array([0.6, 0.4]), rebalance="quarterly",
                        threshold=0.05, index=px.index,
                        contributions=pf._monthly_contributions(px.index, 100.0))
    ref = simulate(px, rule, costs=costs, kinds={"A": "etf", "B": "crypto"}, lag=0,
                   contributions=pf._monthly_contributions(px.index, 100.0), tax_rate=0.26,
                   deposit_fee_pct=0.01)
    np.testing.assert_allclose(rep.result.equity.to_numpy(), ref.equity.to_numpy(), rtol=1e-12)
    assert rep.metrics["taxes"] > 0 and rep.metrics["deposit_fees"] > 0
    crypto = rep.result.trades[rep.result.trades["ticker"] == "B"]
    np.testing.assert_allclose(crypto["fee"].to_numpy(), crypto["notional"].to_numpy() * 0.011)


def test_to_dict_is_json_safe_and_downsampled():
    px = _walk(9, 2000, ["A", "B"])
    rep = pf.simulate_mix(px, {"A": 0.6, "B": 0.4}, benchmark=px["A"].rename("IDX"),
                          monthly_contribution=10.0)
    d = rep.to_dict(max_points=50)
    text = json.dumps(d, allow_nan=False)
    assert "NaN" not in text
    assert len(d["equity"]["dates"]) <= 50 and len(d["benchmark_equity"]["dates"]) <= 50
    assert len(d["weights_history"]["dates"]) <= 50
    assert d["equity"]["dates"][0] == px.index[0].date().isoformat()
    assert d["by_asset"][0]["ticker"] in ("A", "B")
    assert d["annual"][0]["year"] == 2015
    assert d["trades"]["count"] == len(rep.result.trades)


def test_compare_mixes_uses_one_common_window():
    px = _walk(10, 400, ["A", "B", "C"])
    px.loc[px.index[:30], "C"] = np.nan
    out = pf.compare_mixes(px, {"uno": {"A": 1.0}, "due": {"B": 0.5, "C": 0.5}}, costs=FREE)
    assert out["uno"].result.equity.index[0] == out["due"].result.equity.index[0] == px.index[30]


# --------------------------------------------------------------------------- risk split


def test_risk_contributions_sum_to_one_and_ratios():
    rng = np.random.default_rng(0)
    a = rng.normal(size=(4, 6))
    names = list("ABCD")
    cov = pd.DataFrame(a @ a.T / 6 + np.eye(4) * 0.01, index=names, columns=names)
    w = pd.Series([0.1, 0.2, 0.3, 0.4], index=names)
    rc = pf.risk_contributions(w, cov)
    assert rc.sum() == pytest.approx(1.0, abs=1e-12)
    sd = np.array([0.1, 0.2, 0.3])
    same = pd.DataFrame(np.outer(sd, sd), index=list("XYZ"), columns=list("XYZ"))
    assert pf.diversification_ratio(pd.Series([0.2, 0.3, 0.5], index=list("XYZ")), same) == \
        pytest.approx(1.0, abs=1e-12)
    eq = pd.Series(0.25, index=names)
    assert pf.effective_bets(eq) == pytest.approx(4.0)
    diag = pd.DataFrame(np.eye(4) * 0.04, index=names, columns=names)
    assert pf.effective_bets(eq, diag) == pytest.approx(4.0)
    assert pf.diversification_ratio(eq, diag) == pytest.approx(2.0)
    assert pf.risk_contributions(pd.Series({"A": 1.0}), cov.loc[["A"], ["A"]]).iloc[0] == 1.0


def test_correlation_clusters_single_linkage():
    names = list("ABCDE")
    c = np.eye(5)
    for i, j, v in [(0, 1, 0.9), (1, 2, 0.85), (0, 2, 0.6), (3, 4, 0.5), (2, 3, 0.3)]:
        c[i, j] = c[j, i] = v
    corr = pd.DataFrame(c, index=names, columns=names)
    assert pf.correlation_clusters(corr, 0.8) == [["A", "B", "C"]]
    c[3, 4] = c[4, 3] = 0.95
    corr = pd.DataFrame(c, index=names, columns=names)
    assert pf.correlation_clusters(corr, 0.8) == [["A", "B", "C"], ["D", "E"]]
    assert pf.correlation_clusters(corr, 0.99) == []


# --------------------------------------------------------------------------- stress


def test_stress_measures_only_the_windows_the_data_covers():
    idx = pd.date_range("2007-01-01", "2010-12-31", freq="B")
    t = np.arange(len(idx), dtype=float)
    a = 100.0 + t
    trough = idx.get_indexer([pd.Timestamp("2008-06-02")])[0]
    a[trough] = 50.0
    px = pd.DataFrame({"A": a, "B": 100.0 * 1.0002 ** t}, index=idx)
    table = pf.stress(px, {"A": 1.0})
    assert list(table.index) == ["crisi_2008"]
    row = table.loc["crisi_2008"]
    p0 = px["A"].loc[:"2007-10-09"].iloc[-1]
    p1 = px["A"].loc[:"2009-03-09"].iloc[-1]
    assert row["return"] == pytest.approx(p1 / p0 - 1)
    peak = px["A"].iloc[trough - 1]
    assert row["max_drawdown"] == pytest.approx(50.0 / peak - 1)
    assert row["label"].startswith("2008")
    mixed = pf.stress(px, {"A": 0.5, "B": 0.5})
    assert -1 < mixed.loc["crisi_2008", "max_drawdown"] < 0
    assert pf.stress(px.loc["2009-01-01":], {"A": 1.0}).empty


# --------------------------------------------------------------------------- exposures


class FakeStore:
    """Answers like MarketStore for a few symbols; ZZZ was never downloaded."""

    infos = {
        "AAPL": {"quoteType": "EQUITY", "sector": "Technology", "country": "United States",
                 "longName": "Apple Inc.", "currency": "USD"},
        "SPY": {"quoteType": "ETF", "longName": "SPDR S&P 500", "currency": "USD"},
        "BTC-USD": {"quoteType": "CRYPTOCURRENCY", "currency": "USD"},
        "ENI.MI": {"quoteType": "EQUITY", "sector": "Energy", "country": "Italy",
                   "longName": "Eni S.p.A.", "currency": "EUR"},
    }
    kinds = {"AAPL": "stock", "SPY": "etf", "BTC-USD": "crypto", "ENI.MI": "stock"}
    funds = {"SPY": {
        "sector_weightings": {"technology": 0.4, "financial_services": 0.2, "healthcare": 0.3},
        "asset_classes": {"stockPosition": 0.98, "cashPosition": 0.02, "bondPosition": 0.0},
        "top_holdings": [
            {"symbol": "AAPL", "name": "Apple Inc", "weight": 0.07},
            {"symbol": "MSFT", "name": "Microsoft Corp", "weight": 0.06},
            {"symbol": "GOOGL", "name": "Alphabet Inc Class A", "weight": 0.02},
            {"symbol": "GOOG", "name": "Alphabet Inc Class C", "weight": 0.02},
        ],
        "expense_ratio": 0.0009, "overview": {},
    }}

    def __init__(self):
        self.offline_flags = []

    def _check(self, t, offline):
        self.offline_flags.append(offline)
        if t not in self.kinds:
            raise DataNotCached(t)

    def kind(self, t, *, offline=False):
        self._check(t, offline)
        return self.kinds[t]

    def info(self, t, *, offline=False, **_):
        self._check(t, offline)
        return dict(self.infos[t])

    def fund(self, t, *, offline=False, **_):
        self._check(t, offline)
        return dict(self.funds.get(t, {}))

    def currency(self, t, *, offline=False):
        self._check(t, offline)
        return self.infos[t]["currency"]

    def name(self, t, *, offline=False):
        return self.infos.get(t, {}).get("longName", t)


def _row(rows, key):
    found = [r for r in rows if r["key"] == key]
    return found[0]["weight"] if found else 0.0


def test_exposures_look_through_etfs_and_never_guess():
    store = FakeStore()
    out = pf.exposures(store, {"AAPL": 0.2, "SPY": 0.5, "BTC-USD": 0.1, "ZZZ": 0.1}, offline=True)
    json.dumps(out, allow_nan=False)
    assert all(store.offline_flags)
    assert _row(out["by_kind"], "etf") == pytest.approx(0.5)
    assert _row(out["by_kind"], "unknown") == pytest.approx(0.1)
    sectors = out["by_sector"]
    assert _row(sectors, "technology") == pytest.approx(0.2 + 0.5 * 0.98 * 0.4)
    assert _row(sectors, "financial_services") == pytest.approx(0.5 * 0.98 * 0.2)
    assert _row(sectors, "non_equity") == pytest.approx(0.1 + 0.5 * 0.02)
    assert _row(sectors, "unknown") == pytest.approx(0.5 * 0.098 + 0.1)
    assert [r["label"] for r in sectors if r["key"] == "technology"] == ["Tecnologia"]
    assert sectors[-1]["key"] == "unknown" and sectors[-1]["label"] == pf.UNKNOWN_LABEL
    country = out["by_country"]
    assert _row(country, "United States") == pytest.approx(0.2)
    assert [r["label"] for r in country if r["key"] == "United States"] == ["Stati Uniti"]
    assert _row(country, "unknown") == pytest.approx(0.6)
    classes = out["by_asset_class"]
    assert _row(classes, "equity") == pytest.approx(0.2 + 0.49)
    assert _row(classes, "cash") == pytest.approx(0.01 + 0.1)
    assert _row(classes, "crypto") == pytest.approx(0.1)
    assert _row(out["by_currency"], "USD") == pytest.approx(0.8)
    assert out["unknown"]["sector"] == pytest.approx(0.149)
    top = out["top_holdings"]
    assert top[0]["symbol"] == "AAPL" and top[0]["weight"] == pytest.approx(0.2 + 0.035)
    assert {s["via"] for s in top[0]["sources"]} == {"diretta", "SPY"}
    alphabet = [h for h in top if h["name"].startswith("Alphabet")]
    assert len(alphabet) == 1 and alphabet[0]["weight"] == pytest.approx(0.02)
    assert any("prime" in n for n in out["notes"])


def test_exposures_merge_direct_position_by_company_name():
    store = FakeStore()
    store.funds = {"SPY": {"sector_weightings": {}, "asset_classes": {},
                           "top_holdings": [{"symbol": "ENI", "name": "Eni SpA", "weight": 0.1}]}}
    out = pf.exposures(store, {"ENI.MI": 0.5, "SPY": 0.5})
    assert len(out["top_holdings"]) == 1
    assert out["top_holdings"][0]["weight"] == pytest.approx(0.55)
    assert _row(out["by_sector"], "energy") == pytest.approx(0.5)
    assert _row(out["by_sector"], "unknown") == pytest.approx(0.5)
    assert _row(out["by_country"], "Italy") == pytest.approx(0.5)


def test_exposures_with_a_real_store_never_guess_an_uncached_ticker(tmp_path):
    store = MarketStore(tmp_path, fetcher=_Fetcher({}, {}, {}))
    out = pf.exposures(store, {"ZZZ": 0.6, "QQQ": 0.4}, offline=True)
    json.dumps(out, allow_nan=False)
    assert _row(out["by_kind"], "unknown") == pytest.approx(1.0)
    assert _row(out["by_kind"], "stock") == 0.0
    assert _row(out["by_currency"], "unknown") == pytest.approx(1.0)
    assert _row(out["by_currency"], "USD") == 0.0
    assert _row(out["by_sector"], "unknown") == pytest.approx(1.0)
    assert _row(out["by_asset_class"], "unknown") == pytest.approx(1.0)
    assert out["top_holdings"] == []


def test_exposure_breakdowns_add_up_to_the_invested_share():
    store = FakeStore()
    out = pf.exposures(store, {"AAPL": 0.2, "SPY": 0.3, "BTC-USD": 0.1, "ZZZ": 0.1, "ENI.MI": 0.1})
    invested = 0.8
    for key in ("by_kind", "by_currency", "by_country", "by_sector"):
        assert sum(r["weight"] for r in out[key]) == pytest.approx(invested, abs=1e-12), key
        assert out[key][-1]["key"] == "unknown"
    assert sum(r["weight"] for r in out["by_asset_class"]) == pytest.approx(1.0, abs=1e-12)
    assert out["cash"] == pytest.approx(0.2)
    assert _row(out["by_currency"], "EUR") == pytest.approx(0.1)


# --------------------------------------------------------------------------- analyse


def _yahoo(px: pd.Series) -> pd.DataFrame:
    return pd.DataFrame({"Open": px, "High": px * 1.01, "Low": px * 0.99, "Close": px,
                         "Adj Close": px, "Volume": 1000.0, "Dividends": 0.0, "Stock Splits": 0.0},
                        index=px.index)


class _Fetcher:
    def __init__(self, histories, infos, funds):
        self.histories, self.infos, self.funds = histories, infos, funds

    def history(self, symbol):
        frame = self.histories.get(symbol)
        return pd.DataFrame() if frame is None else frame.copy()

    def history_many(self, symbols):
        return {s: self.histories[s].copy() for s in symbols if s in self.histories}

    def info(self, symbol):
        return dict(self.infos.get(symbol, {}))

    def statements(self, symbol):
        return {}

    def calendar(self, symbol):
        return {}

    def earnings(self, symbol):
        return pd.DataFrame()

    def fund(self, symbol):
        return dict(self.funds.get(symbol, {}))


def test_analyse_end_to_end_with_a_fake_fetcher(tmp_path):
    px = _walk(11, 900, ["AAA", "BBB", "SPY"], start="2019-06-03")
    fx = pd.Series(1.1 + 0.01 * np.sin(np.arange(900) / 30), index=px.index)
    histories = {c: _yahoo(px[c]) for c in px.columns}
    histories["EURUSD=X"] = _yahoo(fx)
    infos = {"AAA": {"quoteType": "EQUITY", "sector": "Technology", "country": "Italy",
                     "currency": "EUR", "longName": "Alfa SpA"},
             "BBB": {"quoteType": "ETF", "currency": "EUR", "longName": "Fondo Beta"},
             "SPY": {"quoteType": "ETF", "currency": "USD", "longName": "SPDR S&P 500"}}
    funds = {"BBB": {"sector_weightings": {"technology": 0.5, "realestate": 0.5},
                     "asset_classes": {"stockPosition": 1.0}, "top_holdings": []}}
    store = MarketStore(tmp_path, fetcher=_Fetcher(histories, infos, funds))
    out = pf.analyse(store, {"aaa": 0.6, "BBB": 0.4}, benchmark="SPY", rebalance="quarterly")
    json.dumps(out, allow_nan=False)
    assert out["weights"] == {"AAA": 0.6, "BBB": 0.4}
    assert out["kinds"] == {"AAA": "stock", "BBB": "etf"}
    assert out["benchmark"] == "SPY" and out["benchmark_metrics"]["cagr"] is not None
    assert [s["key"] for s in out["stress"]] == ["covid_2020", "inflazione_2022"]
    assert "benchmark_return" in out["stress"][0]
    assert out["correlation"]["assets"] == ["AAA", "BBB"]
    assert sum(out["risk"]["contributions"].values()) == pytest.approx(1.0, abs=1e-5)
    assert _row(out["exposures"]["by_sector"], "realestate") == pytest.approx(0.2)
    assert out["names"]["AAA"] == "Alfa SpA"
    eur = pf.analyse(store, {"AAA": 0.6, "BBB": 0.4}, benchmark="SPY", currency="EUR",
                     rebalance="yearly", costs=FREE)
    assert eur["currency"] == "EUR"
    assert any("convertiti in EUR" in n for n in eur["notes"])
    assert eur["metrics"]["fees"] == 0
    assert eur["benchmark_metrics"]["cagr"] != out["benchmark_metrics"]["cagr"]
    with pytest.raises(DataNotCached):
        pf.analyse(store, {"CCC": 1.0}, offline=True)
