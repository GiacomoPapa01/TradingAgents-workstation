"""Prices from the eToro public API, with Yahoo Finance as the fallback.

Read-only: only market-data endpoints are called, never an order.  eToro gives
OHLCV candles (at most 1000 per request: about four years of daily bars) and
real-time bid/ask.  It has no dividends, no adjusted closes and no
fundamentals, so everything but the daily price history is delegated to Yahoo,
and a symbol eToro does not list (or any eToro error) falls back to Yahoo too.

Choose it with ``TRADINGAGENTS_PRICE_SOURCE=etoro`` (needs ETORO_API_KEY and
ETORO_USER_KEY); the default stays Yahoo.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import pandas as pd

from tradingagents.broker.etoro import EtoroConfig, requests_transport
from tradingagents.market.store import Fetcher, YFinanceFetcher

log = logging.getLogger(__name__)

PRICE_SOURCE_VAR = "TRADINGAGENTS_PRICE_SOURCE"
_CRYPTO_RE = re.compile(r"^(?P<base>[A-Z0-9]+)-(USD|USDT|USDC|EUR|GBP)$")
_CANDLE_PATH = "/api/v1/market-data/instruments/{id}/history/candles/asc/OneDay/1000"
_MAX_RETRIES = 2

Transport = Callable[[str, str, dict, "dict | None", "dict | None", float], "tuple[int, dict, str]"]


def _etoro_symbol(symbol: str) -> str:
    """Yahoo symbol -> eToro symbol (crypto pairs lose their quote currency)."""
    text = symbol.strip().upper()
    match = _CRYPTO_RE.match(text)
    return match.group("base") if match else text


class EtoroFetcher:
    """Daily prices from eToro; every other part, and every failure, from Yahoo."""

    def __init__(self, config: EtoroConfig, *, fallback: Fetcher | None = None,
                 transport: Transport | None = None):
        self._config = config
        self._fallback: Fetcher = fallback if fallback is not None else YFinanceFetcher()
        self._transport: Transport = transport or requests_transport
        self._ids: dict[str, int | None] = {}
        self._lock = threading.Lock()
        #: where each symbol's last history came from ("etoro" or "yahoo")
        self.sources: dict[str, str] = {}

    def __repr__(self) -> str:  # never show the keys
        return f"EtoroFetcher(environment={self._config.environment!r})"

    # ------------------------------------------------------------------ http

    def _get(self, path: str, query: dict | None = None) -> tuple[int, Any]:
        headers = {"x-api-key": self._config.api_key, "x-user-key": self._config.user_key,
                   "x-request-id": str(uuid.uuid4()), "accept": "application/json"}
        url = self._config.base_url + path
        status, text = 0, ""
        for attempt in range(_MAX_RETRIES + 1):
            try:
                status, _, text = self._transport("GET", url, headers, query, None,
                                                  self._config.timeout)
            except (TimeoutError, ConnectionError):
                return 0, None
            if status != 429 or attempt == _MAX_RETRIES:
                break
            time.sleep(2.0 * (attempt + 1))
        try:
            return status, json.loads(text) if text else None
        except ValueError:
            return status, None

    # ------------------------------------------------------------ instruments

    def instrument_id(self, symbol: str) -> int | None:
        """eToro instrument id of a Yahoo-style symbol, or None when not listed."""
        wanted = _etoro_symbol(symbol)
        with self._lock:
            if wanted in self._ids:
                return self._ids[wanted]
        status, body = self._get("/api/v2/market-data/instruments", {"symbols": wanted})
        found: int | None = None
        if status == 200 and isinstance(body, dict):
            for item in body.get("results") or []:
                if str(item.get("symbol", "")).upper() == wanted and item.get("instrumentId"):
                    found = int(item["instrumentId"])
                    break
        if status in (200, 404):  # a transient failure is not cached
            with self._lock:
                self._ids[wanted] = found
        return found

    # ---------------------------------------------------------------- prices

    def _etoro_history(self, symbol: str) -> pd.DataFrame:
        instrument = self.instrument_id(symbol)
        if instrument is None:
            return pd.DataFrame()
        status, body = self._get(_CANDLE_PATH.format(id=instrument))
        if status != 200 or not isinstance(body, dict):
            return pd.DataFrame()
        rows: list[dict] = []
        for group in body.get("candles") or []:
            for c in group.get("candles") or []:
                if c.get("close") is None or c.get("fromDate") is None:
                    continue
                rows.append({"date": c["fromDate"], "Open": c.get("open"), "High": c.get("high"),
                             "Low": c.get("low"), "Close": c["close"], "Volume": c.get("volume")})
        if not rows:
            return pd.DataFrame()
        frame = pd.DataFrame(rows)
        frame.index = pd.DatetimeIndex(pd.to_datetime(frame.pop("date"), utc=True)).tz_localize(None)
        frame = frame.sort_index()
        return frame[~frame.index.duplicated(keep="last")]

    def history(self, symbol: str) -> pd.DataFrame:
        frame = self._etoro_history(symbol)
        if frame.empty:
            self.sources[symbol] = "yahoo"
            return self._fallback.history(symbol)
        self.sources[symbol] = "etoro"
        return frame

    def history_many(self, symbols: Sequence[str]) -> dict[str, pd.DataFrame]:
        symbols = list(dict.fromkeys(symbols))
        out: dict[str, pd.DataFrame] = {}
        missing: list[str] = []
        for symbol in symbols:
            frame = self._etoro_history(symbol)
            if frame.empty:
                missing.append(symbol)
            else:
                self.sources[symbol] = "etoro"
                out[symbol] = frame
        if missing:
            for symbol in missing:
                self.sources[symbol] = "yahoo"
            out.update(self._fallback.history_many(missing))
        return out

    # ------------------------------------------------------------- real time

    def quote(self, symbol: str) -> dict | None:
        """Real-time bid/ask of one symbol, or None when eToro does not list it."""
        instrument = self.instrument_id(symbol)
        if instrument is None:
            return None
        status, body = self._get("/api/v2/market-data/rates", {"instrumentIds": str(instrument)})
        if status not in (200, 206) or not isinstance(body, dict):
            return None
        for item in body.get("results") or []:
            if item.get("instrumentId") == instrument and item.get("bid") is not None \
                    and item.get("ask") is not None:
                bid, ask = float(item["bid"]), float(item["ask"])
                return {"symbol": symbol, "bid": bid, "ask": ask, "mid": (bid + ask) / 2,
                        "time": item.get("date"), "kind": item.get("quoteType")}
        return None

    # -------------------------------------------------------- other parts: Yahoo

    def info(self, symbol: str) -> dict:
        return self._fallback.info(symbol)

    def statements(self, symbol: str) -> dict[str, pd.DataFrame]:
        return self._fallback.statements(symbol)

    def calendar(self, symbol: str) -> dict:
        return self._fallback.calendar(symbol)

    def earnings(self, symbol: str) -> pd.DataFrame:
        return self._fallback.earnings(symbol)

    def fund(self, symbol: str) -> dict:
        return self._fallback.fund(symbol)


def default_fetcher(env: Mapping[str, str] | None = None) -> Fetcher:
    """Yahoo, unless ``TRADINGAGENTS_PRICE_SOURCE=etoro`` and the eToro keys exist."""
    import os

    source = os.environ if env is None else env
    if (source.get(PRICE_SOURCE_VAR) or "").strip().lower() == "etoro":
        config = EtoroConfig.from_env(source)
        if config is not None:
            return EtoroFetcher(config)
        log.warning("%s=etoro ma mancano le chiavi eToro: uso Yahoo.", PRICE_SOURCE_VAR)
    return YFinanceFetcher()
