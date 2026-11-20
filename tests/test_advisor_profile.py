"""Investor profile: defaults, validation, tolerant reads and atomic writes."""

from __future__ import annotations

import json

import pytest

from tradingagents.advisor.profile import (
    RISK_LEVELS,
    SUPPORTED_CURRENCIES,
    InvestorProfile,
    ProfileStore,
)
from tradingagents.quant.costs import TradingCosts


@pytest.mark.unit
def test_risk_levels_have_italian_labels_and_ranges():
    assert list(RISK_LEVELS) == ["prudente", "bilanciato", "dinamico"]
    previous_hi = 0.0
    previous_tol = 0.0
    for level in RISK_LEVELS.values():
        lo, hi = level["equity_share"]
        assert 0.0 <= lo < hi <= 1.0 and hi > previous_hi
        assert level["max_drawdown_tolerance"] > previous_tol
        assert level["label"] and len(level["description"]) > 40
        previous_hi, previous_tol = hi, level["max_drawdown_tolerance"]
    assert SUPPORTED_CURRENCIES == ("EUR", "USD", "GBP", "CHF")


@pytest.mark.unit
def test_defaults_validate_and_serialise():
    p = InvestorProfile()
    p.validate()
    d = p.to_dict()
    json.dumps(d, allow_nan=False)
    assert d["risk_label"] == "Prudente" and d["equity_share_range"] == [0.2, 0.4]
    assert d["capital"] == 1400.0 and d["benchmark"] == "SWDA.MI"


@pytest.mark.unit
def test_store_round_trip_and_missing_file(tmp_path):
    store = ProfileStore(tmp_path)
    assert store.load() == InvestorProfile()
    saved = store.save(InvestorProfile(name="Mario", base_currency="usd", capital=5000,
                                       monthly_contribution=200, horizon_years=20,
                                       risk_level="bilanciato", benchmark="vwce.de",
                                       costs={"stock_commission": 2}))
    assert saved.base_currency == "USD" and saved.benchmark == "VWCE.DE"
    loaded = store.load()
    assert loaded == saved
    assert loaded.trading_costs() == TradingCosts(stock_commission=2.0)
    assert not list(tmp_path.glob(".tmp-*"))


@pytest.mark.unit
def test_corrupt_and_partly_invalid_files_fall_back_to_defaults(tmp_path):
    store = ProfileStore(tmp_path)
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text("not json at all", encoding="utf-8")
    assert store.load() == InvestorProfile()
    store.path.write_text("[1, 2]", encoding="utf-8")
    assert store.load() == InvestorProfile()
    store.path.write_text(json.dumps({
        "name": "Anna", "capital": 3000, "horizon_years": 99, "risk_level": "temerario",
        "tax_rate": "abc", "max_position_weight": 0.2, "unknown_key": 5,
        "costs": {"nonsense": 1},
    }), encoding="utf-8")
    p = store.load()
    assert p.name == "Anna" and p.capital == 3000.0 and p.max_position_weight == 0.2
    assert p.horizon_years == 10 and p.risk_level == "prudente" and p.tax_rate == 0.26
    assert p.costs == {}


@pytest.mark.unit
@pytest.mark.parametrize("field, value, words", [
    ("max_position_weight", 0.0, "max_position_weight"),
    ("max_fund_weight", 1.5, "max_fund_weight"),
    ("horizon_years", 0, "orizzonte"),
    ("horizon_years", 51, "orizzonte"),
    ("max_drawdown_tolerance", 0.95, "max_drawdown_tolerance"),
    ("max_drawdown_tolerance", 0.0, "max_drawdown_tolerance"),
    ("tax_rate", 0.7, "tax_rate"),
    ("tax_rate", -0.1, "tax_rate"),
    ("base_currency", "JPY", "Valuta di riferimento"),
    ("risk_level", "aggressivo", "Livello di rischio"),
    ("benchmark", "??", "Benchmark"),
    ("capital", -1, "capital"),
    ("costs", {"stock_commission": -1}, "negativo"),
    ("costs", {"bogus": 1}, "sconosciuta"),
])
def test_validation_errors_are_italian(field, value, words):
    p = InvestorProfile(**{field: value})
    with pytest.raises(ValueError, match="Profilo non valido") as info:
        p.validate()
    assert words in str(info.value)


@pytest.mark.unit
def test_validation_lists_every_problem_and_save_refuses(tmp_path):
    p = InvestorProfile(horizon_years=0, tax_rate=0.9)
    with pytest.raises(ValueError) as info:
        p.validate()
    assert "orizzonte" in str(info.value) and "tax_rate" in str(info.value)
    with pytest.raises(ValueError):
        ProfileStore(tmp_path).save(p)
    assert not (tmp_path / "profile.json").exists()


@pytest.mark.unit
def test_from_dict_ignores_unknown_keys_and_coerces_types():
    p = InvestorProfile.from_dict({"capital": "2500", "horizon_years": 15.0,
                                   "risk_level": " Dinamico ", "base_currency": "eur",
                                   "something": "else"})
    assert p.capital == 2500.0 and p.horizon_years == 15 and p.risk_level == "dinamico"
    p.validate()
    with pytest.raises(ValueError, match="numero intero"):
        InvestorProfile.from_dict({"horizon_years": 2.5})
    with pytest.raises(ValueError, match="numero"):
        InvestorProfile.from_dict({"capital": "molto"})
