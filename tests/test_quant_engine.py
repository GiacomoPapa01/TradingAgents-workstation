"""The execution engine: trades, fees, taxes, cash flows, dividends and causality."""

from __future__ import annotations

import importlib.util
import math
import time

import numpy as np
import pandas as pd
import pytest

from tradingagents.quant.costs import TradingCosts
from tradingagents.quant.engine import SimResult, simulate

pytestmark = pytest.mark.unit

FREE = TradingCosts.none()
COLS = ["date", "ticker", "side", "units", "price", "notional", "fee", "tax", "reason"]


def _prices(rows: dict, start="2024-01-02", freq="B") -> pd.DataFrame:
    n = len(next(iter(rows.values())))
    return pd.DataFrame(rows, index=pd.date_range(start, periods=n, freq=freq), dtype=float)


def _walk(rng, n, m, start="2015-01-01", freq="B") -> pd.DataFrame:
    rets = rng.normal(0.0003, 0.015, size=(n, m))
    px = 50.0 * np.exp(np.cumsum(rets, axis=0)) * rng.uniform(0.5, 4.0, size=m)
    return pd.DataFrame(px, index=pd.date_range(start, periods=n, freq=freq),
                        columns=[f"T{j}" for j in range(m)])


def _targets(rows: dict) -> pd.DataFrame:
    return pd.DataFrame.from_dict(rows, orient="index").set_axis(
        pd.DatetimeIndex(list(rows)), axis=0).astype(float)


def _check_identity(res: SimResult, prices: pd.DataFrame) -> None:
    rebuilt = res.cash + (res.units * prices).sum(axis=1)
    np.testing.assert_allclose(res.equity.to_numpy(), rebuilt.to_numpy(), rtol=1e-12, atol=1e-9)
    assert (res.cash >= -1e-9).all()


# --------------------------------------------------------------------------- validation


@pytest.mark.parametrize("bad, match", [
    (pd.DataFrame({"A": []}, dtype=float), "Prezzi mancanti"),
    (_prices({"A": [1.0, np.nan]}), "mancanti"),
    (_prices({"A": [1.0, 0.0]}), "positivi"),
    (_prices({"A": [1.0, 2.0]}).iloc[::-1], "crescente"),
    (pd.DataFrame({"A": [1.0, 2.0]}, index=pd.DatetimeIndex(["2024-01-02", "2024-01-02"])),
     "duplicate"),
    (pd.DataFrame([[1.0, 2.0]], columns=["A", "A"], index=pd.DatetimeIndex(["2024-01-02"])),
     "colonne duplicate"),
])
def test_rejects_bad_prices(bad, match):
    with pytest.raises(ValueError, match=match):
        simulate(bad, lambda *a: None)


def test_rejects_bad_targets_lag_and_dividends():
    px = _prices({"A": [10.0, 11.0, 12.0]})
    with pytest.raises(ValueError, match="non presenti"):
        simulate(px, _targets({"2024-01-02": {"B": 1.0}}))
    with pytest.raises(ValueError, match="negativi"):
        simulate(px, _targets({"2024-01-02": {"A": -0.1}}))
    with pytest.raises(ValueError, match="negativ"):
        simulate(px, _targets({"2024-01-02": {"A": 1.0}}), lag=-1)
    with pytest.raises(ValueError, match="dividendi"):
        simulate(px, _targets({"2024-01-02": {"A": 1.0}}), dividends=px.iloc[:2] * 0)
    shifted = px.copy()
    shifted.index = shifted.index + pd.Timedelta(days=1)
    with pytest.raises(ValueError, match="dividendi"):
        simulate(px, _targets({"2024-01-02": {"A": 1.0}}), dividends=shifted * 0)
    with pytest.raises(ValueError, match="negativi"):
        simulate(px, lambda t, w, p: pd.Series({"A": -1.0}))


# --------------------------------------------------------------------------- invariants


def test_equity_identity_on_a_random_run():
    rng = np.random.default_rng(7)
    px = _walk(rng, 400, 4)
    divs = pd.DataFrame(0.0, index=px.index, columns=px.columns)
    divs.iloc[60::63, :] = 0.4
    tg = pd.DataFrame(rng.uniform(0, 0.4, size=(20, 4)), columns=px.columns,
                      index=px.index[::20])
    tg = tg.mask(rng.random(tg.shape) < 0.3)
    contrib = pd.Series(rng.normal(200, 300, size=12),
                        index=pd.date_range("2015-02-01", periods=12, freq="MS"))
    res = simulate(px, tg, kinds={"T1": "etf", "T2": "crypto"}, contributions=contrib,
                   deposit_fee_pct=0.01, cash_rate=0.03, tax_rate=0.26, min_trade=20,
                   dividends=divs, dividend_tax=0.26, reinvest_dividends=True)
    _check_identity(res, px)
    assert len(res.trades) > 20
    assert res.fees > 0 and res.taxes > 0 and res.deposit_fees > 0
    np.testing.assert_allclose(res.weights.sum(axis=1) + res.cash / res.equity, 1.0, rtol=1e-12)


def test_frictionless_buy_and_hold_reproduces_weighted_price_relatives():
    rng = np.random.default_rng(1)
    px = _walk(rng, 300, 3)
    w = {"T0": 0.5, "T1": 0.3, "T2": 0.15}
    res = simulate(px, _targets({px.index[0]: w}), costs=FREE, lag=0, initial=10_000)
    rel = px / px.iloc[0]
    expected = 10_000 * (0.05 + sum(v * rel[k] for k, v in w.items()))
    np.testing.assert_allclose(res.equity.to_numpy(), expected.to_numpy(), rtol=1e-12)
    np.testing.assert_allclose(res.twr.to_numpy(), (expected / 10_000).to_numpy(), rtol=1e-12)
    assert len(res.trades) == 3 and res.fees == 0


def _assert_same_until(a: SimResult, b: SimResult, t: pd.Timestamp) -> None:
    for name in ("equity", "twr", "cash", "invested", "dividends"):
        pd.testing.assert_series_equal(getattr(a, name).loc[:t], getattr(b, name).loc[:t])
    pd.testing.assert_frame_equal(a.units.loc[:t], b.units.loc[:t])
    ta = a.trades[a.trades["date"] <= t].reset_index(drop=True)
    tb = b.trades[b.trades["date"] <= t].reset_index(drop=True)
    pd.testing.assert_frame_equal(ta, tb)


def test_future_prices_change_nothing_up_to_t_frame_targets():
    rng = np.random.default_rng(3)
    px = _walk(rng, 250, 3)
    tg = pd.DataFrame(rng.uniform(0, 0.5, size=(12, 3)), columns=px.columns, index=px.index[::21])
    t = px.index[130]
    bumped = px.copy()
    bumped.loc[bumped.index > t] *= rng.uniform(0.5, 1.5, size=(len(px) - 131, 3))
    kw = {"tax_rate": 0.2, "cash_rate": 0.02,
          "contributions": pd.Series([500.0, -300.0], index=px.index[[40, 160]])}
    a = simulate(px, tg, **kw)
    b = simulate(bumped, tg, **kw)
    _assert_same_until(a, b, t)
    assert not a.equity.loc[t:].iloc[1:].equals(b.equity.loc[t:].iloc[1:])


def test_future_prices_change_nothing_up_to_t_callable_targets():
    rng = np.random.default_rng(4)
    px = _walk(rng, 250, 3)
    seen = []

    def momentum(t, w, hist):
        seen.append(hist.index[-1])
        assert hist.index[-1] == t
        if len(hist) < 21 or len(hist) % 10:
            return None
        mom = hist.iloc[-1] / hist.iloc[-21] - 1
        best = mom.idxmax()
        return pd.Series(0.0, index=hist.columns).add(pd.Series({best: 0.9}), fill_value=0.0)

    t = px.index[140]
    bumped = px.copy()
    bumped.loc[bumped.index > t] *= rng.uniform(0.5, 1.5, size=(len(px) - 141, 3))
    a = simulate(px, momentum, tax_rate=0.2)
    assert seen == list(px.index)
    b = simulate(bumped, momentum, tax_rate=0.2)
    _assert_same_until(a, b, t)
    assert len(a.trades) > 5


# --------------------------------------------------------------------------- hand-computed


def test_two_asset_example_with_fees_to_the_cent():
    px = pd.DataFrame({"A": [100.0, 125.0, 130.0], "B": [50.0, 40.0, 44.0]},
                      index=pd.DatetimeIndex(["2024-01-02", "2024-01-03", "2024-01-04"]))
    costs = TradingCosts(stock_commission=1.0, etf_commission=0.0, crypto_fee_pct=0.0,
                         spread_pct=0.001, fx_fee_pct=0.0, withdrawal_fee=0.0)
    tg = pd.DataFrame({"A": [0.4, 0.0, 0.1], "B": [0.4, 0.9, np.nan]},
                      index=pd.DatetimeIndex(["2023-12-31", "2024-01-03", "2024-01-04"]))
    res = simulate(px, tg, costs=costs, kinds={"B": "etf"}, lag=0, tax_rate=0.26)
    tr = res.trades
    assert list(tr.columns) == COLS
    # Day 1 (Sunday decision rolled to Jan 2): A 4000 -> 40 u, fee 1 + 4; B 4000 -> 80 u, fee 4.
    # Cash 10000 - 8009 = 1991. Day 2, value 1991 + 40*125 + 80*40 = 10191:
    # sell all A (5000, fee 6, tax 0.26 * 40 * 25 = 260), cash 6725;
    # buy B to 0.9 * 10191 = 9171.9 -> 5971.9 (149.2975 u, fee 5.9719), cash 747.1281.
    # Day 3, value 747.1281 + 229.2975 * 44 = 10836.2181; A at 0.1 exceeds the room left by B,
    # so A gets all the cash; with the fee it buys (747.1281 - 1) / 1.001 = 745.38.
    expected = [
        ("2024-01-02", "A", "buy", 40.0, 100.0, 4000.00, 5.00, 0.0),
        ("2024-01-02", "B", "buy", 80.0, 50.0, 4000.00, 4.00, 0.0),
        ("2024-01-03", "A", "sell", 40.0, 125.0, 5000.00, 6.00, 260.00),
        ("2024-01-03", "B", "buy", 149.2975, 40.0, 5971.90, 5.97, 0.0),
        ("2024-01-04", "A", "buy", 5.733713, 130.0, 745.38, 1.75, 0.0),
    ]
    assert len(tr) == len(expected)
    for row, (d, tk, side, units, price, notional, fee, tax) in zip(
            tr.itertuples(index=False), expected, strict=True):
        assert row.date == pd.Timestamp(d) and row.ticker == tk and row.side == side
        assert row.units == pytest.approx(units, abs=1e-6)
        assert row.price == price
        assert row.notional == pytest.approx(notional, abs=0.005)
        assert row.fee == pytest.approx(fee, abs=0.005)
        assert row.tax == pytest.approx(tax, abs=0.005)
        assert row.reason == "target"
    assert res.cash.round(2).tolist() == [1991.00, 747.13, 0.00]
    assert res.equity.round(2).tolist() == [9991.00, 9919.03, 10834.47]
    assert res.fees == pytest.approx(5 + 4 + 6 + 5.9719 + 1.745383, abs=1e-6)
    assert res.taxes == pytest.approx(260.0)
    assert res.units.iloc[-1].tolist() == pytest.approx([745.382717 / 130, 229.2975], abs=1e-6)


def test_weights_above_one_scale_down_and_nan_assets_stay_untouched():
    px = _prices({"A": [10.0, 10.0, 10.0], "B": [20.0, 20.0, 20.0], "C": [5.0, 5.0, 5.0]})
    tg = pd.DataFrame({"A": [np.nan, 0.4], "B": [np.nan, 0.4], "C": [0.5, np.nan]},
                      index=px.index[:2])
    res = simulate(px, tg, costs=FREE, lag=0)
    day2 = res.trades[res.trades["date"] == px.index[1]]
    assert set(day2["ticker"]) == {"A", "B"}
    np.testing.assert_allclose(res.weights.iloc[-1].to_numpy(), [0.25, 0.25, 0.5])
    assert res.cash.iloc[-1] == pytest.approx(0.0, abs=1e-9)


def test_buys_scale_when_fees_would_make_cash_negative():
    px = _prices({"A": [100.0, 101.0], "B": [10.0, 10.0]})
    costs = TradingCosts(stock_commission=2.0, spread_pct=0.01)
    res = simulate(px, _targets({px.index[0]: {"A": 0.6, "B": 0.4}}), costs=costs, lag=0,
                   initial=1000)
    s = (1000 - 4) / (1000 * 1.01)
    tr = res.trades.set_index("ticker")
    assert tr.loc["A", "notional"] == pytest.approx(600 * s)
    assert tr.loc["B", "notional"] == pytest.approx(400 * s)
    assert tr.loc["A", "fee"] == pytest.approx(2 + 6 * s)
    assert 0 <= res.cash.iloc[0] < 1e-9
    _check_identity(res, px)


def test_no_buys_when_fixed_fees_exceed_cash():
    px = _prices({"A": [100.0, 101.0]})
    res = simulate(px, _targets({px.index[0]: {"A": 1.0}}),
                   costs=TradingCosts(stock_commission=5.0), lag=0, initial=4.0)
    assert res.trades.empty and list(res.trades.columns) == COLS
    assert res.equity.tolist() == [4.0, 4.0]


def test_min_trade_skips_small_orders():
    px = _prices({"A": [10.0, 10.5, 10.5], "B": [10.0, 10.0, 10.0]})
    tg = _targets({px.index[0]: {"A": 0.5, "B": 0.5}, px.index[1]: {"A": 0.5, "B": 0.5}})
    small = simulate(px, tg, costs=FREE, lag=0, min_trade=200)
    assert len(small.trades) == 2
    big = simulate(px, tg, costs=FREE, lag=0, min_trade=100)
    assert len(big.trades) == 4
    assert big.trades["notional"].iloc[2:].tolist() == pytest.approx([125.0, 125.0])


def test_tax_on_realised_gain_and_none_on_loss():
    px = _prices({"A": [100.0, 120.0, 120.0, 90.0, 90.0], "B": [10.0] * 5})
    tg = _targets({px.index[0]: {"A": 1.0}, px.index[1]: {"A": 0.5},
                   px.index[2]: {"A": 1.0}, px.index[3]: {"A": 0.0}})
    res = simulate(px, tg, costs=FREE, lag=0, tax_rate=0.25)
    tr = res.trades
    first_sell = tr.iloc[1]
    assert first_sell["side"] == "sell"
    assert first_sell["notional"] == pytest.approx(6000.0)
    assert first_sell["tax"] == pytest.approx(50 * 20 * 0.25)
    # average cost after rebuying 6000 - 250 at 120: (50*100 + 5750) / (50 + 5750/120)
    avg = (50 * 100 + 5750) / (50 + 5750 / 120)
    assert avg > 90
    last = tr.iloc[-1]
    assert last["side"] == "sell" and last["tax"] == 0.0
    assert res.taxes == pytest.approx(250.0)
    assert res.units.iloc[-1, 0] == 0.0


def test_average_cost_ignores_fees_and_sells():
    px = _prices({"A": [100.0, 200.0, 300.0, 300.0]})
    costs = TradingCosts(stock_commission=10.0, spread_pct=0.0)
    tg = _targets({px.index[0]: {"A": 0.5}, px.index[1]: {"A": 0.8}, px.index[2]: {"A": 0.0}})
    res = simulate(px, tg, costs=costs, lag=0, tax_rate=0.5, initial=10_000)
    tr = res.trades
    u1 = 5000 / 100
    buy2 = tr.iloc[1]
    avg = (u1 * 100 + buy2["notional"]) / (u1 + buy2["units"])
    sell = tr.iloc[2]
    assert sell["tax"] == pytest.approx(sell["units"] * (300 - avg) * 0.5)


# --------------------------------------------------------------------------- flows


def test_contributions_roll_forward_and_withdrawals_are_capped():
    px = _prices({"A": [10.0] * 5}, start="2024-01-05")  # Fri, Mon, Tue, Wed, Thu
    contrib = pd.Series([100.0, 50.0, -1e9, 7.0],
                        index=pd.DatetimeIndex(["2024-01-06", "2024-01-08", "2024-01-10",
                                                "2024-01-31"]))
    res = simulate(px, lambda *a: None, initial=1000, contributions=contrib, deposit_fee_pct=0.01)
    assert res.invested.tolist() == pytest.approx([1000, 1150, 1150, 11.5, 11.5])
    assert res.cash.tolist() == pytest.approx([990, 1138.5, 1138.5, 0, 0])
    assert res.deposit_fees == pytest.approx(11.5)


def test_deposit_fee_shows_in_twr_and_twr_ignores_contribution_size():
    rng = np.random.default_rng(11)
    px = _walk(rng, 260, 2)
    days = px.index[::21]
    tg = pd.DataFrame({"T0": 0.6, "T1": 0.4}, index=days)
    out = []
    for size in (100.0, 5000.0):
        contrib = pd.Series(size, index=days[1:])
        out.append(simulate(px, tg, costs=FREE, lag=0, contributions=contrib))
    np.testing.assert_allclose(out[0].twr.to_numpy(), out[1].twr.to_numpy(), rtol=1e-10)
    assert out[1].invested.iloc[-1] == pytest.approx(10_000 + 5000 * (len(days) - 1))

    fee = simulate(px.iloc[:3], tg.iloc[:1], costs=FREE, lag=0, deposit_fee_pct=0.02)
    assert fee.twr.iloc[0] == pytest.approx(0.98)
    assert fee.invested.iloc[0] == 10_000 and fee.deposit_fees == pytest.approx(200.0)


def test_cash_interest_accrues_by_calendar_days():
    px = pd.DataFrame({"A": [1.0, 1.0, 1.0]},
                      index=pd.DatetimeIndex(["2020-01-01", "2020-07-01", "2021-01-01"]))
    res = simulate(px, lambda *a: None, initial=1000, cash_rate=0.05)
    assert res.equity.iloc[-1] == pytest.approx(1000 * 1.05 ** (366 / 365.25))
    assert res.equity.iloc[1] == pytest.approx(1000 * 1.05 ** (182 / 365.25))


def test_dividends_credited_net_of_tax_and_reinvested():
    px = _prices({"A": [50.0, 50.0, 40.0, 40.0]})
    divs = pd.DataFrame({"A": [0.0, 0.0, 2.0, 0.0]}, index=px.index)
    tg = _targets({px.index[0]: {"A": 0.5}})
    costs = TradingCosts(stock_commission=1.0, spread_pct=0.01)
    plain = simulate(px, tg, costs=FREE, lag=0, dividends=divs, dividend_tax=0.26)
    assert plain.dividends.tolist() == pytest.approx([0, 0, 100 * 2 * 0.74, 0])
    assert plain.cash.iloc[2] == pytest.approx(5000 + 148)
    assert plain.taxes == pytest.approx(52.0)

    re = simulate(px, tg, costs=costs, lag=0, dividends=divs, dividend_tax=0.26,
                  reinvest_dividends=True)
    units0 = 100.0
    tr = re.trades[re.trades["reason"] == "dividend"].iloc[0]
    assert tr["date"] == px.index[2] and tr["side"] == "buy"
    net = units0 * 2 * 0.74
    assert tr["notional"] == pytest.approx(net / 1.01)
    assert tr["fee"] == pytest.approx(0.01 * net / 1.01)
    assert re.units.iloc[-1, 0] == pytest.approx(units0 + net / 1.01 / 40)
    _check_identity(re, px)


# --------------------------------------------------------------------------- timing


def test_lag_zero_versus_lag_one():
    px = _prices({"A": [10.0, 20.0, 30.0]})
    tg = _targets({px.index[0]: {"A": 1.0}})
    r0 = simulate(px, tg, costs=FREE, lag=0)
    r1 = simulate(px, tg, costs=FREE, lag=1)
    assert r0.trades["price"].tolist() == [10.0]
    assert r1.trades["price"].tolist() == [20.0]
    assert r0.equity.iloc[-1] == pytest.approx(30_000)
    assert r1.equity.iloc[-1] == pytest.approx(15_000)


def test_decision_executing_after_last_row_is_dropped():
    px = _prices({"A": [10.0, 20.0, 30.0]})
    res = simulate(px, _targets({px.index[-1]: {"A": 1.0}}), lag=1)
    assert res.trades.empty and list(res.trades.columns) == COLS
    assert res.equity.tolist() == [10_000.0] * 3
    assert math.isnan(simulate(px.iloc[:1], lambda *a: None).turnover)


def test_callable_threshold_rebalance():
    rng = np.random.default_rng(5)
    px = _walk(rng, 500, 2)
    calls = []

    def rule(t, w, hist):
        if w.sum() == 0 or (w - 0.5).abs().max() > 0.05:
            calls.append(t)
            return pd.Series({"T0": 0.5, "T1": 0.5})
        return None

    res = simulate(px, rule, costs=FREE, lag=1)
    exec_days = sorted(set(res.trades["date"]))
    idx = {d: i for i, d in enumerate(px.index)}
    assert exec_days == [px.index[idx[c] + 1] for c in calls if idx[c] + 1 < len(px)]
    assert len(exec_days) > 2
    for d in exec_days:
        np.testing.assert_allclose(res.weights.loc[d].to_numpy(), [0.5, 0.5], atol=1e-9)
    deviation = (res.weights - 0.5).abs().max(axis=1)
    flagged = deviation[deviation > 0.05].index
    assert set(calls) == set(flagged)


# --------------------------------------------------------------------------- reference


def _reference(prices, targets, *, initial, costs, kinds, lag, contributions, deposit_fee_pct,
               cash_rate, tax_rate, min_trade, dividends, dividend_tax):
    """A deliberately plain re-implementation of the contract, asset by asset."""
    dates = list(prices.index)
    names = list(prices.columns)
    n = len(dates)
    fee_of = {a: costs.per_side(kinds.get(a, "stock")) for a in names}
    plan = {}
    for d, row in targets.sort_index(kind="stable").iterrows():
        k = 0
        while k < n and dates[k] < d:
            k += 1
        k += lag
        if k >= n:
            continue
        row = {a: float(v) for a, v in row.items() if not pd.isna(v)}
        if row:
            plan.setdefault(k, {}).update(row)
    flows = [0.0] * n
    for d, v in contributions.items():
        k = 0
        while k < n and dates[k] < d:
            k += 1
        if k < n:
            flows[k] += float(v)
    cash = 0.0
    units = dict.fromkeys(names, 0.0)
    avg = dict.fromkeys(names, 0.0)
    fees = taxes = 0.0
    eq = []
    for i, d in enumerate(dates):
        p = {a: float(prices.iloc[i][a]) for a in names}
        if i:
            cash *= (1 + cash_rate) ** ((d - dates[i - 1]).days / 365.25)
        for a in names:
            dv = units[a] * float(dividends.iloc[i][a])
            cash += dv * (1 - dividend_tax)
            taxes += dv * dividend_tax
        for amt in ([initial, flows[0]] if i == 0 else [flows[i]]):
            if amt > 0:
                cash += amt * (1 - deposit_fee_pct)
            elif amt < 0:
                cash -= min(-amt, max(cash, 0.0))
        total = cash + sum(units[a] * p[a] for a in names)
        if i in plan and total > 0:
            row = plan[i]
            others = sum(units[a] * p[a] for a in names if a not in row) / total
            want = sum(row.values())
            room = max(1 - others, 0.0)
            factor = room / want if want > room and want > 0 else 1.0
            goal = {a: w * factor * total for a, w in row.items()}
            dust = 1e-10 * total
            for a in names:
                if a not in goal:
                    continue
                have = units[a] * p[a]
                if goal[a] >= have or have <= dust:
                    continue
                q = units[a] if goal[a] == 0 else min((have - goal[a]) / p[a], units[a])
                if have - goal[a] <= dust and goal[a] != 0:
                    continue
                if q * p[a] < min_trade:
                    continue
                fx, pc = fee_of[a]
                fee = fx + pc * q * p[a]
                tax = max(q * (p[a] - avg[a]), 0.0) * tax_rate
                if cash + q * p[a] - fee - tax < 0:
                    continue
                cash += q * p[a] - fee - tax
                fees += fee
                taxes += tax
                units[a] -= q
                if units[a] <= 1e-12 * (units[a] + q):
                    units[a] = 0.0
                    avg[a] = 0.0
            orders = {a: goal[a] - units[a] * p[a] for a in names if a in goal}
            orders = {a: v for a, v in orders.items() if v > dust and v >= min_trade}
            s = 1.0
            while orders:
                need = sum(v * (1 + fee_of[a][1]) + fee_of[a][0] for a, v in orders.items())
                if need <= cash:
                    s = 1.0
                    break
                s = (cash - sum(fee_of[a][0] for a in orders)) / sum(
                    v * (1 + fee_of[a][1]) for a, v in orders.items())
                if s <= 0:
                    orders = {}
                    break
                keep = {a: v for a, v in orders.items() if s * v >= min_trade and s * v > dust}
                if len(keep) == len(orders):
                    break
                orders = keep
            for a, v in orders.items():
                notional = s * v
                q = notional / p[a]
                fee = fee_of[a][0] + fee_of[a][1] * notional
                avg[a] = (units[a] * avg[a] + notional) / (units[a] + q)
                units[a] += q
                cash -= notional + fee
                fees += fee
            cash = max(cash, 0.0)
        eq.append(cash + sum(units[a] * p[a] for a in names))
    return np.array(eq), fees, taxes, units


def test_randomised_against_reference_simulator():
    rng = np.random.default_rng(2024)
    for run in range(60):
        n = int(rng.integers(5, 60))
        m = int(rng.integers(1, 5))
        px = _walk(rng, n, m, start=f"20{10 + run % 15}-03-01",
                   freq=str(rng.choice(["B", "D", "W-FRI"])))
        k = int(rng.integers(1, 8))
        when = px.index[0] + pd.to_timedelta(rng.integers(-3, (px.index[-1] - px.index[0]).days + 3,
                                                          size=k), unit="D")
        tg = pd.DataFrame(rng.uniform(0, 0.7, size=(k, m)), index=when, columns=px.columns)
        tg = tg.mask(rng.random(tg.shape) < 0.3)
        tg.iloc[rng.random(k) < 0.2] = 0.0
        cw = px.index[0] + pd.to_timedelta(rng.integers(-2, (px.index[-1] - px.index[0]).days + 5,
                                                        size=int(rng.integers(0, 5))), unit="D")
        contrib = pd.Series(rng.normal(300, 1500, size=len(cw)), index=cw)
        divs = pd.DataFrame(np.where(rng.random((n, m)) < 0.05, rng.uniform(0.1, 2, (n, m)), 0.0),
                            index=px.index, columns=px.columns)
        costs = TradingCosts(stock_commission=float(rng.choice([0.0, 1.0, 5.0])),
                             etf_commission=float(rng.choice([0.0, 2.0])),
                             crypto_fee_pct=float(rng.uniform(0, 0.02)),
                             spread_pct=float(rng.uniform(0, 0.005)))
        kinds = {c: str(rng.choice(["stock", "etf", "crypto"])) for c in px.columns}
        kw = {"initial": float(rng.uniform(0, 20_000)), "costs": costs, "kinds": kinds,
              "lag": int(rng.integers(0, 3)), "contributions": contrib,
              "deposit_fee_pct": float(rng.choice([0.0, 0.01])),
              "cash_rate": float(rng.uniform(0, 0.05)), "tax_rate": float(rng.choice([0.0, 0.26])),
              "min_trade": float(rng.choice([0.0, 0.0, 50.0, 500.0])),
              "dividends": divs, "dividend_tax": float(rng.choice([0.0, 0.26]))}
        res = simulate(px, tg, **kw)
        eq, fees, taxes, units = _reference(px, tg, **kw)
        np.testing.assert_allclose(res.equity.to_numpy(), eq, rtol=1e-9, atol=1e-7,
                                   err_msg=f"run {run}")
        assert res.fees == pytest.approx(fees, rel=1e-9, abs=1e-7), run
        assert res.taxes == pytest.approx(taxes, rel=1e-9, abs=1e-7), run
        assert res.units.iloc[-1].to_numpy() == pytest.approx(
            np.array([units[c] for c in px.columns]), rel=1e-9, abs=1e-9), run
        _check_identity(res, px)


# --------------------------------------------------------------------------- speed and metrics


def test_thirty_years_of_daily_data_is_fast():
    rng = np.random.default_rng(9)
    px = _walk(rng, 30 * 261, 10, start="1995-01-02")
    tg = pd.DataFrame(0.1, index=px.resample("MS").first().index, columns=px.columns)
    t0 = time.perf_counter()
    res = simulate(px, tg)
    assert time.perf_counter() - t0 < 2.0
    assert len(res.trades) > 300
    assert 0 < res.turnover < 5


def _metrics_available() -> bool:
    return importlib.util.find_spec("tradingagents.quant.metrics") is not None


def test_metrics_module_is_available():
    assert _metrics_available()


def test_money_weighted_return_of_a_known_case():
    px = pd.DataFrame({"A": [1.0, 2.0, 2.0]},
                      index=pd.DatetimeIndex(["2021-01-04", "2022-01-04", "2023-01-04"]))
    tg = _targets({px.index[0]: {"A": 1.0}, px.index[1]: {"A": 1.0}})
    res = simulate(px, tg, costs=FREE, lag=0, initial=1000,
                   contributions=pd.Series([2000.0], index=px.index[1:2]))
    assert res.equity.iloc[-1] == pytest.approx(4000.0)
    # -1000 x^2 - 2000 x + 4000 = 0  ->  x = sqrt(5) - 1
    assert res.money_weighted_return() == pytest.approx(math.sqrt(5) - 2, abs=1e-3)


def test_metrics_adds_money_and_cost_figures():
    rng = np.random.default_rng(12)
    px = _walk(rng, 300, 2)
    res = simulate(px, pd.DataFrame({"T0": [0.5], "T1": [0.5]}, index=px.index[:1]), lag=0,
                   contributions=pd.Series([1000.0], index=px.index[100:101]))
    out = res.metrics()
    for key in ("final_value", "invested", "profit", "fees", "taxes", "deposit_fees",
                "dividends_received", "turnover", "trades", "money_weighted_return", "cagr",
                "max_drawdown"):
        assert key in out
    assert out["final_value"] == pytest.approx(res.equity.iloc[-1])
    assert out["invested"] == pytest.approx(11_000.0)
    assert out["trades"] == len(res.trades)


# --------------------------------------------------------------------------- review: twr


def test_twr_stays_positive_when_a_large_deposit_follows_a_tiny_balance():
    # The flow-day costs used to be charged to the previous balance: with 0.01 before a 1000 deposit
    # paying a 1% fee the index went to about -999.
    px = _prices({"A": [100.0] * 5})
    res = simulate(px, lambda *a: None, initial=0.01, deposit_fee_pct=0.01,
                   contributions=pd.Series([1000.0], index=px.index[2:3]))
    assert (res.twr > 0).all()
    assert res.twr.iloc[0] == pytest.approx(0.99)
    assert res.twr.iloc[2] == pytest.approx(0.99 * 0.99, rel=1e-6)

    stuck = simulate(px, _targets({px.index[0]: {"A": 1.0}}), initial=4.0, lag=0,
                     costs=TradingCosts(stock_commission=5.0), deposit_fee_pct=0.01,
                     contributions=pd.Series([10_000.0], index=px.index[2:3]))
    assert stuck.twr.tolist() == pytest.approx([0.99, 0.99] + [0.99 * 9903.96 / 10003.96] * 3)


def test_twr_survives_a_close_that_empties_the_account():
    # Paid in 5 (fee 2%) and withdrew everything on the same close: the index used to drop to 0
    # and stay there for every later deposit.
    px = _prices({"A": [10.0, 10.0, 12.0, 12.0]})
    contrib = pd.Series([-301.0, 1000.0], index=px.index[[0, 1]])
    res = simulate(px, _targets({px.index[1]: {"A": 1.0}}), initial=5.0, lag=0, costs=FREE,
                   deposit_fee_pct=0.02, contributions=contrib)
    assert res.equity.iloc[0] == 0.0
    assert res.invested.tolist() == pytest.approx([0.1, 1000.1, 1000.1, 1000.1])
    assert res.twr.tolist() == pytest.approx([0.98, 0.98 * 0.98, 0.98 * 0.98 * 1.2,
                                              0.98 * 0.98 * 1.2])


def test_future_inputs_change_nothing_up_to_t_with_flows_dividends_and_reinvestment():
    rng = np.random.default_rng(8)
    px = _walk(rng, 200, 3)
    divs = pd.DataFrame(np.where(rng.random(px.shape) < 0.05, 0.5, 0.0), index=px.index,
                        columns=px.columns)
    tg = pd.DataFrame(rng.uniform(0, 0.5, size=(20, 3)), columns=px.columns, index=px.index[::10])
    contrib = pd.Series(rng.normal(300, 800, size=15), index=px.index[rng.choice(200, 15)])
    t = px.index[110]
    later = px.index > t
    px2, divs2 = px.copy(), divs.copy()
    px2.loc[later] *= rng.uniform(0.5, 1.5, size=(int(later.sum()), 3))
    divs2.loc[later] = rng.uniform(0, 3, size=(int(later.sum()), 3))
    tg2 = pd.concat([tg, pd.DataFrame(0.3, columns=px.columns, index=px.index[[111, 150]])])
    c2 = pd.concat([contrib, pd.Series([-1e6, 5e4], index=px.index[[111, 170]])])
    kw = {"tax_rate": 0.26, "dividend_tax": 0.26, "reinvest_dividends": True,
          "deposit_fee_pct": 0.01, "cash_rate": 0.02, "min_trade": 30.0}
    for lag in (0, 1, 2):
        a = simulate(px, tg, lag=lag, dividends=divs, contributions=contrib, **kw)
        b = simulate(px2, tg2, lag=lag, dividends=divs2, contributions=c2, **kw)
        _assert_same_until(a, b, t)
        pd.testing.assert_frame_equal(a.weights.loc[:t], b.weights.loc[:t])


def test_twr_charges_flow_day_costs_to_the_money_they_were_paid_on():
    px = _prices({"A": [100.0, 110.0, 110.0]})
    tg = _targets({px.index[0]: {"A": 1.0}, px.index[1]: {"A": 1.0}})
    res = simulate(px, tg, lag=0, costs=TradingCosts(stock_commission=1.0, spread_pct=0.0),
                   initial=1000, deposit_fee_pct=0.01,
                   contributions=pd.Series([1000.0], index=px.index[1:2]))
    # Day 0: deposit 1000 (fee 10), buy 989 of A (fee 1). Day 1: 9.89 units now worth 1087.9,
    # deposit 1000 (fee 10), buy 989 more (fee 1): equity 2076.9.
    assert res.equity.tolist() == pytest.approx([989.0, 2076.9, 2076.9])
    first = 989.0 / 1000.0
    second = first * (1087.9 / 989.0) * (2076.9 / (1087.9 + 1000.0))
    assert res.twr.tolist() == pytest.approx([first, second, second], rel=1e-12)


def test_twr_equals_the_contract_formula_when_flow_days_carry_no_costs():
    rng = np.random.default_rng(31)
    for _ in range(10):
        px = _walk(rng, 120, 3)
        tg = pd.DataFrame(rng.uniform(0, 0.5, size=(6, 3)), columns=px.columns, index=px.index[::20])
        contrib = pd.Series(rng.uniform(-300, 3000, size=8), index=px.index[rng.choice(120, 8)])
        res = simulate(px, tg, costs=FREE, lag=1, contributions=contrib, cash_rate=0.03,
                       initial=float(rng.uniform(1000, 5000)))
        eq = res.equity.to_numpy()
        flow = np.diff(res.invested.to_numpy(), prepend=0.0)
        expected = [eq[0] / flow[0]]
        for t in range(1, len(eq)):
            expected.append(expected[-1] * (eq[t] - flow[t]) / eq[t - 1])
        np.testing.assert_allclose(res.twr.to_numpy(), expected, rtol=1e-10)


# --------------------------------------------------------------------------- review: inputs


def test_rejects_dates_that_cannot_be_compared_with_the_prices():
    px = _prices({"A": [10.0, 11.0, 12.0]})
    with pytest.raises(ValueError, match="non da numeri"):
        simulate(px, pd.DataFrame({"A": [1.0]}, index=[2]))
    with pytest.raises(ValueError, match="mancanti"):
        simulate(px, pd.DataFrame({"A": [1.0]}, index=pd.DatetimeIndex([pd.NaT])))
    with pytest.raises(ValueError, match="fuso orario"):
        simulate(px, pd.DataFrame({"A": [1.0]}, index=pd.DatetimeIndex(["2024-01-02"], tz="UTC")))
    with pytest.raises(ValueError, match="fuso orario"):
        simulate(px, lambda *a: None,
                 contributions=pd.Series([5.0], index=pd.DatetimeIndex(["2024-01-02"], tz="UTC")))
    with pytest.raises(ValueError, match="non da numeri"):
        simulate(px, lambda *a: None, contributions=pd.Series([5.0, 6.0]))


def test_rejects_an_unknown_asset_kind_instead_of_pricing_it_as_a_stock():
    px = _prices({"A": [10.0, 11.0]})
    with pytest.raises(ValueError, match="sconosciuto"):
        simulate(px, _targets({px.index[0]: {"A": 1.0}}), kinds={"A": "ETF"})
    res = simulate(px, _targets({px.index[0]: {"A": 1.0}}), kinds={"A": "etf", "Z": "whatever"},
                   costs=TradingCosts(etf_commission=0.0, spread_pct=0.0), lag=0)
    assert res.fees == 0.0


def test_timezone_aware_prices_accrue_interest_and_roll_decisions():
    idx = pd.DatetimeIndex(["2020-01-01", "2020-07-01", "2021-01-01"], tz="Europe/Rome")
    px = pd.DataFrame({"A": [1.0, 1.0, 2.0]}, index=idx)
    tg = pd.DataFrame({"A": [0.5]}, index=pd.DatetimeIndex(["2020-06-30 23:30"], tz="UTC"))
    res = simulate(px, tg, costs=FREE, lag=0, initial=1000, cash_rate=0.05)
    # 23:30 UTC on June 30 is 01:30 in Rome on July 1, after midnight: rolled to the next close.
    assert res.trades["date"].tolist() == [idx[2]]
    # elapsed time: daylight saving time removes one hour between January and July
    assert res.equity.iloc[1] == pytest.approx(1000 * 1.05 ** ((182 - 1 / 24) / 365.25), rel=1e-12)


# --------------------------------------------------------------------------- review: money


def test_money_weighted_return_with_a_withdrawal_matches_a_hand_npv():
    from tradingagents.quant import metrics

    px = pd.DataFrame({"A": [1.0, 2.0, 2.0]},
                      index=pd.DatetimeIndex(["2021-01-04", "2022-01-04", "2023-01-04"]))
    res = simulate(px, _targets({px.index[0]: {"A": 0.5}}), costs=FREE, lag=0, initial=1000,
                   contributions=pd.Series([-500.0], index=px.index[1:2]))
    assert res.cash_flows().tolist() == [-1000.0, 500.0, 1000.0]
    assert res.invested.tolist() == [1000.0, 500.0, 500.0]
    assert res.twr.tolist() == pytest.approx([1.0, 1.5, 1.5])
    r = res.money_weighted_return()
    years = np.array([0, 365, 730]) / 365.25
    assert np.sum(np.array([-1000.0, 500.0, 1000.0]) * (1 + r) ** -years) == pytest.approx(0, abs=1e-6)
    # -1000 + 500 x + 1000 x^2 = 0 with x = 1 / (1 + r) on whole years
    assert r == pytest.approx(2000 / (math.sqrt(4_250_000) - 500) - 1, abs=1e-3)
    assert r == metrics.xirr(res.cash_flows())

    nothing = simulate(px, lambda *a: None, initial=0.0)
    assert math.isnan(nothing.money_weighted_return())


def test_metrics_are_quant_metrics_summary_of_the_twr_plus_money_figures():
    from tradingagents.quant import metrics

    rng = np.random.default_rng(21)
    px = _walk(rng, 400, 2)
    contrib = pd.Series(300.0, index=px.index[20::21])
    res = simulate(px, pd.DataFrame({"T0": 0.6, "T1": 0.4}, index=px.index[::63]), lag=1,
                   contributions=contrib, deposit_fee_pct=0.01, tax_rate=0.26)
    bench = px["T0"] * 3.0
    out = res.metrics(benchmark=bench, rf=0.02)
    ref = metrics.summary(res.twr, bench, 0.02)
    for key, val in ref.items():
        if isinstance(val, float) and math.isnan(val):
            assert math.isnan(out[key]), key
        else:
            assert out[key] == val, key
    assert "beta" in out and "excess_cagr" in out
    assert out["money_weighted_return"] == metrics.xirr(res.cash_flows())
    assert math.isfinite(out["money_weighted_return"])
    assert out["invested"] == pytest.approx(10_000 + 300.0 * len(contrib))
    assert out["profit"] == pytest.approx(out["final_value"] - out["invested"])
    assert out["deposit_fees"] == pytest.approx(0.01 * out["invested"])
    assert out["taxes"] == res.taxes and out["fees"] == res.fees
    assert out["dividends_received"] == 0.0


# --------------------------------------------------------------------------- review: robustness


def test_forty_years_of_monthly_saving_stay_consistent():
    rng = np.random.default_rng(41)
    px = _walk(rng, 40 * 261, 3, start="1985-01-01")
    px["T2"] = px["T2"] * 1e-6  # a very cheap asset: billions of units
    months = px.resample("MS").first().index
    contrib = pd.Series(200.0, index=months)
    res = simulate(px, pd.DataFrame({"T0": 0.5, "T1": 0.3, "T2": 0.2}, index=months), lag=1,
                   initial=0.0, contributions=contrib, deposit_fee_pct=0.0075, tax_rate=0.26,
                   cash_rate=0.01, min_trade=10.0)
    _check_identity(res, px)
    assert (res.cash >= 0).all()
    assert np.isfinite(res.twr).all() and (res.twr > 0).all()
    assert res.invested.iloc[-1] == pytest.approx(200.0 * len(contrib))
    assert math.isfinite(res.money_weighted_return())
    assert res.units["T2"].iloc[-1] > 1e7


def test_tiny_positions_and_expensive_assets():
    px = _prices({"A": [250_000.0, 251_000.0, 249_000.0, 260_000.0], "B": [1e-7, 2e-7, 1.5e-7, 1e-7]})
    tg = _targets({px.index[0]: {"A": 0.5, "B": 0.5}, px.index[2]: {"A": 0.5, "B": 0.5}})
    res = simulate(px, tg, initial=37.0, lag=0, costs=TradingCosts(stock_commission=0.0))
    _check_identity(res, px)
    assert (res.cash >= 0).all()
    assert res.units["A"].iloc[0] == pytest.approx(18.5 / 1.0002 / 250_000.0)
    assert res.units["B"].iloc[0] == pytest.approx(18.5 / 1.0002 / 1e-7)
    np.testing.assert_allclose(res.weights.iloc[2].to_numpy(), [0.5, 0.5], rtol=1e-3)


# --------------------------------------------------------------------------- review: reference


def _independent(prices, targets, *, initial=10_000.0, costs=None, kinds=None, lag=1,
                 contributions=None, deposit_fee_pct=0.0, cash_rate=0.0, tax_rate=0.0,
                 min_trade=0.0, dividends=None, dividend_tax=0.0, reinvest_dividends=False):
    """The contract restated with dictionaries and a fund-unit time-weighted index."""
    costs = TradingCosts() if costs is None else costs
    kinds = kinds or {}
    names = list(prices.columns)
    days = list(prices.index)
    n = len(days)
    table = prices.to_numpy(dtype=float)
    divs = (np.zeros_like(table) if dividends is None
            else dividends[names].fillna(0.0).to_numpy(dtype=float))
    charge = {a: costs.per_side(kinds.get(a, "stock")) for a in names}

    def row_of(d):
        return next((k for k, day in enumerate(days) if day >= d), n)

    pending: dict[int, dict] = {}
    if not callable(targets):
        for d, row in sorted(targets.iterrows(), key=lambda kv: kv[0]):
            k = row_of(d) + lag
            spec = {a: float(v) for a, v in row.items() if not pd.isna(v)}
            if k < n and spec:
                pending.setdefault(k, {}).update(spec)
    paid_in = [0.0] * n
    if contributions is not None:
        for d, v in contributions.items():
            if row_of(d) < n:
                paid_in[row_of(d)] += float(v)

    cash = 0.0
    hold = dict.fromkeys(names, 0.0)
    cost = dict.fromkeys(names, 0.0)
    log = []
    tot = {"fees": 0.0, "taxes": 0.0, "deposit": 0.0}
    rec = {k: [] for k in ("equity", "cash", "units", "twr", "invested", "dividends")}
    shares, nav, invested = 0.0, 1.0, 0.0

    def worth(p):
        return cash + sum(hold[a] * p[a] for a in names)

    def buy(day, a, notional, price, fixed, why):
        nonlocal cash
        q = notional / price
        fee = fixed + charge[a][1] * notional
        cost[a] = (hold[a] * cost[a] + notional) / (hold[a] + q)
        hold[a] += q
        cash -= notional + fee
        tot["fees"] += fee
        log.append((day, a, "buy", q, price, notional, fee, 0.0, why))

    def rebalance(day, want, p):
        nonlocal cash
        total = worth(p)
        if total <= 0:
            return
        now = {a: hold[a] * p[a] for a in names}
        rest = sum(now[a] for a in names if a not in want) / total
        room = max(1.0 - rest, 0.0)
        asked = sum(want.values())
        k = room / asked if asked > room and asked > 0 else 1.0
        goal = {a: w * k * total for a, w in want.items()}
        tiny = 1e-10 * total
        for a in names:
            if a not in goal or goal[a] >= now[a] or now[a] <= tiny:
                continue
            if goal[a] == 0:
                q = hold[a]
            elif now[a] - goal[a] <= tiny:
                continue
            else:
                q = min((now[a] - goal[a]) / p[a], hold[a])
            notional = q * p[a]
            if notional < min_trade:
                continue
            fee = charge[a][0] + charge[a][1] * notional
            gain = q * (p[a] - cost[a])
            tax = gain * tax_rate if gain > 0 else 0.0
            if cash + notional - fee - tax < 0:
                continue
            cash += notional - fee - tax
            tot["fees"] += fee
            tot["taxes"] += tax
            left = hold[a] - q
            if left <= hold[a] * 1e-12:
                left, cost[a] = 0.0, 0.0
            hold[a] = left
            log.append((day, a, "sell", q, p[a], notional, fee, tax, "target"))
        orders = {a: goal[a] - now[a] for a in names if a in goal}
        orders = {a: v for a, v in orders.items() if v > tiny and v >= min_trade}
        s = 1.0
        while orders:
            fixed = sum(charge[a][0] for a in orders)
            gross = sum(v * (1.0 + charge[a][1]) for a, v in orders.items())
            if gross + fixed <= cash:
                s = 1.0
                break
            s = (cash - fixed) / gross
            if s <= 0:
                orders = {}
                break
            kept = {a: v for a, v in orders.items() if s * v >= min_trade and s * v > tiny}
            if len(kept) == len(orders):
                break
            orders = kept
        for a, v in orders.items():
            buy(day, a, s * v, p[a], charge[a][0], "target")
        cash = max(cash, 0.0)

    def ask(i, p):
        total = worth(p)
        now = pd.Series({a: hold[a] * p[a] / total if total > 0 else 0.0 for a in names}, dtype=float)
        got = targets(days[i], now, prices.iloc[: i + 1])
        if got is None:
            return None
        spec = {a: float(v) for a, v in dict(got).items() if not pd.isna(v)}
        return spec or None

    for i, day in enumerate(days):
        p = dict(zip(names, table[i], strict=True))
        if i:
            cash *= (1.0 + cash_rate) ** ((day - days[i - 1]).total_seconds() / 86_400 / 365.25)
        net = {a: hold[a] * divs[i][j] * (1.0 - dividend_tax) for j, a in enumerate(names)}
        tot["taxes"] += sum(hold[a] * divs[i][j] * dividend_tax for j, a in enumerate(names))
        cash += sum(net.values())
        if shares > 0 and rec["equity"][-1] > 0:
            nav = worth(p) / shares
        amounts = [initial, paid_in[0]] if i == 0 else [paid_in[i]]
        deposit = sum(a for a in amounts if a > 0)
        if deposit > 0:
            shares += deposit / nav
            tot["deposit"] += deposit * deposit_fee_pct
            cash += deposit * (1.0 - deposit_fee_pct)
            nav = worth(p) / shares
        out = min(-sum(a for a in amounts if a < 0), cash)
        if out > 0:
            shares -= out / nav
            cash -= out
        invested += deposit - out
        if callable(targets) and lag == 0:
            got = ask(i, p)
            if got:
                pending[i] = got
        done = pending.pop(i, {})
        if done:
            rebalance(day, done, p)
        if reinvest_dividends:
            for a in names:
                if net[a] > 0 and a not in done:
                    notional = min(net[a], cash) / (1.0 + charge[a][1])
                    if notional > 0 and notional >= min_trade:
                        buy(day, a, notional, p[a], 0.0, "dividend")
                        cash = max(cash, 0.0)
        if callable(targets) and lag > 0:
            got = ask(i, p)
            if got and i + lag < n:
                pending[i + lag] = got
        value = worth(p)
        if value > 0 and shares > 0:
            nav = value / shares
        else:
            shares = 0.0
        rec["equity"].append(value)
        rec["cash"].append(cash)
        rec["units"].append([hold[a] for a in names])
        rec["twr"].append(nav)
        rec["invested"].append(invested)
        rec["dividends"].append(sum(net.values()))
    out = {k: np.array(v, dtype=float) for k, v in rec.items()}
    out.update(trades=log, **tot)
    return out


def _random_rule(rng, n, names):
    """A path-dependent rule: fixed calendar plus a trigger on the current invested share."""
    plan = rng.uniform(0, 0.6, size=(n, len(names)))
    plan[rng.random(plan.shape) < 0.25] = np.nan
    every = int(rng.integers(3, 12))
    floor = float(rng.uniform(0.2, 0.8))

    def rule(t, w, hist):
        k = len(hist) - 1
        assert hist.index[-1] == t and list(w.index) == names
        if k % every == 0 or w.sum() < floor:
            return pd.Series(plan[k], index=names)
        return None

    return rule


def _scenario(rng, run):
    n = int(rng.integers(4, 70))
    m = int(rng.integers(1, 5))
    px = _walk(rng, n, m, start=f"20{10 + run % 15}-03-01",
               freq=str(rng.choice(["B", "D", "W-FRI"])))
    span = (px.index[-1] - px.index[0]).days
    if run % 3 == 2:
        targets = _random_rule(rng, n, list(px.columns))
    else:
        k = int(rng.integers(1, 9))
        when = px.index[0] + pd.to_timedelta(rng.integers(-4, span + 4, size=k), unit="D")
        targets = pd.DataFrame(rng.uniform(0, 0.8, size=(k, m)), index=when, columns=px.columns)
        targets = targets.mask(rng.random(targets.shape) < 0.3)
        targets.iloc[rng.random(k) < 0.15] = 0.0
    cw = px.index[0] + pd.to_timedelta(rng.integers(-3, span + 5, size=int(rng.integers(0, 6))),
                                       unit="D")
    contrib = pd.Series(rng.normal(200, 2500, size=len(cw)), index=cw)
    divs = pd.DataFrame(np.where(rng.random((n, m)) < 0.08, rng.uniform(0.1, 3, (n, m)), 0.0),
                        index=px.index, columns=px.columns)
    costs = TradingCosts(stock_commission=float(rng.choice([0.0, 1.0, 7.0])),
                         etf_commission=float(rng.choice([0.0, 2.0])),
                         crypto_fee_pct=float(rng.uniform(0, 0.02)),
                         spread_pct=float(rng.uniform(0, 0.01)))
    kw = {"initial": float(rng.choice([0.0, 5.0, rng.uniform(100, 30_000)])), "costs": costs,
          "kinds": {c: str(rng.choice(["stock", "etf", "crypto"])) for c in px.columns},
          "lag": int(rng.integers(0, 4)), "contributions": contrib,
          "deposit_fee_pct": float(rng.choice([0.0, 0.0075, 0.02])),
          "cash_rate": float(rng.uniform(-0.01, 0.06)),
          "tax_rate": float(rng.choice([0.0, 0.26, 1.0])),
          "min_trade": float(rng.choice([0.0, 0.0, 25.0, 400.0])),
          "dividends": divs if rng.random() < 0.7 else None,
          "dividend_tax": float(rng.choice([0.0, 0.26])),
          "reinvest_dividends": bool(rng.random() < 0.5)}
    return px, targets, kw


def test_matches_an_independent_simulator_on_120_random_scenarios():
    rng = np.random.default_rng(20261112)
    counted = {"trades": 0, "dividend_buys": 0, "callable": 0, "withdrawals": 0}
    for run in range(120):
        px, targets, kw = _scenario(rng, run)
        res = simulate(px, targets, **kw)
        ref = _independent(px, targets, **kw)
        msg = f"run {run}"
        for name in ("equity", "cash", "twr", "invested", "dividends"):
            np.testing.assert_allclose(getattr(res, name).to_numpy(), ref[name], rtol=1e-9,
                                       atol=1e-7, err_msg=f"{msg} {name}")
        np.testing.assert_allclose(res.units.to_numpy(), ref["units"], rtol=1e-9, atol=1e-9,
                                   err_msg=msg)
        assert len(res.trades) == len(ref["trades"]), msg
        for got, want in zip(res.trades.itertuples(index=False), ref["trades"], strict=True):
            assert (got.date, got.ticker, got.side, got.reason) == (
                want[0], want[1], want[2], want[8]), msg
            np.testing.assert_allclose([got.units, got.price, got.notional, got.fee, got.tax],
                                       want[3:8], rtol=1e-9, atol=1e-9, err_msg=msg)
        assert res.fees == pytest.approx(ref["fees"], rel=1e-9, abs=1e-9), msg
        assert res.taxes == pytest.approx(ref["taxes"], rel=1e-9, abs=1e-9), msg
        assert res.deposit_fees == pytest.approx(ref["deposit"], rel=1e-12, abs=1e-12), msg
        assert (res.cash >= 0).all(), msg
        assert (res.twr > 0).all() or res.equity.eq(0).all(), msg
        _check_identity(res, px)
        counted["trades"] += len(res.trades)
        counted["dividend_buys"] += int((res.trades["reason"] == "dividend").sum())
        counted["callable"] += int(callable(targets))
        counted["withdrawals"] += int((np.diff(res.invested.to_numpy()) < 0).any())
    assert counted["trades"] > 500 and counted["dividend_buys"] > 10
    assert counted["callable"] == 40 and counted["withdrawals"] > 10
