"""Health scorecard: Piotroski, Altman, Beneish, pillars, grades, banks, ETFs and JSON."""

from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd
import pytest

from tradingagents.market import fundamentals as fund
from tradingagents.market.store import MarketStore, Statements
from tradingagents.quant import health

YEARS = ["2022-12-31", "2023-12-31", "2024-12-31"]
_FRAMES = {"income": "income_annual", "balance": "balance_annual", "cashflow": "cashflow_annual"}


def empty() -> pd.DataFrame:
    return pd.DataFrame(index=pd.Index([], name="item", dtype=str),
                        columns=pd.DatetimeIndex([]), dtype=float)


def yahoo_frames(values: dict[str, list], dates=YEARS) -> dict[str, pd.DataFrame]:
    """Canonical values written under each item's first Yahoo alias."""
    rows: dict[str, dict[str, list]] = {"income": {}, "balance": {}, "cashflow": {}}
    for key, vals in values.items():
        item = fund.LINE_ITEMS[key]
        rows[item.statement][item.aliases[0]] = vals
    out = {}
    cols = pd.DatetimeIndex(pd.to_datetime(dates))
    for statement, key in _FRAMES.items():
        if not rows[statement]:
            out[key] = empty()
            continue
        df = pd.DataFrame({label: [np.nan if v is None else float(v) for v in vals]
                           for label, vals in rows[statement].items()}, index=cols).T
        df.index = pd.Index(list(df.index), name="item", dtype=str)
        out[key] = df.loc[:, sorted(df.columns, reverse=True)].astype(float)
    return out


def company(values: dict[str, list], *, sector="Industrials",
            industry="Specialty Industrial Machinery", dates=YEARS) -> fund.Fundamentals:
    frames = yahoo_frames(values, dates)
    st = Statements(income_annual=frames["income_annual"], income_quarterly=empty(),
                    balance_annual=frames["balance_annual"], balance_quarterly=empty(),
                    cashflow_annual=frames["cashflow_annual"], cashflow_quarterly=empty())
    info = {"longName": "Test S.p.A.", "currency": "EUR", "financialCurrency": "EUR",
            "sector": sector, "industry": industry}
    return fund.build(st, info, ticker="TEST")


# ------------------------------------------------------------------ Piotroski

PIOTROSKI_BASE = {
    "total_assets": [1000, 1000, 1000],
    "net_income": [50, 60, 80],
    "operating_cash_flow": [70, 80, 100],
    "long_term_debt": [300, 300, 250],
    "current_assets": [400, 400, 450],
    "current_liabilities": [300, 300, 300],
    "shares_outstanding": [100, 100, 100],
    "revenue": [800, 800, 900],
    "gross_profit": [300, 300, 360],
}

FLIPS = [
    ({"net_income": [50, -30, -10]}, {"f_roa_positive"}),
    ({"net_income": [50, -30, -10], "operating_cash_flow": [70, 80, -5]},
     {"f_roa_positive", "f_cfo_positive"}),
    ({"net_income": [50, 60, 55]}, {"f_roa_up"}),
    ({"operating_cash_flow": [70, 80, 75]}, {"f_cfo_over_income"}),
    ({"long_term_debt": [300, 300, 350]}, {"f_leverage_down"}),
    ({"current_assets": [400, 400, 380]}, {"f_current_ratio_up"}),
    ({"shares_outstanding": [100, 100, 110]}, {"f_no_new_shares"}),
    ({"gross_profit": [300, 300, 330]}, {"f_gross_margin_up"}),
    ({"revenue": [800, 800, 780], "gross_profit": [300, 300, 312]}, {"f_asset_turnover_up"}),
]


@pytest.mark.unit
def test_piotroski_all_nine_pass():
    p = health.piotroski(company(PIOTROSKI_BASE))
    assert p["score"] == 9 and p["available"] == 9
    assert len(p["components"]) == 9
    assert all(c["status"] == "ok" for c in p["components"])
    assert p["year"] == "2024-12-31" and "9 su 9" in p["text"]


@pytest.mark.unit
@pytest.mark.parametrize(("change", "failing"), FLIPS)
def test_piotroski_each_signal_flips(change, failing):
    p = health.piotroski(company(dict(PIOTROSKI_BASE, **change)))
    bad = {c["key"] for c in p["components"] if c["status"] == "bad"}
    assert bad == failing
    assert p["score"] == 9 - len(failing) and p["available"] == 9


@pytest.mark.unit
def test_piotroski_tolerates_tiny_share_creep_and_counts_available():
    creep = dict(PIOTROSKI_BASE, shares_outstanding=[100, 100, 100.4])
    assert health.piotroski(company(creep))["score"] == 9
    no_current = {k: v for k, v in PIOTROSKI_BASE.items()
                  if k not in ("current_assets", "current_liabilities")}
    p = health.piotroski(company(no_current))
    assert p["available"] == 8 and p["score"] == 8
    na = [c for c in p["components"] if c["status"] == "na"]
    assert [c["key"] for c in na] == ["f_current_ratio_up"] and na[0]["value"] is None
    one_year = company({"net_income": [5], "total_assets": [100]}, dates=["2024-12-31"])
    assert health.piotroski(one_year)["score"] is None


# ------------------------------------------------------------------ Altman

ALTMAN_BASE = {
    "working_capital": [200, 200, 200], "total_assets": [1000, 1000, 1000],
    "retained_earnings": [300, 300, 300], "ebit": [100, 100, 100],
    "total_liabilities": [600, 600, 600], "revenue": [1200, 1200, 1200],
    "equity": [400, 400, 400],
}


@pytest.mark.unit
def test_altman_z_and_z2_by_hand():
    z = health.altman(company(ALTMAN_BASE), market_cap=900.0)
    assert z["variant"] == "Z"
    assert z["z"] == pytest.approx(1.2 * 0.2 + 1.4 * 0.3 + 3.3 * 0.1 + 0.6 * 1.5 + 1.0 * 1.2)
    assert z["zone"] == "safe"
    assert z["terms"]["mve_tl"]["ratio"] == pytest.approx(1.5)
    z2 = health.altman(company(ALTMAN_BASE, sector="Healthcare",
                               industry="Drug Manufacturers - General"), market_cap=900.0)
    assert z2["variant"] == "Z2"
    assert z2["z"] == pytest.approx(6.56 * 0.2 + 3.26 * 0.3 + 6.72 * 0.1 + 1.05 * 400 / 600)
    assert set(z2["terms"]) == {"wc_ta", "re_ta", "ebit_ta", "bve_tl"}
    hardware = company(ALTMAN_BASE, sector="Technology", industry="Semiconductors")
    software = company(ALTMAN_BASE, sector="Technology", industry="Software - Application")
    assert health.altman(hardware, 900.0)["variant"] == "Z"
    assert health.altman(software, 900.0)["variant"] == "Z2"
    no_cap = health.altman(company(ALTMAN_BASE))
    assert no_cap["variant"] == "Z2" and "capitalizzazione" in no_cap["text"]


def _zero_base(**extra) -> dict:
    base = dict(ALTMAN_BASE, working_capital=[0, 0, 0], retained_earnings=[0, 0, 0],
                ebit=[0, 0, 0], revenue=[0, 0, 0], total_liabilities=[1000, 1000, 1000])
    base.update(extra)
    return base


@pytest.mark.unit
@pytest.mark.parametrize(("z", "zone"), [(2.61, "safe"), (2.59, "grey"), (1.11, "grey"),
                                         (1.09, "distress")])
def test_altman_z2_zone_boundaries(z, zone):
    equity = z / 1.05 * 1000
    f = company(_zero_base(equity=[equity] * 3), sector="Utilities",
                industry="Utilities - Regulated Electric")
    out = health.altman(f)
    assert out["z"] == pytest.approx(z)
    assert out["zone"] == zone


@pytest.mark.unit
@pytest.mark.parametrize(("z", "zone"), [(3.0, "safe"), (2.98, "grey"), (1.82, "grey"),
                                         (1.8, "distress")])
def test_altman_z_zone_boundaries(z, zone):
    out = health.altman(company(_zero_base()), market_cap=z / 0.6 * 1000)
    assert out["variant"] == "Z" and out["z"] == pytest.approx(z) and out["zone"] == zone


@pytest.mark.unit
def test_altman_missing_inputs_and_financials():
    missing = {k: v for k, v in ALTMAN_BASE.items() if k != "retained_earnings"}
    out = health.altman(company(missing), market_cap=900.0)
    assert out["z"] is None and out["zone"] is None and "utili non distribuiti" in out["text"]
    bank = company(ALTMAN_BASE, sector="Financial Services", industry="Banks - Diversified")
    out = health.altman(bank, market_cap=900.0)
    assert out["z"] is None and out["variant"] is None and "banche" in out["text"]


# ------------------------------------------------------------------ Beneish

BENEISH = {
    "revenue": [900, 1000, 1200], "gross_profit": [360, 400, 420],
    "receivables": [90, 100, 150], "current_assets": [400, 400, 500],
    "net_ppe": [300, 300, 320], "total_assets": [1000, 1000, 1200],
    "depreciation": [30, 30, 28], "sga": [100, 100, 108],
    "net_income": [80, 80, 100], "operating_cash_flow": [90, 90, 70],
    "current_liabilities": [200, 200, 260], "long_term_debt": [200, 200, 220],
}


@pytest.mark.unit
def test_beneish_by_hand():
    out = health.beneish(company(BENEISH))
    dsri = (150 / 1200) / (100 / 1000)
    gmi = (400 / 1000) / (420 / 1200)
    aqi = (1 - (500 + 320) / 1200) / (1 - (400 + 300) / 1000)
    sgi = 1200 / 1000
    depi = (30 / (30 + 300)) / (28 / (28 + 320))
    sgai = (108 / 1200) / (100 / 1000)
    tata = (100 - 70) / 1200
    lvgi = ((260 + 220) / 1200) / ((200 + 200) / 1000)
    m = (-4.84 + 0.920 * dsri + 0.528 * gmi + 0.404 * aqi + 0.892 * sgi + 0.115 * depi
         - 0.172 * sgai + 4.679 * tata - 0.327 * lvgi)
    assert out["m"] == pytest.approx(m)
    assert out["flag"] == (m > -1.78)
    assert out["terms"]["dsri"]["value"] == pytest.approx(dsri)
    assert out["terms"]["lvgi"]["contribution"] == pytest.approx(-0.327 * lvgi)
    assert not any(t["neutral"] for t in out["terms"].values())


@pytest.mark.unit
def test_beneish_flags_and_neutral_variables():
    aggressive = dict(BENEISH, receivables=[90, 100, 400], operating_cash_flow=[90, 90, -50])
    out = health.beneish(company(aggressive))
    assert out["flag"] is True and "soglia" in out["text"]
    no_sga = {k: v for k, v in BENEISH.items() if k != "sga"}
    out = health.beneish(company(no_sga))
    assert out["terms"]["sgai"]["neutral"] and out["terms"]["sgai"]["value"] == 1.0
    assert "neutre" in out["text"]
    no_cfo = {k: v for k, v in BENEISH.items() if k != "operating_cash_flow"}
    assert health.beneish(company(no_cfo))["m"] is None
    one = company({"revenue": [10], "total_assets": [10]}, dates=["2024-12-31"])
    assert health.beneish(one)["m"] is None


# ------------------------------------------------------------------ the full report

HEALTHY = {
    "revenue": [1000, 1100, 1210], "cost_of_revenue": [600, 650, 700],
    "gross_profit": [400, 450, 510], "operating_income": [200, 220, 245],
    "ebit": [200, 220, 245], "ebitda": [250, 275, 305], "pretax_income": [190, 210, 235],
    "tax_provision": [40, 44, 49], "net_income": [150, 166, 186],
    "interest_expense": [10, 10, 10], "sga": [150, 160, 170], "depreciation": [50, 55, 60],
    "eps_diluted": [1.5, 1.69, 1.92], "shares_diluted": [100, 98, 97],
    "total_assets": [1500, 1600, 1700], "current_assets": [700, 760, 820],
    "cash": [300, 330, 360], "cash_and_investments": [300, 330, 360],
    "receivables": [150, 160, 170], "inventory": [100, 105, 110], "net_ppe": [500, 520, 540],
    "total_liabilities": [600, 620, 640], "current_liabilities": [350, 360, 370],
    "total_debt": [200, 200, 200], "long_term_debt": [180, 180, 180], "equity": [900, 980, 1060],
    "retained_earnings": [500, 580, 660], "shares_outstanding": [100, 98, 97],
    "operating_cash_flow": [200, 220, 245], "capex": [40, 45, 50],
    "dividends_paid": [50, 55, 60], "stock_comp": [5, 5, 5],
}


def _checks(rep: health.HealthReport) -> dict[str, dict]:
    return {c["key"]: c for p in rep.pillars.values() for c in p["checks"]}


@pytest.mark.unit
def test_healthy_company_report():
    rep = health.report(company(HEALTHY), market_cap=4000.0)
    assert rep.applicable and rep.ticker == "TEST" and rep.currency == "EUR"
    assert rep.as_of == "2024-12-31"
    assert rep.coverage == pytest.approx(1.0)
    assert rep.grade == "A" and rep.score >= 80
    checks = _checks(rep)
    assert len(checks) == 3 + 3 + 4 + 3 + 3 + 4
    for c in checks.values():
        assert c["status"] in ("ok", "warn", "bad", "na")
        assert c["text"].endswith(".") and c["label"]
        assert c["value"] is None or math.isfinite(c["value"])
    assert checks["debt_to_equity"]["display"] == "0,19"
    assert "volte il patrimonio netto" in checks["debt_to_equity"]["text"]
    assert checks["net_debt_to_ebitda"]["status"] == "ok"
    assert rep.altman["zone"] == "safe" and rep.altman["variant"] == "Z"
    assert any("Altman" in s for s in rep.strengths)
    assert rep.red_flags == []
    assert set(rep.pillars) == set(health.PILLARS)
    for p in rep.pillars.values():
        assert p["label"] and 0 <= p["score"] <= 100


@pytest.mark.unit
def test_pillar_and_overall_scores_follow_the_weights():
    rep = health.report(company(HEALTHY), market_cap=4000.0)
    for p in rep.pillars.values():
        points = [health.STATUS_POINTS[c["status"]] for c in p["checks"] if c["status"] != "na"]
        assert p["score"] == pytest.approx(np.mean(points))
    expected = sum(health.PILLAR_WEIGHTS[k] * p["score"] for k, p in rep.pillars.items())
    assert rep.score == pytest.approx(expected / sum(health.PILLAR_WEIGHTS.values()))


@pytest.mark.unit
def test_weak_company_gets_red_flags_and_a_low_grade():
    weak = dict(HEALTHY,
                net_income=[20, -40, -30], operating_cash_flow=[30, -10, -20],
                capex=[60, 60, 60], ebit=[30, 5, 4], operating_income=[30, 5, 4],
                ebitda=[60, 40, 40], interest_expense=[20, 20, 20], total_debt=[900, 1100, 1300],
                long_term_debt=[800, 1000, 1200], equity=[600, 560, 520],
                current_assets=[300, 280, 260], cash=[50, 30, 20],
                cash_and_investments=[50, 30, 20], receivables=[100, 110, 120],
                revenue=[1000, 900, 800], gross_profit=[300, 250, 200],
                shares_outstanding=[100, 110, 125], shares_diluted=[100, 110, 125],
                dividends_paid=[30, 30, 30])
    rep = health.report(company(weak), market_cap=200.0)
    checks = _checks(rep)
    assert rep.grade in ("D", "E")
    for key in ("current_ratio", "debt_to_equity", "interest_coverage", "roe", "payout_ratio",
                "fcf_payout", "share_change", "revenue_trend"):
        assert checks[key]["status"] == "bad", key
    assert len(rep.red_flags) >= 8
    assert any("Altman" in s for s in rep.red_flags)
    assert rep.trend["deteriorating"]


@pytest.mark.unit
def test_missing_rows_degrade_to_na_and_lower_coverage():
    sparse = {k: HEALTHY[k] for k in ("revenue", "net_income", "total_assets", "equity",
                                      "operating_cash_flow")}
    rep = health.report(company(sparse))
    checks = _checks(rep)
    assert checks["current_ratio"]["status"] == "na"
    assert checks["current_ratio"]["display"] == "n/d"
    assert 0 < rep.coverage < 1
    computed = sum(c["status"] != "na" for c in checks.values())
    assert rep.coverage == pytest.approx(computed / len(checks))
    nothing = health.report(company({"revenue": [1, 2, 3]}))
    assert nothing.coverage < health.MIN_COVERAGE_FOR_GRADE and nothing.grade is None
    json.dumps(nothing.to_dict(), allow_nan=False)


@pytest.mark.unit
def test_bank_is_scored_on_fewer_pillars():
    bank_values = {
        "revenue": [20, 25, 28], "net_income": [4.0, 7.0, 8.5], "total_assets": [900, 950, 960],
        "equity": [60, 64, 66], "total_debt": [140, 145, 140], "pretax_income": [6, 10, 12],
        "tax_provision": [1.6, 3, 3.4], "operating_cash_flow": [100, -20, 8],
        "dividends_paid": [3, 4.3, 5.8], "shares_outstanding": [19, 18.3, 17.8],
        "shares_diluted": [19, 18.3, 17.8], "receivables": [0.5, 0.5, 0.5],
    }
    f = company(bank_values, sector="Financial Services", industry="Banks - Regional")
    rep = health.report(f, market_cap=100.0)
    assert f.is_financial
    assert rep.applicable and "Banca" in rep.note
    assert rep.altman["z"] is None and rep.beneish["m"] is None
    for key in health.FINANCIAL_SKIPPED_PILLARS:
        assert rep.pillars[key]["skipped"] and rep.pillars[key]["score"] is None
        assert rep.pillars[key]["checks"] == []
    keys = set(_checks(rep))
    assert {"roe", "roa"} <= keys and "roic" not in keys and "operating_margin" not in keys
    assert rep.pillars["profitability"]["score"] is not None
    assert rep.score is not None and rep.grade is not None
    assert rep.coverage > 0.5
    json.dumps(rep.to_dict(), allow_nan=False)


@pytest.mark.unit
def test_bank_cash_flow_is_not_read_as_free_cash():
    # A bank's operating cash flow swings with deposits and loans: it says nothing about the
    # dividend's cover or about earnings quality, so those readings are left out.
    bank_values = {
        "revenue": [20, 25, 28], "net_income": [4.0, 7.0, 8.5], "total_assets": [900, 950, 960],
        "equity": [60, 64, 66], "total_debt": [140, 145, 140], "pretax_income": [6, 10, 12],
        "tax_provision": [1.6, 3, 3.4], "operating_cash_flow": [100, -20, -80],
        "dividends_paid": [3, 4.3, 5.8], "shares_outstanding": [19, 18.3, 17.8],
        "long_term_debt": [100, 100, 90],
    }
    f = company(bank_values, sector="Financial Services", industry="Banks - Regional")
    rep = health.report(f, market_cap=100.0)
    assert "fcf_payout" not in _checks(rep)
    assert not any("cassa libera" in r for r in rep.red_flags)
    comp = {c["key"]: c for c in rep.piotroski["components"]}
    for key in ("f_cfo_positive", "f_cfo_over_income"):
        assert comp[key]["status"] == "na" and "banche" in comp[key]["text"]
    industrial = health.report(company(dict(HEALTHY, operating_cash_flow=[200, 220, -5])))
    assert _checks(industrial)["fcf_payout"]["status"] == "bad"


@pytest.mark.unit
def test_piotroski_verdict_is_relative_to_the_signals_available():
    # A bank has five evaluable signals: 5 of 5 is the best possible reading, 3 of 5 is not
    # "weak" in the sense of 3 of 9.
    bank = {"revenue": [20, 25, 30], "net_income": [4.0, 7.0, 9.0],
            "total_assets": [900, 950, 960], "equity": [60, 64, 66],
            "long_term_debt": [100, 100, 90], "shares_outstanding": [19, 18.3, 17.8],
            "operating_cash_flow": [100, -20, -80], "pretax_income": [6, 10, 12],
            "tax_provision": [1.6, 3, 3.4], "dividends_paid": [3, 4.3, 5.8]}
    f = company(bank, sector="Financial Services", industry="Banks - Regional")
    p = health.piotroski(f)
    assert p["available"] == 5 and p["score"] == 5
    assert "solido" in p["text"]
    rep = health.report(f)
    assert any("Piotroski alto" in s for s in rep.strengths)
    mixed = health.piotroski(company(dict(bank, net_income=[4.0, 7.0, 6.0], revenue=[20, 25, 24]),
                                     sector="Financial Services", industry="Banks - Regional"))
    assert mixed["score"] == 3 and "misto" in mixed["text"]
    assert not any("Piotroski" in r for r in health.report(company(
        dict(bank, net_income=[4.0, 7.0, 6.0], revenue=[20, 25, 24]), sector="Financial Services",
        industry="Banks - Regional")).red_flags)


@pytest.mark.unit
def test_dilution_is_read_on_the_shares_outstanding():
    # Yahoo's average diluted share count can drift on its own (ENEL: +2% a year while the
    # shares in issue fell); dilution is measured on the shares outstanding at year end.
    values = dict(HEALTHY, shares_diluted=[100, 104, 108], shares_outstanding=[100, 99, 98])
    c = _checks(health.report(company(values)))["share_change"]
    assert c["value"] < 0 and c["status"] == "ok"
    only_diluted = {k: v for k, v in values.items() if k != "shares_outstanding"}
    assert _checks(health.report(company(only_diluted)))["share_change"]["value"] > 0


@pytest.mark.unit
def test_reit_note():
    rep = health.report(company(HEALTHY, sector="Real Estate", industry="REIT - Industrial"))
    assert "REIT" in rep.note and "strutturalmente alto" in rep.note


@pytest.mark.unit
def test_etf_is_not_applicable():
    st = Statements(*(empty() for _ in range(6)))
    f = fund.build(st, {"longName": "SPDR S&P 500", "currency": "USD"}, ticker="SPY")
    rep = health.report(f)
    assert rep.applicable is False and rep.grade is None and rep.score is None
    assert rep.coverage == 0.0 and rep.as_of is None and rep.note
    assert rep.piotroski["score"] is None and rep.altman["z"] is None and rep.beneish["m"] is None
    json.dumps(rep.to_dict(), allow_nan=False)


@pytest.mark.unit
def test_dividend_record_from_prices_and_from_statements():
    hist = pd.DataFrame({"dps": [1.0, 1.0, 0.8, 0.9, 1.0, 1.1, 1.2, 1.3],
                         "payments": 4, "growth": np.nan, "complete": True},
                        index=pd.Index(range(2016, 2024), name="year"))
    rep = health.report(company(HEALTHY), dividends=hist)
    c = _checks(rep)["dividend_continuity"]
    assert c["status"] == "ok" and c["value"] == 5.0 and "8 anni" in c["text"]
    cut = hist.copy()
    cut.loc[2023, "dps"] = 0.5
    assert _checks(health.report(company(HEALTHY), dividends=cut))["dividend_continuity"][
        "status"] == "bad"
    from_statements = _checks(health.report(company(HEALTHY)))["dividend_continuity"]
    assert from_statements["status"] == "ok" and "bilanci" in from_statements["text"]
    no_div = dict(HEALTHY, dividends_paid=[0, 0, 0])
    checks = _checks(health.report(company(no_div)))
    assert checks["payout_ratio"]["status"] == "na"
    assert checks["dividend_continuity"]["status"] == "na"


@pytest.mark.unit
def test_trend_phrases():
    better = dict(HEALTHY, operating_income=[100, 110, 245], ebit=[100, 110, 245])
    rep = health.report(company(better))
    assert any(p.startswith("Margine operativo in miglioramento") for p in
               rep.trend["improving"])


@pytest.mark.unit
def test_interest_coverage_variants():
    gross = dict(HEALTHY, interest_expense=[100, 100, 100], interest_income=[90, 90, 90])
    c = _checks(health.report(company(gross)))["interest_coverage"]
    assert c["value"] == pytest.approx((235 + 10) / 10) and "Al netto" in c["text"]
    assert c["status"] == "ok"
    earns = dict(HEALTHY, interest_expense=[10, 10, 10], interest_income=[30, 30, 30])
    assert _checks(health.report(company(earns)))["interest_coverage"]["display"] == \
        "interessi netti attivi"
    plain = _checks(health.report(company(HEALTHY)))["interest_coverage"]
    assert plain["value"] == pytest.approx(245 / 10) and plain["status"] == "ok"
    no_debt = dict(HEALTHY, total_debt=[0, 0, 0], long_term_debt=[0, 0, 0],
                   interest_expense=[0, 0, 0])
    c = _checks(health.report(company(no_debt)))["interest_coverage"]
    assert c["status"] == "ok" and c["display"] == "debito trascurabile"
    loss = dict(HEALTHY, ebit=[200, 220, -5], operating_income=[200, 220, -5])
    assert _checks(health.report(company(loss)))["interest_coverage"]["status"] == "bad"


@pytest.mark.unit
def test_italian_numbers_and_articles():
    assert health._num(1234.5) == "1.234,50" and health._pct(0.153) == "15,3%"
    assert health._art("il", "8,8%") == "l'8,8%" and health._art("il", "5,0%") == "il 5,0%"
    assert health._art("del", "11,0%") == "dell'11,0%" and health._art("al", "83%") == "all'83%"
    assert health._art("il", "1,00%") == "l'1,00%" and health._art("il", "100%") == "il 100%"
    assert health._art("il", "-2,0%") == "il -2,0%"
    # "diciotto" starts with a consonant
    assert health._art("il", "18,0%") == "il 18,0%" and health._art("del", "18%") == "del 18%"


@pytest.mark.unit
def test_dividend_text_from_statements_is_correct_italian():
    text = _checks(health.report(company(HEALTHY)))["dividend_continuity"]["text"]
    assert text.startswith("Secondo i bilanci ")
    hist = pd.DataFrame({"dps": [1.0] * 6, "payments": 4, "growth": np.nan, "complete": True},
                        index=pd.Index(range(2018, 2024), name="year"))
    text = _checks(health.report(company(HEALTHY), dividends=hist))["dividend_continuity"]["text"]
    assert text.startswith("Secondo lo storico dei prezzi ")


@pytest.mark.unit
def test_piotroski_scales_by_assets_at_the_start_of_the_year():
    # Piotroski (2000) divides net income and sales by total assets at the beginning of the
    # year. Here assets triple during the last year: on opening assets ROA rises from 10% to
    # 15% and turnover from 0.80 to 1.20, while an average-assets reading would say both fell.
    values = dict(PIOTROSKI_BASE, total_assets=[1000, 1000, 3000],
                  net_income=[50, 100, 150], operating_cash_flow=[70, 120, 170],
                  revenue=[800, 800, 1200], gross_profit=[300, 300, 460],
                  long_term_debt=[300, 300, 300], shares_outstanding=[100, 100, 100])
    p = health.piotroski(company(values))
    comp = {c["key"]: c for c in p["components"]}
    assert comp["f_roa_up"]["status"] == "ok"
    assert comp["f_roa_up"]["value"] == pytest.approx(0.15)
    assert comp["f_asset_turnover_up"]["status"] == "ok"
    assert comp["f_asset_turnover_up"]["value"] == pytest.approx(1.2)
    assert comp["f_roa_positive"]["value"] == pytest.approx(0.15)
    # With only two years there is no opening balance for the earlier one: both years then
    # use the basis of the ratio table (average assets, closing when there is no opening),
    # never a mix of the two.
    two = {k: v[1:] for k, v in values.items()}
    p2 = health.piotroski(company(two, dates=YEARS[1:]))
    comp2 = {c["key"]: c for c in p2["components"]}
    assert comp2["f_roa_up"]["value"] == pytest.approx(150 / 2000)
    assert comp2["f_roa_up"]["status"] == "bad"


@pytest.mark.unit
def test_report_to_dict_is_json_safe():
    rep = health.report(company(HEALTHY), market_cap=4000.0)
    d = rep.to_dict()
    text = json.dumps(d, allow_nan=False)
    assert "NaN" not in text and "Infinity" not in text
    assert d["piotroski"]["components"][0]["key"] == "f_roa_positive"
    assert isinstance(d["pillars"]["leverage"]["checks"], list)
    assert health.Check("k", "l", None, "n/d", "na", "t.").to_dict()["value"] is None


# ------------------------------------------------------------------ analyse through a store


class FakeFetcher:
    def __init__(self, infos, frames, histories):
        self.infos, self.frames, self.histories = infos, frames, histories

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


def yahoo_history(close: float, dividends: dict[str, float] | None = None):
    idx = pd.bdate_range("2015-01-02", "2024-12-31")
    df = pd.DataFrame({"Open": close, "High": close, "Low": close, "Close": close,
                       "Adj Close": close, "Volume": 1000.0, "Dividends": 0.0,
                       "Stock Splits": 0.0}, index=idx)
    for day, amount in (dividends or {}).items():
        df.loc[pd.Timestamp(day), "Dividends"] = amount
    return df


@pytest.mark.unit
def test_analyse_converts_market_cap_and_reads_dividends(tmp_path):
    divs = {f"{y}-06-15": 1.0 for y in range(2015, 2025)}
    fetcher = FakeFetcher(
        infos={"ACME": {"quoteType": "EQUITY", "currency": "USD", "financialCurrency": "EUR",
                        "marketCap": 5000.0, "longName": "Acme", "sector": "Industrials",
                        "industry": "Specialty Industrial Machinery"},
               "SPY": {"quoteType": "ETF", "currency": "USD"}},
        frames={"ACME": yahoo_frames(HEALTHY)},
        histories={"ACME": yahoo_history(50.0, divs), "USDEUR=X": yahoo_history(0.8),
                   "SPY": yahoo_history(400.0)})
    store = MarketStore(tmp_path, fetcher=fetcher)
    rep = health.analyse(store, "ACME")
    assert rep.altman["variant"] == "Z"
    assert rep.altman["terms"]["mve_tl"]["ratio"] == pytest.approx(5000.0 * 0.8 / 640)
    c = _checks(rep)["dividend_continuity"]
    assert c["status"] == "ok" and "storico dei prezzi" in c["text"]
    offline = health.analyse(store, "ACME", offline=True)
    assert offline.score == pytest.approx(rep.score)
    store.prices("SPY")
    store.info("SPY")
    etf = health.analyse(store, "SPY", offline=True)
    assert etf.applicable is False
    json.dumps(etf.to_dict(), allow_nan=False)
    json.dumps(rep.to_dict(), allow_nan=False)
