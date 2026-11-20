"""The market store: disk layout, freshness, fallbacks, FX, matrices and bulk downloads."""

from __future__ import annotations

import json
import threading
from collections import Counter
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from tradingagents.dataflows.errors import NoMarketDataError
from tradingagents.market import store as store_mod
from tradingagents.market.store import (
    PRICE_COLUMNS,
    STATEMENT_KEYS,
    TICKER_RE,
    DataNotCached,
    DownloadResult,
    MarketStore,
    Statements,
    normalise_ticker,
)


def yahoo_history(start="2024-01-02", n=10, *, tz="America/New_York", base=100.0, freq="B",
                  index=None):
    idx = index if index is not None else pd.date_range(start, periods=n, freq=freq, tz=tz)
    n = len(idx)
    close = base + np.arange(n, dtype=float)
    return pd.DataFrame({
        "Open": close - 0.5, "High": close + 1.0, "Low": close - 1.0, "Close": close,
        "Adj Close": close * 0.99, "Volume": np.arange(n) * 1000.0 + 100.0,
        "Dividends": 0.0, "Stock Splits": 0.0,
    }, index=idx)


def statement_frame():
    return pd.DataFrame(
        {pd.Timestamp("2023-12-31"): [100.0, 10.0], pd.Timestamp("2024-12-31"): [120.0, "12"]},
        index=["Total Revenue", "Net Income"],
    )


class FakeFetcher:
    """Serves deterministic frames and counts every call."""

    def __init__(self, histories=None, infos=None, statements=None, calendars=None,
                 earnings=None, funds=None):
        self.histories = dict(histories or {})
        self.infos = dict(infos or {})
        self.statement_frames = dict(statements or {})
        self.calendars = dict(calendars or {})
        self.earnings_frames = dict(earnings or {})
        self.funds = dict(funds or {})
        self.fail: set[str] = set()
        self.batch_skip: set[str] = set()
        self.batches: list[list[str]] = []
        self.calls: Counter = Counter()
        self._lock = threading.Lock()

    def _hit(self, method, symbol):
        with self._lock:
            self.calls[(method, symbol)] += 1
        if symbol in self.fail:
            raise RuntimeError(f"network down for {symbol}")

    def history(self, symbol):
        self._hit("history", symbol)
        frame = self.histories.get(symbol)
        return pd.DataFrame() if frame is None else frame.copy()

    def history_many(self, symbols):
        with self._lock:
            self.batches.append(list(symbols))
        return {s: self.histories[s].copy() for s in symbols
                if s in self.histories and s not in self.fail and s not in self.batch_skip}

    def info(self, symbol):
        self._hit("info", symbol)
        return dict(self.infos.get(symbol, {}))

    def statements(self, symbol):
        self._hit("statements", symbol)
        return dict(self.statement_frames.get(symbol, {}))

    def calendar(self, symbol):
        self._hit("calendar", symbol)
        return dict(self.calendars.get(symbol, {}))

    def earnings(self, symbol):
        self._hit("earnings", symbol)
        frame = self.earnings_frames.get(symbol)
        return pd.DataFrame() if frame is None else frame.copy()

    def fund(self, symbol):
        self._hit("fund", symbol)
        return dict(self.funds.get(symbol, {}))


class Clock:
    def __init__(self):
        self.t = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)

    def __call__(self):
        return self.t

    def advance(self, hours):
        self.t += timedelta(hours=hours)


def make_store(tmp_path, fetcher, clock=None):
    return MarketStore(tmp_path / "market", fetcher=fetcher, now=clock or Clock())


# ------------------------------------------------------------------ re-exports


@pytest.mark.unit
def test_symbols_are_re_exported():
    assert normalise_ticker(" eni.mi ") == "ENI.MI"
    assert TICKER_RE.match("CON.DE")
    with pytest.raises(ValueError):
        normalise_ticker("../etc")


# ------------------------------------------------------------------ prices


@pytest.mark.unit
def test_prices_normalised_and_round_trip(tmp_path):
    raw = yahoo_history(n=6)
    raw["Capital Gains"] = 0.0
    raw.iloc[2, raw.columns.get_loc("Close")] = np.nan
    raw.iloc[3, raw.columns.get_loc("Close")] = 0.0
    raw.iloc[4, raw.columns.get_loc("Dividends")] = 0.25
    dup = raw.iloc[[5]].copy()
    dup["Close"] = 999.0
    raw = pd.concat([raw.iloc[[5]], raw.iloc[:5], dup])  # unsorted, duplicate last date
    fetcher = FakeFetcher(histories={"AAA": raw})
    store = make_store(tmp_path, fetcher)

    df = store.prices("aaa")
    assert list(df.columns) == PRICE_COLUMNS
    assert df.index.name == "date" and df.index.tz is None
    assert df.index.is_monotonic_increasing and df.index.is_unique
    assert [d.strftime("%Y-%m-%d") for d in df.index] == [
        "2024-01-02", "2024-01-03", "2024-01-08", "2024-01-09"]
    assert df.loc["2024-01-09", "close"] == 999.0  # last duplicate wins
    assert df.loc["2024-01-08", "dividend"] == 0.25
    assert (df["split"] == 0.0).all()
    assert all(df[c].dtype == float for c in PRICE_COLUMNS)

    header = (tmp_path / "market" / "t_AAA" / "prices.csv").read_text().splitlines()[0]
    assert header == "date,open,high,low,close,adj_close,volume,dividend,split"
    again = store.prices("AAA", offline=True)
    pd.testing.assert_frame_equal(df, again)
    assert fetcher.calls[("history", "AAA")] == 1


@pytest.mark.unit
def test_timezone_keeps_local_calendar_date(tmp_path):
    idx = pd.DatetimeIndex([pd.Timestamp("2024-01-02 00:00", tz="Europe/Rome"),
                            pd.Timestamp("2024-01-03 00:00", tz="Europe/Rome")])
    fetcher = FakeFetcher(histories={"ENI.MI": yahoo_history(index=idx)})
    df = make_store(tmp_path, fetcher).prices("ENI.MI")
    assert [d.strftime("%Y-%m-%d") for d in df.index] == ["2024-01-02", "2024-01-03"]


@pytest.mark.unit
def test_mixed_utc_offsets_keep_local_date(tmp_path):
    # A DST change inside an object index of local timestamps (text or datetime objects).
    raw = yahoo_history(n=2)
    raw.index = pd.Index(["2024-03-28 00:00:00+01:00", "2024-04-02 00:00:00+02:00"])
    df = make_store(tmp_path, FakeFetcher(histories={"BBB": raw})).prices("BBB")
    assert [d.strftime("%Y-%m-%d") for d in df.index] == ["2024-03-28", "2024-04-02"]


@pytest.mark.unit
def test_actions_on_dropped_rows_move_to_next_row(tmp_path):
    raw = yahoo_history(n=7)
    raw.iloc[2, raw.columns.get_loc("Close")] = np.nan      # dividend on a row without a price
    raw.iloc[2, raw.columns.get_loc("Dividends")] = 0.4
    raw.iloc[4, raw.columns.get_loc("Close")] = 0.0         # split on a row with a bad price
    raw.iloc[4, raw.columns.get_loc("Stock Splits")] = 2.0
    raw.iloc[-1, raw.columns.get_loc("Close")] = np.nan     # trailing row: nothing to carry to
    df = make_store(tmp_path, FakeFetcher(histories={"AAA": raw})).prices("AAA")
    assert [d.strftime("%Y-%m-%d") for d in df.index] == [
        "2024-01-02", "2024-01-03", "2024-01-05", "2024-01-09"]
    assert df.loc["2024-01-05", "dividend"] == pytest.approx(0.4)
    assert df.loc["2024-01-09", "split"] == pytest.approx(2.0)
    assert df["dividend"].sum() == pytest.approx(0.4)


@pytest.mark.unit
def test_trailing_dot_ticker_rejected(tmp_path):
    # Windows strips a trailing dot from folder names, so "AAA." would share t_AAA.
    fetcher = FakeFetcher(histories={"AAA": yahoo_history(), "AAA.": yahoo_history(base=5.0)})
    store = make_store(tmp_path, fetcher)
    store.prices("AAA")
    with pytest.raises(ValueError, match="punto"):
        store.prices("AAA.")
    [result] = store.download(["AAA."], what=("prices",))
    assert not result.ok and "punto" in result.error
    assert store.prices("AAA", offline=True)["close"].iloc[0] == 100.0


@pytest.mark.unit
def test_prices_start_end_inclusive(tmp_path):
    fetcher = FakeFetcher(histories={"AAA": yahoo_history(n=10)})
    df = make_store(tmp_path, fetcher).prices("AAA", start="2024-01-03", end="2024-01-05")
    assert [d.strftime("%Y-%m-%d") for d in df.index] == ["2024-01-03", "2024-01-04", "2024-01-05"]


@pytest.mark.unit
def test_staleness_with_injected_clock(tmp_path):
    clock = Clock()
    fetcher = FakeFetcher(histories={"AAA": yahoo_history()})
    store = make_store(tmp_path, fetcher, clock)
    calls = lambda: fetcher.calls[("history", "AAA")]  # noqa: E731

    with pytest.raises(DataNotCached):
        store.prices("AAA", offline=True)
    assert calls() == 0
    store.prices("AAA")
    clock.advance(17)
    store.prices("AAA")
    assert calls() == 1  # fresh
    clock.advance(2)
    store.prices("AAA")
    assert calls() == 2  # stale
    clock.advance(1000)
    store.prices("AAA", max_age_hours=None)
    assert calls() == 2  # never refetch when present
    store.prices("AAA", offline=True)
    assert calls() == 2  # offline serves a stale copy
    store.prices("AAA", refresh=True)
    assert calls() == 3
    meta = store.meta("AAA")
    assert meta["fetched_at"]["prices"] == clock.t.isoformat(timespec="seconds")
    assert meta["rows"] == 10 and meta["first_date"] == "2024-01-02"


@pytest.mark.unit
def test_fetch_failure_falls_back_to_older_copy(tmp_path):
    clock = Clock()
    fetcher = FakeFetcher(histories={"AAA": yahoo_history()}, infos={"AAA": {"quoteType": "EQUITY"}})
    store = make_store(tmp_path, fetcher, clock)
    first = store.prices("AAA")
    store.info("AAA")
    fetcher.fail.add("AAA")
    clock.advance(500)
    pd.testing.assert_frame_equal(store.prices("AAA"), first)
    assert store.info("AAA") == {"quoteType": "EQUITY"}
    errors = store.meta("AAA")["errors"]
    assert "network down" in errors["prices"]["message"]
    assert errors["prices"]["at"] == clock.t.isoformat(timespec="seconds")
    assert "info" in errors
    fetcher.fail.discard("AAA")
    store.prices("AAA", refresh=True)
    assert "prices" not in store.meta("AAA")["errors"]


@pytest.mark.unit
def test_no_copy_raises_no_market_data(tmp_path):
    fetcher = FakeFetcher(histories={"AAA": yahoo_history()})
    fetcher.fail.add("AAA")
    store = make_store(tmp_path, fetcher)
    with pytest.raises(NoMarketDataError) as excinfo:
        store.prices("aaa")
    assert excinfo.value.canonical == "AAA"
    with pytest.raises(NoMarketDataError):
        store.prices("ZZZZQQ")  # Yahoo answers with an empty frame
    with pytest.raises(NoMarketDataError):
        store.info("ZZZZQQ")
    assert not (tmp_path / "market" / "t_ZZZZQQ").exists()


@pytest.mark.unit
def test_info_without_quote_type(tmp_path):
    fetcher = FakeFetcher(histories={"AAA": yahoo_history()},
                          infos={"AAA": {"trailingPegRatio": None}, "BBB": {"x": 1}})
    store = make_store(tmp_path, fetcher)
    store.prices("AAA")
    assert store.info("AAA") == {}
    assert store.info("AAA") == {}
    assert fetcher.calls[("info", "AAA")] == 1  # the empty answer is remembered
    assert "info" in store.meta("AAA")["errors"]
    with pytest.raises(NoMarketDataError):
        store.info("BBB")


@pytest.mark.unit
def test_atomic_writes_leave_no_temp_files(tmp_path, monkeypatch):
    fetcher = FakeFetcher(histories={"AAA": yahoo_history()}, infos={"AAA": {"quoteType": "EQUITY"}})
    store = make_store(tmp_path, fetcher)
    for _ in range(3):
        store.prices("AAA", refresh=True)
        store.info("AAA", refresh=True)
    folder = tmp_path / "market" / "t_AAA"
    assert sorted(p.name for p in folder.iterdir()) == ["info.json", "meta.json", "prices.csv"]

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(store_mod.os, "replace", broken_replace)
    with pytest.raises(OSError):
        store._write_text(folder / "x.json", "{}")
    assert not [p for p in folder.iterdir() if p.name.startswith(".tmp-")]


@pytest.mark.unit
def test_reserved_windows_name_gets_prefix(tmp_path):
    fetcher = FakeFetcher(histories={"CON.DE": yahoo_history(tz="Europe/Berlin")})
    store = make_store(tmp_path, fetcher)
    store.prices("con.de")
    assert (tmp_path / "market" / "t_CON.DE" / "prices.csv").is_file()
    assert store.tickers() == ["CON.DE"]


@pytest.mark.unit
def test_concurrent_reads_fetch_once(tmp_path):
    gate = threading.Event()

    class Slow(FakeFetcher):
        def history(self, symbol):
            gate.wait(2)
            return super().history(symbol)

    fetcher = Slow(histories={"AAA": yahoo_history()})
    store = make_store(tmp_path, fetcher)
    threads = [threading.Thread(target=store.prices, args=("AAA",)) for _ in range(4)]
    for t in threads:
        t.start()
    gate.set()
    for t in threads:
        t.join(5)
    assert fetcher.calls[("history", "AAA")] == 1


# ------------------------------------------------------------------ other parts


@pytest.mark.unit
def test_every_part_round_trips_through_disk(tmp_path):
    earnings = pd.DataFrame(
        {"EPS Estimate": [1.0, 1.1, 1.2], "Reported EPS": [1.05, 1.0, np.nan],
         "Surprise(%)": [5.0, -9.09, np.nan]},
        index=pd.DatetimeIndex(["2026-01-28 16:00", "2025-10-29 16:00", "2026-04-29 16:00"])
        .tz_localize("America/New_York"),
    )
    fund = {
        "sector_weightings": {"technology": 0.3, "energy": np.float64(0.05)},
        "asset_classes": {"stockPosition": 0.99, "cashPosition": 0.01},
        "top_holdings": pd.DataFrame({"Name": ["Nvidia", "Apple"], "Holding Percent": [0.07, 0.06]},
                                     index=pd.Index(["NVDA", "AAPL"], name="Symbol")),
        "expense_ratio": 0.0009,
        "overview": {"categoryName": "Large Blend", "family": "X"},
    }
    fetcher = FakeFetcher(
        histories={"AAA": yahoo_history()},
        infos={"AAA": {"quoteType": "EQUITY", "longName": "Alpha Inc", "currency": "USD",
                       "marketCap": 1e9, "ratio": float("nan"), "officers": [{"age": None}]}},
        statements={"AAA": {"income_annual": statement_frame(),
                            "balance_quarterly": statement_frame()}},
        calendars={"AAA": {"Earnings Date": [date(2026, 1, 28), date(2026, 1, 30)],
                           "Ex-Dividend Date": date(2025, 11, 20), "Dividend Date": date(2025, 12, 1),
                           "Earnings Average": 1.2}},
        earnings={"AAA": earnings},
        funds={"AAA": fund},
    )
    store = make_store(tmp_path, fetcher)

    info = store.info("AAA")
    assert info["longName"] == "Alpha Inc" and info["ratio"] is None
    assert store.info("AAA", offline=True) == info

    st = store.statements("AAA")
    assert isinstance(st, Statements) and not st.is_empty()
    income = st.income_annual
    assert list(income.columns) == [pd.Timestamp("2024-12-31"), pd.Timestamp("2023-12-31")]
    assert income.loc["Net Income", pd.Timestamp("2024-12-31")] == 12.0
    assert income.dtypes.eq(float).all()
    assert st.cashflow_quarterly.empty
    again = store.statements("AAA", offline=True)
    for key in STATEMENT_KEYS:
        pd.testing.assert_frame_equal(st.get(key), again.get(key), check_index_type=False)
    first_line = (tmp_path / "market" / "t_AAA" / "income_annual.csv").read_text().splitlines()[0]
    assert first_line == "item,2024-12-31,2023-12-31"

    cal = store.calendar("AAA")
    assert cal["earnings_dates"] == ["2026-01-28", "2026-01-30"]
    assert cal["ex_dividend_date"] == "2025-11-20" and cal["dividend_date"] == "2025-12-01"
    assert store.calendar("AAA", offline=True) == cal

    ear = store.earnings("AAA")
    assert list(ear.columns) == ["eps_estimate", "eps_reported", "surprise_pct"]
    assert [d.strftime("%Y-%m-%d") for d in ear.index] == ["2025-10-29", "2026-01-28", "2026-04-29"]
    assert ear.loc["2025-10-29", "surprise_pct"] == pytest.approx(-0.0909)
    pd.testing.assert_frame_equal(ear, store.earnings("AAA", offline=True))

    fd = store.fund("AAA")
    assert fd["top_holdings"][0] == {"symbol": "NVDA", "name": "Nvidia", "weight": 0.07}
    assert fd["expense_ratio"] == 0.0009 and fd["sector_weightings"]["energy"] == 0.05
    assert store.fund("AAA", offline=True) == fd

    meta = json.loads((tmp_path / "market" / "t_AAA" / "meta.json").read_text())
    assert set(meta["fetched_at"]) == {"info", "statements", "calendar", "earnings", "fund"}
    assert meta["name"] == "Alpha Inc" and meta["kind"] == "stock" and meta["currency"] == "USD"


@pytest.mark.unit
def test_empty_part_of_unknown_symbol_leaves_no_folder(tmp_path):
    fetcher = FakeFetcher()
    store = make_store(tmp_path, fetcher)
    assert store.statements("ZZZZQQ").is_empty()
    assert store.earnings("ZZZZQQ").empty and store.fund("ZZZZQQ") == {}
    assert store.calendar("ZZZZQQ") == {}
    assert not (tmp_path / "market" / "t_ZZZZQQ").exists()
    assert store.tickers() == [] and store.status() == []
    with pytest.raises(DataNotCached, match="bilanci"):
        store.statements("ZZZZQQ", offline=True)


@pytest.mark.unit
def test_empty_parts_are_stored_once(tmp_path):
    fetcher = FakeFetcher(infos={"SPY": {"quoteType": "ETF"}})
    store = make_store(tmp_path, fetcher)
    store.info("SPY")
    assert store.statements("SPY").is_empty()
    assert store.statements("SPY").is_empty()
    assert store.earnings("SPY").empty and store.fund("SPY") == {} and store.calendar("SPY") == {}
    assert fetcher.calls[("statements", "SPY")] == 1


# ------------------------------------------------------------------ identity


@pytest.mark.unit
def test_kind_currency_and_price_scale(tmp_path):
    infos = {
        "LLOY.L": {"quoteType": "EQUITY", "currency": "GBp", "longName": "Lloyds"},
        "SPY": {"quoteType": "ETF", "currency": "USD"},
        "VFIAX": {"quoteType": "MUTUALFUND", "currency": "USD"},
        "NPN.JO": {"quoteType": "EQUITY", "currency": "ZAc"},
        "TEVA.TA": {"quoteType": "EQUITY", "currency": "ILA"},
        "ENI.MI": {"quoteType": "EQUITY", "currency": "EUR"},
    }
    store = make_store(tmp_path, FakeFetcher(infos=infos))
    assert store.currency("LLOY.L") == "GBP" and store.price_scale("LLOY.L") == 0.01
    assert store.name("LLOY.L") == "Lloyds"
    assert store.currency("NPN.JO") == "ZAR" and store.price_scale("NPN.JO") == 0.01
    assert store.currency("TEVA.TA") == "ILS" and store.price_scale("TEVA.TA") == 0.01
    assert store.currency("ENI.MI") == "EUR" and store.price_scale("ENI.MI") == 1.0
    assert store.kind("SPY") == "etf" and store.kind("VFIAX") == "fund"
    assert store.kind("LLOY.L") == "stock"
    # No information from Yahoo: fall back to the symbol shape.
    assert store.kind("BTC-USD") == "crypto"
    assert store.kind("EURUSD=X") == "fx" and store.currency("EURUSD=X") == "USD"
    assert store.kind("^GSPC") == "index" and store.kind("GC=F") == "future"
    assert store.kind("BRK-B") == "stock"
    assert store.currency("NOPE") == "USD" and store.name("NOPE") == "NOPE"


# ------------------------------------------------------------------ FX


def fx_history(values, start="2024-01-02"):
    idx = pd.date_range(start, periods=len(values), freq="B", tz="Europe/London")
    frame = yahoo_history(index=idx)
    frame["Close"] = values
    frame["Adj Close"] = values
    return frame


@pytest.mark.unit
def test_fx_direct_inverse_and_triangulated(tmp_path):
    fetcher = FakeFetcher(histories={
        "EURUSD=X": fx_history([1.10, 1.12, 1.08]),
        "GBPUSD=X": fx_history([1.25, 1.30, 1.20]),
        "USDCHF=X": fx_history([0.90, 0.80, 1.00]),
    })
    store = make_store(tmp_path, fetcher)
    direct = store.fx("eur", "usd")
    assert direct.tolist() == pytest.approx([1.10, 1.12, 1.08]) and direct.name == "EURUSD"
    inverse = store.fx("USD", "EUR")
    assert inverse.tolist() == pytest.approx([1 / 1.10, 1 / 1.12, 1 / 1.08])
    tri = store.fx("GBP", "CHF")
    assert tri.tolist() == pytest.approx([1.25 * 0.90, 1.30 * 0.80, 1.20 * 1.00])
    with pytest.raises(ValueError):
        store.fx("EUR", "EUR")
    with pytest.raises(NoMarketDataError):
        store.fx("JPY", "SEK")
    # The missing direct pair is not probed again on the next call.
    before = fetcher.calls[("history", "USDEUR=X")]
    store.fx("USD", "EUR")
    assert fetcher.calls[("history", "USDEUR=X")] == before
    with pytest.raises(DataNotCached):
        make_store(tmp_path / "other", FakeFetcher()).fx("EUR", "USD", offline=True)


# ------------------------------------------------------------------ matrix


@pytest.mark.unit
def test_matrix_alignment_ffill_and_common_trim(tmp_path):
    days = pd.bdate_range("2024-01-01", periods=10)
    a_idx = days.delete([3, 5, 6, 7]).tz_localize("America/New_York")  # gap of 3 rows
    b_idx = days[2:].tz_localize("Europe/Rome")                         # starts later
    a = yahoo_history(index=a_idx, base=10.0)
    a.loc[a.index[1], "Dividends"] = 0.5
    store = make_store(tmp_path, FakeFetcher(histories={"AAA": a, "BBB": yahoo_history(index=b_idx)}))

    full = store.matrix(["AAA", "BBB"], field="close", dropna="none", ffill_limit=1)
    assert list(full.columns) == ["AAA", "BBB"] and full.index.equals(days)
    assert np.isnan(full.loc[days[0], "BBB"])
    assert full.loc[days[3], "AAA"] == full.loc[days[2], "AAA"]   # filled once
    assert np.isnan(full.loc[days[6], "AAA"])                       # beyond the limit

    common = store.matrix(["AAA", "BBB"], field="close", ffill_limit=1)
    assert common.index[0] == days[2]
    assert days[6] not in common.index and days[5] in common.index
    assert not common.isna().any().any()

    wide = store.matrix(["AAA", "BBB"], field="close", ffill_limit=5)
    assert list(wide.index) == list(days[2:])
    sliced = store.matrix(["AAA", "BBB"], field="close", start=days[4], end=days[8])
    assert list(sliced.index) == list(days[4:9])

    div = store.matrix(["AAA", "BBB"], field="dividend", dropna="none")
    assert div.loc[days[1], "AAA"] == 0.5 and div.loc[days[3], "AAA"] == 0.0
    assert np.isnan(div.loc[days[0], "BBB"])                        # before BBB existed
    vol = store.matrix(["AAA", "BBB"], field="volume")
    assert vol.loc[days[6], "AAA"] == 0.0 and vol.index[0] == days[2]
    with pytest.raises(ValueError):
        store.matrix(["AAA"], field="price")


@pytest.mark.unit
def test_matrix_currency_conversion_to_eur(tmp_path):
    days = pd.bdate_range("2024-01-01", periods=4)
    lloy = yahoo_history(index=days.tz_localize("Europe/London"), base=50.0)   # pence
    lloy.loc[lloy.index[2], "Dividends"] = 2.0
    spy = yahoo_history(index=days.tz_localize("America/New_York"), base=400.0)
    gbpeur = fx_history([1.15, 1.16, 1.17], start="2024-01-02")   # starts one day later
    eurusd = fx_history([1.10, 1.10, 1.25, 1.00], start="2024-01-01")
    fetcher = FakeFetcher(
        histories={"LLOY.L": lloy, "SPY": spy, "GBPEUR=X": gbpeur, "EURUSD=X": eurusd},
        infos={"LLOY.L": {"quoteType": "EQUITY", "currency": "GBp"},
               "SPY": {"quoteType": "ETF", "currency": "USD"}},
    )
    store = make_store(tmp_path, fetcher)
    native = store.matrix(["LLOY.L", "SPY"], field="close", dropna="none")
    assert native.loc[days[0], "LLOY.L"] == pytest.approx(0.50)     # pence to pounds

    eur = store.matrix(["LLOY.L", "SPY"], field="close", currency="EUR")
    assert eur.index[0] == days[1]                                   # FX starts later
    assert eur.loc[days[1], "LLOY.L"] == pytest.approx(0.51 * 1.15)
    assert eur.loc[days[2], "SPY"] == pytest.approx(402.0 / 1.25)
    div = store.matrix(["LLOY.L"], field="dividend", currency="EUR")
    assert div.loc[days[2], "LLOY.L"] == pytest.approx(0.02 * 1.16)
    vol = store.matrix(["LLOY.L"], field="volume", currency="EUR")
    assert vol.loc[days[0], "LLOY.L"] == 100.0                       # never converted


@pytest.mark.unit
def test_matrix_currency_with_ffill_disabled(tmp_path):
    days = pd.bdate_range("2024-01-01", periods=4)
    spy = yahoo_history(index=days.tz_localize("America/New_York"), base=400.0)
    eurusd = fx_history([1.10, 1.25, 1.00], start="2024-01-01")
    eurusd = eurusd.drop(eurusd.index[1])                         # FX gap on day 1
    fetcher = FakeFetcher(histories={"SPY": spy, "EURUSD=X": eurusd},
                          infos={"SPY": {"quoteType": "ETF", "currency": "USD"}})
    eur = make_store(tmp_path, fetcher).matrix(["SPY"], field="close", currency="EUR",
                                               ffill_limit=0, dropna="none")
    assert eur.loc[days[0], "SPY"] == pytest.approx(400.0 / 1.10)  # USD divided by EURUSD
    assert np.isnan(eur.loc[days[1], "SPY"])                       # no fill when disabled
    assert np.isnan(eur.loc[days[3], "SPY"])                       # FX ended on day 2


@pytest.mark.unit
def test_fx_missing_pair_is_used_once_downloaded(tmp_path):
    fetcher = FakeFetcher(histories={"EURUSD=X": fx_history([1.10, 1.12, 1.08])})
    store = make_store(tmp_path, fetcher)
    assert store.fx("USD", "EUR").tolist() == pytest.approx([1 / 1.10, 1 / 1.12, 1 / 1.08])
    # The direct pair appears later (for example through download()).
    fetcher.histories["USDEUR=X"] = fx_history([0.5, 0.5, 0.5])
    store.download(["USDEUR=X"], what=("prices",))
    assert store.fx("USD", "EUR").tolist() == pytest.approx([0.5, 0.5, 0.5])


@pytest.mark.unit
def test_concurrent_download_and_reads_fetch_each_part_once(tmp_path):
    names = [f"T{i}" for i in range(8)]

    class Slow(FakeFetcher):
        def info(self, symbol):
            threading.Event().wait(0.01)
            return super().info(symbol)

    fetcher = Slow(histories={n: yahoo_history(n=3) for n in names},
                   infos={n: {"quoteType": "EQUITY", "currency": "USD"} for n in names})
    store = make_store(tmp_path, fetcher)
    readers = [threading.Thread(target=store.info, args=(n,)) for n in names]
    for t in readers:
        t.start()
    results = store.download(names, what=("prices", "info"), workers=8)
    for t in readers:
        t.join(5)
    assert all(r.ok for r in results)
    assert all(fetcher.calls[("info", n)] == 1 for n in names)
    folders = list((tmp_path / "market").iterdir())
    assert not [p for f in folders for p in f.iterdir() if p.name.startswith(".tmp-")]


@pytest.mark.unit
def test_coverage(tmp_path):
    store = make_store(tmp_path, FakeFetcher(histories={"AAA": yahoo_history(n=5)}))
    store.prices("AAA")
    assert store.coverage(["aaa", "BBB"]) == {"AAA": ("2024-01-02", "2024-01-08", 5)}


# ------------------------------------------------------------------ download


@pytest.mark.unit
def test_download_bad_ticker_progress_and_kinds(tmp_path):
    fetcher = FakeFetcher(
        histories={"AAA": yahoo_history(), "SPY": yahoo_history(), "CCC": yahoo_history()},
        infos={"AAA": {"quoteType": "EQUITY", "longName": "Alpha"}, "SPY": {"quoteType": "ETF"},
               "CCC": {"quoteType": "EQUITY"}},
        statements={"AAA": {"income_annual": statement_frame()}},
        funds={"SPY": {"expense_ratio": 0.0009}},
    )
    fetcher.batch_skip.add("CCC")
    store = make_store(tmp_path, fetcher)
    seen = []
    results = store.download(
        ["AAA", "spy", "ZZZZQQ", "bad ticker!", "CCC", "aaa"],
        what=("prices", "info", "statements", "fund"),
        on_progress=lambda done, total, r: seen.append((done, total, r.ticker)),
    )
    assert [r.ticker for r in results] == ["AAA", "SPY", "ZZZZQQ", "bad ticker!", "CCC"]
    assert [s[0] for s in seen] == [1, 2, 3, 4, 5] and {s[1] for s in seen} == {5}
    assert sorted(s[2] for s in seen) == sorted(r.ticker for r in results)
    by = {r.ticker: r for r in results}
    assert all(isinstance(r, DownloadResult) for r in results)

    aaa = by["AAA"]
    assert aaa.ok and aaa.parts == {"prices": "fetched", "info": "fetched",
                                    "statements": "fetched", "fund": "empty"}
    assert aaa.rows == 10 and aaa.first_date == "2024-01-02" and aaa.last_date == "2024-01-15"
    assert by["SPY"].ok and by["SPY"].parts["statements"] == "empty"
    assert by["SPY"].parts["fund"] == "fetched"
    assert fetcher.calls[("statements", "SPY")] == 0 and fetcher.calls[("fund", "AAA")] == 0
    assert fetcher.calls[("history", "AAA")] == 0                    # came from the batch
    assert fetcher.calls[("history", "CCC")] == 1 and by["CCC"].ok   # per-ticker fallback
    bad = by["ZZZZQQ"]
    assert not bad.ok and bad.parts["prices"].startswith("error:") and bad.error
    assert fetcher.calls[("info", "ZZZZQQ")] == 0                    # rest skipped
    assert not by["bad ticker!"].ok and "Ticker non valido" in by["bad ticker!"].error
    assert fetcher.batches == [["AAA", "SPY", "ZZZZQQ", "CCC"]]

    again = store.download(["AAA", "SPY"], what=("prices", "info", "statements"))
    assert all(set(r.parts.values()) <= {"fresh", "empty"} for r in again)
    assert len(fetcher.batches) == 1


@pytest.mark.unit
def test_download_batches_of_forty(tmp_path):
    names = [f"T{i:02d}" for i in range(45)]
    fetcher = FakeFetcher(histories={n: yahoo_history(n=3) for n in names})
    store = make_store(tmp_path, fetcher)
    results = store.download(names, what=("prices",), workers=3)
    assert [len(b) for b in fetcher.batches] == [40, 5]
    assert all(r.ok and r.parts == {"prices": "fetched"} for r in results)
    assert sum(fetcher.calls.values()) == 0
    with pytest.raises(ValueError):
        store.download(names, what=("prices", "gossip"))


@pytest.mark.unit
def test_download_survives_a_failing_batch(tmp_path):
    class Broken(FakeFetcher):
        def history_many(self, symbols):
            raise RuntimeError("batch endpoint down")

    fetcher = Broken(histories={"AAA": yahoo_history()})
    [result] = make_store(tmp_path, fetcher).download(["AAA"], what=("prices",))
    assert result.ok and fetcher.calls[("history", "AAA")] == 1


# ------------------------------------------------------------------ inventory


@pytest.mark.unit
def test_status_tickers_and_delete(tmp_path):
    fetcher = FakeFetcher(
        histories={"AAA": yahoo_history(), "LLOY.L": yahoo_history()},
        infos={"AAA": {"quoteType": "EQUITY", "longName": "Alpha", "currency": "USD"},
               "LLOY.L": {"quoteType": "EQUITY", "currency": "GBp"}},
        statements={"AAA": {"income_annual": statement_frame()}},
    )
    clock = Clock()
    store = make_store(tmp_path, fetcher, clock)
    store.download(["AAA", "LLOY.L"])
    fetcher.fail.add("LLOY.L")
    clock.advance(100)
    store.prices("LLOY.L")
    calls_before = sum(fetcher.calls.values())

    rows = {r["ticker"]: r for r in store.status()}
    assert sum(fetcher.calls.values()) == calls_before               # disk only
    assert set(rows) == {"AAA", "LLOY.L"} and store.tickers() == ["AAA", "LLOY.L"]
    a = rows["AAA"]
    assert a["name"] == "Alpha" and a["kind"] == "stock" and a["currency"] == "USD"
    assert a["rows"] == 10 and a["first_date"] == "2024-01-02" and a["has_statements"]
    assert a["prices_fetched_at"] and a["info_fetched_at"] and a["statements_fetched_at"]
    assert a["error"] == ""
    assert rows["LLOY.L"]["currency"] == "GBP" and not rows["LLOY.L"]["has_statements"]
    assert rows["LLOY.L"]["error"].startswith("prices: ")
    [missing] = store.status(["nope"])
    assert missing["ticker"] == "NOPE" and missing["rows"] == 0 and missing["error"]
    expected_keys = {"ticker", "name", "kind", "currency", "rows", "first_date", "last_date",
                     "prices_fetched_at", "info_fetched_at", "statements_fetched_at",
                     "has_statements", "error"}
    assert set(a) == expected_keys

    store.delete("aaa")
    assert not (tmp_path / "market" / "t_AAA").exists()
    assert store.tickers() == ["LLOY.L"]
    store.delete("AAA")  # deleting twice is harmless
    assert MarketStore(tmp_path / "empty", fetcher=fetcher).tickers() == []
