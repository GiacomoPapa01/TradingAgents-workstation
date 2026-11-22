"""Test per la strategia Rimbalzo di Bollinger nel trend (bollinger_bounce).

Verifica la registrazione, la validazione dei parametri, il segnale di ingresso/uscita
e il backtest con il motore del portafoglio.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from tradingagents.quant.costs import TradingCosts
from tradingagents.quant.strategies import (
    STRATEGIES,
    backtest,
    build_targets,
    describe,
    resolve_params,
    sweep,
)


# ---------------------------------------------------------------- fixtures


def _make_prices(n: int = 500, seed: int = 42, columns: list[str] | None = None) -> pd.DataFrame:
    """Prezzi sintetici con un trend rialzista e oscillazioni."""
    rng = np.random.default_rng(seed)
    cols = columns or ["ETF_A", "ETF_B"]
    dates = pd.bdate_range("2018-01-02", periods=n, freq="B")
    data = {}
    for col in cols:
        log_ret = 0.0003 + 0.012 * rng.standard_normal(n)
        data[col] = 100.0 * np.exp(np.cumsum(log_ret))
    return pd.DataFrame(data, index=dates)


# ---------------------------------------------------------------- test: registrata


def test_bollinger_bounce_registered():
    assert "bollinger_bounce" in STRATEGIES
    spec = STRATEGIES["bollinger_bounce"]
    assert spec.scope == "single"
    assert spec.label == "Rimbalzo di Bollinger nel trend"
    param_names = [p.name for p in spec.params]
    assert "bb_period" in param_names
    assert "bb_width" in param_names
    assert "trend_period" in param_names
    assert "exit_period" in param_names
    assert "max_hold" in param_names


def test_bollinger_bounce_in_describe():
    info = describe()
    keys = [d["key"] for d in info]
    assert "bollinger_bounce" in keys


# ---------------------------------------------------------------- test: parametri


def test_resolve_defaults():
    p = resolve_params("bollinger_bounce")
    assert p["bb_period"] == 20
    assert p["bb_width"] == 2.0
    assert p["trend_period"] == 200
    assert p["exit_period"] == 20
    assert p["max_hold"] == 15


def test_resolve_custom_params():
    p = resolve_params("bollinger_bounce", {"bb_period": 25, "bb_width": 1.8, "max_hold": 10})
    assert p["bb_period"] == 25
    assert p["bb_width"] == 1.8
    assert p["max_hold"] == 10


def test_cross_check_exit_gt_trend():
    with pytest.raises(ValueError, match="exit_period"):
        build_targets("bollinger_bounce", _make_prices(), exit_period=250, trend_period=200)


def test_reject_unknown_param():
    with pytest.raises(ValueError, match="sconosciuto"):
        resolve_params("bollinger_bounce", {"bogus": 42})


# ---------------------------------------------------------------- test: segnale e target


def test_targets_shape_and_values():
    prices = _make_prices(600)
    targets = build_targets("bollinger_bounce", prices)
    # I target sono un DataFrame con le stesse colonne dei prezzi
    assert set(targets.columns) == set(prices.columns)
    # Tutti i pesi tra 0 e 1
    assert (targets.to_numpy() >= 0.0).all()
    assert (targets.to_numpy() <= 1.0).all()
    # Almeno una riga (la prima, tutto a 0 o con segnale)
    assert len(targets) >= 1


def test_targets_emits_some_signals():
    """Con 600 barre di dati sintetici deve esserci almeno un ingresso."""
    prices = _make_prices(600)
    targets = build_targets("bollinger_bounce", prices)
    # Almeno un peso > 0 in qualche riga (il segnale si è attivato)
    assert (targets.to_numpy() > 0).any(), "Nessun segnale generato su 600 barre sintetiche"


def test_no_signal_when_prices_flat():
    """Se il prezzo non scende mai sotto la banda bassa, non deve entrare."""
    # Prezzo che sale monotono: non scende mai sotto la banda
    dates = pd.bdate_range("2020-01-02", periods=300, freq="B")
    prices = pd.DataFrame({"X": np.linspace(100, 200, 300)}, index=dates)
    targets = build_targets("bollinger_bounce", prices)
    assert (targets.to_numpy() == 0).all()


# ---------------------------------------------------------------- test: backtest completo


def test_backtest_runs():
    """Il backtest con il motore del portafoglio deve girare senza errori."""
    prices = _make_prices(500)
    report = backtest("bollinger_bounce", prices, costs=TradingCosts(), initial=10_000.0)
    assert report.key == "bollinger_bounce"
    assert report.metrics["final_value"] > 0
    assert report.result.equity.iloc[-1] > 0
    # Le note devono essere presenti
    assert len(report.notes) >= 1


def test_backtest_with_custom_params():
    prices = _make_prices(500)
    report = backtest("bollinger_bounce", prices,
                      params={"bb_width": 1.8, "trend_period": 150, "max_hold": 10},
                      costs=TradingCosts(), initial=5_000.0)
    assert report.key == "bollinger_bounce"
    assert report.params["bb_width"] == 1.8
    assert report.params["trend_period"] == 150


def test_backtest_no_costs():
    prices = _make_prices(500)
    report = backtest("bollinger_bounce", prices, costs=TradingCosts.none(), initial=10_000.0)
    assert report.metrics["fees"] == 0.0


# ---------------------------------------------------------------- test: sweep (griglia parametri)


def test_sweep_small_grid():
    """La ricerca parametri deve girare su una griglia piccola."""
    prices = _make_prices(500)
    result = sweep(
        "bollinger_bounce", prices,
        grid={"bb_width": [1.8, 2.0, 2.2], "max_hold": [10, 15]},
        split=0.7, metric="sharpe", costs=TradingCosts(), max_runs=10,
    )
    assert result["key"] == "bollinger_bounce"
    assert result["n_trials"] == 6  # 3 × 2
    assert len(result["rows"]) == 6
    # Deve avere un verdetto
    assert isinstance(result["verdict"], str) and len(result["verdict"]) > 0


# ---------------------------------------------------------------- test: single-asset


def test_single_asset():
    """Deve funzionare anche con un solo titolo."""
    dates = pd.bdate_range("2018-01-02", periods=500, freq="B")
    rng = np.random.default_rng(99)
    prices = pd.DataFrame({"SOLO": 100.0 * np.exp(np.cumsum(0.0003 + 0.015 * rng.standard_normal(500)))},
                          index=dates)
    targets = build_targets("bollinger_bounce", prices)
    assert targets.columns.tolist() == ["SOLO"]
    report = backtest("bollinger_bounce", prices, costs=TradingCosts.none())
    assert report.result.equity.iloc[-1] > 0
