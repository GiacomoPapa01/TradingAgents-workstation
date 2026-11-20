"""Tests for the factor screener: factor values, percentiles, coverage, presets and filters."""

from __future__ import annotations

import json
import math
from collections import Counter

import numpy as np
import pandas as pd
import pytest

from tradingagents.market.store import MarketStore
from tradingagents.quant import screener

N_DAYS = 800
END = "2026-10-30"


# --------------------------------------------------------------------------- a small fake market


def yahoo_frame(returns, *, last: float = 50.0, dividends: dict | None = None) -> pd.DataFrame:
    """Yahoo-style history built from daily returns, rescaled so the last close is ``last``."""
    returns = np.asarray(returns, dtype=float)
    idx = pd.bdate_range(end=END, periods=len(returns) + 1)
    close = np.concatenate([[1.0], np.cumprod(1.0 + returns)])
    close = close * (last / close[-1])
    div = pd.Series(0.0, index=idx)
    for day, amount in (dividends or {}).items():
        div.loc[pd.Timestamp(day)] = amount
    return pd.DataFrame({
        "Open": close, "High": close, "Low": close, "Close": close, "Adj Close": close,
        "Volume": 1000.0, "Dividends": div.to_numpy(), "Stock Splits": 0.0}, index=idx)


def statement(rows: dict[str, list[float]]) -> pd.DataFrame:
    dates = [pd.Timestamp("2025-12-31"), pd.Timestamp("2024-12-31"), pd.Timestamp("2023-12-31")]
    return pd.DataFrame({d: {k: v[i] for k, v in rows.items()} for i, d in enumerate(dates)})


def acme_statements() -> dict[str, pd.DataFrame]:
    empty = pd.DataFrame()
    return {
        "income_annual": statement({
            "Total Revenue": [1000, 800, 640], "Operating Income": [150, 120, 96],
            "EBITDA": [200, 160, 128], "Pretax Income": [130, 104, 83], "Tax Provision": [30, 24, 19],
            "Net Income": [100, 80, 64], "Interest Expense": [10, 10, 10],
            "Diluted EPS": [5.0, 4.0, 3.2], "Diluted Average Shares": [20, 20, 20]}),
        "balance_annual": statement({
            "Total Assets": [1000] * 3, "Total Liabilities Net Minority Interest": [750] * 3,
            "Stockholders Equity": [250] * 3, "Total Debt": [100] * 3,
            "Cash And Cash Equivalents": [40] * 3, "Current Assets": [400] * 3,
            "Current Liabilities": [200] * 3, "Retained Earnings": [150] * 3,
            "Ordinary Shares Number": [20] * 3}),
        "cashflow_annual": statement({
            "Operating Cash Flow": [150, 120, 96], "Capital Expenditure": [-100, -80, -64],
            "Free Cash Flow": [50, 40, 32], "Cash Dividends Paid": [-30, -24, -19]}),
        "income_quarterly": empty, "balance_quarterly": empty, "cashflow_quarterly": empty,
    }


class FakeFetcher:
    def __init__(self) -> None:
        self.histories: dict[str, pd.DataFrame] = {}
        self.infos: dict[str, dict] = {}
        self.statement_map: dict[str, dict] = {}
        self.calls: Counter = Counter()

    def history(self, symbol):
        self.calls[("history", symbol)] += 1
        return self.histories.get(symbol, pd.DataFrame()).copy()

    def history_many(self, symbols):
        return {s: self.history(s) for s in symbols if s in self.histories}

    def info(self, symbol):
        self.calls[("info", symbol)] += 1
        return dict(self.infos.get(symbol, {}))

    def statements(self, symbol):
        self.calls[("statements", symbol)] += 1
        return dict(self.statement_map.get(symbol, {}))

    def calendar(self, symbol):
        return {}

    def earnings(self, symbol):
        return pd.DataFrame()

    def fund(self, symbol):
        return {}


def etf_info(name: str) -> dict:
    return {"quoteType": "ETF", "longName": name, "currency": "USD"}


@pytest.fixture(scope="module")
def market(tmp_path_factory):
    """A store on tmp_path holding hand-built tickers; tests only read it, offline."""
    rng = np.random.default_rng(7)
    bench = rng.normal(0.0004, 0.01, N_DAYS)
    chop = np.where(np.arange(N_DAYS) % 2 == 0, 0.01, -0.01)
    fetcher = FakeFetcher()
    series = {"UPUP": np.full(N_DAYS, 0.002), "SLOW": np.full(N_DAYS, 0.0005),
              "DOWN": np.full(N_DAYS, -0.001), "CHOP": chop, "SPY": bench,
              "TWOX": 2 * bench, "NEG": -bench, "ACME": np.full(N_DAYS, 0.0008),
              "COIN-USD": np.full(N_DAYS, 0.001)}
    dividends = {f"{y}-{m:02d}-{d:02d}": 0.5
                 for y in (2024, 2025) for m, d in ((3, 14), (6, 13), (9, 12), (12, 12))}
    for ticker, returns in series.items():
        fetcher.histories[ticker] = yahoo_frame(returns, dividends=dividends if ticker == "ACME"
                                                else None)
        fetcher.infos[ticker] = etf_info(f"{ticker} fund")
    fetcher.infos["ACME"] = {"quoteType": "EQUITY", "longName": "Acme Spa", "currency": "USD",
                             "sector": "Technology", "country": "Italy", "marketCap": 500.0,
                             "dividendRate": 2.0}
    fetcher.infos["COIN-USD"] = {"quoteType": "CRYPTOCURRENCY", "longName": "Coin",
                                 "currency": "USD"}
    fetcher.statement_map["ACME"] = acme_statements()
    store = MarketStore(tmp_path_factory.mktemp("screener") / "market", fetcher=fetcher)
    store.download(list(series), what=("prices", "info", "statements"), workers=1)
    fetcher.calls.clear()
    store.fetcher = fetcher
    return store


def row_of(table: pd.DataFrame, ticker: str) -> pd.Series:
    return table.loc[ticker]


# --------------------------------------------------------------------------- the registries


@pytest.mark.unit
def test_factors_cover_the_required_keys_and_groups():
    required = {
        "valore": ["earnings_yield", "fcf_yield", "book_to_price", "ev_ebitda"],
        "qualita": ["roe", "roic", "net_margin", "health_score", "piotroski", "debt_to_equity",
                    "interest_coverage", "fcf_conversion"],
        "crescita": ["revenue_cagr", "eps_cagr", "revenue_growth"],
        "momentum": ["mom_12_1", "mom_6m", "mom_3m", "above_sma200", "from_high_52w"],
        "rischio": ["volatility", "max_drawdown_3y", "beta"],
        "dividendi": ["dividend_yield", "payout_ratio", "dividend_years"],
    }
    for group, keys in required.items():
        for key in keys:
            assert screener.FACTORS[key].group == group
    for factor in screener.FACTORS.values():
        assert factor.fmt in {"pct", "ratio", "money", "score", "flag"}
        assert factor.label and factor.description
    lower_is_better = {k for k, f in screener.FACTORS.items() if not f.higher_is_better}
    assert lower_is_better == {"ev_ebitda", "debt_to_equity", "volatility", "beta",
                               "payout_ratio"}


@pytest.mark.unit
def test_presets_are_complete_and_weights_are_known_factors():
    assert set(screener.PRESETS) == {"qualita_prezzo", "dividendi", "momentum", "difensivo",
                                     "valore"}
    for preset in screener.PRESETS.values():
        assert preset["label"] and preset["description"]
        assert set(preset["weights"]) <= set(screener.FACTORS)
        assert sum(preset["weights"].values()) == pytest.approx(1.0)
    shares = {}
    for key, weight in screener.PRESETS["qualita_prezzo"]["weights"].items():
        group = screener.FACTORS[key].group
        shares[group] = shares.get(group, 0.0) + weight
    assert shares == pytest.approx({"qualita": 0.5, "valore": 0.3, "momentum": 0.2})
    assert screener.PRESETS["valore"]["filters"] == {"min": {"health_score": 50}}


# --------------------------------------------------------------------------- the factor table


@pytest.mark.unit
def test_price_factors_have_the_hand_computed_values(market):
    table, missing = screener.factor_table(market, ["UPUP", "DOWN", "CHOP"])
    assert missing == []
    up, down, chop = (row_of(table, t) for t in ("UPUP", "DOWN", "CHOP"))
    assert up["mom_12_1"] == pytest.approx(1.002**231 - 1)
    assert up["mom_6m"] == pytest.approx(1.002**126 - 1)
    assert up["mom_3m"] == pytest.approx(1.002**63 - 1)
    assert up["above_sma200"] == 1.0
    assert up["from_high_52w"] == pytest.approx(0.0, abs=1e-12)
    assert up["max_drawdown_3y"] == pytest.approx(0.0, abs=1e-12)
    assert down["mom_12_1"] == pytest.approx(0.999**231 - 1)
    assert down["above_sma200"] == 0.0
    assert down["from_high_52w"] == pytest.approx(0.999**251 - 1)
    assert down["max_drawdown_3y"] == pytest.approx(0.999**755 - 1)
    assert chop["volatility"] == pytest.approx(0.01 * math.sqrt(252 / 251) * math.sqrt(252))
    assert up["price"] == pytest.approx(50.0)
    assert up["price_date"] == END or up["price_date"] <= END


@pytest.mark.unit
def test_company_factors_have_the_hand_computed_values(market):
    table, _ = screener.factor_table(market, ["ACME"])
    acme = row_of(table, "ACME")
    assert acme["kind"] == "stock" and acme["sector"] == "Technology"
    assert acme["country"] == "Italy" and acme["name"] == "Acme Spa"
    assert acme["currency"] == "USD" and acme["market_cap"] == 500.0
    assert acme["earnings_yield"] == pytest.approx(5.0 / 50.0)
    assert acme["fcf_yield"] == pytest.approx(50.0 / 500.0)
    assert acme["book_to_price"] == pytest.approx(250.0 / 500.0)
    assert acme["ev_ebitda"] == pytest.approx((500.0 + 60.0) / 200.0)
    assert acme["net_margin"] == pytest.approx(0.1)
    assert acme["roe"] == pytest.approx(100.0 / 250.0)
    assert acme["debt_to_equity"] == pytest.approx(100.0 / 250.0)
    assert acme["interest_coverage"] == pytest.approx(15.0)
    assert acme["fcf_conversion"] == pytest.approx(0.5)
    assert acme["payout_ratio"] == pytest.approx(0.3)
    assert acme["revenue_growth"] == pytest.approx(0.25)
    assert acme["revenue_cagr"] == pytest.approx(0.25, abs=2e-3)
    assert acme["eps_cagr"] == pytest.approx(0.25, abs=2e-3)
    assert acme["dividend_yield"] == pytest.approx(2.0 / 50.0)
    assert acme["dividend_years"] == 2.0
    assert 0.0 <= acme["health_score"] <= 100.0
    assert 0.0 <= acme["piotroski"] <= 9.0
    assert acme["note"] == ""


@pytest.mark.unit
def test_etf_gets_price_and_dividend_factors_but_no_fundamentals(market):
    table, _ = screener.factor_table(market, ["SLOW", "ACME"])
    etf = row_of(table, "SLOW")
    assert etf["kind"] == "etf"
    fundamental = ["earnings_yield", "fcf_yield", "book_to_price", "ev_ebitda", "roe", "roic",
                   "net_margin", "health_score", "piotroski", "debt_to_equity",
                   "interest_coverage", "fcf_conversion", "revenue_cagr", "eps_cagr",
                   "revenue_growth", "payout_ratio"]
    assert etf[fundamental].isna().all()
    assert etf["mom_12_1"] == pytest.approx(1.0005**231 - 1)
    # An ETF that pays nothing has a yield of zero; a company's statements are not needed.
    assert etf["dividend_yield"] == 0.0 and etf["dividend_years"] == 0.0
    assert etf["note"] == ""


@pytest.mark.unit
def test_crypto_has_no_dividend_factors(market):
    table, _ = screener.factor_table(market, ["COIN-USD"])
    coin = row_of(table, "COIN-USD")
    assert coin["kind"] == "crypto"
    assert math.isnan(coin["dividend_yield"]) and math.isnan(coin["dividend_years"])
    assert coin["mom_3m"] == pytest.approx(1.001**63 - 1)


@pytest.mark.unit
def test_beta_against_the_benchmark(market):
    table, _ = screener.factor_table(market, ["SPY", "TWOX", "NEG", "UPUP"])
    assert row_of(table, "SPY")["beta"] == pytest.approx(1.0)
    assert row_of(table, "TWOX")["beta"] == pytest.approx(2.0, abs=0.1)
    assert row_of(table, "NEG")["beta"] == pytest.approx(-1.0, abs=0.1)
    assert abs(row_of(table, "UPUP")["beta"]) < 0.3
    assert table.attrs["benchmark"] == "SPY"


@pytest.mark.unit
def test_beta_is_skipped_without_a_benchmark_on_disk(market):
    table, _ = screener.factor_table(market, ["TWOX", "UPUP"], benchmark="NOTHERE")
    assert table["beta"].isna().all()
    assert table["mom_6m"].notna().all()
    assert table.attrs["benchmark"] is None
    table, _ = screener.factor_table(market, ["TWOX"], benchmark=None)
    assert math.isnan(row_of(table, "TWOX")["beta"])


@pytest.mark.unit
def test_missing_tickers_are_listed_and_nothing_is_downloaded(market):
    seen = []
    table, missing = screener.factor_table(
        market, ["UPUP", "NEVER", "up up!", "upup", "SLOW"],
        progress=lambda done, total: seen.append((done, total)))
    assert list(table.index) == ["UPUP", "SLOW"]
    assert missing == ["up up!", "NEVER"]
    assert seen[-1] == (4, 4)
    assert [d for d, _ in seen] == sorted(d for d, _ in seen)
    assert market.fetcher.calls == Counter()


@pytest.mark.unit
def test_progress_counts_every_ticker(market):
    seen = []
    screener.factor_table(market, ["UPUP", "NEVER", "SLOW"],
                          progress=lambda done, total: seen.append((done, total)))
    assert seen[-1] == (3, 3)
    assert all(total == 3 for _, total in seen)


@pytest.mark.unit
def test_empty_input_gives_an_empty_table(market):
    table, missing = screener.factor_table(market, [])
    assert table.empty and missing == []
    assert "mom_12_1" in table.columns and "note" in table.columns
    ranked = screener.rank(table)
    assert ranked.empty


@pytest.mark.unit
def test_a_failing_block_is_reported_in_the_note_and_the_table_survives(market, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("bilancio illeggibile")

    monkeypatch.setattr(screener.health, "report", boom)
    table, missing = screener.factor_table(market, ["ACME", "UPUP"])
    assert missing == []
    acme = row_of(table, "ACME")
    assert "bilancio illeggibile" in acme["note"]
    assert math.isnan(acme["roe"])
    assert acme["mom_6m"] == pytest.approx(1.0008**126 - 1)
    assert row_of(table, "UPUP")["note"] == ""


@pytest.mark.unit
def test_a_failing_price_block_keeps_the_rest(market, monkeypatch):
    def boom(*args, **kwargs):
        raise ValueError("prezzi corrotti")

    monkeypatch.setattr(screener, "_price_factors", boom)
    table, _ = screener.factor_table(market, ["ACME"])
    acme = row_of(table, "ACME")
    assert "prezzi corrotti" in acme["note"]
    assert math.isnan(acme["mom_12_1"])
    assert acme["net_margin"] == pytest.approx(0.1)


@pytest.mark.unit
def test_a_stock_without_statements_on_disk_is_noted(tmp_path):
    fetcher = FakeFetcher()
    fetcher.histories["LONE"] = yahoo_frame(np.full(300, 0.001))
    fetcher.infos["LONE"] = {"quoteType": "EQUITY", "longName": "Lone", "currency": "USD"}
    store = MarketStore(tmp_path / "m", fetcher=fetcher)
    store.download(["LONE"], what=("prices", "info"), workers=1)
    table, missing = screener.factor_table(store, ["LONE"])
    assert missing == []
    lone = row_of(table, "LONE")
    assert "Bilanci" in lone["note"]
    assert lone["mom_3m"] == pytest.approx(1.001**63 - 1)
    assert math.isnan(lone["roe"])


@pytest.mark.unit
def test_short_history_leaves_long_factors_missing(tmp_path):
    fetcher = FakeFetcher()
    fetcher.histories["NEWF"] = yahoo_frame(np.full(100, 0.001))
    fetcher.infos["NEWF"] = etf_info("New fund")
    store = MarketStore(tmp_path / "m", fetcher=fetcher)
    store.download(["NEWF"], what=("prices", "info"), workers=1)
    table, _ = screener.factor_table(store, ["NEWF"], benchmark=None)
    new = row_of(table, "NEWF")
    assert new["mom_3m"] == pytest.approx(1.001**63 - 1)
    for key in ("mom_12_1", "mom_6m", "above_sma200", "from_high_52w", "max_drawdown_3y"):
        assert math.isnan(new[key]), key
    assert new["volatility"] == pytest.approx(0.0, abs=1e-9) or math.isnan(new["volatility"])


# --------------------------------------------------------------------------- ranking


def hand_table() -> pd.DataFrame:
    table = pd.DataFrame(
        {"name": ["A", "B", "C", "D"], "kind": ["stock", "stock", "etf", "stock"],
         "sector": ["Technology", "Energy", "", "Technology"],
         "roe": [0.30, 0.20, 0.10, np.nan], "volatility": [0.10, 0.20, 0.30, 0.15],
         "above_sma200": [1.0, 1.0, 0.0, 0.0], "health_score": [80.0, 60.0, np.nan, 40.0]},
        index=pd.Index(["A", "B", "C", "D"], name="ticker"))
    table["note"] = ""
    return table


@pytest.mark.unit
def test_percentiles_follow_the_direction_of_each_factor():
    ranked = screener.rank(hand_table(), weights={"roe": 1, "volatility": 1})
    # roe: higher is better, among the three rows that have it
    assert ranked.loc["A", "roe_pct"] == pytest.approx(100.0)
    assert ranked.loc["B", "roe_pct"] == pytest.approx(200.0 / 3)
    assert ranked.loc["C", "roe_pct"] == pytest.approx(100.0 / 3)
    assert math.isnan(ranked.loc["D", "roe_pct"])
    # volatility: lower is better, so the calmest row gets the top percentile
    assert ranked.loc["A", "volatility_pct"] == pytest.approx(100.0)
    assert ranked.loc["D", "volatility_pct"] == pytest.approx(75.0)
    assert ranked.loc["B", "volatility_pct"] == pytest.approx(50.0)
    assert ranked.loc["C", "volatility_pct"] == pytest.approx(25.0)


@pytest.mark.unit
def test_ties_share_the_average_percentile():
    ranked = screener.rank(hand_table(), weights={"above_sma200": 1})
    assert ranked.loc["A", "above_sma200_pct"] == pytest.approx(87.5)
    assert ranked.loc["C", "above_sma200_pct"] == pytest.approx(37.5)


@pytest.mark.unit
def test_composite_score_renormalises_weights_over_what_exists():
    ranked = screener.rank(hand_table(), weights={"roe": 1, "volatility": 1})
    assert ranked.loc["A", "score"] == pytest.approx(100.0)
    assert ranked.loc["B", "score"] == pytest.approx((200.0 / 3 + 50.0) / 2)
    assert ranked.loc["C", "score"] == pytest.approx((100.0 / 3 + 25.0) / 2)
    # D has no roe: its score is its volatility percentile alone, over half of the weight
    assert ranked.loc["D", "score"] == pytest.approx(75.0)
    assert ranked.loc["D", "coverage"] == pytest.approx(0.5)
    assert ranked.loc["A", "coverage"] == pytest.approx(1.0)


@pytest.mark.unit
def test_unequal_weights_and_coverage():
    ranked = screener.rank(hand_table(), weights={"roe": 3, "volatility": 1})
    assert ranked.loc["B", "score"] == pytest.approx((3 * 200.0 / 3 + 50.0) / 4)
    assert ranked.loc["D", "coverage"] == pytest.approx(0.25)
    assert ranked.loc["D", "score"] == pytest.approx(75.0)


@pytest.mark.unit
def test_low_coverage_rows_are_kept_flagged_and_listed_last():
    ranked = screener.rank(hand_table(), weights={"roe": 3, "volatility": 1})
    assert list(ranked.index) == ["A", "B", "C", "D"]
    assert "25%" in ranked.loc["D", "note"] and "insufficienti" in ranked.loc["D", "note"]
    assert ranked.loc["A", "note"] == ""
    # D's score (75) beats C's (about 31) but it is flagged and so it goes after C.
    assert ranked.loc["D", "score"] > ranked.loc["C", "score"]


@pytest.mark.unit
def test_group_score_is_the_mean_of_the_available_factor_percentiles():
    ranked = screener.rank(hand_table(), weights={"roe": 1})
    # quality factors available for A: roe (100) and health_score (top of three: 100)
    assert ranked.loc["A", "score_qualita"] == pytest.approx(100.0)
    assert ranked.loc["B", "score_qualita"] == pytest.approx((200.0 / 3 + 200.0 / 3) / 2)
    assert ranked.loc["D", "score_qualita"] == pytest.approx(100.0 / 3)
    assert math.isnan(ranked.loc["A", "score_valore"])
    assert ranked.loc["A", "score_rischio"] == pytest.approx(100.0)


@pytest.mark.unit
def test_filters_are_applied_before_ranking():
    ranked = screener.rank(hand_table(), weights={"roe": 1}, filters={"kinds": ["stock"]})
    assert set(ranked.index) == {"A", "B", "D"}
    assert ranked.loc["A", "roe_pct"] == pytest.approx(100.0)
    assert ranked.loc["B", "roe_pct"] == pytest.approx(50.0)


@pytest.mark.unit
def test_filters_by_kind_sector_min_and_max():
    t = hand_table()
    assert set(screener.rank(t, filters={"kinds": ["ETF"]}).index) == {"C"}
    assert set(screener.rank(t, filters={"sectors": ["technology"]}).index) == {"A", "D"}
    assert set(screener.rank(t, filters={"min": {"roe": 0.15}}).index) == {"A", "B"}
    assert set(screener.rank(t, filters={"max": {"volatility": 0.15}}).index) == {"A", "D"}
    both = screener.rank(t, filters={"kinds": ["stock"], "min": {"health_score": 50},
                                     "max": {"volatility": 0.2}})
    assert set(both.index) == {"A", "B"}
    assert set(screener.rank(t, filters={"kinds": []}).index) == {"A", "B", "C", "D"}
    assert screener.rank(t, filters={"min": {"roe": 5}}).empty


@pytest.mark.unit
def test_a_missing_value_does_not_pass_a_limit():
    ranked = screener.rank(hand_table(), filters={"min": {"roe": 0.0}})
    assert "D" not in ranked.index


@pytest.mark.unit
def test_bad_filters_and_weights_raise_italian_errors():
    t = hand_table()
    with pytest.raises(ValueError, match="Filtro sconosciuto"):
        screener.rank(t, filters={"colour": "red"})
    with pytest.raises(ValueError, match="colonna che non esiste"):
        screener.rank(t, filters={"min": {"nothing": 1}})
    with pytest.raises(ValueError, match="Fattore sconosciuto"):
        screener.rank(t, weights={"magic": 1})
    with pytest.raises(ValueError, match="maggiore di zero"):
        screener.rank(t, weights={"roe": 0})
    with pytest.raises(ValueError, match="maggiore o uguale a zero"):
        screener.rank(t, weights={"roe": -1})


@pytest.mark.unit
def test_rank_does_not_change_the_input_table():
    t = hand_table()
    before = t.copy()
    screener.rank(t, weights={"roe": 1})
    pd.testing.assert_frame_equal(t, before)


@pytest.mark.unit
def test_rank_defaults_to_the_quality_at_a_price_preset():
    t = pd.DataFrame({"kind": ["stock", "stock"], "sector": ["", ""], "mom_12_1": [0.5, 0.1]},
                     index=pd.Index(["X", "Y"], name="ticker"))
    ranked = screener.rank(t)
    expected = screener.PRESETS["qualita_prezzo"]["weights"]
    assert ranked.loc["X", "coverage"] == pytest.approx(expected["mom_12_1"])
    assert ranked.index[0] == "X"


@pytest.mark.unit
def test_ranking_on_real_table_orders_by_momentum(market):
    table, _ = screener.factor_table(market, ["UPUP", "SLOW", "DOWN"])
    ranked = screener.rank(table, weights={"mom_12_1": 1})
    assert list(ranked.index) == ["UPUP", "SLOW", "DOWN"]
    assert ranked["mom_12_1_pct"].tolist() == pytest.approx([100.0, 200.0 / 3, 100.0 / 3])


# --------------------------------------------------------------------------- screen


@pytest.fixture
def hand_screen(monkeypatch):
    """screen() over the hand-made table, with one ticker reported as missing."""
    table = hand_table()
    for key in screener.FACTOR_KEYS:
        if key not in table:
            table[key] = np.nan
    table["price"] = 10.0
    table["price_date"] = "2026-10-30"
    monkeypatch.setattr(screener, "factor_table",
                        lambda store, tickers, **kwargs: (table.copy(), ["ZZZ"]))
    return table


@pytest.mark.unit
@pytest.mark.parametrize("preset", list(screener.PRESETS))
def test_every_preset_runs_and_is_json_safe(hand_screen, preset):
    out = screener.screen(None, ["A", "B", "C", "D", "ZZZ"], preset=preset)
    json.dumps(out, allow_nan=False)
    assert out["preset"] == preset
    assert out["preset_label"] == screener.PRESETS[preset]["label"]
    assert out["missing"] == ["ZZZ"]
    assert sum(out["weights"].values()) == pytest.approx(1.0)
    assert any("passato" in n and "futuri" in n for n in out["notes"])
    assert any("ZZZ" in n for n in out["notes"])
    assert any("indicizzato" in n for n in out["notes"])
    for row in out["rows"]:
        assert next(iter(row)) == "ticker"


@pytest.mark.unit
def test_valore_preset_drops_rows_below_the_health_threshold(hand_screen):
    hand_screen["earnings_yield"] = [0.10, 0.08, 0.20, 0.30]
    out = screener.screen(None, ["A", "B", "C", "D"], preset="valore")
    tickers = [r["ticker"] for r in out["rows"]]
    # C has no health score and D scores 40: neither can be shown to pass the minimum of 50.
    assert tickers == ["A", "B"]
    assert out["total"] == 2
    assert any("salute" in n and "almeno 50,0" in n for n in out["notes"])
    assert any("Dopo i filtri restano 2 strumenti su 4" in n for n in out["notes"])


@pytest.mark.unit
def test_user_filters_add_to_the_preset_and_weights_replace_it(hand_screen):
    out = screener.screen(None, ["A"], preset="valore",
                          filters={"min": {"roe": 0.25}, "kinds": ["stock"]})
    assert out["filters"]["min"] == {"health_score": 50, "roe": 0.25}
    assert [r["ticker"] for r in out["rows"]] == ["A"]
    out = screener.screen(None, ["A"], preset="momentum", weights={"roe": 2, "volatility": 2})
    assert out["weights"] == pytest.approx({"roe": 0.5, "volatility": 0.5})
    assert out["rows"][0]["ticker"] == "A"


@pytest.mark.unit
def test_screen_without_a_preset_uses_the_default_and_says_so(hand_screen):
    out = screener.screen(None, ["A", "B"])
    assert out["preset"] is None
    assert any("Nessun criterio scelto" in n for n in out["notes"])
    custom = screener.screen(None, ["A", "B"], weights={"roe": 1})
    assert any("personalizzato" in n for n in custom["notes"])


@pytest.mark.unit
def test_unknown_preset_raises_an_italian_error(hand_screen):
    with pytest.raises(ValueError, match="Preset sconosciuto"):
        screener.screen(None, ["A"], preset="miracolo")


@pytest.mark.unit
def test_screen_limits_rows_with_top_and_describes_columns(hand_screen):
    out = screener.screen(None, ["A", "B", "C", "D"], weights={"roe": 1, "volatility": 1},
                          top=2)
    assert len(out["rows"]) == 2 and out["total"] == 4
    assert any("primi 2 su 4" in n for n in out["notes"])
    keys = [c["key"] for c in out["columns"]]
    assert keys[0] == "score" and "coverage" in keys and "score_valore" in keys
    for key in screener.FACTOR_KEYS:
        assert key in keys
    for column in out["columns"]:
        assert set(column) == {"key", "label", "group", "fmt", "higher_is_better"}
    by_key = {c["key"]: c for c in out["columns"]}
    assert by_key["volatility"]["higher_is_better"] is False
    assert by_key["roe"]["higher_is_better"] is True
    assert by_key["roe"]["fmt"] == "pct" and by_key["roe"]["label"]
    # weighted factors come first among the factors
    assert keys.index("roe") < keys.index("mom_12_1")
    row = out["rows"][0]
    assert row["ticker"] == "A" and row["score"] == pytest.approx(100.0)
    assert row["roe_pct"] == pytest.approx(100.0)
    assert row["roe"] == pytest.approx(0.30)
    assert row["mom_12_1"] is None


@pytest.mark.unit
def test_screen_notes_warn_about_low_coverage_etfs_and_empty_results(hand_screen):
    out = screener.screen(None, ["A", "B", "C", "D"], weights={"roe": 3, "volatility": 1})
    assert any("meno del 30%" in n for n in out["notes"])
    assert any("ETF e criptovalute" in n for n in out["notes"])
    none_left = screener.screen(None, ["A"], weights={"roe": 1}, filters={"min": {"roe": 9}})
    assert none_left["rows"] == [] and none_left["total"] == 0
    assert any("Nessuno strumento supera i filtri" in n for n in none_left["notes"])


@pytest.mark.unit
def test_screen_flags_stale_prices(hand_screen):
    hand_screen.loc["B", "price_date"] = "2026-09-01"
    out = screener.screen(None, ["A"], weights={"roe": 1})
    assert any("non aggiornati" in n and "B" in n for n in out["notes"])


@pytest.mark.unit
def test_describe_filters_uses_italian_numbers():
    text = screener._describe_filters({"kinds": ["stock", "etf"], "max": {"volatility": 0.2},
                                       "min": {"market_cap": 1234567.0}})
    assert "solo ETF, azioni" in text
    assert "volatilità annua al massimo 20,0%" in text
    assert "market_cap almeno 1.234.567,0" in text


@pytest.mark.unit
def test_screen_on_the_fake_store_end_to_end(market):
    tickers = ["ACME", "UPUP", "SLOW", "DOWN", "SPY", "COIN-USD", "NEVER"]
    out = screener.screen(market, tickers, preset="qualita_prezzo", top=5)
    json.dumps(out, allow_nan=False)
    assert out["missing"] == ["NEVER"]
    assert len(out["rows"]) == 5 and out["total"] == 6
    assert out["rows"][0]["ticker"] == "ACME"
    assert market.fetcher.calls == Counter()
    defensive = screener.screen(market, tickers, preset="difensivo", top=50)
    json.dumps(defensive, allow_nan=False)
    assert {r["ticker"] for r in defensive["rows"]} == set(tickers) - {"NEVER"}
