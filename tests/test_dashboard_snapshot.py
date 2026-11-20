"""The free snapshot: hand-checked figures, fundamentals scaling, checks and the store loader."""

from __future__ import annotations

import math
from datetime import date

import numpy as np
import pandas as pd
import pytest

from tests.dashboard_helpers import FakeFetcher
from tradingagents.dashboard import snapshot as snap
from tradingagents.dataflows.errors import NoMarketDataError
from tradingagents.market.store import DataNotCached, MarketStore

TODAY = date(2026, 10, 30)


def _ohlcv(n=300, start=100.0, drift=0.002, seed=1, noise=0.004):
    """Yahoo-style columns, as the old loader served them."""
    idx = pd.bdate_range(end="2026-10-30", periods=n)
    rng = np.random.default_rng(seed)
    close = start * np.cumprod(1 + drift + rng.normal(0, noise, n))
    return pd.DataFrame({
        "Date": idx, "Open": close * 0.995, "High": close * 1.01, "Low": close * 0.99,
        "Close": close, "Volume": 1_000_000,
    })


def _small():
    """Twenty business days in store layout; a dividend makes adj_close differ from close."""
    idx = pd.DatetimeIndex(pd.bdate_range("2026-10-05", periods=20), name="date")
    close = np.array([100, 101, 102, 101, 103, 104, 103, 105, 106, 104,
                      107, 108, 107, 109, 110, 108, 111, 112, 111, 113], dtype=float)
    adj = close.copy()
    adj[:10] *= 0.98            # a 2% dividend paid on the 11th day
    return pd.DataFrame({
        "open": close - 0.5, "high": close + 1.0, "low": close - 1.5, "close": close,
        "adj_close": adj, "volume": np.arange(1, 21) * 1000.0, "dividend": 0.0, "split": 0.0,
    }, index=idx)


INFO = {
    "longName": "Acme Corp", "sector": "Technology", "industry": "Software", "currency": "USD",
    "quoteType": "EQUITY", "marketCap": 5e9, "trailingPE": 30.0, "forwardPE": 20.0,
    "trailingPegRatio": 1.5, "dividendYield": 1.94, "payoutRatio": 0.4, "beta": 1.1,
    "profitMargins": 0.2, "returnOnEquity": 0.25, "debtToEquity": 54.7, "revenueGrowth": 0.06,
    "targetMeanPrice": 150.0, "numberOfAnalystOpinions": 12, "recommendationKey": "buy",
    "shortPercentOfFloat": 0.01, "longBusinessSummary": "Acme makes things. " * 60,
}


@pytest.mark.unit
def test_small_frame_matches_hand_calculations():
    df = _small()
    close, adj = df["close"].to_numpy(), df["adj_close"].to_numpy()
    s = snap.compute_snapshot("acme", df, {"quoteType": "EQUITY"}, {}, today=TODAY)
    t = s["technicals"]
    assert s["ticker"] == "ACME" and s["kind"] == "stock" and s["name"] == "ACME"
    # Price levels come from the close.
    assert t["price"] == 113.0 and t["prev_close"] == 111.0
    assert t["last_date"] == "2026-10-30" and t["rows"] == 20
    assert t["high_52w"] == 114.0 and t["low_52w"] == 98.5
    assert t["from_high_52w"] == pytest.approx(113 / 114 - 1)
    assert t["range_pos_52w"] == pytest.approx((113 - 98.5) / (114 - 98.5))
    assert t["sma50"] is None and t["sma200"] is None and t["vs_sma50"] is None
    # Returns come from adj_close; one week back from Fri 30 Oct is Fri 23 Oct (row 14).
    assert t["change_1d"] == pytest.approx(113 / 111 - 1)
    assert t["ret_1s"] == pytest.approx(adj[-1] / adj[14] - 1)
    assert t["ret_1m"] is None          # 30 Sep is before the first row
    # Across the dividend the adjusted return is higher than the price change.
    whole = adj[-1] / adj[0] - 1
    assert whole > close[-1] / close[0] - 1
    # Volatility of the last 30 log returns of adj_close (19 here), business-day year.
    logret = np.diff(np.log(adj))
    assert t["vol_30d"] == pytest.approx(np.std(logret, ddof=1) * math.sqrt(252))
    # Drawdown on adj_close.
    peak = np.maximum.accumulate(adj)
    assert t["max_dd_1y"] == pytest.approx((adj / peak - 1).min())
    # RSI (Wilder, seeded with the simple mean of the first 14 moves).
    delta = np.diff(close)
    up, down = np.clip(delta, 0, None), np.clip(-delta, 0, None)
    avg_up, avg_down = up[:14].mean(), down[:14].mean()
    for u, d in zip(up[14:], down[14:], strict=True):
        avg_up += (u - avg_up) / 14
        avg_down += (d - avg_down) / 14
    assert t["rsi14"] == pytest.approx(100 * avg_up / (avg_up + avg_down))
    # ATR (Wilder) on high, low and the previous close.
    high, low = df["high"].to_numpy(), df["low"].to_numpy()
    tr = [high[0] - low[0]] + [max(high[i] - low[i], abs(high[i] - close[i - 1]),
                                   abs(low[i] - close[i - 1])) for i in range(1, 20)]
    atr = float(np.mean(tr[:14]))
    for value in tr[14:]:
        atr += (value - atr) / 14
    assert t["atr14"] == pytest.approx(atr) and t["atr14_pct"] == pytest.approx(atr / 113)
    assert t["volume"] == 20000.0 and t["avg_volume_30d"] == pytest.approx(10500.0)
    assert t["macd_hist"] is None       # needs 26 + 9 rows
    series = s["series"]
    assert series["dates"][0] == "2026-10-05" and series["close"][-1] == 113.0
    assert len(series["dates"]) == len(series["sma50"]) == 20


@pytest.mark.unit
def test_long_frame_averages_and_calendar_returns():
    df = _ohlcv()
    close = df["Close"].to_numpy()
    s = snap.compute_snapshot("acme", df, INFO, {"Earnings Date": [date(2026, 11, 20)]}, today=TODAY)
    t = s["technicals"]
    assert s["as_of"] == "2026-10-30" and s["name"] == "Acme Corp"
    assert t["price"] == pytest.approx(close[-1])
    # Without an adjusted column the returns use the close.
    assert t["change_1d"] == pytest.approx(close[-1] / close[-2] - 1)
    dates = pd.DatetimeIndex(df["Date"])
    one_year_back = np.flatnonzero(dates <= pd.Timestamp("2025-10-30"))[-1]
    assert t["ret_1a"] == pytest.approx(close[-1] / close[one_year_back] - 1)
    assert t["sma200"] == pytest.approx(close[-200:].mean())
    assert t["vs_sma50"] == pytest.approx(close[-1] / close[-50:].mean() - 1)
    window = dates > pd.Timestamp("2025-10-30")
    assert t["high_52w"] == pytest.approx((close[window] * 1.01).max())
    assert 0 <= t["rsi14"] <= 100 and t["macd_hist"] is not None
    assert len(s["series"]["dates"]) == int(window.sum())
    assert s["series"]["sma200"][-1] == pytest.approx(t["sma200"], abs=1e-3)


@pytest.mark.unit
def test_crypto_uses_a_365_day_year_for_volatility():
    idx = pd.date_range(end="2026-10-30", periods=60, freq="D")
    rng = np.random.default_rng(3)
    close = 100 * np.cumprod(1 + rng.normal(0, 0.03, 60))
    df = pd.DataFrame({"close": close, "adj_close": close}, index=idx)
    t = snap.compute_snapshot("BTC-USD", df, {}, {}, today=TODAY)
    logret = np.diff(np.log(close))[-30:]
    assert t["kind"] == "crypto"
    assert t["technicals"]["vol_30d"] == pytest.approx(np.std(logret, ddof=1) * math.sqrt(365))
    assert t["technicals"]["atr14"] is None
    checks = {c["key"]: c for c in t["checks"]}
    assert checks["valuation"]["status"] == "na" and "criptovaluta" in checks["valuation"]["text"]


@pytest.mark.unit
def test_fundamentals_normalise_yfinance_scales_and_both_calendar_layouts():
    yahoo = {"Earnings Date": [date(2026, 11, 20)], "Ex-Dividend Date": date(2026, 11, 24)}
    store = {"earnings_dates": ["2026-11-20"], "ex_dividend_date": "2026-11-24",
             "dividend_date": "2026-12-10", "yahoo": {}}
    for calendar in (yahoo, store):
        f = snap.compute_snapshot("ACME", _ohlcv(), INFO, calendar, today=TODAY)["fundamentals"]
        assert f["name"] == "Acme Corp" and f["is_fund"] is False and f["currency"] == "USD"
        assert f["dividend_yield"] == pytest.approx(0.0194)
        assert f["debt_to_equity"] == pytest.approx(0.547)
        assert f["payout_ratio"] == pytest.approx(0.4)
        assert f["next_earnings"] == "2026-11-20" and f["last_earnings"] is None
        assert f["ex_dividend_date"] == "2026-11-24"
        assert f["summary"].endswith("…") and len(f["summary"]) <= 702
    assert f["dividend_date"] == "2026-12-10"


@pytest.mark.unit
def test_minor_currency_prices_are_scaled_to_the_major_unit():
    df = _small()
    info = dict(INFO, currency="GBp", targetMeanPrice=12000.0)
    s = snap.compute_snapshot("LLOY.L", df, info, {}, today=TODAY, currency="GBP",
                              price_scale=0.01)
    assert s["technicals"]["price"] == pytest.approx(1.13)
    assert s["technicals"]["high_52w"] == pytest.approx(1.14)
    f = s["fundamentals"]
    assert f["currency"] == "GBP" and f["quote_currency"] == "GBp" and f["price_scale"] == 0.01
    assert f["target_mean"] == pytest.approx(120.0)
    # Returns do not depend on the unit.
    plain = snap.compute_snapshot("LLOY.L", df, info, {}, today=TODAY)
    assert s["technicals"]["ret_1s"] == pytest.approx(plain["technicals"]["ret_1s"])


@pytest.mark.unit
def test_earnings_dates_split_past_and_future_and_read_the_timestamp():
    info = dict(INFO, earningsTimestamp=1791894600)  # 2026-10-13 UTC
    f = snap.compute_snapshot("ACME", _ohlcv(), info, {"Earnings Date": [date(2026, 10, 13)]},
                              today=TODAY)["fundamentals"]
    assert f["next_earnings"] is None and f["last_earnings"] == "2026-10-13"


@pytest.mark.unit
def test_funds_use_the_fraction_yield_and_skip_company_checks():
    info = {"longName": "Some ETF", "quoteType": "ETF", "dividendYield": 0.99, "yield": 0.0099,
            "totalAssets": 8e11, "category": "Large Blend"}
    s = snap.compute_snapshot("SPY", _ohlcv(), info, {}, today=TODAY)
    f = s["fundamentals"]
    assert s["kind"] == "etf" and f["is_fund"] is True
    assert f["dividend_yield"] == pytest.approx(0.0099)
    by_key = {c["key"]: c for c in s["checks"]}
    assert by_key["valuation"]["status"] == "na"
    assert "profitability" not in by_key and "debt" not in by_key
    assert by_key["dividend"]["status"] == "ok"


@pytest.mark.unit
def test_checks_follow_the_rules():
    s = snap.compute_snapshot("ACME", _ohlcv(), INFO, {"Earnings Date": [date(2026, 11, 5)]},
                              today=TODAY)
    by_key = {c["key"]: c for c in s["checks"]}
    assert by_key["trend"]["status"] == "ok"
    assert by_key["valuation"]["status"] == "ok" and "P/E atteso 20" in by_key["valuation"]["text"]
    assert by_key["events"]["status"] == "warn" and "tra 6 giorni" in by_key["events"]["text"]
    assert by_key["dividend"]["status"] == "ok" and "1,9%" in by_key["dividend"]["text"]
    assert by_key["analysts"]["label"] == "Analisti" and "12 analisti" in by_key["analysts"]["text"]
    assert "short" not in by_key

    bad_info = dict(INFO, forwardPE=50.0, profitMargins=-0.1, payoutRatio=1.2, revenueGrowth=-0.05,
                    debtToEquity=220.0, shortPercentOfFloat=0.15)
    s = snap.compute_snapshot("ACME", _ohlcv(drift=-0.003), bad_info, {}, today=TODAY)
    by_key = {c["key"]: c for c in s["checks"]}
    assert by_key["trend"]["status"] == "bad"
    assert by_key["valuation"]["status"] == "warn"
    assert by_key["profitability"]["status"] == "bad"
    assert by_key["debt"]["status"] == "warn" and "2,2 volte" in by_key["debt"]["text"]
    assert by_key["growth"]["status"] == "warn"
    assert by_key["dividend"]["status"] == "warn"
    assert by_key["short"]["status"] == "warn"
    assert by_key["drawdown"]["status"] == "warn"


@pytest.mark.unit
def test_short_history_degrades_gracefully():
    s = snap.compute_snapshot("NEW", _ohlcv(n=30), {}, {}, today=TODAY)
    t = s["technicals"]
    assert t["sma200"] is None and t["ret_1a"] is None and t["ret_1s"] is not None
    by_key = {c["key"]: c for c in s["checks"]}
    assert by_key["trend"]["status"] == "na"
    assert len(s["series"]["dates"]) == 30
    assert s["fundamentals"]["name"] == "" and s["name"] == "NEW"
    one = snap.compute_snapshot("ONE", _ohlcv(n=1), {}, {}, today=TODAY)["technicals"]
    assert one["change_1d"] is None and one["prev_close"] is None and one["rsi14"] is None


@pytest.mark.unit
def test_compute_snapshot_rejects_unusable_frames():
    with pytest.raises(ValueError):
        snap.compute_snapshot("X", pd.DataFrame({"Date": [], "Close": []}), {}, {}, today=TODAY)
    with pytest.raises(ValueError):
        snap.compute_snapshot("X", pd.DataFrame({"Open": [1.0]}), {}, {}, today=TODAY)
    with pytest.raises(ValueError):
        snap.compute_snapshot("X", pd.DataFrame({"close": [0.0, -1.0]},
                                                index=pd.bdate_range("2026-01-05", periods=2)),
                              {}, {}, today=TODAY)


@pytest.mark.unit
def test_load_snapshot_reads_the_store(tmp_path):
    fetcher = FakeFetcher()
    store = MarketStore(tmp_path, fetcher=fetcher)
    s = snap.load_snapshot(store, "acme", today=TODAY)
    prices = store.prices("ACME", offline=True)
    assert s["ticker"] == "ACME" and s["name"] == "Acme Industries" and s["kind"] == "stock"
    assert s["technicals"]["price"] == pytest.approx(prices["close"].iloc[-1])
    assert s["technicals"]["change_1d"] == pytest.approx(
        prices["adj_close"].iloc[-1] / prices["adj_close"].iloc[-2] - 1)
    assert s["fundamentals"]["next_earnings"] == "2026-11-19"
    assert s["fundamentals"]["currency"] == "USD"
    # Offline reads only the disk and makes no new request.
    before = sum(fetcher.calls.values())
    again = snap.load_snapshot(store, "ACME", today=TODAY, offline=True)
    assert again["technicals"] == s["technicals"] and sum(fetcher.calls.values()) == before
    with pytest.raises(DataNotCached):
        snap.load_snapshot(store, "MSFT", today=TODAY, offline=True)
    with pytest.raises(NoMarketDataError):
        snap.load_snapshot(store, "ZZZZ", today=TODAY)
    with pytest.raises(ValueError):
        snap.load_snapshot(store, "bad ticker!", today=TODAY)


@pytest.mark.unit
def test_load_snapshot_handles_funds_crypto_pence_and_missing_info(tmp_path):
    fetcher = FakeFetcher()
    store = MarketStore(tmp_path, fetcher=fetcher)
    etf = snap.load_snapshot(store, "SPY", today=TODAY)
    assert etf["kind"] == "etf" and etf["fundamentals"]["is_fund"] is True
    btc = snap.load_snapshot(store, "BTC-USD", today=TODAY)
    assert btc["kind"] == "crypto" and fetcher.calls[("calendar", "BTC-USD")] == 0
    lloy = snap.load_snapshot(store, "LLOY.L", today=TODAY)
    raw = store.prices("LLOY.L", offline=True)["close"].iloc[-1]
    assert lloy["fundamentals"]["currency"] == "GBP"
    assert lloy["technicals"]["price"] == pytest.approx(raw * 0.01)

    fetcher.overrides["NOINFO"] = {"info": {}}
    bare = snap.load_snapshot(store, "NOINFO", today=TODAY)
    assert bare["name"] == "NOINFO" and bare["fundamentals"]["name"] == ""
    assert bare["technicals"]["price"] > 0


@pytest.mark.unit
def test_rsi_alias_is_the_toolkit_rsi():
    from tradingagents.quant import indicators

    assert snap.rsi is indicators.rsi


@pytest.mark.unit
def test_earnings_today_and_tomorrow_read_naturally():
    today = snap.compute_snapshot("ACME", _ohlcv(), INFO, {"Earnings Date": [TODAY]},
                                  today=TODAY)
    events = {c["key"]: c for c in today["checks"]}["events"]
    assert events["status"] == "warn" and "oggi" in events["text"] and "tra 0 giorni" not in events["text"]
    tomorrow = snap.compute_snapshot("ACME", _ohlcv(), INFO, {"Earnings Date": [date(2026, 10, 31)]},
                                     today=TODAY)
    events = {c["key"]: c for c in tomorrow["checks"]}["events"]
    assert "domani" in events["text"] and "tra 1 giorni" not in events["text"]
