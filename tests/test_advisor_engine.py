"""The advisor engine on a synthetic market where the numbers can be checked by hand.

Market (tests.test_advisor_holdings.build_market): BENCH.MI and FUNDX are cheap,
diversified EUR funds driven by one common factor; PRICEY an expensive,
concentrated fund; STRONG, STRONG2 and EARN healthy USD companies (EARN reports
in 7 days); WEAK a shrinking, indebted, loss-making company with a wild price;
COIN-USD a crypto asset trading every day; EUROCO.MI a EUR company. USD converts
at 0.8 EUR, GBP at 1.2 EUR. The store clock is 2026-10-30.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from tests.test_advisor_holdings import assert_json_safe, build_market
from tradingagents.advisor import engine
from tradingagents.advisor.holdings import Holding, Holdings
from tradingagents.advisor.profile import InvestorProfile
from tradingagents.market.store import MarketStore
from tradingagents.quant import indicators


@pytest.fixture(scope="module")
def market(tmp_path_factory):
    store, fetcher = build_market(tmp_path_factory.mktemp("advisor-market"))
    store.download(list(fetcher.frames), what=("prices", "info", "statements", "calendar",
                                               "earnings", "fund"))
    return store


def prof(**kw) -> InvestorProfile:
    base = {"benchmark": "BENCH.MI", "risk_level": "dinamico", "max_drawdown_tolerance": 0.5,
            "max_position_weight": 0.5, "max_fund_weight": 0.9, "min_positions": 1}
    base.update(kw)
    return InvestorProfile(**base)


def units_for(store: MarketStore, ticker: str, eur: float) -> float:
    """Units of ``ticker`` worth ``eur`` euros at the last close."""
    close = float(store.prices(ticker)["close"].iloc[-1]) * store.price_scale(ticker)
    rate = 1.0 if store.currency(ticker) == "EUR" else 0.8
    return eur / (close * rate)


def check(result: dict, key: str) -> dict:
    return next(c for c in result["checks"] if c["key"] == key)


# --------------------------------------------------------------------------- dossier


@pytest.mark.unit
def test_dossier_strong_company_is_solido(market):
    d = engine.dossier(market, "strong", profile=prof())
    assert_json_safe(d)
    assert d["category"] == "company"
    assert list(d["pillars"]) == ["qualita", "valutazione", "crescita", "tendenza", "rischio"]
    for p in d["pillars"].values():
        assert p["score"] is None or 0 <= p["score"] <= 100
        assert p["summary"] and 3 <= len(p["points"]) <= 6
    assert d["pillars"]["qualita"]["score"] >= engine.SOLID_MIN_QUALITY
    assert d["verdict"]["class"] == "solido"
    text = d["verdict"]["text"]
    assert "regole fisse" in text and "previsione" in text and "BENCH.MI" in text
    assert d["header"]["currency"] == "USD" and d["header"]["as_of"] == "2026-10-30"
    assert d["events"]["earnings_within_14_days"] is False
    assert d["unavailable"] == []


@pytest.mark.unit
def test_dossier_weak_company_is_fragile_and_scores_lower(market):
    strong = engine.dossier(market, "STRONG", profile=prof())
    weak = engine.dossier(market, "WEAK", profile=prof())
    assert_json_safe(weak)
    assert weak["verdict"]["class"] == "fragile"
    assert weak["health"]["altman_zone"] == "distress"
    assert "Altman" in weak["verdict"]["text"]
    assert weak["pillars"]["qualita"]["score"] < engine.FRAGILE_MAX_QUALITY
    for key in ("qualita", "crescita", "rischio"):
        assert weak["pillars"][key]["score"] < strong["pillars"][key]["score"]
    assert any(p.startswith("Segnale d'allarme") for p in weak["pillars"]["qualita"]["points"])


@pytest.mark.unit
def test_dossier_funds_replace_company_pillars(market):
    cheap = engine.dossier(market, "FUNDX", profile=prof())
    pricey = engine.dossier(market, "PRICEY", profile=prof())
    assert_json_safe([cheap, pricey])
    assert list(cheap["pillars"]) == ["fondo", "tendenza", "rischio"]
    assert cheap["fund"]["expense_ratio"] == pytest.approx(0.002)
    assert cheap["fund"]["top_holdings_weight"] == pytest.approx(0.15)
    assert any("0,20%" in p for p in cheap["pillars"]["fondo"]["points"])
    assert cheap["pillars"]["fondo"]["score"] > pricey["pillars"]["fondo"]["score"]
    assert cheap["verdict"]["class"] == "solido"
    assert pricey["verdict"]["class"] == "fragile"
    assert cheap["health"] is None and cheap["valuation"] is None


@pytest.mark.unit
def test_dossier_crypto_is_not_assessable(market):
    d = engine.dossier(market, "COIN-USD", profile=prof())
    assert_json_safe(d)
    assert list(d["pillars"]) == ["tendenza", "rischio"]
    assert d["verdict"]["class"] == "non valutabile"
    assert "flussi di cassa" in d["verdict"]["text"]
    assert d["events"]["next_earnings"] is None


@pytest.mark.unit
def test_dossier_earnings_event(market):
    d = engine.dossier(market, "EARN", profile=prof())
    assert d["events"]["earnings_within_14_days"] is True
    assert d["events"]["days_to_earnings"] == 7
    assert d["events"]["next_earnings"] == "2026-11-06"


@pytest.mark.unit
def test_risk_pillar_numbers_by_hand():
    idx = pd.bdate_range("2019-01-01", periods=1500)
    z = np.random.default_rng(3).normal(0.0, 1.0, len(idx))
    z[0] = 0.0
    bench = pd.Series(100 * np.cumprod(1 + 0.01 * z), index=idx)
    calm = pd.Series(100 * np.cumprod(1 + 0.005 * z), index=idx)
    wild = pd.Series(100 * np.cumprod(1 + 0.02 * z), index=idx)
    p_calm, d_calm = engine._risk_pillar(calm, bench, "B", 0.0, "EUR")
    p_wild, d_wild = engine._risk_pillar(wild, bench, "B", 0.0, "EUR")
    assert d_calm["volatility_ratio"] == pytest.approx(0.5, rel=1e-9)
    assert d_wild["volatility_ratio"] == pytest.approx(2.0, rel=1e-9)
    assert p_calm["score"] > p_wild["score"]
    assert "rischio più basso" in p_calm["summary"]
    # A known fall: 100 -> 120 -> 90 -> 130 is a drawdown of exactly 25%.
    levels = np.r_[np.linspace(100, 120, 300), np.linspace(120, 90, 300)[1:],
                   np.linspace(90, 130, 400)[1:]]
    known = pd.Series(levels, index=pd.bdate_range("2020-01-01", periods=len(levels)))
    _, data = engine._risk_pillar(known, None, "B", 0.0, "EUR")
    assert data["max_drawdown"] == pytest.approx(-0.25)


@pytest.mark.unit
def test_trend_pillar_moves_with_the_trend():
    idx = pd.bdate_range("2023-01-01", periods=600)
    up = pd.DataFrame({"close": np.linspace(100, 200, len(idx))}, index=idx)
    down = pd.DataFrame({"close": np.linspace(200, 100, len(idx))}, index=idx)
    p_up, d_up = engine._trend_pillar(up)
    p_down, d_down = engine._trend_pillar(down)
    assert p_up["score"] == 100 and p_down["score"] == 0
    c = up["close"]
    assert d_up["momentum_12_1"] == pytest.approx(c.iloc[-22] / c.iloc[-253] - 1)
    assert d_up["from_high_1y"] == pytest.approx(0.0)
    assert d_down["from_high_1y"] == pytest.approx(100 / c.iloc[-252:].max() * 0 + 100 /
                                                   down["close"].iloc[-252] - 1)
    assert "positiva" in p_up["summary"] and "negativa" in p_down["summary"]
    short = engine._trend_pillar(up.iloc[:100])[0]
    assert short["score"] is None


@pytest.mark.unit
def test_valuation_pillar_direction_and_words():
    def val(pct, implied, historical, base, prudent):
        return {"history": {"percentile": {"pe": pct, "pb": pct}, "readings": {}},
                "implied_growth": {"growth_1": implied, "historical_growth_1": historical},
                "scenarios": {"base": {"margin_of_safety": base},
                              "prudente": {"margin_of_safety": prudent}}}

    dear = engine._valuation_pillar(val(100.0, 0.15, 0.05, -0.4, -0.6))
    cheap = engine._valuation_pillar(val(0.0, 0.0, 0.05, 0.4, 0.2))
    middle = engine._valuation_pillar(val(50.0, 0.05, 0.05, 0.0, 0.0))
    assert dear["score"] < middle["score"] < cheap["score"]
    assert "caro rispetto alla propria storia" in dear["summary"]
    assert "a sconto rispetto alla propria storia" in cheap["summary"]
    assert "in linea rispetto alla propria storia" in middle["summary"]
    assert middle["score"] == pytest.approx(50.0)
    for p in (dear, cheap, middle):
        assert "comprare" not in p["summary"] and "vendere" not in p["summary"]
    assert engine._valuation_pillar({})["score"] is None


@pytest.mark.unit
def test_growth_pillar_direction():
    def g(cagr, pos, n=4):
        item = {"cagr": cagr, "years": 3.0, "positive_years": pos, "observations": n,
                "last_yoy": cagr}
        return {"revenue": item, "eps_diluted": item, "net_income": item,
                "free_cash_flow": item}

    fast = engine._growth_pillar(g(0.12, 3))
    slow = engine._growth_pillar(g(-0.05, 0))
    assert fast["score"] > 80 > 30 > slow["score"]
    assert fast["points"][0].startswith("Ricavi: crescita media +12,0% l'anno")
    assert engine._growth_pillar({})["score"] is None


@pytest.mark.unit
def test_missing_data_gives_unavailable_entries_not_exceptions(market, tmp_path):
    partial = MarketStore(tmp_path / "partial", fetcher=market.fetcher, now=market._now)
    partial.prices("STRONG")           # prices only: no info, statements, calendar or FX
    d = engine.dossier(partial, "STRONG", profile=prof(), offline=True)
    assert_json_safe(d)
    blocks = {u["block"] for u in d["unavailable"]}
    assert {"salute", "valutazione", "crescita"} <= blocks
    assert all(u["reason"] and u["label"] for u in d["unavailable"])
    assert d["verdict"]["class"] == "non valutabile"
    assert d["pillars"]["tendenza"]["score"] is not None
    nothing = engine.dossier(partial, "NOTHING", profile=prof(), offline=True)
    assert_json_safe(nothing)
    assert "prezzi" in {u["block"] for u in nothing["unavailable"]}
    p = engine.pretrade(partial, "NOTHING", 100, profile=prof(),
                        holdings=Holdings([Holding("STRONG", 1, 10.0)], cash=500), offline=True)
    assert_json_safe(p)
    assert p["verdict"]["class"] == "aspetta" and p["unavailable"]
    r = engine.review(partial, profile=prof(), offline=True,
                      holdings=Holdings([Holding("STRONG", 1, 10.0), Holding("GHOST", 2, 5.0)],
                                        cash=100))
    assert_json_safe(r)
    assert "GHOST" in r["value"]["missing"]


# --------------------------------------------------------------------------- pretrade


@pytest.mark.unit
def test_pretrade_cap_binds(market):
    p = engine.pretrade(market, "STRONG", 80, profile=prof(max_position_weight=0.05),
                        holdings=Holdings([], cash=1000.0))
    assert_json_safe(p)
    s = p["sizing"]
    assert s["by_cap"] == pytest.approx(50.0)
    assert s["binding"] == "limite di peso" and s["suggested_amount"] == 50.0
    assert p["verdict"]["class"] == "riduci"
    assert check(p, "position_cap")["status"] == "warn"
    assert "limite di peso" in s["reason"]


@pytest.mark.unit
def test_pretrade_risk_binds(market):
    p = engine.pretrade(market, "COIN-USD", 300, profile=prof(),
                        holdings=Holdings([], cash=1000.0))
    assert_json_safe(p)
    px = market.prices("COIN-USD")
    a = float(indicators.atr(px["high"], px["low"], px["close"], 14).iloc[-1] /
              px["close"].iloc[-1])
    s = p["sizing"]
    assert s["atr_fraction"] == pytest.approx(a, abs=1e-6)
    assert s["by_risk"] == pytest.approx(0.01 * 1000.0 / (2 * a))
    assert s["binding"] == "limite di rischio"
    assert s["suggested_amount"] == engine._round_down(s["by_risk"])
    assert p["verdict"]["class"] == "riduci"
    assert check(p, "fees")["status"] == "warn"           # crypto pays 1% per side
    assert check(p, "horizon")["status"] == "ok"


@pytest.mark.unit
def test_pretrade_cash_binds(market):
    holdings = Holdings([Holding("FUNDX", units_for(market, "FUNDX", 2000.0), 80.0)], cash=60.0)
    p = engine.pretrade(market, "STRONG", 100, profile=prof(), holdings=holdings)
    s = p["sizing"]
    assert s["by_cash"] == pytest.approx((60.0 - 1.0) / 1.0002)
    assert s["binding"] == "liquidità" and s["suggested_amount"] == 55.0
    assert check(p, "cash")["status"] == "warn"
    assert p["effect"]["new_money"] == pytest.approx(100 + 1.02 - 60.0)
    assert p["verdict"]["class"] == "riduci"


@pytest.mark.unit
def test_pretrade_procedi_and_effect(market):
    holdings = Holdings([Holding("FUNDX", units_for(market, "FUNDX", 2500.0), 80.0)],
                        cash=500.0)
    p = engine.pretrade(market, "STRONG", 150, profile=prof(max_position_weight=0.1),
                        holdings=holdings)
    assert_json_safe(p)
    assert p["sizing"]["binding"] == "richiesta" and p["sizing"]["suggested_amount"] == 150.0
    assert p["verdict"]["class"] == "procedi"
    keys = {c["key"] for c in p["checks"]}
    assert {"position_cap", "fees", "cash", "concentration_sector", "concentration_currency",
            "correlation", "volatility_change", "drawdown_change", "red_flags", "valuation",
            "trend", "earnings", "liquidity", "horizon", "fund_alternative"} <= keys
    for c in p["checks"]:
        assert c["status"] in ("ok", "warn", "bad", "na") and c["text"]
    before, after = p["effect"]["before"], p["effect"]["after"]
    assert before["volatility"] is not None and after["volatility"] > before["volatility"]
    assert after["top_positions"][0]["ticker"] == "FUNDX"
    assert -1.0 <= p["effect"]["candidate_correlation"] <= 1.0
    assert 5 <= len(p["questions"]) <= 7
    assert any("BENCH.MI" in q for q in p["questions"])
    assert any("30%" in q for q in p["questions"])


@pytest.mark.unit
@pytest.mark.parametrize("amount, status", [(25.0, "bad"), (60.0, "warn"), (500.0, "ok")])
def test_pretrade_fee_thresholds(market, amount, status):
    p = engine.pretrade(market, "STRONG", amount, profile=prof(),
                        holdings=Holdings([], cash=5000.0))
    fee = check(p, "fees")
    assert fee["value"] == pytest.approx((1.0 + 0.0002 * amount) / amount, abs=1e-6)
    assert fee["status"] == status
    if status == "bad":
        assert p["verdict"]["class"] == "evita"


@pytest.mark.unit
def test_pretrade_earnings_within_14_days_gives_aspetta(market):
    p = engine.pretrade(market, "EARN", 200, profile=prof(), holdings=Holdings([], cash=5000.0))
    assert check(p, "earnings")["status"] == "warn"
    assert p["verdict"]["class"] == "aspetta"
    assert "2026-11-06" in p["verdict"]["text"]
    assert any("2026-11-06" in q for q in p["questions"])


@pytest.mark.unit
def test_pretrade_evita_on_severe_flags_and_far_above_cap(market):
    weak = engine.pretrade(market, "WEAK", 100, profile=prof(), holdings=Holdings([], cash=5000))
    assert check(weak, "red_flags")["status"] == "bad"
    assert weak["verdict"]["class"] == "evita"
    assert weak["verdict"]["reasons"][0].startswith("Segnali gravi")
    big = engine.pretrade(market, "STRONG", 600, profile=prof(max_position_weight=0.1),
                          holdings=Holdings([], cash=2000))
    assert check(big, "position_cap")["status"] == "bad"
    assert big["verdict"]["class"] == "evita"


@pytest.mark.unit
def test_pretrade_rejects_a_bad_amount(market):
    with pytest.raises(ValueError, match="importo"):
        engine.pretrade(market, "STRONG", 0, profile=prof(), holdings=Holdings([], cash=10))


# --------------------------------------------------------------------------- review


def action_keys(r: dict) -> list[str]:
    return [a["key"] for a in r["actions"]]


@pytest.mark.unit
def test_review_nothing_to_do(market):
    h = Holdings([Holding("FUNDX", units_for(market, "FUNDX", 750.0), 80.0)], cash=250.0)
    r = engine.review(market, profile=prof(), holdings=h)
    assert_json_safe(r)
    assert r["actions"] == []
    assert r["summary"].startswith("Nessuna azione necessaria")
    assert r["fine"]
    assert r["diagnosis"]["risk"]["max_drawdown"] < 0
    assert "benchmark_comparison" in r["diagnosis"]
    assert r["diagnosis"]["cost_drag"]["yearly"] == pytest.approx(0.002 * 0.75, rel=1e-3)
    assert r["positions"][0]["verdict"] == "solido"


@pytest.mark.unit
def test_review_cash_above_30_percent(market):
    h = Holdings([Holding("FUNDX", units_for(market, "FUNDX", 400.0), 80.0)], cash=600.0)
    r = engine.review(market, profile=prof(), holdings=h)
    assert action_keys(r) == ["cash"]
    assert "60%" in r["actions"][0]["reason"]


@pytest.mark.unit
def test_review_position_above_cap(market):
    h = Holdings([Holding("FUNDX", units_for(market, "FUNDX", 600.0), 80.0),
                  Holding("STRONG", units_for(market, "STRONG", 300.0), 40.0)], cash=100.0)
    r = engine.review(market, profile=prof(max_position_weight=0.1), holdings=h)
    a = next(x for x in r["actions"] if x["key"] == "position_cap")
    assert a["tickers"] == ["STRONG"] and a["priority"] == 1       # 30% is three times the cap
    assert "30,0%" in a["reason"] and "10%" in a["reason"]


@pytest.mark.unit
def test_review_sector_and_few_positions(market):
    h = Holdings([Holding("STRONG", units_for(market, "STRONG", 450.0), 40.0),
                  Holding("STRONG2", units_for(market, "STRONG2", 450.0), 30.0)], cash=100.0)
    r = engine.review(market, profile=prof(min_positions=6), holdings=h)
    keys = action_keys(r)
    assert "sector" in keys and "few_positions" in keys
    sector = next(a for a in r["actions"] if a["key"] == "sector")
    assert "Tecnologia" in sector["title"] and "90,0%" in sector["reason"]


@pytest.mark.unit
def test_review_currency_for_a_prudent_profile(market):
    h = Holdings([Holding("STRONG", units_for(market, "STRONG", 450.0), 40.0),
                  Holding("STRONG2", units_for(market, "STRONG2", 450.0), 30.0)], cash=100.0)
    prudent = engine.review(market, profile=prof(risk_level="prudente"), holdings=h)
    assert "currency" in action_keys(prudent)
    assert "90,0%" in next(a for a in prudent["actions"] if a["key"] == "currency")["reason"]
    bold = engine.review(market, profile=prof(), holdings=h)
    assert "currency" not in action_keys(bold)


@pytest.mark.unit
def test_review_drawdown_above_tolerance_and_ordering(market):
    h = Holdings([Holding("FUNDX", units_for(market, "FUNDX", 900.0), 80.0)], cash=100.0)
    r = engine.review(market, profile=prof(max_drawdown_tolerance=0.02), holdings=h)
    assert action_keys(r)[0] == "drawdown"
    assert r["actions"][0]["severity"] == "alta"
    priorities = [a["priority"] for a in r["actions"]]
    assert priorities == sorted(priorities)


@pytest.mark.unit
def test_review_fragile_holding(market):
    h = Holdings([Holding("FUNDX", units_for(market, "FUNDX", 800.0), 80.0),
                  Holding("WEAK", units_for(market, "WEAK", 50.0), 20.0)], cash=150.0)
    r = engine.review(market, profile=prof(), holdings=h)
    fragile = next(a for a in r["actions"] if a["key"] == "fragile")
    assert fragile["tickers"] == ["WEAK"] and fragile["priority"] == 1
    assert "Altman" in fragile["reason"]


@pytest.mark.unit
def test_review_correlation_cluster(market):
    h = Holdings([Holding("FUNDX", units_for(market, "FUNDX", 450.0), 80.0),
                  Holding("BENCH.MI", units_for(market, "BENCH.MI", 400.0), 80.0)], cash=150.0)
    r = engine.review(market, profile=prof(), holdings=h)
    cluster = next(a for a in r["actions"] if a["key"] == "cluster")
    assert sorted(cluster["tickers"]) == ["BENCH.MI", "FUNDX"]
    assert r["diagnosis"]["clusters"][0]["weight"] == pytest.approx(0.85, abs=1e-6)


# --------------------------------------------------------------------------- rebalancing


@pytest.mark.unit
def test_rebalance_equal_weight_trades_net_to_zero(market):
    h = Holdings([Holding("FUNDX", units_for(market, "FUNDX", 1600.0), 80.0),
                  Holding("EUROCO.MI", units_for(market, "EUROCO.MI", 400.0), 30.0)],
                 cash=100.0)
    r = engine.rebalance_plan(market, profile=prof(), holdings=h)
    assert_json_safe(r)
    sides = {t["ticker"]: t["side"] for t in r["trades"]}
    assert sides == {"FUNDX": "sell", "EUROCO.MI": "buy"}
    tot = r["totals"]
    sells = [t for t in r["trades"] if t["side"] == "sell"]
    buys = [t for t in r["trades"] if t["side"] == "buy"]
    net = (sum(t["amount"] - t["fee"] - t["tax"] for t in sells)
           - sum(t["amount"] + t["fee"] for t in buys))
    assert net == pytest.approx(0.0, abs=1e-6)
    assert tot["cash_change"] == pytest.approx(0.0, abs=1e-6)
    assert r["cash_after"] == pytest.approx(100.0)
    for t in r["trades"]:
        assert t["units"] == pytest.approx(t["amount"] / t["price"])
    assert r["weights_after"]["FUNDX"] == pytest.approx(r["weights_after"]["EUROCO.MI"],
                                                        abs=0.01)


@pytest.mark.unit
def test_rebalance_skips_small_and_expensive_trades(market):
    h = Holdings([Holding("FUNDX", units_for(market, "FUNDX", 510.0), 80.0),
                  Holding("STRONG", units_for(market, "STRONG", 490.0), 40.0)], cash=0.0)
    r = engine.rebalance_plan(market, profile=prof(), holdings=h)
    assert r["trades"] == []
    reasons = " ".join(s["reason"] for s in r["skipped"])
    assert "soglia minima" in reasons
    assert r["text"].startswith("Nessuna operazione conviene")
    h2 = Holdings([Holding("FUNDX", units_for(market, "FUNDX", 700.0), 80.0),
                   Holding("STRONG", units_for(market, "STRONG", 300.0), 40.0)], cash=0.0)
    r2 = engine.rebalance_plan(market, profile=prof(), holdings=h2)
    # Buying 100 EUR of STRONG costs 1.02 EUR, above 0.5% of the trade.
    skipped = {s["ticker"]: s for s in r2["skipped"]}
    assert "STRONG" in skipped and "Commissione" in skipped["STRONG"]["reason"]


@pytest.mark.unit
def test_rebalance_tax_on_gain_and_none_on_loss(market):
    units = units_for(market, "STRONG", 500.0)
    price_eur = 500.0 / units
    gain = Holdings([Holding("STRONG", units, 10.0)], cash=500.0)
    r = engine.rebalance_plan(market, profile=prof(), holdings=gain, targets={"STRONG": 0.0})
    sell = r["trades"][0]
    assert sell["side"] == "sell" and sell["amount"] == pytest.approx(500.0)
    expected_gain = units * (price_eur - 10.0 * 0.8)
    assert sell["gain"] == pytest.approx(expected_gain)
    assert sell["tax"] == pytest.approx(0.26 * expected_gain)
    assert r["totals"]["taxes"] == pytest.approx(0.26 * expected_gain)
    assert r["cash_after"] == pytest.approx(1000.0 - sell["fee"] - sell["tax"])
    assert any("minusvalenze" in n for n in r["notes"])
    loss = Holdings([Holding("STRONG", units, 1000.0)], cash=500.0)
    r2 = engine.rebalance_plan(market, profile=prof(), holdings=loss, targets={"STRONG": 0.0})
    assert r2["trades"][0]["gain"] < 0 and r2["trades"][0]["tax"] == 0.0


@pytest.mark.unit
def test_rebalance_contribution_only_alternative(market):
    h = Holdings([Holding("FUNDX", units_for(market, "FUNDX", 900.0), 80.0),
                  Holding("EUROCO.MI", units_for(market, "EUROCO.MI", 300.0), 30.0)],
                 cash=50.0)
    r = engine.rebalance_plan(market, profile=prof(monthly_contribution=100.0), holdings=h)
    wc = r["with_contributions"]
    # Equal weights with the cash kept: the fund already holds 900, so 600 more is needed.
    assert wc["amount"] == pytest.approx(600.0)
    assert wc["months"] == 6 and "6 mesi" in wc["text"]


@pytest.mark.unit
def test_contribution_plan_buys_the_underweight_only(market):
    h = Holdings([Holding("FUNDX", units_for(market, "FUNDX", 900.0), 80.0),
                  Holding("BENCH.MI", units_for(market, "BENCH.MI", 300.0), 80.0)], cash=0.0)
    c = engine.contribution_plan(market, profile=prof(), holdings=h, amount=200.0)
    assert_json_safe(c)
    assert [t["ticker"] for t in c["trades"]] == ["BENCH.MI"]
    assert sum(t["amount"] + t["fee"] for t in c["trades"]) == pytest.approx(200.0)
    assert c["distance_after"] < c["distance_before"]
    small = engine.contribution_plan(
        market, profile=prof(), amount=30.0,
        holdings=Holdings([Holding("FUNDX", units_for(market, "FUNDX", 900.0), 80.0),
                           Holding("STRONG", units_for(market, "STRONG", 300.0), 40.0)]))
    assert small["trades"] == [] and small["left_in_cash"] == pytest.approx(30.0)
    # 1 EUR fixed + 0.02% must stay under 0.5% of the order: 1 / 0.0048 = 208 EUR.
    assert "208 EUR" in small["text"]


@pytest.mark.unit
def test_rebalance_with_an_optimiser_key_and_explicit_targets(market):
    h = Holdings([Holding("FUNDX", units_for(market, "FUNDX", 600.0), 80.0),
                  Holding("STRONG", units_for(market, "STRONG", 600.0), 40.0)], cash=200.0)
    r = engine.rebalance_plan(market, profile=prof(), holdings=h, targets="min_variance")
    assert_json_safe(r)
    assert sum(r["targets"].values()) == pytest.approx(1200.0 / 1400.0, rel=1e-6)
    assert r["targets"]["FUNDX"] > r["targets"]["STRONG"]
    explicit = engine.rebalance_plan(market, profile=prof(), holdings=h,
                                     targets={"fundx": 0.5, "BENCH.MI": 0.3})
    assert explicit["targets"]["STRONG"] == 0.0
    assert explicit["cash_target"] == pytest.approx(0.2 * 1400.0)
    assert any("porta a zero" in n for n in explicit["notes"])
    with pytest.raises(ValueError, match="Metodo sconosciuto"):
        engine.rebalance_plan(market, profile=prof(), holdings=h, targets="magic")
    assert math.isfinite(explicit["cash_after"])
