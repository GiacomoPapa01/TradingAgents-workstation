"""Valuation: multiples, own history, two-stage DCF, reverse DCF, scenarios and analyse()."""

from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd
import pytest

from tradingagents.dataflows.errors import NoMarketDataError
from tradingagents.market import fundamentals as fund
from tradingagents.market.store import DataNotCached, Statements
from tradingagents.quant import valuation as val
from tradingagents.quant.util import to_jsonable
from tradingagents.quant.valuation import DcfInputs

YEARS = ["2022-12-31", "2023-12-31", "2024-12-31"]
_FRAMES = {"income": "income_annual", "balance": "balance_annual", "cashflow": "cashflow_annual"}

BASE_VALUES = {
    "revenue": [800, 900, 1000],
    "net_income": [100, 150, 200],
    "eps_diluted": [1.0, 1.5, 2.0],
    "shares_diluted": [100, 100, 100],
    "shares_outstanding": [100, 100, 100],
    "equity": [400, 450, 500],
    "total_debt": [150, 140, 130],
    "cash_and_investments": [40, 40, 30],
    "minority_interest": [0, 0, 20],
    "free_cash_flow": [50, 60, 80],
    "ebitda": [150, 180, 200],
    "dividends_paid": [20, 25, 30],
}


def empty() -> pd.DataFrame:
    return pd.DataFrame(index=pd.Index([], name="item", dtype=str),
                        columns=pd.DatetimeIndex([]), dtype=float)


def statements(values: dict[str, list], dates=YEARS) -> Statements:
    rows: dict[str, dict[str, list]] = {"income": {}, "balance": {}, "cashflow": {}}
    for key, vals in values.items():
        item = fund.LINE_ITEMS[key]
        rows[item.statement][item.aliases[0]] = vals
    cols = pd.DatetimeIndex(pd.to_datetime(dates))
    frames = {}
    for statement, key in _FRAMES.items():
        if not rows[statement]:
            frames[key] = empty()
            continue
        df = pd.DataFrame({label: [float(v) for v in vals] for label, vals in
                           rows[statement].items()}, index=cols).T
        df.index = pd.Index(list(df.index), name="item", dtype=str)
        frames[key] = df.loc[:, sorted(df.columns, reverse=True)].astype(float)
    return Statements(income_annual=frames["income_annual"], income_quarterly=empty(),
                      balance_annual=frames["balance_annual"], balance_quarterly=empty(),
                      cashflow_annual=frames["cashflow_annual"], cashflow_quarterly=empty())


def info_for(**extra) -> dict:
    info = {"longName": "Test S.p.A.", "currency": "USD", "financialCurrency": "USD",
            "sector": "Industrials", "industry": "Specialty Industrial Machinery"}
    info.update(extra)
    return info


def company(values=None, *, dates=YEARS, **info_extra) -> fund.Fundamentals:
    return fund.build(statements(values or BASE_VALUES, dates), info_for(**info_extra),
                      ticker="TEST")


def staircase_prices() -> pd.DataFrame:
    """Daily closes that jump at each year end so that look-ahead would show."""
    index = pd.bdate_range("2022-01-03", "2025-03-31")
    close = np.where(index <= "2022-12-31", 10.0,
                     np.where(index <= "2023-12-31", 20.0,
                              np.where(index <= "2024-12-31", 30.0, 40.0)))
    return pd.DataFrame({"close": close}, index=pd.DatetimeIndex(index, name="date"))


def inputs(**kw) -> DcfInputs:
    base = {"base_fcf": 100.0, "growth_1": 0.10, "growth_2": 0.05, "terminal_growth": 0.02,
            "discount_rate": 0.08, "net_debt": 0.0, "shares": 10.0, "years_1": 5, "years_2": 5}
    base.update(kw)
    return DcfInputs(**base)


# ------------------------------------------------------------------ DCF

@pytest.mark.unit
def test_dcf_zero_growth_perpetuity_is_cash_flow_over_rate():
    res = val.dcf(inputs(base_fcf=100, growth_1=0, growth_2=0, terminal_growth=0,
                         discount_rate=0.10, shares=1))
    assert res["applicable"] is True
    assert res["enterprise_value"] == pytest.approx(1000.0)
    assert res["value_per_share"] == pytest.approx(1000.0)
    assert res["pv_explicit"] + res["pv_terminal"] == pytest.approx(res["enterprise_value"])


@pytest.mark.unit
def test_dcf_two_stage_matches_hand_computation():
    res = val.dcf(DcfInputs(base_fcf=100, growth_1=0.10, growth_2=0.05, terminal_growth=0.02,
                            discount_rate=0.08, net_debt=50, shares=10, years_1=2, years_2=1))
    f1, f2, f3 = 110.0, 121.0, 127.05
    pv_explicit = f1 / 1.08 + f2 / 1.08**2 + f3 / 1.08**3
    terminal = f3 * 1.02 / (0.08 - 0.02)
    pv_terminal = terminal / 1.08**3
    assert res["pv_explicit"] == pytest.approx(pv_explicit)
    assert res["terminal_value"] == pytest.approx(terminal)
    assert res["pv_terminal"] == pytest.approx(pv_terminal)
    assert res["enterprise_value"] == pytest.approx(pv_explicit + pv_terminal)
    assert res["equity_value"] == pytest.approx(pv_explicit + pv_terminal - 50)
    assert res["value_per_share"] == pytest.approx((pv_explicit + pv_terminal - 50) / 10)
    assert res["terminal_share"] == pytest.approx(pv_terminal / (pv_explicit + pv_terminal))
    table = res["table"]
    assert list(table.columns) == ["year", "fcf", "discount_factor", "pv"]
    assert table["year"].tolist() == [1, 2, 3]
    assert table["fcf"].tolist() == pytest.approx([f1, f2, f3])
    assert table["discount_factor"].iloc[2] == pytest.approx(1 / 1.08**3)


@pytest.mark.unit
def test_dcf_rejects_invalid_assumptions_in_italian():
    with pytest.raises(ValueError, match="tasso di sconto"):
        val.dcf(inputs(discount_rate=0.02, terminal_growth=0.02))
    with pytest.raises(ValueError, match="tasso di sconto"):
        val.dcf(inputs(discount_rate=0.01, terminal_growth=0.02))
    with pytest.raises(ValueError, match="azioni"):
        val.dcf(inputs(shares=0))
    with pytest.raises(ValueError, match="azioni"):
        val.dcf(inputs(shares=-5))
    with pytest.raises(ValueError):
        val.dcf(inputs(years_1=0))


@pytest.mark.unit
def test_dcf_on_non_positive_cash_flow_is_flagged_not_raised():
    for base in (0.0, -50.0):
        res = val.dcf(inputs(base_fcf=base))
        assert res["applicable"] is False
        assert "Non applicabile" in res["note"]
        assert math.isnan(res["value_per_share"])
        assert len(res["table"]) == 0
    assert math.isnan(val.reverse_dcf(10.0, inputs(base_fcf=-5)))
    assert val.dcf_sensitivity(inputs(base_fcf=-5)).isna().all().all()


@pytest.mark.unit
def test_sensitivity_grid_shape_and_monotonicity():
    grid = val.dcf_sensitivity(inputs())
    assert grid.shape == (5, 5)
    assert grid.index.name == "growth_1" and grid.columns.name == "discount_rate"
    assert grid.index.tolist() == pytest.approx([0.06, 0.08, 0.10, 0.12, 0.14])
    assert grid.columns.tolist() == pytest.approx([0.06, 0.07, 0.08, 0.09, 0.10])
    values = grid.to_numpy()
    assert (np.diff(values, axis=1) < 0).all()  # a higher discount rate lowers the value
    assert (np.diff(values, axis=0) > 0).all()  # more growth raises it
    centre = val.dcf(inputs())["value_per_share"]
    assert grid.iloc[2, 2] == pytest.approx(centre)


@pytest.mark.unit
def test_sensitivity_custom_axes_and_invalid_cells():
    grid = val.dcf_sensitivity(inputs(), growths=[0.0, 0.05], discounts=[0.02, 0.06, 0.09])
    assert grid.shape == (2, 3)
    assert grid.iloc[:, 0].isna().all()  # discount equal to the terminal growth
    assert grid.iloc[:, 1:].notna().all().all()


@pytest.mark.unit
def test_reverse_dcf_recovers_the_growth_that_made_the_price():
    base = inputs(net_debt=30.0)
    for g in (-0.05, 0.0, 0.07, 0.25):
        price = val.dcf(DcfInputs(**{**base.__dict__, "growth_1": g, "growth_2": g / 2}))[
            "value_per_share"]
        assert val.reverse_dcf(price, base) == pytest.approx(g, abs=1e-6)


@pytest.mark.unit
def test_reverse_dcf_is_nan_outside_the_search_range():
    assert math.isnan(val.reverse_dcf(1e12, inputs()))
    assert math.isnan(val.reverse_dcf(1e-9, inputs(net_debt=1e6)))
    assert math.isnan(val.reverse_dcf(float("nan"), inputs()))


# ------------------------------------------------------------------ rules of thumb

@pytest.mark.unit
def test_graham_number_by_hand():
    assert val.graham_number(2.0, 11.25) == pytest.approx(math.sqrt(22.5 * 2.0 * 11.25))
    assert val.graham_number(2.0, 11.25) == pytest.approx(22.5)
    assert math.isnan(val.graham_number(-1.0, 10.0))
    assert math.isnan(val.graham_number(2.0, 0.0))
    assert math.isnan(val.graham_number(float("nan"), 10.0))


@pytest.mark.unit
def test_justified_pb_by_hand():
    assert val.justified_pb(0.12, 0.03, 0.09) == pytest.approx(1.5)
    assert val.justified_pb(0.05, 0.02, 0.09) == pytest.approx(3 / 7)
    assert math.isnan(val.justified_pb(0.12, 0.09, 0.09))
    assert math.isnan(val.justified_pb(0.12, 0.10, 0.09))
    assert math.isnan(val.justified_pb(0.01, 0.03, 0.09))  # negative result is not meaningful


# ------------------------------------------------------------------ default inputs and scenarios

@pytest.mark.unit
def test_default_inputs_follow_the_documented_rules():
    f = company()
    d = val.default_inputs(f, {"beta": 1.0})
    years = (pd.Timestamp("2024-12-31") - pd.Timestamp("2022-12-31")).days / 365.25
    cagr = (1000 / 800) ** (1 / years) - 1
    assert d.base_fcf == pytest.approx((50 + 60 + 80) / 3)
    assert d.growth_1 == pytest.approx(cagr)
    assert d.growth_2 == pytest.approx(cagr / 2)
    assert d.terminal_growth == 0.02
    assert d.discount_rate == pytest.approx(0.08)
    # Net debt 130 - 30 plus the 20 of equity that belongs to minority holders: the free
    # cash flow is consolidated, so their share is a claim ahead of the ordinary shareholders
    # (the same bridge that multiples() uses for the enterprise value).
    assert d.net_debt == pytest.approx(120.0)
    assert d.shares == pytest.approx(100.0)
    assert val.default_inputs(f, {"beta": 0.5}).discount_rate == pytest.approx(0.06)
    assert val.default_inputs(f, {"beta": 2.0}).discount_rate == pytest.approx(0.12)
    assert val.default_inputs(f, None).discount_rate == pytest.approx(0.08)


@pytest.mark.unit
def test_default_growth_is_clipped_between_zero_and_fifteen_percent():
    fast = company({**BASE_VALUES, "revenue": [100, 300, 900]})
    assert val.default_inputs(fast, {}).growth_1 == pytest.approx(0.15)
    shrinking = company({**BASE_VALUES, "revenue": [1000, 900, 800]})
    assert val.default_inputs(shrinking, {}).growth_1 == 0.0


@pytest.mark.unit
def test_default_base_cash_flow_uses_ttm_when_fewer_than_three_years():
    f = company({**BASE_VALUES, "free_cash_flow": [50, 60, 80]}, dates=YEARS)
    short = fund.build(statements({k: v[1:] for k, v in BASE_VALUES.items()}, YEARS[1:]),
                       info_for(), ticker="T")
    assert val.default_inputs(f, {}).base_fcf == pytest.approx(190 / 3)
    assert val.default_inputs(short, {}).base_fcf == pytest.approx(80.0)


@pytest.mark.unit
def test_scenarios_follow_the_rules_and_are_ordered():
    f = company()
    sc = val.scenarios(f, {"beta": 1.0}, price=20.0)
    assert list(sc) == ["prudente", "base", "ottimista"]
    base = val.default_inputs(f, {"beta": 1.0})
    assert sc["base"]["inputs"]["growth_1"] == pytest.approx(base.growth_1, abs=1e-5)
    assert sc["prudente"]["inputs"]["growth_1"] == pytest.approx(base.growth_1 * 2 / 3, abs=1e-5)
    assert sc["prudente"]["inputs"]["discount_rate"] == pytest.approx(0.09, abs=1e-5)
    assert sc["ottimista"]["inputs"]["growth_1"] == pytest.approx(base.growth_1 * 4 / 3, abs=1e-5)
    assert sc["ottimista"]["inputs"]["discount_rate"] == pytest.approx(0.07, abs=1e-5)
    p, b, o = (sc[k]["value_per_share"] for k in ("prudente", "base", "ottimista"))
    assert p <= b <= o
    assert p < o
    assert b == pytest.approx(val.dcf(base)["value_per_share"])
    for entry in sc.values():
        assert entry["margin_of_safety"] == pytest.approx(entry["value_per_share"] / 20.0 - 1)
        assert entry["disclaimer"] == "stima, non previsione"


@pytest.mark.unit
def test_optimistic_scenario_is_capped_and_floored():
    f = company()
    base = DcfInputs(base_fcf=100, growth_1=0.15, growth_2=0.075, terminal_growth=0.02,
                     discount_rate=0.06, net_debt=0, shares=10)
    sc = val.scenarios(f, {}, price=10.0, base=base)
    assert sc["ottimista"]["inputs"]["growth_1"] == pytest.approx(0.20, abs=1e-5)
    assert sc["ottimista"]["inputs"]["discount_rate"] == pytest.approx(0.06, abs=1e-5)
    assert sc["prudente"]["inputs"]["growth_1"] == pytest.approx(0.10, abs=1e-5)
    assert sc["prudente"]["value_per_share"] <= sc["base"]["value_per_share"] <= \
        sc["ottimista"]["value_per_share"]


@pytest.mark.unit
def test_scenarios_differ_from_the_base_even_without_growth():
    f = company()
    base = DcfInputs(base_fcf=100, growth_1=0.0, growth_2=0.0, terminal_growth=0.02,
                     discount_rate=0.06, net_debt=0, shares=10)
    sc = val.scenarios(f, {}, price=10.0, base=base)
    assert sc["prudente"]["inputs"]["growth_1"] == pytest.approx(-0.01, abs=1e-6)
    assert sc["ottimista"]["inputs"]["growth_1"] == pytest.approx(0.01, abs=1e-6)
    p, b, o = (sc[k]["value_per_share"] for k in ("prudente", "base", "ottimista"))
    assert p < b < o


@pytest.mark.unit
def test_dcf_equity_bridge_subtracts_minority_interest_in_analyse():
    values = {**BASE_VALUES, "minority_interest": [0, 0, 500]}
    out = val.analyse(stock_store(values, info=info_for(beta=1.0)), "TEST", offline=True)
    assert out["dcf"]["inputs"]["net_debt"] == pytest.approx(100.0 + 500.0)
    assert any("terzi" in n for n in out["notes"])


@pytest.mark.unit
def test_analyse_explains_a_negative_value_per_share():
    # Tiny free cash flow against a large debt: the equity left by the DCF is below zero.
    values = {**BASE_VALUES, "free_cash_flow": [2, 2, 2], "total_debt": [3000, 3000, 3000]}
    out = val.analyse(stock_store(values, info=info_for(beta=1.0)), "TEST", offline=True)
    json.dumps(out, allow_nan=False)
    assert out["dcf"]["result"]["value_per_share"] < 0
    assert any("negativ" in n and "debito" in n for n in out["notes"])
    assert out["implied_growth"]["growth_1"] is None or out["implied_growth"]["growth_1"] > 0


@pytest.mark.unit
def test_italian_texts_of_the_valuation():
    assert val._art("il", "87%") == "l'87%" and val._art("il", "65%") == "il 65%"
    assert val._art("nel", "80%") == "nell'80%" and val._art("nel", "18%") == "nel 18%"
    history = {"current": {"pe": 20.0, "ps": 2.0, "pb": 3.0, "p_fcf": 10.0},
               "median": {"pe": 15.0, "ps": 2.0, "pb": 4.0, "p_fcf": 10.0},
               "percentile": {"pe": 80.0, "ps": 50.0, "pb": 0.0, "p_fcf": 100.0}}
    r = val._history_readings(history)
    assert "più alto della mediana" in r["pe"] and "nell'80% degli anni" in r["pe"]
    assert "uguale alla mediana" in r["ps"] and "nel 50% degli anni" in r["ps"]
    assert "più basso della mediana" in r["pb"]
    overrides = {"growth_1": 0.0, "growth_2": 0.0, "discount_rate": 0.06, "years_1": 2,
                 "years_2": 1}
    out = val.analyse(stock_store(), "TEST", overrides=overrides, offline=True)
    share = out["dcf"]["result"]["terminal_share"]
    assert 0.8 <= share < 0.9
    assert any(n.startswith("L'8") and "valore finale" in n for n in out["notes"])
    assert not any(" di la " in n or " a la " in n or "Il 8" in n for n in out["notes"])


@pytest.mark.unit
def test_scenario_values_are_converted_to_the_price_currency():
    f = company()
    plain = val.scenarios(f, {}, price=20.0)
    converted = val.scenarios(f, {}, price=20.0, fx_to_statement=2.0)
    for key in plain:
        assert converted[key]["value_per_share_statement"] == pytest.approx(
            plain[key]["value_per_share_statement"])
        assert converted[key]["value_per_share"] == pytest.approx(
            plain[key]["value_per_share"] / 2.0)


# ------------------------------------------------------------------ multiples

@pytest.mark.unit
def test_multiples_by_hand():
    f = company()
    m = val.multiples(f, price=20.0, info={"dividendRate": 0.5, "forwardPE": 8.0})
    assert m["market_cap"] == pytest.approx(2000.0)
    assert m["pe_ttm"] == pytest.approx(10.0)
    assert m["earnings_yield"] == pytest.approx(0.10)
    assert m["pe_forward"] == pytest.approx(8.0)
    assert m["p_sales"] == pytest.approx(2.0)
    assert m["p_book"] == pytest.approx(4.0)
    assert m["p_fcf"] == pytest.approx(25.0)
    assert m["fcf_yield"] == pytest.approx(0.04)
    assert m["enterprise_value"] == pytest.approx(2000 + 100 + 20)
    assert m["ev_ebitda"] == pytest.approx(2120 / 200)
    assert m["ev_sales"] == pytest.approx(2.12)
    assert m["dividend_yield"] == pytest.approx(0.025)
    years = (pd.Timestamp("2024-12-31") - pd.Timestamp("2022-12-31")).days / 365.25
    eps_cagr = 2.0 ** (1 / years) - 1
    assert m["peg"] == pytest.approx(10.0 / (eps_cagr * 100))


@pytest.mark.unit
def test_multiples_convert_the_price_into_the_statement_currency():
    f = company()
    m = val.multiples(f, price=20.0, fx_to_statement=1.5, info={"dividendRate": 0.5})
    assert m["market_cap"] == pytest.approx(3000.0)
    assert m["pe_ttm"] == pytest.approx(15.0)
    assert m["p_book"] == pytest.approx(6.0)
    assert m["p_sales"] == pytest.approx(3.0)
    assert m["ev_ebitda"] == pytest.approx((3000 + 120) / 200)
    assert m["dividend_yield"] == pytest.approx(0.025)  # a ratio of two price-currency amounts
    given = val.multiples(f, price=20.0, fx_to_statement=1.5, market_cap=4000.0)
    assert given["market_cap"] == pytest.approx(6000.0)
    assert given["p_book"] == pytest.approx(12.0)


@pytest.mark.unit
def test_multiples_dividend_yield_falls_back_on_dividends_paid():
    m = val.multiples(company(), price=20.0)
    assert m["dividend_yield"] == pytest.approx(30 / 2000)
    assert val.multiples(company(), price=20.0, info={"dividendRate": 0})["dividend_yield"] == 0.0


@pytest.mark.unit
def test_multiples_negative_earnings_and_financials():
    loss = company({**BASE_VALUES, "eps_diluted": [1.0, 0.5, -2.0],
                    "net_income": [100, 50, -200], "free_cash_flow": [50, 20, -80]})
    m = val.multiples(loss, price=20.0)
    assert math.isnan(m["pe_ttm"])
    assert m["earnings_yield"] == pytest.approx(-0.10)
    assert math.isnan(m["p_fcf"])
    assert m["fcf_yield"] == pytest.approx(-0.04)
    bank = company(sector="Financial Services", industry="Banks - Regional")
    mb = val.multiples(bank, price=20.0)
    assert math.isnan(mb["ev_ebitda"]) and math.isnan(mb["ev_sales"])
    assert mb["p_book"] == pytest.approx(4.0)
    # A bank's free cash flow moves with deposits and loans: no price/cash multiples.
    assert math.isnan(mb["p_fcf"]) and math.isnan(mb["fcf_yield"])
    hb = val.historical_multiples(bank, staircase_prices())
    assert hb["table"]["p_fcf"].isna().all() and math.isnan(hb["current"]["p_fcf"])
    assert hb["table"]["pe"].notna().all()


@pytest.mark.unit
def test_multiples_without_a_usable_rate_are_nan():
    m = val.multiples(company(), price=20.0, fx_to_statement=float("nan"))
    assert math.isnan(m["pe_ttm"]) and math.isnan(m["p_book"]) and math.isnan(m["ev_ebitda"])


# ------------------------------------------------------------------ historical multiples

@pytest.mark.unit
def test_historical_multiples_use_the_last_close_on_or_before_period_end():
    h = val.historical_multiples(company(), staircase_prices())
    table = h["table"]
    assert table["price"].tolist() == [10.0, 20.0, 30.0]  # 2022-12-31 is a Saturday
    assert table["pe"].tolist() == pytest.approx([10.0, 20 / 1.5, 15.0])
    assert table["ps"].tolist() == pytest.approx([10 / 8, 20 / 9, 30 / 10])
    assert table["pb"].tolist() == pytest.approx([10 / 4, 20 / 4.5, 30 / 5])
    assert table["p_fcf"].tolist() == pytest.approx([10 / 0.5, 20 / 0.6, 30 / 0.8])
    assert h["current"]["pe"] == pytest.approx(20.0)  # latest close 40, TTM EPS 2
    assert h["current"]["pb"] == pytest.approx(8.0)
    assert h["median"]["pe"] == pytest.approx(20 / 1.5)
    assert h["low"]["pe"] == pytest.approx(10.0)
    assert h["high"]["pe"] == pytest.approx(15.0)
    assert h["percentile"]["pe"] == pytest.approx(100.0)
    assert h["count"]["pe"] == 3


@pytest.mark.unit
def test_historical_multiples_ignore_later_prices():
    prices = staircase_prices()
    first = val.historical_multiples(company(), prices)["table"]
    altered = prices.copy()
    altered.loc[altered.index > "2023-12-31", "close"] = 999.0
    second = val.historical_multiples(company(), altered)["table"]
    pd.testing.assert_frame_equal(first.iloc[:2], second.iloc[:2])


@pytest.mark.unit
def test_historical_multiples_apply_the_currency_rate():
    plain = val.historical_multiples(company(), staircase_prices())
    converted = val.historical_multiples(company(), staircase_prices(), fx_to_statement=2.0)
    assert converted["table"]["pe"].tolist() == pytest.approx(
        [2 * x for x in plain["table"]["pe"]])
    assert converted["table"]["price"].tolist() == plain["table"]["price"].tolist()
    assert converted["current"]["pe"] == pytest.approx(2 * plain["current"]["pe"])


@pytest.mark.unit
def test_percentile_needs_three_years():
    two = company({k: v[1:] for k, v in BASE_VALUES.items()}, dates=YEARS[1:])
    h = val.historical_multiples(two, staircase_prices())
    assert len(h["table"]) == 2
    assert math.isnan(h["percentile"]["pe"])
    assert h["median"]["pe"] == pytest.approx((20 / 1.5 + 15.0) / 2)
    assert h["current"]["pe"] == pytest.approx(20.0)


@pytest.mark.unit
def test_percentile_places_the_current_value_inside_the_history():
    cheap = company({**BASE_VALUES, "eps_diluted": [1.0, 1.5, 4.0]})
    h = val.historical_multiples(cheap, staircase_prices())
    # yearly P/E: 10, 13.33, 7.5; today 40 / 4 = 10 -> two of three values are at or below it
    assert h["current"]["pe"] == pytest.approx(10.0)
    assert h["percentile"]["pe"] == pytest.approx(200 / 3)


@pytest.mark.unit
def test_historical_multiples_survive_empty_inputs():
    empty_prices = pd.DataFrame({"close": pd.Series(dtype=float)},
                                index=pd.DatetimeIndex([], name="date"))
    h = val.historical_multiples(company(), empty_prices)
    assert len(h["table"]) == 0 and math.isnan(h["current"]["pe"])
    none = fund.build(Statements(*(empty() for _ in range(6))), info_for(), ticker="X")
    h2 = val.historical_multiples(none, staircase_prices())
    assert len(h2["table"]) == 0
    json.dumps(to_jsonable(h2), allow_nan=False)


# ------------------------------------------------------------------ analyse

class FakeStore:
    """Just enough of MarketStore for fundamentals.load and valuation.analyse."""

    def __init__(self, st: Statements | None, info: dict, prices: pd.DataFrame | None = None, *,
                 kind: str = "stock", scale: float = 1.0, fx=None):
        self._st, self._info, self._prices = st, info, prices
        self._kind, self._scale, self._fx = kind, scale, fx
        self.fx_calls: list[tuple[str, str]] = []

    def info(self, ticker, *, offline=False):
        return dict(self._info)

    def kind(self, ticker, *, offline=False):
        return self._kind

    def statements(self, ticker, *, offline=False):
        if self._st is None:
            raise DataNotCached(ticker)
        return self._st

    def currency(self, ticker, *, offline=False):
        return str(self._info.get("currency", "USD"))

    def name(self, ticker, *, offline=False):
        return str(self._info.get("longName", ticker))

    def prices(self, ticker, *, offline=False, **kw):
        if self._prices is None:
            raise DataNotCached(ticker)
        return self._prices

    def price_scale(self, ticker, *, offline=False):
        return self._scale

    def fx(self, base, quote, *, offline=False):
        self.fx_calls.append((base, quote))
        if self._fx is None:
            raise NoMarketDataError(f"{base}{quote}")
        return self._fx


def stock_store(values=None, *, info=None, **kw) -> FakeStore:
    return FakeStore(statements(values or BASE_VALUES), info or info_for(),
                     staircase_prices(), **kw)


@pytest.mark.unit
def test_analyse_industrial_company_is_complete_and_json_safe():
    out = val.analyse(stock_store(info=info_for(beta=1.0, forwardPE=8.0)), "TEST", offline=True)
    json.dumps(out, allow_nan=False)
    assert out["applicable"] is True
    assert out["price"] == pytest.approx(40.0)
    assert out["currency"] == "USD" and out["statement_currency"] == "USD"
    assert out["multiples"]["pe_ttm"] == pytest.approx(20.0)
    assert out["history"]["current"]["pe"] == pytest.approx(20.0)
    assert out["history"]["readings"]["pe"]
    assert out["dcf"]["applicable"] is True
    assert out["dcf"]["inputs"]["shares"] == pytest.approx(100.0)
    result = out["dcf"]["result"]
    assert result["value_per_share"] == pytest.approx(
        val.dcf(val.default_inputs(company(), {"beta": 1.0}))["value_per_share"], rel=1e-5)
    assert len(out["dcf"]["sensitivity"]["rows"]) == 5
    assert set(out["scenarios"]) == {"prudente", "base", "ottimista"}
    vp = [out["scenarios"][k]["value_per_share"] for k in ("prudente", "base", "ottimista")]
    assert vp[0] <= vp[1] <= vp[2]
    assert out["implied_growth"]["growth_1"] is not None
    assert out["graham"]["value_per_share"] == pytest.approx(
        math.sqrt(22.5 * 2.0 * 5.0), rel=1e-6)
    assert "justified_pb" not in out


@pytest.mark.unit
def test_analyse_labels_every_estimate_and_explains_how_to_read_it():
    out = val.analyse(stock_store(), "TEST", offline=True)
    label = "stima, non previsione"
    assert label in out["notes"][0]
    assert out["dcf"]["disclaimer"] == label
    assert out["graham"]["disclaimer"] == label
    assert out["implied_growth"]["disclaimer"] == label
    assert all(s["disclaimer"] == label for s in out["scenarios"].values())
    text = " ".join(out["notes"])
    for word in ("Multipli", "Storia dei multipli", "sensibile", "Scenari", "Crescita implicita",
                 "Numero di Graham"):
        assert word in text


@pytest.mark.unit
def test_analyse_warns_when_most_of_the_value_is_in_the_terminal_value():
    overrides = {"growth_1": 0.0, "growth_2": 0.0, "discount_rate": 0.06, "years_1": 2,
                 "years_2": 1}
    out = val.analyse(stock_store(), "TEST", overrides=overrides, offline=True)
    assert out["dcf"]["result"]["terminal_share"] >= 0.65
    assert any("valore finale" in n and "soprattutto" in n for n in out["notes"])
    assert out["dcf"]["inputs"]["years_1"] == 2


@pytest.mark.unit
def test_analyse_overrides_replace_inputs_and_are_validated():
    out = val.analyse(stock_store(), "TEST", overrides={"growth_1": 0.03, "discount_rate": 0.1},
                      offline=True)
    assert out["dcf"]["inputs"]["growth_1"] == pytest.approx(0.03)
    assert out["scenarios"]["base"]["inputs"]["discount_rate"] == pytest.approx(0.1)
    with pytest.raises(ValueError, match="sconosciute"):
        val.analyse(stock_store(), "TEST", overrides={"colore": 1}, offline=True)
    with pytest.raises(ValueError, match="tasso di sconto"):
        val.analyse(stock_store(), "TEST", overrides={"discount_rate": 0.01}, offline=True)


@pytest.mark.unit
def test_analyse_financial_company_has_no_dcf_but_a_justified_price_to_book():
    info = info_for(sector="Financial Services", industry="Banks - Regional", beta=1.0)
    out = val.analyse(stock_store(info=info), "TEST", offline=True)
    json.dumps(out, allow_nan=False)
    assert out["is_financial"] is True
    assert out["dcf"]["applicable"] is False
    assert out["scenarios"] == {}
    jpb = out["justified_pb"]
    roe = float(np.mean([100 / 400, 150 / 425, 200 / 475]))
    assert jpb["roe"] == pytest.approx(roe, rel=1e-6)
    assert jpb["justified_pb"] == pytest.approx((roe - 0.02) / (0.08 - 0.02), rel=1e-6)
    assert jpb["value_per_share"] == pytest.approx(jpb["justified_pb"] * 5.0, rel=1e-6)
    assert jpb["margin_of_safety"] == pytest.approx(jpb["value_per_share"] / 40.0 - 1, rel=1e-6)
    assert jpb["disclaimer"] == "stima, non previsione"
    assert out["applicable"] is True
    assert out["multiples"]["ev_ebitda"] is None
    assert out["multiples"]["p_book"] == pytest.approx(8.0)
    assert any("banche" in n for n in out["notes"])


@pytest.mark.unit
def test_analyse_negative_free_cash_flow_is_not_applicable_without_raising():
    values = {**BASE_VALUES, "free_cash_flow": [-50, -60, -80]}
    out = val.analyse(stock_store(values), "TEST", offline=True)
    json.dumps(out, allow_nan=False)
    assert out["applicable"] is False
    assert out["dcf"]["applicable"] is False
    assert "non applicabile" in out["dcf"]["note"].lower()
    assert out["scenarios"] == {}
    assert out["implied_growth"]["applicable"] is False
    assert out["multiples"]["pe_ttm"] == pytest.approx(20.0)  # multiples are still shown
    assert out["history"]["current"]["pe"] == pytest.approx(20.0)


@pytest.mark.unit
def test_analyse_etf_is_not_applicable():
    store = FakeStore(Statements(*(empty() for _ in range(6))),
                      {"longName": "Fondo Test", "currency": "USD", "quoteType": "ETF"},
                      staircase_prices(), kind="etf")
    out = val.analyse(store, "FUND", offline=True)
    json.dumps(out, allow_nan=False)
    assert out["applicable"] is False
    assert out["kind"] == "etf"
    assert out["price"] == pytest.approx(40.0)
    assert "ETF" in out["notes"][0] and "non applicabile" in out["notes"][0]
    assert out["dcf"]["applicable"] is False and out["scenarios"] == {}


@pytest.mark.unit
def test_analyse_etf_without_cached_statements_does_not_raise():
    store = FakeStore(None, {"longName": "Fondo Test", "currency": "USD"}, None, kind="etf")
    out = val.analyse(store, "FUND", offline=True)
    assert out["applicable"] is False
    assert out["price"] is None


@pytest.mark.unit
def test_analyse_converts_when_statement_and_price_currencies_differ():
    fx = pd.Series([0.9, 0.8, 0.5], index=pd.bdate_range("2025-03-27", periods=3))
    info = info_for(financialCurrency="EUR", beta=1.0)
    store = stock_store(info=info, fx=fx)
    out = val.analyse(store, "ADR", offline=True)
    json.dumps(out, allow_nan=False)
    assert store.fx_calls == [("USD", "EUR")]
    assert out["fx_to_statement"] == pytest.approx(0.5)
    assert out["currency"] == "USD" and out["statement_currency"] == "EUR"
    # price 40 USD = 20 EUR, EPS 2 EUR: P/E 10
    assert out["multiples"]["pe_ttm"] == pytest.approx(10.0)
    base = out["scenarios"]["base"]
    assert base["value_per_share"] == pytest.approx(base["value_per_share_statement"] / 0.5)
    assert any("cambio" in n for n in out["notes"])


@pytest.mark.unit
def test_analyse_skips_price_comparisons_when_the_rate_is_missing():
    info = info_for(financialCurrency="EUR", beta=1.0)
    out = val.analyse(stock_store(info=info, fx=None), "ADR", offline=True)
    json.dumps(out, allow_nan=False)
    assert out["fx_to_statement"] is None
    assert out["multiples"]["pe_ttm"] is None
    assert out["history"]["current"]["pe"] is None
    assert out["scenarios"]["base"]["value_per_share"] is None
    assert out["scenarios"]["base"]["margin_of_safety"] is None
    assert out["scenarios"]["base"]["value_per_share_statement"] is not None
    assert out["implied_growth"]["growth_1"] is None
    assert any("non è disponibile" in n and "cambio" in n for n in out["notes"])


@pytest.mark.unit
def test_analyse_scales_prices_quoted_in_pence():
    prices = staircase_prices()
    prices["close"] = prices["close"] * 100.0
    store = FakeStore(statements(BASE_VALUES), info_for(currency="GBp", financialCurrency="GBP"),
                      prices, scale=0.01)
    out = val.analyse(store, "UK.L", offline=True)
    assert out["price"] == pytest.approx(40.0)
    assert out["currency"] == "GBP"
    assert out["multiples"]["pe_ttm"] == pytest.approx(20.0)
    assert out["history"]["table"]["data"]["price"] == pytest.approx([10.0, 20.0, 30.0])


@pytest.mark.unit
def test_analyse_is_deterministic_and_does_not_mutate_the_store_prices():
    prices = staircase_prices()
    snapshot = prices.copy()
    store = FakeStore(statements(BASE_VALUES), info_for(), prices, scale=0.5)
    a = val.analyse(store, "T", offline=True)
    b = val.analyse(store, "T", offline=True)
    assert a == b
    pd.testing.assert_frame_equal(prices, snapshot)
