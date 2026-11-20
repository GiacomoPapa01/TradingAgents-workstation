"""Canonical line items, TTM, ratios, growth, per-share and dividend tables."""

from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd
import pytest

from tradingagents.market import fundamentals as fund
from tradingagents.market.store import DataNotCached, MarketStore, Statements

YEARS = ["2022-12-31", "2023-12-31", "2024-12-31"]
QUARTERS = ["2024-06-30", "2024-09-30", "2024-12-31", "2025-03-31", "2025-06-30"]


def frame(rows: dict[str, list], dates: list[str]) -> pd.DataFrame:
    """A Yahoo-shaped statement: line items as rows, period ends as columns, newest first."""
    df = pd.DataFrame({label: [np.nan if v is None else float(v) for v in values]
                       for label, values in rows.items()},
                      index=pd.DatetimeIndex(pd.to_datetime(dates)))
    df = df.T.astype(float)
    df.index = pd.Index([str(i) for i in df.index], name="item", dtype=str)
    return df.loc[:, sorted(df.columns, reverse=True)]


def empty() -> pd.DataFrame:
    return pd.DataFrame(index=pd.Index([], name="item", dtype=str),
                        columns=pd.DatetimeIndex([]), dtype=float)


def statements(income=None, balance=None, cashflow=None, q_income=None, q_balance=None,
               q_cashflow=None, years=YEARS, quarters=QUARTERS) -> Statements:
    def make(rows, dates):
        return frame(rows, dates) if rows else empty()
    return Statements(
        income_annual=make(income, years), income_quarterly=make(q_income, quarters),
        balance_annual=make(balance, years), balance_quarterly=make(q_balance, quarters),
        cashflow_annual=make(cashflow, years), cashflow_quarterly=make(q_cashflow, quarters))


INCOME = {
    "Total Revenue": [1000, 1100, 1210],
    "Cost Of Revenue": [600, 650, 700],
    "Gross Profit": [400, 450, 510],
    "Operating Income": [150, 170, 200],
    "EBIT": [160, 180, 210],
    "EBITDA": [210, 235, 270],
    "Pretax Income": [140, 160, 190],
    "Tax Provision": [35, 40, 38],
    "Net Income": [105, 120, 152],
    "Interest Expense": [20, 20, 20],
    "Interest Income": [5, 6, 7],
    "Research And Development": [50, 55, 60],
    "Selling General And Administration": [200, 225, 250],
    "Reconciled Depreciation": [50, 55, 60],
    "Diluted EPS": [1.05, 1.2, 1.6],
    "Diluted Average Shares": [100, 100, 95],
}
BALANCE = {
    "Total Assets": [2000, 2200, 2400],
    "Current Assets": [800, 900, 1000],
    "Cash And Cash Equivalents": [200, 250, 300],
    "Cash Cash Equivalents And Short Term Investments": [250, 300, 350],
    "Receivables": [150, 160, 170],
    "Inventory": [100, 110, 120],
    "Net PPE": [700, 750, 800],
    "Goodwill And Other Intangible Assets": [300, 300, 300],
    "Total Liabilities Net Minority Interest": [1200, 1300, 1400],
    "Current Liabilities": [500, 550, 600],
    "Total Debt": [600, 600, 550],
    "Long Term Debt And Capital Lease Obligation": [500, 500, 450],
    "Current Debt And Capital Lease Obligation": [100, 100, 100],
    "Stockholders Equity": [800, 900, 1000],
    "Retained Earnings": [400, 450, 520],
    "Working Capital": [300, 350, 400],
    "Ordinary Shares Number": [100, 98, 95],
    "Minority Interest": [0, 0, 0],
}
CASHFLOW = {
    "Operating Cash Flow": [150, 170, 190],
    "Capital Expenditure": [-50, -60, -70],
    "Free Cash Flow": [100, 110, 120],
    "Cash Dividends Paid": [-40, -44, -50],
    "Repurchase Of Capital Stock": [-10, -20, -30],
    "Issuance Of Capital Stock": [0, 5, 0],
    "Issuance Of Debt": [50, 0, 0],
    "Repayment Of Debt": [-20, 0, -50],
    "Stock Based Compensation": [10, 11, 12],
    "Change In Working Capital": [-5, -10, -15],
}
INFO = {"longName": "Acme S.p.A.", "currency": "EUR", "financialCurrency": "EUR",
        "sector": "Industrials", "industry": "Specialty Industrial Machinery",
        "quoteType": "EQUITY"}

# canonical key -> expected values for 2022, 2023, 2024
EXPECTED = {
    "revenue": [1000, 1100, 1210], "cost_of_revenue": [600, 650, 700],
    "gross_profit": [400, 450, 510], "operating_income": [150, 170, 200],
    "ebit": [160, 180, 210], "ebitda": [210, 235, 270], "pretax_income": [140, 160, 190],
    "tax_provision": [35, 40, 38], "net_income": [105, 120, 152],
    "interest_expense": [20, 20, 20], "interest_income": [5, 6, 7],
    "rd_expense": [50, 55, 60], "sga": [200, 225, 250], "depreciation": [50, 55, 60],
    "eps_diluted": [1.05, 1.2, 1.6], "shares_diluted": [100, 100, 95],
    "total_assets": [2000, 2200, 2400], "current_assets": [800, 900, 1000],
    "cash": [200, 250, 300], "cash_and_investments": [250, 300, 350],
    "receivables": [150, 160, 170], "inventory": [100, 110, 120], "net_ppe": [700, 750, 800],
    "goodwill_intangibles": [300, 300, 300], "total_liabilities": [1200, 1300, 1400],
    "current_liabilities": [500, 550, 600], "total_debt": [600, 600, 550],
    "long_term_debt": [500, 500, 450], "current_debt": [100, 100, 100],
    "equity": [800, 900, 1000], "retained_earnings": [400, 450, 520],
    "working_capital": [300, 350, 400], "shares_outstanding": [100, 98, 95],
    "minority_interest": [0, 0, 0], "net_debt": [350, 300, 200],
    "operating_cash_flow": [150, 170, 190], "capex": [50, 60, 70],
    "free_cash_flow": [100, 110, 120], "dividends_paid": [40, 44, 50],
    "buybacks": [10, 20, 30], "share_issuance": [0, 5, 0], "debt_issuance": [50, 0, 0],
    "debt_repayment": [20, 0, 50], "stock_comp": [10, 11, 12],
    "change_working_capital": [-5, -10, -15],
    "net_income_common": [np.nan, np.nan, np.nan],   # no such row in INCOME
}


def acme(**kw) -> fund.Fundamentals:
    st = statements(kw.pop("income", INCOME), kw.pop("balance", BALANCE),
                    kw.pop("cashflow", CASHFLOW), **kw)
    return fund.build(st, INFO, ticker="ACME")


# ------------------------------------------------------------------ line items


@pytest.mark.unit
def test_every_canonical_item_is_read_and_signs_are_normalised():
    f = acme()
    assert set(EXPECTED) == set(fund.LINE_ITEMS)
    assert list(f.annual.columns) == list(fund.LINE_ITEMS)
    assert list(f.annual.index) == list(pd.to_datetime(YEARS))
    for key, values in EXPECTED.items():
        np.testing.assert_allclose(f.annual[key].to_numpy(), values, err_msg=key)
    for key in ("capex", "dividends_paid", "buybacks", "debt_repayment", "interest_expense"):
        assert fund.LINE_ITEMS[key].absolute
        assert (f.annual[key] >= 0).all()
    assert f.name == "Acme S.p.A." and f.currency == "EUR" and f.price_currency == "EUR"
    assert not f.is_financial and not f.is_reit and not f.is_empty()


@pytest.mark.unit
def test_aliases_first_wins_and_fallbacks_per_period():
    income = {"Operating Revenue": [10, 20, 30], "Net Income": [1, 2, None],
              "Net Income Common Stockholders": [1, 2, 3],
              "Interest Expense Non Operating": [-4, -4, -5]}
    f = fund.build(statements(income=income), {})
    np.testing.assert_allclose(f.annual["revenue"], [10, 20, 30])
    # "Net Income" wins; the newest year comes from a sibling row that reports the same figure.
    np.testing.assert_allclose(f.annual["net_income"], [1, 2, 3])
    # A sibling row that measures something else never fills the gaps.
    other = dict(income, **{"Net Income Common Stockholders": [9, 9, 3]})
    np.testing.assert_allclose(fund.build(statements(income=other), {}).annual["net_income"],
                               [1, 2, np.nan])
    balance = {"Goodwill And Other Intangible Assets": [50, 52, None], "Goodwill": [20, 21, 22],
               "Total Assets": [100, 100, 100]}
    assert math.isnan(fund.build(statements(balance=balance), {}).annual[
        "goodwill_intangibles"].iloc[-1])
    # Interest expense is a positive magnitude even when Yahoo reports it negative.
    np.testing.assert_allclose(f.annual["interest_expense"], [4, 4, 5])
    both = {"Total Revenue": [100, 110, 120], "Operating Revenue": [1, 1, 1]}
    np.testing.assert_allclose(fund.build(statements(income=both), {}).annual["revenue"],
                               [100, 110, 120])


@pytest.mark.unit
def test_outflow_signs_are_flipped_per_row_not_per_cell():
    # Yahoo sometimes derives a quarter by difference and it comes out with the "wrong"
    # sign (ENEL's quarterly interest expense: -155, 1747, -3734, 5172). The magnitude of
    # the year is the absolute value of the signed sum, not the sum of absolute values.
    q_income = {"Total Revenue": [300, 310, 320, 330, 340],
                "Net Income": [40, 41, 42, 43, 44],
                "Interest Expense": [-1065, 5172, -3734, 1747, -155]}
    f = acme(q_income=q_income)
    assert f.latest("interest_expense") == pytest.approx(5172 - 3734 + 1747 - 155)
    np.testing.assert_allclose(f.quarterly["interest_expense"], [-1065, 5172, -3734, 1747, -155])
    cashflow = dict(CASHFLOW, **{"Capital Expenditure": [-50, 10, -70]})
    capex = acme(cashflow=cashflow).annual["capex"]
    np.testing.assert_allclose(capex, [50, -10, 70])     # a year of net disposals stays negative


@pytest.mark.unit
def test_derived_items_when_yahoo_omits_them():
    income = {"Total Revenue": [100, 120, 150], "Cost Of Revenue": [60, 70, 80],
              "EBIT": [20, 25, 30], "Reconciled Depreciation": [5, 6, 7]}
    balance = {"Current Assets": [50, 60, 70], "Current Liabilities": [30, 35, 40],
               "Current Debt": [10, 10, 10], "Long Term Debt": [40, 30, 20],
               "Cash And Cash Equivalents": [15, 16, 17]}
    cashflow = {"Operating Cash Flow": [30, 32, 34], "Capital Expenditure": [-10, -12, -14]}
    f = fund.build(statements(income, balance, cashflow), {})
    np.testing.assert_allclose(f.annual["gross_profit"], [40, 50, 70])
    np.testing.assert_allclose(f.annual["ebitda"], [25, 31, 37])
    np.testing.assert_allclose(f.annual["working_capital"], [20, 25, 30])
    np.testing.assert_allclose(f.annual["total_debt"], [50, 40, 30])
    np.testing.assert_allclose(f.annual["cash_and_investments"], [15, 16, 17])
    np.testing.assert_allclose(f.annual["net_debt"], [35, 24, 13])
    np.testing.assert_allclose(f.annual["free_cash_flow"], [20, 20, 20])
    # Yahoo's own figure is kept where it exists.
    income2 = dict(income, **{"Gross Profit": [41, None, 71]})
    f2 = fund.build(statements(income2, balance, cashflow), {})
    np.testing.assert_allclose(f2.annual["gross_profit"], [41, 50, 71])


@pytest.mark.unit
def test_missing_rows_stay_nan_and_empty_statements_are_empty():
    f = fund.build(statements(income={"Total Revenue": [1, 2, 3]}), {"quoteType": "ETF"})
    assert f.annual["net_income"].isna().all()
    assert math.isnan(f.latest("net_income")) and not f.has("net_income")
    assert f.has("revenue") and f.latest("revenue") == 3
    e = fund.build(statements(), {"longName": "Some ETF", "currency": "USD"}, ticker="SPY")
    assert e.is_empty() and e.annual.empty and e.as_of() is None
    assert fund.ratios(e).empty
    assert math.isnan(fund.growth(e)["revenue"]["cagr"])
    assert fund.per_share(e).empty
    json.dumps(e.to_dict(), allow_nan=False)


@pytest.mark.unit
def test_identity_flags_and_currencies():
    bank = fund.build(statements(), {"sector": "Financial Services",
                                     "industry": "Banks - Regional"})
    insurer = fund.build(statements(), {"sector": "Financial Services",
                                        "industry": "Insurance - Life"})
    exchange = fund.build(statements(), {"sector": "Financial Services",
                                         "industry": "Financial Data & Stock Exchanges"})
    reit = fund.build(statements(), {"sector": "Real Estate", "industry": "REIT - Retail"})
    developer = fund.build(statements(), {"sector": "Real Estate",
                                          "industry": "Real Estate - Development"})
    assert bank.is_financial and insurer.is_financial and not exchange.is_financial
    lender = fund.build(statements(), {"sector": "Financial Services",
                                       "industry": "Mortgage Finance"})
    assert lender.is_financial          # a lender's balance sheet reads like a bank's
    assert reit.is_reit and not developer.is_reit and not reit.is_financial
    lse = fund.build(statements(), {"currency": "GBp", "financialCurrency": "GBP"})
    assert lse.price_currency == "GBP" and lse.currency == "GBP"
    adr = fund.build(statements(), {"currency": "USD", "financialCurrency": "EUR"})
    assert adr.price_currency == "USD" and adr.currency == "EUR"
    plain = fund.build(statements(), {"currency": "USD"}, ticker="X")
    assert plain.currency == "USD" and plain.name == "X"


# ------------------------------------------------------------------ TTM


Q_INCOME = {"Total Revenue": [300, 310, 320, 330, 340], "Net Income": [40, 41, 42, 43, 44],
            "Diluted EPS": [0.4, 0.41, 0.42, 0.43, 0.44],
            "Diluted Average Shares": [96, 95, 95, 94, 94]}
Q_BALANCE = {"Total Assets": [2300, 2350, 2400, 2450, 2500],
             "Stockholders Equity": [950, 980, 1000, 1020, 1050]}
Q_CASHFLOW = {"Operating Cash Flow": [50, 50, 50, 50, 50],
              "Capital Expenditure": [-20, -20, -20, -20, -20]}


@pytest.mark.unit
def test_ttm_sums_four_quarters_and_takes_the_latest_balance():
    f = acme(q_income=Q_INCOME, q_balance=Q_BALANCE, q_cashflow=Q_CASHFLOW)
    assert f.latest("revenue") == pytest.approx(310 + 320 + 330 + 340)
    assert f.latest("net_income") == pytest.approx(41 + 42 + 43 + 44)
    assert f.latest("eps_diluted") == pytest.approx(0.41 + 0.42 + 0.43 + 0.44)
    assert f.latest("shares_diluted") == pytest.approx((95 + 95 + 94 + 94) / 4)
    assert f.latest("capex") == pytest.approx(80)
    assert f.latest("free_cash_flow") == pytest.approx(200 - 80)
    assert f.latest("total_assets") == 2500 and f.latest("equity") == 1050
    # Items without quarters fall back to the last fiscal year (flows) or balance sheet.
    assert f.latest("ebit") == 210 and f.latest("total_debt") == 550
    assert f.as_of() == "2025-06-30"


@pytest.mark.unit
def test_ttm_falls_back_to_the_last_fiscal_year():
    three = {"Net Income": [None, None, 42, 43, 44]}
    f = acme(q_income=three)
    assert f.latest("net_income") == 152
    gap = acme(q_income={"Net Income": [41, None, 42, 43, 44]})
    assert gap.latest("net_income") == 152           # a missing quarter in the window
    older = acme(q_income={"Net Income": [1, 2, 3, 4]},
                 quarters=["2023-12-31", "2024-03-31", "2024-06-30", "2024-09-30"])
    assert older.latest("net_income") == 152         # the fiscal year is more recent


@pytest.mark.unit
def test_ttm_flows_share_one_window_when_the_latest_quarter_is_partly_empty():
    # Yahoo left revenue empty in the newest quarter but kept net income there: every flow
    # must cover the same four quarters, or the net margin mixes two different years.
    q_income = {"Total Revenue": [300, 310, 320, 330, None],
                "Net Income": [40, 41, 42, 43, 44],
                "Diluted EPS": [0.4, 0.41, 0.42, 0.43, 0.44],
                "Diluted Average Shares": [96, 95, 95, 94, 94]}
    f = acme(q_income=q_income)
    assert f.latest("revenue") == pytest.approx(300 + 310 + 320 + 330)
    assert f.latest("net_income") == pytest.approx(40 + 41 + 42 + 43)
    assert f.latest("eps_diluted") == pytest.approx(0.4 + 0.41 + 0.42 + 0.43)
    r = fund.ratios(f, "ttm").iloc[-1]
    assert r["net_margin"] == pytest.approx(166 / 1260)


@pytest.mark.unit
def test_ttm_uses_the_fiscal_year_for_every_flow_when_the_window_is_incomplete():
    # The newest four quarters have revenue and net income, but operating cash flow is
    # missing in one of them: cash conversion would compare different periods, so every
    # flow falls back to the last fiscal year.
    q_income = {"Total Revenue": [300, 310, 320, 330, 340],
                "Net Income": [40, 41, 42, 43, 44]}
    q_cashflow = {"Operating Cash Flow": [50, 50, None, 50, 50],
                  "Capital Expenditure": [-20, -20, -20, -20, -20]}
    f = acme(q_income=q_income, q_cashflow=q_cashflow)
    assert f.latest("revenue") == 1210
    assert f.latest("net_income") == 152
    assert f.latest("operating_cash_flow") == 190
    assert f.latest("free_cash_flow") == 120


@pytest.mark.unit
def test_ttm_items_missing_in_the_window_are_not_taken_from_another_period():
    # SG&A is reported for only three of the four quarters: the trailing figure is unknown,
    # not the fiscal-year one (which covers other months); EPS without quarterly figures in
    # the window comes from net income over the average diluted shares.
    q_income = {"Total Revenue": [300, 310, 320, 330, 340],
                "Net Income": [40, 41, 42, 43, 44],
                "Selling General And Administration": [60, 60, None, 60, 60],
                "Diluted EPS": [0.4, None, 0.42, 0.43, 0.44],
                "Diluted Average Shares": [96, 95, 95, 94, 94]}
    q_cashflow = {"Operating Cash Flow": [50, 50, 50, 50, 50],
                  "Cash Dividends Paid": [-10, -10, None, -10, -10]}
    f = acme(q_income=q_income, q_cashflow=q_cashflow)
    assert f.latest("revenue") == pytest.approx(1300)
    assert math.isnan(f.latest("sga"))
    assert f.latest("eps_diluted") == pytest.approx(170 / ((95 + 95 + 94 + 94) / 4))
    # Items Yahoo never gives by quarter still come from the last fiscal year.
    assert f.latest("ebit") == 210
    # Financing flows are lumpy and Yahoo leaves the quarters without a payment empty: they
    # keep the fiscal-year figure (Ferrari pays its dividend once a year).
    assert f.latest("dividends_paid") == 50


@pytest.mark.unit
def test_ttm_window_closing_on_the_fiscal_year_end_uses_the_year_for_its_gaps():
    quarters = ["2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31"]
    q_income = {"Total Revenue": [300, 300, 300, 310], "Net Income": [38, 38, 38, 38],
                "Selling General And Administration": [60, None, 60, 65]}
    q_cashflow = {"Operating Cash Flow": [47, 47, 48, 48]}
    f = acme(q_income=q_income, q_cashflow=q_cashflow, quarters=quarters)
    assert f.latest("revenue") == pytest.approx(1210)
    assert f.latest("sga") == 250                 # the same twelve months, from the year


@pytest.mark.unit
def test_eps_without_yahoo_figures_uses_the_ordinary_shareholders_earnings():
    # A bank with hybrid capital: 10 of each year's profit goes to coupons, not to the
    # ordinary shares, and Yahoo gives no EPS for the quarters.
    income = {k: v for k, v in INCOME.items() if k != "Diluted EPS"}
    income["Net Income Common Stockholders"] = [95, 110, 142]
    q_income = {"Total Revenue": [300, 310, 320, 330, 340],
                "Net Income": [40, 41, 42, 43, 44],
                "Net Income Common Stockholders": [38, 39, 40, 41, 42],
                "Diluted Average Shares": [None, None, 95, None, None]}
    f = acme(income=income, q_income=q_income)
    np.testing.assert_allclose(fund.per_share(f)["eps"], [95 / 100, 110 / 100, 142 / 95])
    assert f.latest("net_income") == pytest.approx(170)
    assert f.latest("shares_diluted") == pytest.approx(95)     # one quarter is enough for a level
    assert f.latest("eps_diluted") == pytest.approx((39 + 40 + 41 + 42) / 95)


@pytest.mark.unit
def test_stale_values_are_not_reported_as_latest():
    balance = dict(BALANCE, **{"Retained Earnings": [400, None, None]})
    income = dict(INCOME, **{"Research And Development": [50, None, None]})
    f = acme(balance=balance, income=income)
    assert f.annual.loc["2022-12-31", "retained_earnings"] == 400
    assert math.isnan(f.latest("retained_earnings"))  # two years older than the newest balance
    assert math.isnan(f.latest("rd_expense"))
    assert f.latest("equity") == 1000


# ------------------------------------------------------------------ ratios


@pytest.mark.unit
def test_annual_ratios_by_hand():
    r = fund.ratios(acme())
    assert list(r.columns) == list(fund.RATIO_COLUMNS)
    last = r.iloc[-1]
    expected = {
        "gross_margin": 510 / 1210, "operating_margin": 200 / 1210, "net_margin": 152 / 1210,
        "fcf_margin": 120 / 1210, "roe": 152 / 950, "roa": 152 / 2300,
        "roic": 210 * (1 - 0.2) / 1250, "asset_turnover": 1210 / 2300,
        "current_ratio": 1000 / 600, "quick_ratio": (350 + 170) / 600, "cash_ratio": 350 / 600,
        "debt_to_equity": 550 / 1000, "net_debt_to_ebitda": 200 / 270,
        "interest_coverage": 210 / 20, "fcf_conversion": 120 / 152,
        "capex_to_revenue": 70 / 1210, "payout_ratio": 50 / 152, "fcf_payout": 50 / 120,
        "share_change": 95 / 100 - 1, "revenue_growth": 0.1, "net_income_growth": 152 / 120 - 1,
        "eps_growth": 1.6 / 1.2 - 1, "fcf_growth": 120 / 110 - 1,
        "accruals_ratio": (152 - 190) / 2300, "effective_tax_rate": 0.2,
        "sbc_to_revenue": 12 / 1210,
    }
    for key, value in expected.items():
        assert last[key] == pytest.approx(value), key
    first = r.iloc[0]
    assert first["roe"] == pytest.approx(105 / 800)        # closing balance only
    assert math.isnan(first["revenue_growth"])


@pytest.mark.unit
def test_ratios_with_meaningless_denominators_are_nan():
    balance = dict(BALANCE, **{"Stockholders Equity": [800, 900, -50],
                               "Minority Interest": [0, 0, 0]})
    income = dict(INCOME, **{"Net Income": [105, -10, 152], "EBITDA": [210, 235, -5],
                             "Interest Expense": [20, 20, 0]})
    r = fund.ratios(acme(income=income, balance=balance))
    last = r.iloc[-1]
    assert math.isnan(last["debt_to_equity"])
    assert math.isnan(last["net_debt_to_ebitda"])
    assert math.isnan(last["interest_coverage"])
    assert math.isnan(last["net_income_growth"])       # from a loss
    assert math.isnan(r.iloc[1]["payout_ratio"])        # dividends out of a loss
    with pytest.raises(ValueError):
        fund.ratios(acme(), "monthly")


@pytest.mark.unit
def test_debt_to_equity_includes_minority_interest():
    balance = dict(BALANCE, **{"Minority Interest": [0, 0, 100]})
    assert fund.ratios(acme(balance=balance)).iloc[-1]["debt_to_equity"] == \
        pytest.approx(550 / 1100)


@pytest.mark.unit
def test_quarterly_and_ttm_ratios():
    f = acme(q_income=Q_INCOME, q_balance=Q_BALANCE, q_cashflow=Q_CASHFLOW)
    q = fund.ratios(f, "quarterly")
    assert q.iloc[-1]["net_margin"] == pytest.approx(44 / 340)
    assert q.iloc[-1]["roe"] == pytest.approx(44 * 4 / ((1020 + 1050) / 2))
    assert q.iloc[-1]["revenue_growth"] == pytest.approx(340 / 300 - 1)   # same quarter a year ago
    t = fund.ratios(f, "ttm")
    assert len(t) == 1 and t.index[0] == pd.Timestamp("2025-06-30")
    # opening balance = the quarter a year before the latest one
    assert t.iloc[0]["roe"] == pytest.approx(170 / ((950 + 1050) / 2))
    assert t.iloc[0]["roa"] == pytest.approx(170 / ((2300 + 2500) / 2))
    assert math.isnan(t.iloc[0]["revenue_growth"])


# ------------------------------------------------------------------ growth and per share


@pytest.mark.unit
def test_growth_by_hand():
    g = fund.growth(acme())
    years = (pd.Timestamp("2024-12-31") - pd.Timestamp("2022-12-31")).days / 365.25
    assert g["revenue"]["cagr"] == pytest.approx(1.21 ** (1 / years) - 1)
    assert g["revenue"]["years"] == pytest.approx(round(years, 2))
    assert g["revenue"]["positive_years"] == 2 and g["revenue"]["observations"] == 3
    assert g["net_income"]["last_yoy"] == pytest.approx(152 / 120 - 1)
    assert g["eps_diluted"]["cagr"] == pytest.approx((1.6 / 1.05) ** (1 / years) - 1)
    assert g["free_cash_flow"]["cagr"] == pytest.approx(1.2 ** (1 / years) - 1)
    loss = fund.growth(acme(income=dict(INCOME, **{"Net Income": [-5, 120, 152]})))
    assert math.isnan(loss["net_income"]["cagr"])
    assert loss["net_income"]["positive_years"] == 2


@pytest.mark.unit
def test_per_share_by_hand():
    ps = fund.per_share(acme())
    last = ps.iloc[-1]
    assert list(ps.columns) == ["eps", "fcf_per_share", "book_per_share", "revenue_per_share",
                                "dividends_per_share"]
    assert last["eps"] == pytest.approx(1.6)
    assert last["fcf_per_share"] == pytest.approx(120 / 95)
    assert last["book_per_share"] == pytest.approx(1000 / 95)
    assert last["revenue_per_share"] == pytest.approx(1210 / 95)
    assert last["dividends_per_share"] == pytest.approx(50 / 95)
    no_eps = fund.per_share(acme(income={k: v for k, v in INCOME.items() if k != "Diluted EPS"}))
    assert no_eps.iloc[0]["eps"] == pytest.approx(105 / 100)


# ------------------------------------------------------------------ dividends


def price_frame(payments: dict[str, float], start="2019-01-01", end="2024-06-28") -> pd.DataFrame:
    idx = pd.bdate_range(start, end, name="date")
    df = pd.DataFrame({"close": 10.0, "dividend": 0.0}, index=idx)
    for day, amount in payments.items():
        df.loc[pd.Timestamp(day), "dividend"] = amount
    return df


def quarterly_payments(per_year: dict[int, float]) -> dict[str, float]:
    out = {}
    for year, each in per_year.items():
        for month in (3, 6, 9, 12):
            out[str(pd.Timestamp(year=year, month=month, day=15) + pd.offsets.BDay(0))] = each
    return out


@pytest.mark.unit
def test_dividend_history_and_streak():
    pay = quarterly_payments({2019: 0.25, 2020: 0.26, 2021: 0.24, 2022: 0.25, 2023: 0.275})
    pay.update({"2024-03-15": 0.28, "2024-06-14": 0.28})
    h = fund.dividend_history(price_frame(pay))
    assert list(h.index) == [2019, 2020, 2021, 2022, 2023, 2024]
    np.testing.assert_allclose(h["dps"], [1.0, 1.04, 0.96, 1.0, 1.1, 0.56])
    assert list(h["payments"]) == [4, 4, 4, 4, 4, 2]
    assert h.loc[2020, "growth"] == pytest.approx(0.04)
    assert math.isnan(h.loc[2019, "growth"])
    assert list(h["complete"]) == [True] * 5 + [False]
    s = fund.dividend_streak(h)
    assert s["years_paid"] == 5 and s["years_without_cut"] == 2   # 2021 was a cut
    assert s["last_dps"] == pytest.approx(1.1) and s["last_year"] == 2023
    assert math.isnan(s["cagr_5y"])                                # needs six complete years


@pytest.mark.unit
def test_dividend_streak_cagr_tolerance_and_gaps():
    pay = quarterly_payments({2018: 0.25, 2019: 0.2499, 2020: 0.3, 2021: 0.32, 2022: 0.35,
                              2023: 0.375})
    h = fund.dividend_history(price_frame(pay, start="2018-01-01", end="2023-12-29"))
    assert h["complete"].all()
    s = fund.dividend_streak(h)
    assert s["years_paid"] == 6 and s["years_without_cut"] == 6   # -0.04% is not a cut
    assert s["cagr_5y"] == pytest.approx((1.5 / 1.0) ** (1 / 5) - 1)
    gap = quarterly_payments({2018: 0.25, 2019: 0.25, 2021: 0.25, 2022: 0.25, 2023: 0.25})
    hg = fund.dividend_history(price_frame(gap, start="2018-01-01", end="2023-12-29"))
    assert hg.loc[2020, "dps"] == 0 and hg.loc[2020, "payments"] == 0
    sg = fund.dividend_streak(hg)
    assert sg["years_paid"] == 3 and sg["years_without_cut"] == 3
    none = fund.dividend_history(price_frame({}))
    assert none.empty and fund.dividend_streak(none)["years_paid"] == 0


# ------------------------------------------------------------------ store and JSON


class FakeFetcher:
    def __init__(self, infos, statement_frames, histories=None):
        self.infos, self.frames, self.histories = infos, statement_frames, histories or {}

    def history(self, symbol):
        return self.histories.get(symbol, pd.DataFrame()).copy()

    def history_many(self, symbols):
        return {s: self.histories[s].copy() for s in symbols if s in self.histories}

    def info(self, symbol):
        return dict(self.infos.get(symbol, {}))

    def statements(self, symbol):
        return dict(self.frames.get(symbol, {}))

    def calendar(self, symbol):
        return {}

    def earnings(self, symbol):
        return pd.DataFrame()

    def fund(self, symbol):
        return {}


def yahoo_history(n=5):
    idx = pd.date_range("2024-01-02", periods=n, freq="B")
    close = 100.0 + np.arange(n)
    return pd.DataFrame({"Open": close, "High": close, "Low": close, "Close": close,
                         "Adj Close": close, "Volume": 1000.0, "Dividends": 0.0,
                         "Stock Splits": 0.0}, index=idx)


@pytest.mark.unit
def test_load_through_the_store(tmp_path):
    st = statements(INCOME, BALANCE, CASHFLOW)
    raw = {"income_annual": st.income_annual, "balance_annual": st.balance_annual,
           "cashflow_annual": st.cashflow_annual}
    fetcher = FakeFetcher(
        infos={"ACME": INFO, "SPY": {"quoteType": "ETF", "currency": "USD",
                                    "longName": "SPDR S&P 500"}},
        statement_frames={"ACME": raw},
        histories={"ACME": yahoo_history(), "SPY": yahoo_history()})
    store = MarketStore(tmp_path, fetcher=fetcher)
    f = fund.load(store, "ACME")
    np.testing.assert_allclose(f.annual["net_income"], [105, 120, 152])
    assert f.ticker == "ACME" and f.latest("net_income") == 152
    offline = fund.load(store, "ACME", offline=True)
    assert offline.latest("revenue") == 1210
    store.prices("SPY")
    store.info("SPY")
    etf = fund.load(store, "SPY", offline=True)          # statements never downloaded
    assert etf.is_empty() and etf.name == "SPDR S&P 500"
    fetcher.infos["NEWCO"] = {"quoteType": "EQUITY", "currency": "USD"}
    fetcher.histories["NEWCO"] = yahoo_history()
    store.prices("NEWCO")
    store.info("NEWCO")
    with pytest.raises(DataNotCached):
        fund.load(store, "NEWCO", offline=True)          # a company without its statements


@pytest.mark.unit
def test_to_dict_is_json_safe():
    f = acme(q_income=Q_INCOME, q_balance=Q_BALANCE, q_cashflow=Q_CASHFLOW)
    d = f.to_dict()
    text = json.dumps(d, allow_nan=False)
    assert "NaN" not in text
    assert d["annual"]["dates"][-1] == "2024-12-31"
    assert d["ttm"]["revenue"] == 1300 and d["labels"]["revenue"] == "Ricavi"
    assert d["as_of"] == "2025-06-30"
