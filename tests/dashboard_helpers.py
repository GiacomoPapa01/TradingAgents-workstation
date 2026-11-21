"""Shared toolbox for the dashboard tests: a fake market, a workspace and a real server.

Every route test drives the handlers through a real HTTP server on a free
port, with no network and nothing written outside ``tmp_path``::

    from tests.dashboard_helpers import call, make_workspace, running_server

    @pytest.mark.unit
    def test_something(tmp_path):
        ws = make_workspace(tmp_path)
        with running_server(ws) as base:
            status, data, headers = call(base, "GET", "/api/ticker/ACME/snapshot")
            assert status == 200 and data["ticker"] == "ACME"
            status, data, _ = call(base, "POST", "/api/some/route", {"x": 1})   # token added

What is here:

* :class:`FakeFetcher` - a deterministic stand-in for Yahoo Finance. It answers
  for ANY ticker: prices (seeded from the symbol, so the same ticker always
  gives the same series), info, statements, calendar, earnings and fund data.
  The behaviour follows a profile chosen from the ticker (see
  :func:`profile_for`): ``"company"`` (an industrial company with full
  statements and a dividend), ``"bank"`` (a bank: interest income, no gross
  profit or inventory), ``"etf"`` (a fund with look-through data and no
  statements) and ``"crypto"`` (trades every day, no statements, no calendar).
  Named tickers: ACME/NVDA/MSFT/AAPL/ENI.MI/LLOY.L company, BANK/JPM/ISP.MI
  bank, SPY/QQQ/TLT/GLD/VWCE.DE/SWDA.MI/ETF etf, anything ending in -USD/-EUR
  crypto, the rest company. Tickers in ``fetcher.unknown`` (default
  ``{"UNKNOWN", "ZZZZ"}``) have no data at all (the store raises
  NoMarketDataError). ``fetcher.fail`` makes a ticker raise like a network
  error; ``fetcher.calls`` counts every call as ``(method, symbol)``.
  ``FakeFetcher(end="2026-10-30", years=3)`` sets the price window;
  ``fetcher.overrides[ticker] = {"history": df, "info": {...}, ...}``
  replaces any part for one ticker.
* :class:`FakeGraph` and :func:`fake_graph_factory` - an agents' graph that
  streams partial states and never calls a model.
* :func:`make_workspace` ``(tmp_path, **overrides)`` - a Workspace on folders
  under ``tmp_path`` with the fake fetcher, the fake graph, the token
  ``TOKEN`` and an Anthropic configuration (the key is the placeholder set by
  ``tests/conftest.py``). Any keyword of ``Workspace.create`` overrides.
* :func:`running_server` ``(ws)`` - context manager yielding the base URL
  (``http://127.0.0.1:<port>``) of a real server on a free port.
* :func:`call` ``(base, method, path, body=None, token=AUTO, headers=None)`` -
  one request; returns ``(status, parsed JSON or text, headers)``. A dict or
  list body is sent as JSON; writes carry the server's token unless
  ``token=None`` (no token) or another string is given.
* :func:`wait_job` ``(base, job_id)`` - poll ``/api/jobs/{id}`` until it ends.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import threading
import time
import zlib
from collections import Counter
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit

import numpy as np
import pandas as pd

from tradingagents.dashboard.app import Workspace
from tradingagents.dashboard.server import make_server

TOKEN = "test-token-0123456789"
AUTO: Any = object()

NAMED_PROFILES = {
    "ACME": "company", "NVDA": "company", "MSFT": "company", "AAPL": "company",
    "ENI.MI": "company", "LLOY.L": "company", "CON.DE": "company",
    "BANK": "bank", "JPM": "bank", "ISP.MI": "bank",
    "SPY": "etf", "QQQ": "etf", "TLT": "etf", "GLD": "etf", "VWCE.DE": "etf",
    "SWDA.MI": "etf", "ETF": "etf",
}
_PROFILE_QUOTE_TYPES = {"company": "EQUITY", "bank": "EQUITY", "etf": "ETF",
                        "crypto": "CRYPTOCURRENCY"}


def profile_for(ticker: str) -> str:
    """Which fake profile a ticker gets: company, bank, etf or crypto."""
    t = ticker.upper()
    if t in NAMED_PROFILES:
        return NAMED_PROFILES[t]
    if t.endswith(("-USD", "-EUR", "-USDT")):
        return "crypto"
    return "company"


def currency_for(ticker: str) -> str:
    t = ticker.upper()
    if t.endswith((".MI", ".DE", ".AS", ".PA", ".MC", ".BR")):
        return "EUR"
    if t.endswith(".L"):
        return "GBp"
    if t.endswith("-EUR"):
        return "EUR"
    return "USD"


def _seed(ticker: str) -> int:
    return zlib.crc32(ticker.upper().encode("utf-8"))


# --------------------------------------------------------------------------- the fake market


class FakeFetcher:
    """Deterministic market data for any ticker; never touches the network."""

    def __init__(self, *, end: str = "2026-10-30", years: float = 3.0,
                 unknown: set[str] | None = None) -> None:
        self.end = pd.Timestamp(end)
        self.years = float(years)
        self.unknown = {"UNKNOWN", "ZZZZ"} if unknown is None else set(unknown)
        self.fail: set[str] = set()
        self.overrides: dict[str, dict[str, Any]] = {}
        self.calls: Counter = Counter()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ plumbing

    def _hit(self, method: str, symbol: str) -> None:
        with self._lock:
            self.calls[(method, symbol)] += 1
        if symbol in self.fail:
            raise RuntimeError(f"network down for {symbol}")

    def _override(self, symbol: str, part: str) -> Any:
        return self.overrides.get(symbol.upper(), {}).get(part)

    # ------------------------------------------------------------------ prices

    def frame(self, symbol: str) -> pd.DataFrame:
        """The full Yahoo-style history this fetcher serves for ``symbol``."""
        profile = profile_for(symbol)
        start = self.end - pd.DateOffset(days=int(round(365.25 * self.years)))
        if profile == "crypto":
            idx = pd.date_range(start, self.end, freq="D")
        else:
            idx = pd.bdate_range(start, self.end)
        n = len(idx)
        rng = np.random.default_rng(_seed(symbol))
        drift = {"company": 0.0006, "bank": 0.0003, "etf": 0.0004, "crypto": 0.001}[profile]
        vol = {"company": 0.018, "bank": 0.014, "etf": 0.009, "crypto": 0.035}[profile]
        base = 20.0 + (_seed(symbol) % 200)
        rets = drift + rng.normal(0.0, vol, n)
        close = base * np.cumprod(1.0 + rets)
        spread = np.abs(rng.normal(0.0, vol / 2, n)) + 0.002
        high = close * (1.0 + spread)
        low = close * (1.0 - spread)
        open_ = close * (1.0 + rng.normal(0.0, vol / 4, n))
        open_ = np.clip(open_, low, high)
        volume = (1_000_000 * (1.0 + rng.random(n))).round()
        dividends = np.zeros(n)
        if profile in ("company", "bank", "etf"):
            months = {"company": (2, 5, 8, 11), "bank": (5, 11), "etf": (3, 6, 9, 12)}[profile]
            seen: set[tuple[int, int]] = set()
            for i, day in enumerate(idx):
                key = (day.year, day.month)
                if day.month in months and day.day >= 10 and key not in seen:
                    seen.add(key)
                    dividends[i] = round(close[i] * 0.005, 4)
        # Adjusted close: every dividend scales the closes before its ex-date.
        factor = np.ones(n)
        running = 1.0
        for i in range(n - 1, 0, -1):
            if dividends[i] > 0:
                running *= 1.0 - dividends[i] / close[i - 1]
            factor[i - 1] = running
        return pd.DataFrame({
            "Open": open_, "High": high, "Low": low, "Close": close,
            "Adj Close": close * factor, "Volume": volume, "Dividends": dividends,
            "Stock Splits": 0.0,
        }, index=idx)

    def history(self, symbol: str) -> pd.DataFrame:
        self._hit("history", symbol)
        override = self._override(symbol, "history")
        if override is not None:
            return override.copy()
        if symbol.upper() in self.unknown:
            return pd.DataFrame()
        return self.frame(symbol)

    def history_many(self, symbols: list[str]) -> dict[str, pd.DataFrame]:
        out = {}
        for symbol in symbols:
            try:
                frame = self.history(symbol)
            except Exception:
                continue
            if not frame.empty:
                out[symbol] = frame
        return out

    # ------------------------------------------------------------------ information

    def info(self, symbol: str) -> dict:
        self._hit("info", symbol)
        override = self._override(symbol, "info")
        if override is not None:
            return dict(override)
        t = symbol.upper()
        if t in self.unknown:
            return {}
        profile = profile_for(t)
        base = t.split(".")[0].split("-")[0].title()
        info: dict[str, Any] = {
            "symbol": t, "quoteType": _PROFILE_QUOTE_TYPES[profile],
            "currency": currency_for(t), "exchange": "FAKE",
        }
        if profile == "company":
            info.update({
                "longName": f"{base} Industries", "sector": "Technology", "industry": "Software",
                "country": "United States", "marketCap": 5.0e10, "trailingPE": 24.0,
                "forwardPE": 20.0, "priceToBook": 6.0, "trailingEps": 4.2, "forwardEps": 5.0,
                "dividendYield": 1.5, "payoutRatio": 0.35, "beta": 1.1, "profitMargins": 0.18,
                "operatingMargins": 0.24, "returnOnEquity": 0.22, "debtToEquity": 60.0,
                "currentRatio": 1.6, "revenueGrowth": 0.08, "earningsGrowth": 0.1,
                "totalRevenue": 2.0e10, "freeCashflow": 3.0e9, "targetMeanPrice": 150.0,
                "numberOfAnalystOpinions": 20, "recommendationKey": "buy",
                "sharesOutstanding": 4.0e8, "shortPercentOfFloat": 0.02,
                "longBusinessSummary": f"{base} Industries makes software for factories.",
            })
        elif profile == "bank":
            info.update({
                "longName": f"{base} Banca", "sector": "Financial Services",
                "industry": "Banks - Diversified", "country": "Italy", "marketCap": 6.0e10,
                "trailingPE": 9.0, "forwardPE": 8.5, "priceToBook": 1.1, "trailingEps": 0.5,
                "forwardEps": 0.55, "dividendYield": 6.5, "payoutRatio": 0.7, "beta": 1.2,
                "profitMargins": 0.35, "returnOnEquity": 0.14, "revenueGrowth": 0.03,
                "sharesOutstanding": 1.8e10,
                "longBusinessSummary": f"{base} Banca raccoglie depositi e presta denaro.",
            })
        elif profile == "etf":
            info.update({
                "longName": f"{base} World ETF", "category": "Global Large-Cap Blend",
                "fundFamily": "Fake Funds", "totalAssets": 1.2e10, "yield": 0.015,
                "netExpenseRatio": 0.22,
                "longBusinessSummary": "Replica un indice azionario globale.",
            })
        else:
            info.update({"longName": f"{base} USD", "shortName": f"{base} USD"})
        return info

    def statements(self, symbol: str) -> dict[str, pd.DataFrame]:
        self._hit("statements", symbol)
        override = self._override(symbol, "statements")
        if override is not None:
            return dict(override)
        profile = profile_for(symbol)
        if symbol.upper() in self.unknown or profile in ("etf", "crypto"):
            return {}
        years = [pd.Timestamp(f"{y}-12-31") for y in range(self.end.year - 1, self.end.year - 5, -1)]
        quarters = list(pd.date_range(end=self.end - pd.offsets.QuarterEnd(1), periods=5,
                                      freq="QE"))[::-1]

        def table(rows: dict[str, float], periods: list, scale: float) -> pd.DataFrame:
            data = {}
            for k, period in enumerate(periods):
                growth = (1.08 ** -k) * scale
                data[period] = {item: value * growth for item, value in rows.items()}
            return pd.DataFrame(data)

        if profile == "company":
            income = {"Total Revenue": 2.0e10, "Cost Of Revenue": 1.1e10, "Gross Profit": 0.9e10,
                      "Operating Income": 4.8e9, "EBITDA": 6.0e9, "Interest Expense": 2.0e8,
                      "Pretax Income": 4.6e9, "Tax Provision": 1.0e9, "Net Income": 3.6e9,
                      "Diluted EPS": 9.0, "Diluted Average Shares": 4.0e8}
            balance = {"Total Assets": 4.0e10, "Total Liabilities Net Minority Interest": 2.2e10,
                       "Stockholders Equity": 1.8e10, "Total Debt": 1.1e10,
                       "Cash And Cash Equivalents": 5.0e9, "Current Assets": 1.5e10,
                       "Current Liabilities": 9.0e9, "Inventory": 2.0e9,
                       "Retained Earnings": 1.0e10, "Ordinary Shares Number": 4.0e8}
            cashflow = {"Operating Cash Flow": 5.0e9, "Capital Expenditure": -2.0e9,
                        "Free Cash Flow": 3.0e9, "Cash Dividends Paid": -1.2e9,
                        "Repurchase Of Capital Stock": -5.0e8}
        else:
            income = {"Total Revenue": 2.4e10, "Interest Income": 3.0e10,
                      "Interest Expense": 1.4e10, "Net Interest Income": 1.6e10,
                      "Pretax Income": 1.2e10, "Tax Provision": 3.5e9, "Net Income": 8.5e9,
                      "Diluted EPS": 0.47, "Diluted Average Shares": 1.8e10}
            balance = {"Total Assets": 9.5e11, "Total Liabilities Net Minority Interest": 8.9e11,
                       "Stockholders Equity": 6.0e10, "Total Debt": 1.6e11,
                       "Cash And Cash Equivalents": 8.0e10, "Ordinary Shares Number": 1.8e10}
            cashflow = {"Operating Cash Flow": 1.0e10, "Capital Expenditure": -1.0e9,
                        "Free Cash Flow": 9.0e9, "Cash Dividends Paid": -6.0e9}
        return {
            "income_annual": table(income, years, 1.0),
            "income_quarterly": table(income, quarters, 0.25),
            "balance_annual": table(balance, years, 1.0),
            "balance_quarterly": table(balance, quarters, 1.0),
            "cashflow_annual": table(cashflow, years, 1.0),
            "cashflow_quarterly": table(cashflow, quarters, 0.25),
        }

    def calendar(self, symbol: str) -> dict:
        self._hit("calendar", symbol)
        override = self._override(symbol, "calendar")
        if override is not None:
            return dict(override)
        profile = profile_for(symbol)
        if symbol.upper() in self.unknown or profile == "crypto":
            return {}
        if profile == "etf":
            return {"Ex-Dividend Date": (self.end + pd.Timedelta(days=40)).date()}
        return {
            "Earnings Date": [(self.end + pd.Timedelta(days=20)).date()],
            "Ex-Dividend Date": (self.end + pd.Timedelta(days=30)).date(),
            "Dividend Date": (self.end + pd.Timedelta(days=45)).date(),
        }

    def earnings(self, symbol: str) -> pd.DataFrame:
        self._hit("earnings", symbol)
        override = self._override(symbol, "earnings")
        if override is not None:
            return override.copy()
        if symbol.upper() in self.unknown or profile_for(symbol) not in ("company", "bank"):
            return pd.DataFrame()
        dates = pd.date_range(end=self.end, periods=8, freq="QE") + pd.Timedelta(days=25)
        dates = dates.append(pd.DatetimeIndex([self.end + pd.Timedelta(days=20)]))
        estimate = np.linspace(1.5, 2.4, len(dates))
        reported = estimate * 1.03
        reported[-1] = np.nan
        surprise = (reported / estimate - 1.0) * 100.0
        return pd.DataFrame({"EPS Estimate": estimate, "Reported EPS": reported,
                             "Surprise(%)": surprise},
                            index=pd.DatetimeIndex(dates, name="Earnings Date"))

    def fund(self, symbol: str) -> dict:
        self._hit("fund", symbol)
        override = self._override(symbol, "fund")
        if override is not None:
            return dict(override)
        if symbol.upper() in self.unknown or profile_for(symbol) != "etf":
            return {}
        return {
            "sector_weightings": {"technology": 0.25, "financial_services": 0.15,
                                  "healthcare": 0.12, "industrials": 0.11,
                                  "consumer_cyclical": 0.10, "other": 0.27},
            "asset_classes": {"stockPosition": 0.99, "cashPosition": 0.01},
            "top_holdings": [
                {"symbol": "AAPL", "name": "Apple Inc", "weight": 0.045},
                {"symbol": "MSFT", "name": "Microsoft Corp", "weight": 0.042},
                {"symbol": "NVDA", "name": "NVIDIA Corp", "weight": 0.040},
            ],
            "expense_ratio": 0.0022,
        }


# --------------------------------------------------------------------------- the fake agents

PM_TEXT = """**Rating**: Overweight

**Executive Summary**: Add a little; the trend is intact.

**Investment Thesis**: Revenue up 20% and margins hold.

**Price Target**: 150.0

**Time Horizon**: 6-12 months"""


class FakeGraph:
    """Streams partial states like the real graph, then returns the final one; never spends."""

    def __init__(self, rating: str = "Overweight", fail: bool = False,
                 gate: threading.Event | None = None) -> None:
        self.calls: list[dict] = []
        self.rating = rating
        self.fail = fail
        self.gate = gate

    def propagate(self, ticker, date, asset_type="stock", position_context="", on_chunk=None):
        self.calls.append({"ticker": ticker, "date": date, "asset_type": asset_type,
                           "position_context": position_context})
        if self.gate is not None:
            self.gate.wait(5)
        if self.fail:
            raise RuntimeError("boom")
        states = [
            {"market_report": "# Technicals\n\nRSI 48."},
            {"market_report": "# Technicals\n\nRSI 48.", "news_report": "No news found.",
             "investment_debate_state": {"bull_history": "Bull: up.", "bear_history": "Bear: down.",
                                         "judge_decision": "**Recommendation**: Overweight"},
             "trader_investment_plan": "**Action**: Buy"},
        ]
        final = dict(states[-1], risk_debate_state={
            "aggressive_history": "Go big.", "conservative_history": "Careful.",
            "neutral_history": "Balanced.", "judge_decision": PM_TEXT,
        }, final_trade_decision=PM_TEXT)
        for state in [*states, final]:
            if on_chunk is not None:
                on_chunk(state)
        return final, self.rating


def fake_graph_factory(graph: FakeGraph | None = None):
    """A graph factory for ``Workspace.create`` that always hands out ``graph``."""
    graph = graph or FakeGraph()

    def factory(asset_type, config, callbacks):
        return graph

    factory.graph = graph   # type: ignore[attr-defined]
    return factory


# --------------------------------------------------------------------------- workspace and server


class NoNetworkFetcher:
    """Stands in when a test passes ``fetcher=None``: any download fails the test."""

    def _refuse(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a dashboard test tried to download from Yahoo Finance")

    history = history_many = info = statements = calendar = earnings = fund = _refuse


def no_spend_graph_factory(asset_type, config, callbacks):
    """Stands in when a test passes ``graph_factory=None``: building the real graph fails."""
    raise AssertionError("a dashboard test tried to build the real agents' graph (it costs money)")


_SECRET_SUFFIXES = ("_API_KEY", "_USER_KEY", "_SECRET", "_TOKEN", "_PASSWORD")


def safe_env() -> dict[str, str]:
    """``os.environ`` as the workspace may see it in a test: keys become placeholders.

    ``import tradingagents`` loads the developer's ``.env``; a test must never
    see the real LLM keys or any eToro key, whatever it forgets to fake.
    """
    out: dict[str, str] = {}
    for name, value in os.environ.items():
        if name.upper().startswith("ETORO_"):
            continue
        if name.upper().endswith(_SECRET_SUFFIXES) and value:
            value = "placeholder"
        out[name] = value
    return out


def make_workspace(tmp_path, **overrides: Any) -> Workspace:
    """A Workspace on folders under ``tmp_path`` with the fake market and the fake agents.

    The workspace can never spend or reach the network: ``graph_factory=None``
    and ``fetcher=None`` become tripwires, and ``env`` defaults to
    :func:`safe_env` (placeholders for keys, no eToro variables).
    """
    kwargs: dict[str, Any] = {
        "config": {"llm_provider": "anthropic", "quick_think_llm": "q-model",
                   "deep_think_llm": "d-model", "data_cache_dir": str(tmp_path / "cache"),
                   "output_language": "Italian"},
        "fetcher": FakeFetcher(),
        "market_dir": tmp_path / "market",
        "advisor_dir": tmp_path / "advisor",
        "dashboard_dir": tmp_path / "dashboard",
        "broker_dir": tmp_path / "broker",
        "strategies_dir": tmp_path / "strategies",
        "token": TOKEN,
        "graph_factory": fake_graph_factory(),
        "env": safe_env(),
    }
    kwargs.update(overrides)
    if kwargs.get("graph_factory") is None:
        kwargs["graph_factory"] = no_spend_graph_factory
    if kwargs.get("fetcher") is None:
        kwargs["fetcher"] = NoNetworkFetcher()
    if kwargs.get("env") is None:
        kwargs["env"] = safe_env()
    return Workspace.create(**kwargs)


_TOKENS: dict[str, str] = {}


@contextlib.contextmanager
def running_server(ws: Workspace, host: str = "127.0.0.1") -> Iterator[str]:
    """Serve ``ws`` on a free port in a background thread; yields the base URL."""
    server = make_server(ws, host, 0)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                              daemon=True)
    thread.start()
    label = f"[{host}]" if ":" in host else host
    base = f"http://{label}:{server.server_address[1]}"
    _TOKENS[base] = ws.token
    try:
        yield base
    finally:
        _TOKENS.pop(base, None)
        server.shutdown()
        server.server_close()
        ws.jobs.shutdown()


def call(base: str, method: str, path: str, body: Any = None, token: Any = AUTO,
         headers: dict[str, str] | None = None, timeout: float = 20.0
         ) -> tuple[int, Any, Any]:
    """One request to the server at ``base``: ``(status, JSON or text, headers)``."""
    parts = urlsplit(base)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout)
    send_headers: dict[str, str] = {}
    data: bytes | None = None
    if isinstance(body, (dict, list)):
        data = json.dumps(body).encode("utf-8")
        send_headers["Content-Type"] = "application/json"
    elif isinstance(body, str):
        data = body.encode("utf-8")
        send_headers["Content-Type"] = "application/json"
    elif isinstance(body, bytes):
        data = body
    if token is AUTO:
        token = _TOKENS.get(base) if method.upper() not in ("GET", "HEAD") else None
    if token is not None:
        send_headers["X-TA-Token"] = token
    send_headers.update(headers or {})
    try:
        conn.request(method, path, body=data, headers=send_headers)
        resp = conn.getresponse()
        raw = resp.read()
        ctype = resp.getheader("Content-Type") or ""
        if "json" in ctype and raw:
            payload: Any = json.loads(raw.decode("utf-8"))
        else:
            payload = raw.decode("utf-8", "replace")
        return resp.status, payload, resp.headers
    finally:
        conn.close()


def wait_job(base: str, job_id: str, timeout: float = 20.0) -> dict:
    """Poll ``/api/jobs/{id}`` until the job is done, failed or cancelled."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status, job, _ = call(base, "GET", f"/api/jobs/{job_id}")
        if status != 200:
            raise AssertionError(f"job {job_id}: HTTP {status} {job}")
        if job["status"] in ("done", "error", "cancelled"):
            return job
        time.sleep(0.05)
    raise TimeoutError(f"job {job_id} still running after {timeout}s")


def wait_analysis(base: str, analysis_id: str, timeout: float = 20.0) -> dict:
    """Poll ``/api/agents/analyses/{id}`` until the analysis is done or failed."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status, record, _ = call(base, "GET", f"/api/agents/analyses/{analysis_id}")
        if status == 200 and record["status"] in ("done", "error"):
            return record
        time.sleep(0.05)
    raise TimeoutError(f"analysis {analysis_id} still running after {timeout}s")
