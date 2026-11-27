"""EtoroFetcher: eToro prices with a Yahoo fallback; no network, no keys, no orders."""

from __future__ import annotations

import json

import pandas as pd
import pytest

from tradingagents.broker.etoro import EtoroConfig
from tradingagents.market import etoro_fetcher as ef
from tradingagents.market.store import MarketStore, YFinanceFetcher


class FakeYahoo:
    """Records what is delegated to Yahoo."""

    def __init__(self):
        self.calls: list[tuple[str, object]] = []

    def history(self, symbol):
        self.calls.append(("history", symbol))
        return pd.DataFrame({"Close": [10.0, 11.0]},
                            index=pd.to_datetime(["2020-01-02", "2020-01-03"]))

    def history_many(self, symbols):
        self.calls.append(("history_many", tuple(symbols)))
        return {s: self.history(s) for s in symbols}

    def info(self, symbol):
        self.calls.append(("info", symbol))
        return {"shortName": "from yahoo"}

    def statements(self, symbol):
        return {}

    def calendar(self, symbol):
        return {}

    def earnings(self, symbol):
        return pd.DataFrame()

    def fund(self, symbol):
        return {}


def _candles(n=3):
    return {"interval": "OneDay", "candles": [{"instrumentId": 3000, "candles": [
        {"instrumentID": 3000, "fromDate": f"2026-11-{20 + i}T00:00:00Z", "open": 100.0 + i,
         "high": 102.0 + i, "low": 99.0 + i, "close": 101.0 + i, "volume": None if i == 0 else 500.0}
        for i in range(n)]}]}


class FakeTransport:
    """eToro stand-in: SPY (3000) exists, everything else is unknown."""

    def __init__(self, *, status_candles=200, rates=None):
        self.requests: list[tuple[str, dict]] = []
        self.status_candles = status_candles
        self.rates = rates

    def __call__(self, method, url, headers, query, json_body, timeout):
        self.requests.append((url, dict(headers)))
        assert method == "GET" and json_body is None
        if url.endswith("/api/v2/market-data/instruments"):
            sym = (query or {}).get("symbols", "")
            if sym.upper() == "SPY":
                body = {"results": [{"instrumentId": 3000, "symbol": "SPY", "type": "ETF"}]}
                return 200, {}, json.dumps(body)
            if sym.upper() == "BTC":
                body = {"results": [{"instrumentId": 100000, "symbol": "BTC", "type": "Crypto"}]}
                return 200, {}, json.dumps(body)
            return 404, {}, "{}"
        if "/history/candles/" in url:
            if self.status_candles != 200:
                return self.status_candles, {}, "{}"
            return 200, {}, json.dumps(_candles())
        if url.endswith("/api/v2/market-data/rates"):
            if self.rates is None:
                return 404, {}, "{}"
            return 200, {}, json.dumps({"results": self.rates})
        raise AssertionError(url)


@pytest.fixture
def config():
    return EtoroConfig(api_key="k" * 12, user_key="u" * 12, environment="demo")


def _fetcher(config, transport, yahoo=None):
    return ef.EtoroFetcher(config, fallback=yahoo or FakeYahoo(), transport=transport)


def test_history_comes_from_etoro_daily_candles(config):
    t = FakeTransport()
    yahoo = FakeYahoo()
    frame = _fetcher(config, t, yahoo).history("SPY")
    assert list(frame.columns) == ["Open", "High", "Low", "Close", "Volume"]
    assert len(frame) == 3
    assert frame["Close"].iloc[-1] == 103.0
    assert frame.index.is_monotonic_increasing and frame.index.tz is None
    assert not yahoo.calls


def test_candle_request_asks_for_1000_daily_candles_oldest_first(config):
    t = FakeTransport()
    _fetcher(config, t).history("SPY")
    candle_url = next(u for u, _ in t.requests if "/history/candles/" in u)
    assert candle_url.endswith("/instruments/3000/history/candles/asc/OneDay/1000")


def test_unknown_symbol_falls_back_to_yahoo(config):
    yahoo = FakeYahoo()
    frame = _fetcher(config, FakeTransport(), yahoo).history("^GSPC")
    assert ("history", "^GSPC") in yahoo.calls
    assert len(frame) == 2


def test_candle_error_falls_back_to_yahoo_and_is_recorded(config):
    yahoo = FakeYahoo()
    fetcher = _fetcher(config, FakeTransport(status_candles=500), yahoo)
    fetcher.history("SPY")
    assert ("history", "SPY") in yahoo.calls
    assert fetcher.sources["SPY"] == "yahoo"


def test_source_is_recorded_per_symbol(config):
    fetcher = _fetcher(config, FakeTransport())
    fetcher.history("SPY")
    fetcher.history("^GSPC")
    assert fetcher.sources == {"SPY": "etoro", "^GSPC": "yahoo"}


def test_crypto_yahoo_symbol_maps_to_etoro_base_symbol(config):
    t = FakeTransport()
    fetcher = _fetcher(config, t)
    fetcher.history("BTC-USD")
    assert fetcher.sources["BTC-USD"] == "etoro"
    assert any("/instruments/100000/history/candles/" in u for u, _ in t.requests)


def test_instrument_id_is_cached(config):
    t = FakeTransport()
    fetcher = _fetcher(config, t)
    fetcher.history("SPY")
    fetcher.history("SPY")
    lookups = [u for u, _ in t.requests if u.endswith("/api/v2/market-data/instruments")]
    assert len(lookups) == 1


def test_history_many_uses_etoro_then_yahoo_for_the_rest(config):
    yahoo = FakeYahoo()
    out = _fetcher(config, FakeTransport(), yahoo).history_many(["SPY", "^GSPC"])
    assert set(out) == {"SPY", "^GSPC"}
    assert ("history_many", ("^GSPC",)) in yahoo.calls


def test_non_price_parts_are_delegated_to_yahoo(config):
    yahoo = FakeYahoo()
    assert _fetcher(config, FakeTransport(), yahoo).info("SPY") == {"shortName": "from yahoo"}
    assert ("info", "SPY") in yahoo.calls


def test_keys_are_sent_as_headers_and_never_appear_in_repr(config):
    t = FakeTransport()
    fetcher = _fetcher(config, t)
    fetcher.history("SPY")
    headers = t.requests[0][1]
    assert headers["x-api-key"] == "k" * 12 and headers["x-user-key"] == "u" * 12
    assert headers["x-request-id"]
    assert "kkkk" not in repr(fetcher) and "uuuu" not in repr(fetcher)


def test_quote_returns_realtime_bid_ask(config):
    rates = [{"instrumentId": 3000, "bid": 729.87, "ask": 729.93,
              "date": "2026-11-27T09:52:29.713", "quoteType": "realtime"}]
    q = _fetcher(config, FakeTransport(rates=rates)).quote("SPY")
    assert q == {"symbol": "SPY", "bid": 729.87, "ask": 729.93, "mid": pytest.approx(729.90),
                 "time": "2026-11-27T09:52:29.713", "kind": "realtime"}


def test_quote_of_unknown_symbol_is_none(config):
    assert _fetcher(config, FakeTransport()).quote("ZZZZ") is None


def test_default_fetcher_is_yahoo_unless_asked():
    assert isinstance(ef.default_fetcher({}), YFinanceFetcher)
    assert isinstance(ef.default_fetcher({"TRADINGAGENTS_PRICE_SOURCE": "yahoo"}), YFinanceFetcher)


def test_default_fetcher_etoro_without_keys_falls_back_to_yahoo():
    assert isinstance(ef.default_fetcher({"TRADINGAGENTS_PRICE_SOURCE": "etoro"}), YFinanceFetcher)


def test_default_fetcher_etoro_with_keys():
    env = {"TRADINGAGENTS_PRICE_SOURCE": "etoro", "ETORO_API_KEY": "a" * 12,
           "ETORO_USER_KEY": "b" * 12}
    assert isinstance(ef.default_fetcher(env), ef.EtoroFetcher)


def test_store_end_to_end_with_etoro_prices(tmp_path, config):
    store = MarketStore(tmp_path, fetcher=_fetcher(config, FakeTransport()))
    prices = store.prices("SPY", refresh=True)
    assert len(prices) == 3
    assert prices["close"].iloc[-1] == 103.0
    assert (prices["dividend"] == 0).all()
