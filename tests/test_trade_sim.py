"""Tests for the per-trade simulator. Synthetic data only: no network, no LLM, no broker."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
import pytest

from tradingagents.quant.trade_sim import (
    BASE_COSTS,
    OPTIMISTIC_COSTS,
    STRESS_COSTS,
    CostModel,
    EntryOrder,
    Rejection,
    TradeSimResult,
    exposure_matched,
    market_benchmark,
    simulate,
)

ZERO = CostModel(0.0, 0.0)
SL = TP = 0.05


# --------------------------------------------------------------------------------------
# Toy implementations of the Rule / Selector / Breaker protocols
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Cand:
    ticker: str
    date: pd.Timestamp
    close: float


class ToyRule:
    """Signals on listed dates; exits by listed dates ("media") or after max_hold bars ("tempo")."""

    def __init__(self, signals=None, exits=None, max_hold=15, everywhere=False):
        self.signals = signals or {}
        self.exits = exits or {}
        self.max_hold = max_hold
        self.everywhere = everywhere
        self.seen_last_rows: list[tuple[pd.Timestamp, pd.Timestamp]] = []

    def prepare(self, ohlcv):
        out = ohlcv.copy()
        out["sma3"] = out["Close"].rolling(3).mean()  # causal
        return out

    def candidates(self, frames, date):
        out = []
        for tk, df in frames.items():
            self.seen_last_rows.append((date, df.index[-1]))
            if self.everywhere or date in self.signals.get(tk, ()):
                out.append(Cand(tk, date, float(df["Close"].iloc[-1])))
        return out

    def exit_reason(self, row, position):
        if position.bars_held >= self.max_hold:
            return "tempo"
        if row.name in self.exits.get(position.ticker, ()):
            return "media"
        return None


class ToySelector:
    def __init__(self, size=300.0, sl=SL, tp=TP, per_day=None):
        self.size, self.sl, self.tp, self.per_day = size, sl, tp, per_day
        self.calls = 0
        self.books = []

    def select(self, candidates, book, date):
        self.calls += 1
        self.books.append(book)
        picked = candidates if self.per_day is None else candidates[: self.per_day]
        return [
            EntryOrder(c.ticker, date, c.close, self.size, self.sl, self.tp, float(i))
            for i, c in enumerate(picked)
        ], []


class ToyBreaker:
    def __init__(self, halt_from=None):
        self.halt_from = halt_from
        self.halted = False
        self.updates = []

    def update(self, date, capital_eur, closed_trades, exposure_eur):
        self.updates.append((date, capital_eur, len(closed_trades), exposure_eur))
        self.halted = self.halt_from is not None and date >= self.halt_from


# --------------------------------------------------------------------------------------
# Data helpers
# --------------------------------------------------------------------------------------


def days(n=12, start="2024-01-01"):
    return pd.bdate_range(start, periods=n)


def frame(rows, start="2024-01-01"):
    """rows: list of (open, high, low, close)."""
    return pd.DataFrame(rows, columns=["Open", "High", "Low", "Close"], index=days(len(rows), start))


def flat(price=100.0, n=12):
    return frame([(price, price, price, price)] * n)


def run(rows_by_ticker, signals, exits=None, costs=ZERO, selector=None, rule=None, **kw):
    data = {tk: (v if isinstance(v, pd.DataFrame) else frame(v)) for tk, v in rows_by_ticker.items()}
    d = next(iter(data.values())).index
    rule = rule or ToyRule(signals=signals, exits=exits)
    return simulate(
        data, rule, selector or ToySelector(), costs=costs,
        start=kw.pop("start", str(d[0].date())), end=kw.pop("end", str(d[-1].date())), **kw,
    )


def one_trade(rows, entry_signal_day=1, costs=ZERO, sl=SL, tp=TP, **kw):
    """Signal at the close of day ``entry_signal_day``; flat history before; return the only trade."""
    d = days(len(rows))
    res = run({"A": rows}, {"A": {d[entry_signal_day]}}, costs=costs,
              selector=ToySelector(sl=sl, tp=tp), **kw)
    assert len(res.trades) == 1, res.rejected
    return res.trades.iloc[0], d


# --------------------------------------------------------------------------------------
# Hand computed trades
# --------------------------------------------------------------------------------------


def test_entry_at_next_open_and_exit_at_next_open_after_flag():
    # day: 0     1(signal)  2(entry)      3            4(flag)       5(exit open)
    rows = [(100, 100.5, 99.5, 100), (100, 100.5, 99.5, 100), (101, 101.5, 100.5, 101.5),
            (102, 102.5, 101.5, 102), (103, 103.5, 102.5, 103), (104, 104.5, 103.5, 104),
            (104, 104.5, 103.5, 104), (104, 104.5, 103.5, 104)]
    d = days(len(rows))
    res = run({"A": rows}, {"A": {d[1]}}, exits={"A": {d[4]}})
    t = res.trades.iloc[0]
    assert t.signal_date == d[1] and t.entry_date == d[2] and t.exit_date == d[5]
    assert t.fill == pytest.approx(101.0) and t.exit_price == pytest.approx(104.0)
    assert t.reason == "media" and t.days == 3 and not t.open_at_end
    assert t.units == pytest.approx(300 / 101)
    assert t.cost_eur == pytest.approx(300.0)
    assert t.pnl_eur == pytest.approx(300 * (104 / 101 - 1))
    assert t.ret_net == pytest.approx(t.pnl_eur / 300)


def test_time_exit_happens_at_open_of_bar_16():
    n = 25
    d = days(n)
    res = run({"A": flat(100, n)}, {"A": {d[1]}})
    t = res.trades.iloc[0]
    assert t.entry_date == d[2]
    assert t.exit_date == d[17]  # entry day is bar 1, bar 15 is d[16], sold at the open of bar 16
    assert t.days == 15 and t.reason == "tempo"


def test_signal_on_last_day_makes_no_trade():
    d = days(6)
    res = run({"A": flat(100, 6)}, {"A": {d[-1]}})
    assert res.trades.empty


def test_no_trade_before_start():
    d = days(10)
    res = run({"A": flat(100, 10)}, {"A": {d[1]}}, start=str(d[3].date()))
    assert res.trades.empty and res.equity.index[0] == d[3]


# --------------------------------------------------------------------------------------
# Costs
# --------------------------------------------------------------------------------------


def _flat_round_trip(costs):
    d = days(10)
    res = run({"A": flat(100, 10)}, {"A": {d[1]}}, exits={"A": {d[3]}}, costs=costs)
    return res.trades.iloc[0]


def test_round_trip_costs_on_300_eur_base():
    t = _flat_round_trip(BASE_COSTS)
    assert t.fees_eur == pytest.approx(0.90, abs=0.01)
    assert t.slippage_eur == pytest.approx(0.15, abs=0.005)
    assert t.pnl_eur == pytest.approx(-1.05, abs=0.02)
    assert t.pnl_eur == pytest.approx(-(t.fees_eur + t.slippage_eur))
    assert t.fill == pytest.approx(100 * 1.00025) and t.exit_price == pytest.approx(100 * 0.99975)


def test_round_trip_costs_on_300_eur_stress():
    t = _flat_round_trip(STRESS_COSTS)
    assert t.fees_eur == pytest.approx(0.90, abs=0.01)
    assert t.slippage_eur == pytest.approx(0.30, abs=0.005)
    assert t.pnl_eur == pytest.approx(-1.20, abs=0.02)


def test_cost_model_round_trip_percentages():
    assert BASE_COSTS.round_trip == pytest.approx(0.0035)
    assert STRESS_COSTS.round_trip == pytest.approx(0.004)
    assert OPTIMISTIC_COSTS.round_trip == pytest.approx(0.001)
    assert CostModel() == BASE_COSTS


# --------------------------------------------------------------------------------------
# Stop / target
# --------------------------------------------------------------------------------------

ENTRY = [(100, 100, 100, 100), (100, 100, 100, 100), (100, 100, 100, 100)]  # d0, d1 signal, d2 fill at 100


def _day3(bar):
    return ENTRY + [bar] + [(100, 100, 100, 100)] * 4


def test_stop_hit_by_low_exits_at_stop_price():
    t, d = one_trade(_day3((100, 101, 94, 96)))
    assert t.reason == "stop" and t.exit_date == d[3]
    assert t.exit_price == pytest.approx(95.0)
    assert t.pnl_eur == pytest.approx(300 * (95 / 100 - 1))
    assert t.days == 2


def test_target_hit_by_high_exits_at_target_price():
    t, _ = one_trade(_day3((101, 106, 100, 105)))
    assert t.reason == "target" and t.exit_price == pytest.approx(105.0)
    assert t.pnl_eur == pytest.approx(15.0)


def test_gap_below_stop_exits_at_the_open():
    t, _ = one_trade(_day3((90, 92, 88, 91)))
    assert t.reason == "stop" and t.exit_price == pytest.approx(90.0)
    assert t.pnl_eur == pytest.approx(-30.0)


def test_gap_above_target_exits_at_the_open():
    t, _ = one_trade(_day3((110, 112, 109, 111)))
    assert t.reason == "target" and t.exit_price == pytest.approx(110.0)


def test_stop_and_target_in_same_bar_stop_wins():
    t, _ = one_trade(_day3((100, 106, 94, 100)))
    assert t.reason == "stop" and t.exit_price == pytest.approx(95.0)


def test_slippage_worsens_stop_exit():
    t, _ = one_trade(_day3((100, 101, 94, 96)), costs=CostModel(0.0, 0.001))
    assert t.exit_price == pytest.approx(100 * 1.001 * 0.95 * 0.999)  # stop is below the slipped fill


def test_stop_can_hit_on_the_entry_day_itself():
    rows = [(100, 100, 100, 100), (100, 100, 100, 100), (100, 101, 94, 99)] + [(99, 99, 99, 99)] * 4
    t, d = one_trade(rows)
    assert t.entry_date == d[2] and t.exit_date == d[2]
    assert t.reason == "stop" and t.exit_price == pytest.approx(95.0) and t.days == 1


def test_gap_guard_skips_entry_below_stop_level():
    rows = [(100, 100, 100, 100)] * 2 + [(94, 95, 93, 94)] + [(100, 100, 100, 100)] * 4
    d = days(len(rows))
    res = run({"A": rows}, {"A": {d[1]}})
    assert res.trades.empty
    assert list(res.rejected.reason) == ["salto in apertura"] and res.rejected.ticker[0] == "A"
    assert res.equity.iloc[-1] == pytest.approx(1000.0)


def test_gap_guard_skips_entry_above_target_level():
    rows = [(100, 100, 100, 100)] * 2 + [(106, 107, 105, 106)] + [(106, 106, 106, 106)] * 4
    d = days(len(rows))
    res = run({"A": rows}, {"A": {d[1]}})
    assert res.trades.empty and list(res.rejected.reason) == ["salto in apertura"]


# --------------------------------------------------------------------------------------
# FX
# --------------------------------------------------------------------------------------


def test_usd_listing_converted_to_eur_with_known_rate():
    rows = [(100, 100, 100, 100)] * 4 + [(104, 104, 104, 104)] * 4
    d = days(len(rows))
    fx = pd.Series([0.5, 0.6], index=[d[0], d[4]])  # EUR per USD, forward filled
    res = run({"A": rows}, {"A": {d[1]}}, exits={"A": {d[3]}}, fx={"A": fx})
    t = res.trades.iloc[0]
    assert t.units == pytest.approx(300 / (100 * 0.5))  # 6 units
    assert t.cost_eur == pytest.approx(300.0)
    assert t.exit_date == d[4]
    assert t.pnl_eur == pytest.approx(6 * 104 * 0.6 - 300)  # price gain and currency gain
    assert res.equity.iloc[-1] == pytest.approx(1000 + 74.4)


def test_signal_prices_stay_in_native_currency_for_stop():
    # stop is 5% below the USD fill whatever the fx is
    rows = _day3((100, 101, 94, 96))
    d = days(len(rows))
    res = run({"A": rows}, {"A": {d[1]}}, fx={"A": pd.Series([0.5], index=[d[0]])})
    assert res.trades.iloc[0].exit_price == pytest.approx(95.0)
    assert res.trades.iloc[0].pnl_eur == pytest.approx(-15.0)


# --------------------------------------------------------------------------------------
# Hard limits
# --------------------------------------------------------------------------------------


def _random_data(seed, tickers=5, n=160):
    rng = np.random.default_rng(seed)
    idx = days(n)
    out = {}
    for k in range(tickers):
        steps = rng.normal(0.002, 0.02, n)  # rising on average
        close = 100 * np.exp(np.cumsum(steps))
        open_ = close * (1 + rng.normal(0, 0.006, n))
        high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.008, n)))
        low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.008, n)))
        out[f"T{k}"] = pd.DataFrame(
            {"Open": open_, "High": high, "Low": low, "Close": close}, index=idx)
    return out


def _held_after_entries(trades, date):
    """Positions alive after the open phase of ``date`` (stop/target exits come later in the day)."""
    intraday = trades.reason.isin(["stop", "target"])
    alive = (trades.entry_date <= date) & ((trades.exit_date > date) | ((trades.exit_date == date) & intraday))
    return trades[alive]


@pytest.mark.parametrize("seed", range(40))
def test_caps_never_exceeded_with_signals_everywhere(seed):
    data = _random_data(seed)
    res = simulate(data, ToyRule(everywhere=True, max_hold=4), ToySelector(size=300),
                   costs=BASE_COSTS, start="2024-01-01", end="2024-08-31")
    assert len(res.trades) > 5 and len(res.rejected) > 0  # the limits were really tested
    assert (res.exposure <= 1000.0 + 1e-6).all()
    assert (res.trades.cost_eur <= 300.0 + 1e-6).all()
    assert (res.equity > 0).all()
    for date in res.equity.index:
        held = _held_after_entries(res.trades, date)
        assert len(held) <= 3
        assert held.cost_eur.sum() <= 1000.0 + 1e-6


class DishonestSelector:
    """Ignores every limit: five orders of 500 EUR each time something is a candidate."""

    def select(self, candidates, book, date):
        return [EntryOrder(c.ticker, date, c.close, 500.0, SL, TP, 0.0) for c in candidates[:5]], []


def test_dishonest_selector_is_stopped_by_the_simulator():
    n = 12
    d = days(n)
    data = {f"T{k}": flat(100 + k, n) for k in range(5)}
    sigs = {tk: {d[1]} for tk in data}
    res = simulate(data, ToyRule(signals=sigs), DishonestSelector(), costs=ZERO,
                   start=str(d[0].date()), end=str(d[-1].date()))
    first = res.trades[res.trades.entry_date == d[2]]
    assert len(first) == 3 and (first.cost_eur == 300.0).all()
    assert list(res.rejected.reason).count("posti") == 2
    assert res.exposure.max() <= 900.0 + 1e-6


def test_budget_cap_reduces_then_refuses_the_order():
    n = 8
    d = days(n)
    data = {f"T{k}": flat(100, n) for k in range(3)}
    sigs = {tk: {d[1]} for tk in data}
    res = simulate(data, ToyRule(signals=sigs, max_hold=3), ToySelector(size=300), costs=ZERO,
                   start=str(d[0].date()), end=str(d[-1].date()), budget_eur=500.0)
    entry = res.trades[res.trades.entry_date == d[2]].sort_values("ticker")
    assert list(entry.cost_eur) == [300.0, 200.0]
    assert list(res.rejected.reason) == ["tetto"]  # 0 EUR of room is below the 100 EUR minimum


def test_cash_never_negative_when_fees_do_not_fit():
    n = 8
    d = days(n)
    data = {f"T{k}": flat(100, n) for k in range(3)}
    sigs = {tk: {d[1]} for tk in data}
    res = simulate(data, ToyRule(signals=sigs, max_hold=3), ToySelector(size=300), costs=BASE_COSTS,
                   start=str(d[0].date()), end=str(d[-1].date()), budget_eur=500.0)
    entry = res.trades[res.trades.entry_date == d[2]]
    assert list(entry.cost_eur) == [300.0]
    assert "liquidità" in set(res.rejected.reason)
    assert (res.equity > 0).all()


def test_max_positions_parameter_can_be_lowered():
    n = 8
    d = days(n)
    data = {f"T{k}": flat(100, n) for k in range(3)}
    sigs = {tk: {d[1]} for tk in data}
    res = simulate(data, ToyRule(signals=sigs), ToySelector(size=100), costs=ZERO,
                   start=str(d[0].date()), end=str(d[-1].date()), max_positions=1)
    assert len(res.trades) == 1 and list(res.rejected.reason) == ["posti", "posti"]


def test_duplicate_and_invalid_orders_are_rejected():
    class Bad:
        def select(self, candidates, book, date):
            c = candidates[0]
            return [EntryOrder(c.ticker, date, c.close, 100.0, SL, TP),
                    EntryOrder(c.ticker, date, c.close, 100.0, SL, TP),
                    EntryOrder("ZZZ", date, 100.0, 100.0, SL, TP),
                    EntryOrder("B", date, 100.0, -5.0, SL, TP)], [Rejection("A", "mio motivo")]

    d = days(8)
    data = {"A": flat(100, 8), "B": flat(100, 8)}
    res = simulate(data, ToyRule(signals={"A": {d[1]}}), Bad(), costs=ZERO,
                   start=str(d[0].date()), end=str(d[-1].date()))
    assert len(res.trades) == 1
    assert sorted(res.rejected.reason) == ["duplicato", "mio motivo", "ordine non valido", "sconosciuto"]


# --------------------------------------------------------------------------------------
# No look-ahead
# --------------------------------------------------------------------------------------


def test_rule_only_sees_rows_up_to_the_decision_date():
    data = _random_data(3, tickers=3, n=80)
    rule = ToyRule(everywhere=True, max_hold=3)
    simulate(data, rule, ToySelector(), costs=ZERO, start="2024-01-01", end="2024-04-30")
    assert rule.seen_last_rows
    assert all(last <= date for date, last in rule.seen_last_rows)


def test_selector_book_has_no_future_rows():
    data = _random_data(4, tickers=3, n=80)
    sel = ToySelector()
    simulate(data, ToyRule(everywhere=True, max_hold=3), sel, costs=ZERO,
             start="2024-01-01", end="2024-04-30")
    assert sel.books
    for book in sel.books:
        assert all(f.index[-1] <= book.date for f in book.frames.values())


class SmaDipRule(ToyRule):
    """Signal when the close is below its causal 3-day mean; exit when above it."""

    def candidates(self, frames, date):
        return [Cand(tk, date, float(df["Close"].iloc[-1])) for tk, df in frames.items()
                if df["Close"].iloc[-1] < df["sma3"].iloc[-1]]

    def exit_reason(self, row, position):
        return "media" if row["Close"] > row["sma3"] else None


def test_changing_prices_after_t_changes_no_decision_up_to_t():
    data = _random_data(11, tickers=4, n=140)
    cutoff = pd.Timestamp(days(140)[70])
    base = simulate(data, SmaDipRule(), ToySelector(per_day=2), costs=BASE_COSTS,
                    start="2024-01-01", end=str(days(140)[-1].date()))
    rng = np.random.default_rng(99)
    changed = {}
    for tk, df in data.items():
        df2 = df.copy()
        later = df2.index > cutoff
        df2.loc[later, :] = df2.loc[later, :].to_numpy() * rng.uniform(0.7, 1.3, (later.sum(), 1))
        changed[tk] = df2
    other = simulate(changed, SmaDipRule(), ToySelector(per_day=2), costs=BASE_COSTS,
                     start="2024-01-01", end=str(days(140)[-1].date()))

    def decided(res):
        t = res.trades[res.trades.signal_date < cutoff]  # the fill of a signal at cutoff uses the next open
        return sorted(zip(t.ticker, t.signal_date, strict=True))

    assert len(decided(base)) > 3
    assert decided(base) == decided(other)
    pd.testing.assert_series_equal(base.equity.loc[:cutoff], other.equity.loc[:cutoff])
    r1 = base.rejected[base.rejected.date <= cutoff].reset_index(drop=True)
    r2 = other.rejected[other.rejected.date <= cutoff].reset_index(drop=True)
    pd.testing.assert_frame_equal(r1, r2)
    assert not base.equity.equals(other.equity)  # the later prices did matter after the cutoff


# --------------------------------------------------------------------------------------
# End of period, equity, breaker
# --------------------------------------------------------------------------------------


def test_positions_open_at_end_are_marked_and_closed_at_last_close():
    rows = [(100, 100, 100, 100)] * 3 + [(100, 103, 100, 102), (102, 104, 101, 104)]
    d = days(len(rows))
    res = run({"A": rows}, {"A": {d[1]}}, costs=CostModel(0.0, 0.001))
    t = res.trades.iloc[0]
    assert t.reason == "fine periodo" and bool(t.open_at_end) and t.exit_date == d[-1]
    assert t.exit_price == pytest.approx(104 * 0.999)
    assert res.equity.iloc[-1] == pytest.approx(1000 + t.pnl_eur)
    assert res.metrics()["n_trades"] == 1 and res.metrics()["n_open_at_end"] == 1
    assert res.metrics(include_open_at_end=False)["n_trades"] == 0


def test_equity_marks_open_positions_to_market():
    rows = [(100, 100, 100, 100)] * 3 + [(100, 103, 100, 102)] * 3 + [(100, 100, 100, 100)]
    d = days(len(rows))
    res = run({"A": rows}, {"A": {d[1]}})
    assert res.equity.loc[d[1]] == pytest.approx(1000.0)
    assert res.equity.loc[d[3]] == pytest.approx(1000 + 300 * 0.02)
    assert res.exposure.loc[d[3]] == pytest.approx(306.0)  # max(cost, value)
    assert res.exposure.loc[d[2]] == pytest.approx(300.0)


def test_instruments_trade_only_on_their_own_days():
    a = frame([(100, 100, 100, 100)] * 10)
    b = a.drop(a.index[3])  # B is closed on d[3]
    d = a.index
    res = run({"A": a, "B": b}, {"B": {d[2]}}, exits={"B": {d[4]}})
    t = res.trades.iloc[0]
    assert t.ticker == "B" and t.entry_date == d[4]  # next B bar after the signal, d[3] is a holiday
    assert t.exit_date == d[5] and t.days == 1


def test_breaker_halts_new_entries_and_records_rejections():
    d = days(14)
    br = ToyBreaker(halt_from=d[4])
    sel = ToySelector()
    res = run({"A": flat(100, 14), "B": flat(100, 14)}, {"A": {d[1]}, "B": {d[5], d[6]}}, selector=sel, breaker=br)
    assert [t.signal_date for t in res.trades.itertuples()] == [d[1]]
    assert list(res.rejected.reason) == ["interruttore", "interruttore"]
    assert sel.calls == 1
    assert len(res.halts) == 1 and res.halts[0]["date"] == d[4]
    assert len(br.updates) == 13  # every close except the last


def test_default_no_breaker_means_no_halts():
    res = run({"A": flat(100, 10)}, {"A": {days(10)[1]}})
    assert res.halts == []


# --------------------------------------------------------------------------------------
# Metrics and benchmarks
# --------------------------------------------------------------------------------------


def _manual_result():
    d = pd.to_datetime
    cols = ["ticker", "signal_date", "entry_date", "exit_date", "fill", "exit_price", "units",
            "cost_eur", "fees_eur", "slippage_eur", "pnl_eur", "ret_net", "days", "reason",
            "open_at_end"]
    rows = [
        ["A", d("2023-01-02"), d("2023-01-03"), d("2023-01-10"), 1, 1, 1, 300, 0, 0, 30.0, 0.10, 5, "media", False],
        ["A", d("2023-02-02"), d("2023-02-03"), d("2023-02-10"), 1, 1, 1, 300, 0, 0, -15.0, -0.05, 5, "stop", False],
        ["B", d("2024-01-02"), d("2024-01-03"), d("2024-01-10"), 1, 1, 1, 300, 0, 0, 6.0, 0.02, 4, "media", False],
        ["B", d("2024-02-02"), d("2024-02-03"), d("2024-02-10"), 1, 1, 1, 300, 0, 0, -9.0, -0.03, 2, "tempo", True],
    ]
    idx = pd.to_datetime(["2023-01-02", "2023-12-29", "2024-12-30"])
    eq = pd.Series([1000.0, 1100.0, 1000.0 * 1.1 * 0.9], index=idx)
    ex = pd.Series([300.0, 330.0, 0.0], index=idx)
    return TradeSimResult(
        trades=pd.DataFrame(rows, columns=cols), equity=eq, exposure=ex,
        rejected=pd.DataFrame(columns=["date", "ticker", "reason"]), halts=[],
        drift={"A": 0.001, "B": 0.0},
    )


def test_metrics_on_hand_computed_trades():
    m = _manual_result().metrics()
    assert m["n_trades"] == 4 and m["win_rate"] == pytest.approx(0.5)
    assert m["pnl_eur"] == pytest.approx(12.0)
    assert m["expectancy_pct"] == pytest.approx((0.10 - 0.05 + 0.02 - 0.03) / 4)
    assert m["profit_factor"] == pytest.approx(36 / 24)
    # excess: ret - drift*days -> 0.095, -0.055, 0.02, -0.03
    assert m["excess_pct"] == pytest.approx((0.095 - 0.055 + 0.02 - 0.03) / 4)
    assert m["pnl_by_year"] == {2023: pytest.approx(15.0), 2024: pytest.approx(-3.0)}
    assert m["by_instrument"]["A"]["n_trades"] == 2
    assert m["by_instrument"]["A"]["mean_ret_net"] == pytest.approx(0.025)
    assert m["exit_reasons"] == {"media": 2, "stop": 1, "tempo": 1}
    assert m["max_drawdown"] == pytest.approx(0.10)  # positive fraction of the peak
    assert m["avg_exposure_fraction"] == pytest.approx(np.mean([0.3, 0.3, 0.0]))
    assert "market_cagr" not in m


def test_metrics_excluding_open_at_end_trades():
    m = _manual_result().metrics(include_open_at_end=False)
    assert m["n_trades"] == 3 and m["pnl_eur"] == pytest.approx(21.0)


def test_metrics_with_market_equity():
    res = _manual_result()
    market = pd.Series([1000.0, 1200.0, 1440.0], index=res.equity.index)
    m = res.metrics(market_equity=market)
    assert m["market_cagr"] > m["cagr"]
    matched = exposure_matched(market, m["avg_exposure_fraction"])
    assert m["market_cagr_matched"] == pytest.approx(
        (matched.iloc[-1] / matched.iloc[0]) ** (365.25 / ((market.index[-1] - market.index[0]).days)) - 1,
        rel=1e-3)
    assert m["market_cagr_matched"] < m["market_cagr"]


def test_metrics_without_trades_do_not_crash():
    d = days(5)
    res = run({"A": flat(100, 5)}, {})
    m = res.metrics()
    assert m["n_trades"] == 0 and m["pnl_eur"] == 0.0 and np.isnan(m["win_rate"])
    assert m["max_drawdown"] == pytest.approx(0.0) and res.equity.index[0] == d[0]


def test_exposure_matched_scales_daily_returns():
    m = pd.Series([100.0, 110.0, 121.0], index=days(3))
    out = exposure_matched(m, 0.5)
    assert list(out.round(4)) == [100.0, 105.0, 110.25]
    assert list(exposure_matched(m, 0.0).round(4)) == [100.0] * 3


def test_market_benchmark_rebalances_monthly_in_eur():
    idx = pd.bdate_range("2024-01-01", "2024-02-29")
    a = pd.DataFrame({"Close": 100.0}, index=idx)
    b_close = pd.Series(100.0, index=idx)
    b_close[b_close.index >= "2024-01-31"] = 110.0
    b_close[b_close.index >= "2024-02-29"] = 121.0
    b = pd.DataFrame({"Close": b_close})
    out = market_benchmark({"A": a, "B": b}, None, "2024-01-01", "2024-02-29", budget_eur=1000.0)
    assert out.iloc[0] == pytest.approx(1000.0)
    assert out.loc["2024-01-30"] == pytest.approx(1000.0)
    assert out.loc["2024-01-31"] == pytest.approx(1050.0)
    assert out.loc["2024-02-28"] == pytest.approx(1050.0)
    # rebalanced on 1 Feb to 525/525: without rebalancing the result would be 1105
    assert out.loc["2024-02-29"] == pytest.approx(525 + 525 * 1.1)


def test_market_benchmark_applies_fx_and_uses_available_instruments():
    idx = pd.bdate_range("2024-01-01", periods=5)
    a = pd.DataFrame({"Close": [100.0] * 5}, index=idx)
    late = pd.DataFrame({"Close": [50.0] * 3}, index=idx[2:])  # starts on day 3
    fx = {"A": pd.Series([0.5, 1.0], index=[idx[0], idx[3]])}
    out = market_benchmark({"A": a, "L": late}, fx, "2024-01-01", "2024-01-31")
    assert out.iloc[0] == pytest.approx(1000.0)
    assert out.iloc[2] == pytest.approx(1000.0)  # the late joiner waits for the next rebalance
    assert out.iloc[3] == pytest.approx(2000.0)  # A doubled in EUR (fx 0.5 -> 1.0), all in A
