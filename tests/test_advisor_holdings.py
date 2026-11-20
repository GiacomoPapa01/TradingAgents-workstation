"""Holdings store and valuation, plus the synthetic market shared by the advisor tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pandas as pd
import pytest

from tradingagents.advisor.holdings import Holding, Holdings, HoldingsStore, value_holdings
from tradingagents.market.store import MarketStore

NOW = datetime(2026, 10, 30, 20, 0, tzinfo=UTC)
END = pd.Timestamp("2026-10-30")


# --------------------------------------------------------------------------- synthetic market


class SyntheticFetcher:
    """A Yahoo stand-in that serves exactly what a test put in; unknown symbols have nothing."""

    def __init__(self) -> None:
        self.frames: dict[str, pd.DataFrame] = {}
        self.infos: dict[str, dict] = {}
        self.statement_sets: dict[str, dict] = {}
        self.calendars: dict[str, dict] = {}
        self.earnings_frames: dict[str, pd.DataFrame] = {}
        self.funds: dict[str, dict] = {}

    def add(self, ticker: str, close: pd.Series, *, info: dict | None = None,
            band: float = 0.01, adj: pd.Series | None = None, volume: float = 1e6,
            statements: dict | None = None, calendar: dict | None = None,
            fund: dict | None = None, earnings: pd.DataFrame | None = None) -> None:
        close = close.astype(float)
        self.frames[ticker] = pd.DataFrame({
            "Open": close, "High": close * (1 + band), "Low": close * (1 - band),
            "Close": close, "Adj Close": close if adj is None else adj.astype(float),
            "Volume": volume, "Dividends": 0.0, "Stock Splits": 0.0,
        }, index=close.index)
        if info is not None:
            self.infos[ticker] = info
        if statements is not None:
            self.statement_sets[ticker] = statements
        if calendar is not None:
            self.calendars[ticker] = calendar
        if fund is not None:
            self.funds[ticker] = fund
        if earnings is not None:
            self.earnings_frames[ticker] = earnings

    def history(self, symbol: str) -> pd.DataFrame:
        return self.frames.get(symbol, pd.DataFrame()).copy()

    def history_many(self, symbols) -> dict:
        return {s: self.frames[s].copy() for s in symbols if s in self.frames}

    def info(self, symbol: str) -> dict:
        return dict(self.infos.get(symbol, {}))

    def statements(self, symbol: str) -> dict:
        return dict(self.statement_sets.get(symbol, {}))

    def calendar(self, symbol: str) -> dict:
        return dict(self.calendars.get(symbol, {}))

    def earnings(self, symbol: str) -> pd.DataFrame:
        return self.earnings_frames.get(symbol, pd.DataFrame()).copy()

    def fund(self, symbol: str) -> dict:
        return dict(self.funds.get(symbol, {}))


def business_days(years: float = 6.5, end: pd.Timestamp = END) -> pd.DatetimeIndex:
    return pd.bdate_range(end - pd.DateOffset(days=int(365.25 * years)), end)


def path(index: pd.DatetimeIndex, *, start: float = 100.0, drift: float = 0.0003,
         vol: float = 0.01, seed: int = 0, factor: np.ndarray | None = None,
         beta: float = 0.0) -> pd.Series:
    """A seeded random walk; ``factor`` adds a common component for correlated assets."""
    rng = np.random.default_rng(seed)
    rets = drift + rng.normal(0.0, vol, len(index))
    if factor is not None:
        rets = rets + beta * factor
    rets[0] = 0.0
    return pd.Series(start * np.cumprod(1.0 + rets), index=index)


def statement_tables(income: dict, balance: dict, cashflow: dict, *, growth: float,
                     end: pd.Timestamp = END) -> dict:
    """Yahoo-shaped statements: four fiscal years, each older year divided by ``growth``."""
    years = [pd.Timestamp(f"{y}-12-31") for y in range(end.year - 1, end.year - 5, -1)]
    quarters = list(pd.date_range(end=end - pd.offsets.QuarterEnd(1), periods=5, freq="QE"))[::-1]

    def table(rows: dict, periods: list, scale: float) -> pd.DataFrame:
        return pd.DataFrame({p: {k: v * scale * growth ** -i for k, v in rows.items()}
                             for i, p in enumerate(periods)})

    return {
        "income_annual": table(income, years, 1.0),
        "income_quarterly": table(income, quarters, 0.25),
        "balance_annual": table(balance, years, 1.0),
        "balance_quarterly": table(balance, quarters, 1.0),
        "cashflow_annual": table(cashflow, years, 1.0),
        "cashflow_quarterly": table(cashflow, quarters, 0.25),
    }


def strong_statements() -> dict:
    income = {"Total Revenue": 2.0e10, "Cost Of Revenue": 1.1e10, "Gross Profit": 0.9e10,
              "Operating Income": 4.8e9, "EBITDA": 6.0e9, "Interest Expense": 2.0e8,
              "Pretax Income": 4.6e9, "Tax Provision": 1.0e9, "Net Income": 3.6e9,
              "Diluted EPS": 9.0, "Diluted Average Shares": 4.0e8}
    balance = {"Total Assets": 4.0e10, "Total Liabilities Net Minority Interest": 2.2e10,
               "Stockholders Equity": 1.8e10, "Total Debt": 1.1e10,
               "Cash And Cash Equivalents": 5.0e9, "Current Assets": 1.5e10,
               "Current Liabilities": 9.0e9, "Inventory": 2.0e9, "Receivables": 3.0e9,
               "Retained Earnings": 1.0e10, "Ordinary Shares Number": 4.0e8}
    cashflow = {"Operating Cash Flow": 5.0e9, "Capital Expenditure": -2.0e9,
                "Free Cash Flow": 3.0e9, "Cash Dividends Paid": -1.2e9,
                "Repurchase Of Capital Stock": -5.0e8}
    return statement_tables(income, balance, cashflow, growth=1.08)


def weak_statements() -> dict:
    income = {"Total Revenue": 1.0e9, "Cost Of Revenue": 0.95e9, "Gross Profit": 0.05e9,
              "Operating Income": -1.0e8, "EBITDA": -0.5e8, "Interest Expense": 1.0e8,
              "Pretax Income": -2.0e8, "Tax Provision": 0.0, "Net Income": -2.0e8,
              "Diluted EPS": -2.0, "Diluted Average Shares": 1.0e8}
    balance = {"Total Assets": 2.0e9, "Total Liabilities Net Minority Interest": 2.2e9,
               "Stockholders Equity": -2.0e8, "Total Debt": 1.5e9,
               "Cash And Cash Equivalents": 0.05e9, "Current Assets": 0.3e9,
               "Current Liabilities": 0.8e9, "Retained Earnings": -1.0e9,
               "Ordinary Shares Number": 1.0e8}
    cashflow = {"Operating Cash Flow": -1.0e8, "Capital Expenditure": -0.5e8,
                "Free Cash Flow": -1.5e8}
    # Shrinking business: every older year was larger.
    return statement_tables(income, balance, cashflow, growth=0.9)


def stock_info(name: str, currency: str = "USD", sector: str = "Technology",
               **extra: Any) -> dict:
    info = {"quoteType": "EQUITY", "currency": currency, "longName": name, "sector": sector,
            "industry": "Software", "country": "United States", "marketCap": 5.0e10,
            "sharesOutstanding": 4.0e8, "beta": 1.0}
    info.update(extra)
    return info


def etf_info(name: str, currency: str = "EUR") -> dict:
    return {"quoteType": "ETF", "currency": currency, "longName": name,
            "totalAssets": 2.0e10, "category": "Global Large-Cap Blend"}


CHEAP_FUND = {
    "sector_weightings": {"technology": 0.22, "financial_services": 0.15, "healthcare": 0.12,
                          "industrials": 0.11, "consumer_cyclical": 0.10, "energy": 0.05,
                          "utilities": 0.05, "basic_materials": 0.05, "realestate": 0.05,
                          "communication_services": 0.05, "consumer_defensive": 0.05},
    "asset_classes": {"stockPosition": 0.99, "cashPosition": 0.01},
    "top_holdings": [{"symbol": f"H{i}", "name": f"Holding {i}", "weight": 0.015}
                     for i in range(10)],
    "expense_ratio": 0.002,
}


def build_market(root, *, years: float = 6.5) -> tuple[MarketStore, SyntheticFetcher]:
    """The market every advisor test uses (see the module docstrings of the tests)."""
    f = SyntheticFetcher()
    idx = business_days(years)
    rng = np.random.default_rng(42)
    factor = rng.normal(0.0, 0.008, len(idx))
    factor[0] = 0.0
    f.add("EURUSD=X", pd.Series(1.25, index=idx),
          info={"quoteType": "CURRENCY", "currency": "USD"})
    f.add("GBPEUR=X", pd.Series(1.2, index=idx),
          info={"quoteType": "CURRENCY", "currency": "EUR"})
    f.add("BENCH.MI", path(idx, drift=0.0003, vol=0.002, seed=1, factor=factor, beta=1.0),
          info=etf_info("Bench World"), fund=CHEAP_FUND,
          calendar={"Ex-Dividend Date": (END + pd.Timedelta(days=40)).date()})
    f.add("FUNDX", path(idx, drift=0.0003, vol=0.002, seed=2, factor=factor, beta=1.0),
          info=etf_info("Fund X"), fund=CHEAP_FUND)
    f.add("PRICEY", path(idx, drift=0.0003, vol=0.004, seed=3, factor=factor, beta=1.0),
          info=etf_info("Pricey Fund"),
          fund={"expense_ratio": 0.02, "sector_weightings": {"technology": 0.9, "energy": 0.1},
                "top_holdings": [{"symbol": "A", "name": "A", "weight": 0.5},
                                 {"symbol": "B", "name": "B", "weight": 0.3}],
                "asset_classes": {"stockPosition": 1.0}})
    far = {"Earnings Date": [(END + pd.Timedelta(days=60)).date()]}
    f.add("STRONG", path(idx, start=50.0, drift=0.0004, vol=0.006, seed=4, factor=factor,
                         beta=0.8),
          info=stock_info("Strong Industries"), statements=strong_statements(), calendar=far,
          band=0.005)
    f.add("STRONG2", path(idx, start=40.0, drift=0.0004, vol=0.006, seed=5, factor=factor,
                          beta=0.8),
          info=stock_info("Strong Two"), statements=strong_statements(), calendar=far,
          band=0.005)
    f.add("WEAK", path(idx, start=30.0, drift=-0.0002, vol=0.03, seed=6),
          info=stock_info("Weak Corp", marketCap=5.0e8, sharesOutstanding=1.0e8),
          statements=weak_statements(), calendar=far, band=0.03)
    f.add("EARN", path(idx, start=60.0, drift=0.0004, vol=0.006, seed=7, factor=factor,
                       beta=0.8),
          info=stock_info("Earnings Soon"), statements=strong_statements(),
          calendar={"Earnings Date": [(END + pd.Timedelta(days=7)).date()]}, band=0.005)
    f.add("EUROCO.MI", path(idx, start=20.0, drift=0.0003, vol=0.008, seed=8, factor=factor,
                            beta=0.8),
          info=stock_info("Euro Co", currency="EUR", sector="Energy", country="Italy"),
          statements=strong_statements(), calendar=far, band=0.005)
    f.add("LSE.L", pd.Series(250.0, index=idx),
          info=stock_info("London Plc", currency="GBp", sector="Industrials"),
          statements=strong_statements(), calendar=far)
    days = pd.date_range(idx[0], END, freq="D")
    f.add("COIN-USD", path(days, start=1000.0, drift=0.001, vol=0.04, seed=9),
          info={"quoteType": "CRYPTOCURRENCY", "currency": "USD", "longName": "Coin USD"},
          band=0.03)
    store = MarketStore(root, fetcher=f, now=lambda: NOW)
    return store, f


def assert_json_safe(obj: Any) -> None:
    json.dumps(obj, allow_nan=False)


# --------------------------------------------------------------------------- holdings store


@pytest.mark.unit
def test_holdings_store_round_trip_upsert_remove(tmp_path):
    hs = HoldingsStore(tmp_path)
    assert hs.load().positions == [] and hs.load().cash == 0.0
    saved = hs.save(Holdings([Holding("nvda", 2, 100.0, opened="2025-01-02"),
                              Holding("ENI.MI", 10, 14.5)], cash=250.0))
    assert [p.ticker for p in saved.positions] == ["NVDA", "ENI.MI"]
    assert saved.updated_at
    again = hs.load()
    assert again.cash == 250.0 and again.get("nvda").units == 2.0
    assert again.get("NVDA").opened == "2025-01-02"
    hs.upsert(Holding("NVDA", 3, 110.0))
    loaded = hs.load()
    assert loaded.get("NVDA").units == 3.0 and loaded.tickers() == ["NVDA", "ENI.MI"]
    hs.upsert(Holding("SPY", 1, 500.0))
    assert hs.load().tickers() == ["NVDA", "ENI.MI", "SPY"]
    hs.remove("eni.mi")
    assert hs.load().tickers() == ["NVDA", "SPY"]
    hs.remove("ZZZ")      # not held: nothing happens
    assert hs.load().tickers() == ["NVDA", "SPY"]
    assert not list(tmp_path.glob(".tmp-*"))


@pytest.mark.unit
def test_holdings_store_tolerates_corrupt_files(tmp_path):
    hs = HoldingsStore(tmp_path)
    hs.path.parent.mkdir(parents=True, exist_ok=True)
    hs.path.write_text("{not json", encoding="utf-8")
    assert hs.load().positions == []
    hs.path.write_text(json.dumps({"positions": [
        {"ticker": "NVDA", "units": 1, "avg_price": 10, "extra": "ignored"},
        {"ticker": "!!bad", "units": 1, "avg_price": 10},
        {"ticker": "MSFT", "units": -1, "avg_price": 10},
        {"ticker": "SPY", "units": "x", "avg_price": 10},
    ], "cash": "nope", "unknown": 1}), encoding="utf-8")
    loaded = hs.load()
    assert loaded.tickers() == ["NVDA"] and loaded.cash == 0.0


@pytest.mark.unit
def test_holding_validation_errors_are_italian(tmp_path):
    with pytest.raises(ValueError, match="unità"):
        Holding("NVDA", 0, 10).validate()
    with pytest.raises(ValueError, match="prezzo medio"):
        Holding("NVDA", 1, -1).validate()
    with pytest.raises(ValueError, match="Ticker non valido"):
        Holding("??", 1, 1).validate()
    with pytest.raises(ValueError, match="data di apertura"):
        Holding("NVDA", 1, 1, opened="ieri").validate()
    with pytest.raises(ValueError, match="liquidità"):
        HoldingsStore(tmp_path).save(Holdings([], cash=-5))


# --------------------------------------------------------------------------- valuation


@pytest.fixture(scope="module")
def market(tmp_path_factory):
    store, fetcher = build_market(tmp_path_factory.mktemp("market"), years=1.5)
    return store


@pytest.mark.unit
def test_value_holdings_two_currencies_pence_and_cash(market):
    usd = float(market.prices("STRONG")["close"].iloc[-1])
    eur = float(market.prices("EUROCO.MI")["close"].iloc[-1])
    h = Holdings([Holding("STRONG", 2, 40.0), Holding("EUROCO.MI", 10, 15.0),
                  Holding("LSE.L", 100, 2.0)], cash=100.0)
    v = value_holdings(market, h, currency="EUR")
    assert_json_safe(v)
    rows = {r["ticker"]: r for r in v["positions"]}
    # USD -> EUR through the inverse of EURUSD=X (1.25), i.e. 0.8 EUR per USD.
    assert rows["STRONG"]["value"] == pytest.approx(2 * usd * 0.8)
    assert rows["STRONG"]["cost"] == pytest.approx(2 * 40.0 * 0.8)
    assert rows["STRONG"]["profit"] == pytest.approx(2 * (usd - 40.0) * 0.8)
    assert rows["EUROCO.MI"]["value"] == pytest.approx(10 * eur)
    assert rows["EUROCO.MI"]["fx_rate"] == 1.0
    # 250 pence = 2.50 GBP, at 1.2 EUR per GBP = 3 EUR a share.
    assert rows["LSE.L"]["price"] == pytest.approx(2.5)
    assert rows["LSE.L"]["price_currency"] == "GBP"
    assert rows["LSE.L"]["value"] == pytest.approx(100 * 3.0)
    assert rows["LSE.L"]["profit_pct"] == pytest.approx(2.5 / 2.0 - 1.0)
    total = sum(r["value"] for r in v["positions"]) + 100.0
    assert v["total"] == pytest.approx(total)
    assert v["cash"] == 100.0 and v["missing"] == []
    assert sum(v["weights"].values()) + v["cash_weight"] == pytest.approx(1.0)
    assert v["weights"]["LSE.L"] == pytest.approx(300.0 / total)
    assert v["as_of"] == "2026-10-30"


@pytest.mark.unit
def test_value_holdings_missing_price_is_valued_at_cost(market):
    h = Holdings([Holding("STRONG", 1, 40.0), Holding("NOPRICE", 4, 25.0)], cash=0.0)
    v = value_holdings(market, h, currency="USD", offline=True)
    rows = {r["ticker"]: r for r in v["positions"]}
    assert v["missing"] == ["NOPRICE"]
    assert rows["NOPRICE"]["priced"] is False
    assert rows["NOPRICE"]["value"] == pytest.approx(100.0)
    assert "prezzo di carico" in rows["NOPRICE"]["note"]
    assert any("NOPRICE" in n for n in v["notes"])
    assert v["weights"]["NOPRICE"] == pytest.approx(100.0 / v["total"])
    assert_json_safe(v)


@pytest.mark.unit
def test_value_holdings_merges_duplicates_and_handles_only_cash(market):
    h = Holdings([Holding("STRONG", 1, 30.0), Holding("STRONG", 3, 50.0)], cash=10.0)
    v = value_holdings(market, h, currency="USD")
    assert len(v["positions"]) == 1
    row = v["positions"][0]
    assert row["units"] == 4.0 and row["avg_price"] == pytest.approx(45.0)
    empty = value_holdings(market, Holdings([], cash=50.0), currency="EUR")
    assert empty["total"] == 50.0 and empty["weights"] == {} and empty["cash_weight"] == 1.0
