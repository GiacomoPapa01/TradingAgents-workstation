"""Tests of the common core of the "bot 2" research (research/bot2_core.py, protocol PREREG_BOT2.md).

Synthetic prices and temporary folders only: no network, no broker, no LLM. The few tests that use the
real price snapshot read it read-only through the loader, which cuts it at 2019-12-31 (holdout closed);
they skip when the snapshot is not there. Each test names the audit item of section 12 it covers.
The script lives outside the package, so it is loaded from its file path.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import math
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

_PATH = Path(__file__).resolve().parents[1] / "research" / "bot2_core.py"
_SPEC = importlib.util.spec_from_file_location("bot2_core", _PATH)
core = importlib.util.module_from_spec(_SPEC)
sys.modules["bot2_core"] = core
_SPEC.loader.exec_module(core)

SEED = core.SEED_TESTS                      # 20261127, the protocol's seed for the random parts
FROZEN_PROTOCOL_SHA = "62e75a50fb57b029d8a4b8b460b47542f908dc6bd9b697fc5195851d3afc950f"


# --------------------------------------------------------------------------- helpers


def make_table(n=300, seed=1, start="1998-01-02", mu=0.0004, sigma=0.01, irx=3.0) -> pd.DataFrame:
    """Random-walk US/INTL/BOND on business days, constant IRX, T-bill index from the project's formula."""
    idx = pd.bdate_range(start, periods=n)
    rng = np.random.default_rng(seed)

    def walk(m, s):
        return 100.0 * np.cumprod(1.0 + rng.normal(m, s, n))

    t = pd.DataFrame({"US": walk(mu, sigma), "INTL": walk(mu, 1.2 * sigma),
                      "BOND": walk(mu / 3, sigma / 4), "IRX": float(irx)}, index=idx)
    t["TBILL"] = core.tbill_index(t["IRX"])
    return t


def table_from_returns(r, irx=0.0, start="2000-01-03") -> pd.DataFrame:
    """US follows the daily returns ``r`` (first one ignored); INTL and BOND are flat."""
    r = np.asarray(r, dtype=float).copy()
    r[0] = 0.0
    idx = pd.bdate_range(start, periods=len(r))
    t = pd.DataFrame({"US": 100.0 * np.cumprod(1.0 + r), "INTL": 100.0, "BOND": 100.0,
                      "IRX": float(irx)}, index=idx)
    t["TBILL"] = core.tbill_index(t["IRX"])
    return t


def flat_table(n=120, irx=0.0, start="2000-01-03") -> pd.DataFrame:
    return table_from_returns(np.zeros(n), irx=irx, start=start)


def make_raw(start="2018-01-01", end="2021-06-30", seed=2, sigma=0.01) -> pd.DataFrame:
    idx = pd.bdate_range(start, end)
    rng = np.random.default_rng(seed)
    n = len(idx)
    return pd.DataFrame({"US": 100 * np.cumprod(1 + rng.normal(0.0004, sigma, n)),
                         "INTL": 100 * np.cumprod(1 + rng.normal(0.0003, sigma, n)),
                         "BOND": 100 * np.cumprod(1 + rng.normal(0.0001, sigma / 3, n)),
                         "IRX": 2.0}, index=idx)


def fake_run(returns: pd.Series, weights: dict, scenario=None) -> core.Run:
    """A Run with only what the walk-forward reads: returns and end-of-day weights."""
    w = pd.DataFrame(0.0, index=returns.index, columns=core.INSTRUMENTS)
    for name, value in weights.items():
        w[name] = value
    return core.Run(result=None, returns=returns, weights=w, scenario=scenario or core.Scenario(),
                    ruined=False, ruin_date=None)


def sim(table, rows, *, scenario=None, lag=1):
    inst = core.build_instruments(table, scenario or core.Scenario())
    return core.simulate_targets(inst, core.targets_frame(rows), start=table.index[0], lag=lag)


@pytest.fixture(scope="module")
def real():
    """The real snapshot through the loader (cut at 2019-12-31); skipped when absent."""
    path = core.paths.home() / "ricerca" / core.SNAPSHOT_NAME
    if not path.is_file():
        pytest.skip("istantanea dei prezzi non presente")
    return core.load_snapshot()


# --------------------------------------------------------------------------- audit 4: data and snapshot


def test_snapshot_hash_columns_and_dates(real):
    path = core.paths.home() / "ricerca" / core.SNAPSHOT_NAME
    assert hashlib.sha256(path.read_bytes()).hexdigest() == core.SNAPSHOT_SHA256
    assert core.SNAPSHOT_SHA256 == "41da67d4f7f9099c57df4465c76548f7ecc3648983f4fd5cc412a7722945f6db"
    assert list(real.raw.columns) == ["US", "INTL", "BOND", "IRX"]
    assert list(real.table.columns) == ["US", "INTL", "BOND", "IRX", "TBILL"]
    assert real.table.index[0] == pd.Timestamp("1996-04-29")
    assert real.table.index[-1] <= pd.Timestamp("2019-12-31")
    assert real.raw.index.max() <= pd.Timestamp("2019-12-31")
    assert real.raw["US"].dropna().index[0] == pd.Timestamp("1988-01-04")
    assert real.holdout is False


def test_snapshot_has_no_daily_jump_above_15_percent(real):
    r = real.table[["US", "INTL", "BOND"]].pct_change().dropna()
    assert r.abs().max().max() < 0.15
    assert r["US"].idxmax() == pd.Timestamp("2008-10-13")
    assert r["US"].max() == pytest.approx(0.1158, abs=1e-3)


def test_data_windows_match_the_protocol_table(real):
    idx = real.table.index
    assert idx[idx >= "1998-01-01"][0] == pd.Timestamp(core.SIM_START)
    assert ((idx >= core.SIM_START) & (idx <= core.TRAIN_END)).sum() == 1256
    assert ((idx >= core.VALID_START) & (idx <= core.VALID_END)).sum() == 4279
    assert real.table["IRX"].min() > 0          # the negative IRX values are all after 2019


def test_assemble_table_matches_the_projects_assemble_with_gaps():
    raw = make_raw("2010-01-01", "2012-12-31")
    raw.loc[raw.index[40:50], "BOND"] = np.nan          # a 10-day hole: more than the 5 allowed
    raw.loc[raw.index[200:203], "INTL"] = np.nan        # a short one: forward-filled
    ours = core.assemble_table(raw)
    theirs = core.rs.assemble(raw)
    pd.testing.assert_frame_equal(ours[["US", "INTL", "BOND", "TBILL"]], theirs)


def test_negative_irx_is_used_as_it_is_and_lowers_the_tbill_index():
    t = flat_table(30, irx=-0.1)
    assert t["TBILL"].is_monotonic_decreasing and t["TBILL"].iloc[-1] < 1.0
    mk = core.market_of(t)
    assert (mk.rf.iloc[1:] < 0).all()
    inst = core.build_instruments(t, core.Scenario("M1"))
    assert (inst.prices["TBILL"] == t["TBILL"]).all()


# --------------------------------------------------------------------------- audit 8: cash and T-bill


def test_tbill_follows_the_formula_with_calendar_days():
    t = make_table(n=40, irx=4.2)
    expected = [1.0]
    for i in range(1, len(t)):
        dd = (t.index[i] - t.index[i - 1]).days
        expected.append(expected[-1] * (1 + t["IRX"].iloc[i - 1] / 100 * dd / 360))
    assert np.max(np.abs(t["TBILL"].to_numpy() / np.array(expected) - 1)) < 1e-12
    assert t["TBILL"].iloc[1:].pct_change().max() > 0


def test_m2_cash_does_not_earn_and_m1_cash_does():
    t = flat_table(60, irx=4.0)
    m1 = core.build_instruments(t, core.Scenario("M1"))
    m2 = core.build_instruments(t, core.Scenario("M2"))
    assert m1.prices["TBILL"].iloc[-1] > 1.0
    assert (m2.prices["TBILL"] == 1.0).all()
    run_m1 = sim(t, {t.index[0]: {"TBILL": 1.0}}, scenario=core.Scenario("M1"))
    run_m2 = sim(t, {t.index[0]: {"TBILL": 1.0}}, scenario=core.Scenario("M2"))
    assert run_m1.returns.iloc[-1] > 0
    assert run_m2.returns.abs().max() == 0.0
    assert run_m2.weights["TBILL"].iloc[-1] == pytest.approx(1.0)


def test_targets_sum_to_one_and_engine_cash_is_empty_after_first_execution():
    t = make_table(150)
    rows = {t.index[0]: {"US1": 0.4, "INTL1": 0.35}, t.index[60]: {"US2": 0.5, "BOND1": 0.2}}
    run = sim(t, rows)
    tg = core.targets_frame(rows)
    assert np.allclose(tg.sum(axis=1), 1.0)
    cash = run.result.cash.iloc[2:] / run.result.equity.iloc[2:]
    assert cash.abs().max() < 1e-9
    assert run.weights.sum(axis=1).iloc[2:].sub(1.0).abs().max() < 1e-9


def test_complete_targets_rejects_bad_weights_and_unknown_columns():
    idx = pd.bdate_range("2020-01-01", periods=2)
    with pytest.raises(ValueError, match="negativ"):
        core.complete_targets(pd.DataFrame({"US1": [1.2, 0.5], "TBILL": [-0.2, 0.5]}, index=idx))
    with pytest.raises(ValueError, match="sommare"):
        core.complete_targets(pd.DataFrame({"US1": [0.7, 0.5], "TBILL": [0.7, 0.5]}, index=idx))
    with pytest.raises(ValueError, match="sconosciuti"):
        core.complete_targets(pd.DataFrame({"GLD1": [1.0, 1.0]}, index=idx))
    out = core.complete_targets(pd.DataFrame({"US1": [0.25, 1.0]}, index=idx))
    assert out["TBILL"].tolist() == pytest.approx([0.75, 0.0])


# --------------------------------------------------------------------------- audit 3: universe


def test_universe_is_exactly_us_intl_bond_tbill_and_their_synthetics():
    t = make_table(50)
    inst = core.build_instruments(t)
    assert set(inst.prices.columns) == {"US1", "US2", "US3", "INTL1", "INTL2", "INTL3", "BOND1",
                                        "BOND2", "BOND3", "TBILL"}
    assert set(core.INSTRUMENTS) == set(inst.prices.columns) and len(core.INSTRUMENTS) == 10
    legacy = core.rs.complete(pd.DataFrame({"US": [1.0]}, index=t.index[:1]))
    out = core.legacy_to_core(legacy)
    assert out.loc[t.index[0], "US1"] == 1.0 and set(out.columns) == set(core.INSTRUMENTS)


def test_module_imports_nothing_from_broker_network_or_llm():
    src = _PATH.read_text(encoding="utf-8")
    for banned in ("tradingagents.broker", "tradingagents.llm", "requests", "yfinance", "urllib",
                   "httpx", "langchain", "anthropic", "openai"):
        assert not re.search(rf"^\s*(from|import)\s+{re.escape(banned)}", src, re.MULTILINE), banned


# --------------------------------------------------------------------------- audit 7: synthetic leverage


@pytest.mark.parametrize("asset", core.ASSET_NAMES)
def test_leverage_one_reproduces_the_underlying(asset):
    t = make_table(60)
    for scenario in (core.Scenario("M1"), core.Scenario("M2")):
        inst = core.build_instruments(t, scenario)
        assert (inst.prices[f"{asset}1"] == t[asset]).all()


def test_leverage_with_constant_return_and_no_financing_is_compound_growth(monkeypatch):
    monkeypatch.setattr(core, "S_BASE", 0.0)
    r, n = 0.01, 60
    t = table_from_returns(np.full(n, r), irx=0.0)
    inst = core.build_instruments(t, core.Scenario("M1"))
    for k in (2, 3):
        expected = (1.0 + k * r) ** np.arange(n)
        assert np.max(np.abs(inst.prices[f"US{k}"].to_numpy() / expected - 1.0)) < 1e-12


def test_leverage_decay_with_alternating_returns(monkeypatch):
    monkeypatch.setattr(core, "S_BASE", 0.0)
    x, n = 0.02, 40
    r = np.where(np.arange(n) % 2 == 1, x, -x)
    r[0] = 0.0
    t = table_from_returns(r, irx=0.0)
    inst = core.build_instruments(t, core.Scenario("M1"))
    for k in (2, 3):
        p = inst.prices[f"US{k}"].to_numpy()
        pairs = (1.0 + k * x) * (1.0 - k * x)
        assert pairs < 1.0
        for m in range(1, n // 2):
            assert p[2 * m] == pytest.approx(pairs ** m, rel=1e-12)
        assert p[-2] < p[0]


def test_leverage_financing_on_a_monday_matches_the_closed_form():
    n = 25
    t = table_from_returns(np.zeros(n), irx=4.0)
    inst = core.build_instruments(t, core.Scenario("M1"))
    dd = pd.Series(np.r_[1, np.diff(t.index.values).astype("timedelta64[D]").astype(int)], index=t.index)
    assert (dd == 3).any() and (dd == 1).any()
    for k in (2, 3):
        ratio = inst.prices[f"US{k}"] / inst.prices[f"US{k}"].shift(1)
        for day in range(1, n):
            d = int(dd.iloc[day])
            expected = 1.0 - (k - 1) * (0.04 * d / 360 + 0.01 * d / 365)
            assert ratio.iloc[day] == pytest.approx(expected, abs=1e-12, rel=0)
        assert ratio.iloc[1:][dd.iloc[1:] == 3].iloc[0] == pytest.approx(
            1.0 - (k - 1) * (0.04 * 3 / 360 + 0.01 * 3 / 365), abs=1e-12)


def test_leverage_ruin_is_absorbing_and_marks_the_configuration_that_holds_it():
    n = 40
    r = np.zeros(n)
    r[10] = -0.5                 # k=2: 1 + 2*(-0.5) = 0 before financing -> ruin
    r[15] = 1.0                  # a rebound does not bring it back
    t = table_from_returns(r, irx=0.0)
    inst = core.build_instruments(t, core.Scenario("M1"))
    assert "US2" in inst.ruin and inst.ruin["US2"] == t.index[10]
    assert "US1" not in inst.ruin
    assert (inst.prices["US2"].iloc[10:] == core.RUIN_PRICE).all()
    assert inst.prices["US2"].iloc[:10].min() > 0.5
    holds = sim(t, {t.index[0]: {"US2": 1.0}})
    assert holds.ruined and holds.ruin_date == t.index[10]
    assert holds.result.equity.iloc[-1] < 1e-6 * core.INITIAL
    exits = sim(t, {t.index[0]: {"US2": 1.0}, t.index[5]: {"TBILL": 1.0}})
    assert not exits.ruined
    unlevered = sim(t, {t.index[0]: {"US1": 1.0}})
    assert not unlevered.ruined
    # k=3 dies at -33.4%, k=2 survives it
    r2 = np.zeros(n)
    r2[10] = -0.34
    inst2 = core.build_instruments(table_from_returns(r2), core.Scenario("M1"))
    assert "US3" in inst2.ruin and "US2" not in inst2.ruin


def test_m2_cfd_formula_with_full_notional_financing():
    n = 6
    r = np.zeros(n)
    r[2] = 0.01
    t = table_from_returns(r, irx=4.0, start="2000-01-04")      # Tuesday: dd = 1 on that day
    inst = core.build_instruments(t, core.Scenario("M2"))
    k = 2
    expected = (1 + 2 * 0.01 - 2 * (0.04 + 0.0468) * 1 / 365 - 0.0003 * 2 * 1 * 0.01 / (1 + 2 * 0.01))
    ratio = inst.prices["US2"].iloc[2] / inst.prices["US2"].iloc[1]
    assert ratio == pytest.approx(expected, abs=1e-12, rel=0)
    # a flat day: only the overnight cost on the whole notional
    flat = inst.prices["US3"].iloc[1] / inst.prices["US3"].iloc[0]
    assert flat == pytest.approx(1 - 3 * (0.04 + 0.0468) * 1 / 365, abs=1e-12, rel=0)
    assert k == 2 and (inst.prices["US1"] == t["US"]).all()


def test_scenario_costs_base_and_stress():
    base, stress = core.Scenario("M1"), core.Scenario("M1", stress=True)
    assert base.c == 0.0015 and stress.c == pytest.approx(0.00195, abs=1e-15)
    assert stress.s == pytest.approx(0.013, abs=1e-15)
    assert stress.m == pytest.approx(0.0468 * 1.3, abs=1e-15) and stress.c_cfd == pytest.approx(0.00039)
    assert base.side_cost("TBILL") == 0.0 and base.side_cost("US3") == 0.0015
    m2 = core.Scenario("M2")
    assert m2.side_cost("US1") == 0.0015 and m2.side_cost("BOND2") == 2 * 0.0003
    assert m2.side_cost("INTL3") == pytest.approx(3 * 0.0003)
    with pytest.raises(ValueError):
        core.Scenario("M3")


@pytest.mark.parametrize("level", [0.0, 0.3, 1.0, 1.5, 1.999, 2.0, 2.2, 3.0])
def test_exposure_mix_is_exact_and_capital_sums_to_one(level):
    w = core.exposure_weights(level, "INTL")
    assert w.sum() == pytest.approx(1.0, abs=1e-12) and (w >= 0).all()
    exposure = sum(w[c] * core.LEVEL[c] for c in core.RISKY)
    assert exposure == pytest.approx(level, abs=1e-12)
    assert w[[c for c in core.RISKY if not c.startswith("INTL")]].sum() == 0.0


def test_exposure_mix_is_continuous_at_one_and_two():
    for edge in (1.0, 2.0):
        lo, hi = core.exposure_weights(edge - 1e-9), core.exposure_weights(edge + 1e-9)
        assert (lo - hi).abs().max() < 1e-8
    assert core.exposure_weights(1.0)["US1"] == 1.0 and core.exposure_weights(2.0)["US2"] == 1.0
    with pytest.raises(ValueError):
        core.exposure_weights(3.2)
    with pytest.raises(ValueError):
        core.exposure_weights(-0.1)


def test_basket_exposure_is_g_times_base_weight():
    base = {"US": 0.5, "INTL": 0.3, "BOND": 0.2}
    w = core.basket_weights(1.5, base)
    assert w.sum() == pytest.approx(1.0, abs=1e-12)
    for asset, wi in base.items():
        exposure = sum(w[f"{asset}{k}"] * k for k in (1, 2, 3))
        assert exposure == pytest.approx(1.5 * wi, abs=1e-12)
    with pytest.raises(ValueError):
        core.basket_weights(1.0, {"US": 0.5, "INTL": 0.4})


# --------------------------------------------------------------------------- audit 2: execution delay


@pytest.mark.parametrize("jump_row,expected_gain", [(10, False), (11, False), (12, True)])
def test_signal_on_day_j_earns_nothing_from_a_jump_on_j_or_j_plus_1(jump_row, expected_gain):
    n, j = 30, 10
    r = np.zeros(n)
    r[jump_row] = 0.10
    t = table_from_returns(r)
    run = sim(t, {t.index[0]: {"TBILL": 1.0}, t.index[j]: {"US1": 1.0}})
    twr, c = run.result.twr, core.Scenario().c
    assert twr.iloc[j] == pytest.approx(1.0, abs=1e-12)
    assert twr.iloc[j + 1] == pytest.approx(1.0 / (1 + c), abs=1e-12)
    final = twr.iloc[-1]
    if expected_gain:
        assert final == pytest.approx(1.1 / (1 + c), abs=1e-12)
    else:
        assert final == pytest.approx(1.0 / (1 + c), abs=1e-12)
    assert run.result.trades.query("ticker == 'US1'")["date"].iloc[0] == t.index[j + 1]


def test_lag_below_one_is_refused_and_default_engine_call_uses_lag_one(monkeypatch):
    t = flat_table(30)
    inst = core.build_instruments(t)
    tg = core.targets_frame({t.index[0]: {"US1": 1.0}})
    with pytest.raises(ValueError, match="ritardo"):
        core.simulate_targets(inst, tg, start=t.index[0], lag=0)
    seen = []
    original = core.engine_simulate

    def spy(*args, **kwargs):
        seen.append(kwargs["lag"])
        return original(*args, **kwargs)

    monkeypatch.setattr(core, "engine_simulate", spy)
    core.simulate_targets(inst, tg, start=t.index[0])
    core.simulate_targets(inst, tg, start=t.index[0], lag=2)
    assert seen == [1, 2]


def test_simulation_starts_in_cash_and_first_return_day_is_the_second_row():
    t = make_table(80)
    run = sim(t, {t.index[0]: {"US1": 1.0}})
    assert run.returns.index[0] == t.index[1] and run.base_date == t.index[0]
    # row 1 is the execution day: only the cost; the market return starts on row 2
    assert run.returns.iloc[0] == pytest.approx(-0.0015 / 1.0015, abs=1e-12)
    assert run.returns.iloc[1] == pytest.approx(t["US"].iloc[2] / t["US"].iloc[1] - 1, abs=1e-12)


# --------------------------------------------------------------------------- audit 5 and 6: costs and drift


@pytest.mark.parametrize("stress", [False, True])
def test_every_weight_change_pays_c_on_the_traded_value_and_tbill_is_free(stress):
    n = 6
    t = flat_table(5 * 2 * n + 10)
    rows = {t.index[5 * i]: ({"US1": 1.0} if i % 2 == 0 else {"TBILL": 1.0}) for i in range(2 * n)}
    sc = core.Scenario("M1", stress=stress)
    run = sim(t, rows, scenario=sc)
    c = 0.00195 if stress else 0.0015
    assert sc.c == pytest.approx(c, abs=1e-15)
    tr = run.result.trades
    us = tr[tr["ticker"] == "US1"]
    assert len(us) == 2 * n
    assert (us["fee"] - c * us["notional"]).abs().max() < 1e-9
    assert tr[tr["ticker"] == "TBILL"]["fee"].abs().max() == 0.0
    assert run.result.fees == pytest.approx(c * us["notional"].sum(), abs=1e-9)
    nav = run.result.equity.iloc[-1] / core.INITIAL
    assert abs(nav - ((1 - c) / (1 + c)) ** n) < 1e-9


def test_stress_costs_exactly_1_3_times_base_per_unit_traded():
    t = flat_table(40)
    rows = {t.index[0]: {"US1": 1.0}, t.index[20]: {"TBILL": 1.0}}
    fees = {}
    for stress in (False, True):
        run = sim(t, rows, scenario=core.Scenario(stress=stress))
        us = run.result.trades.query("ticker == 'US1'")
        fees[stress] = (us["fee"] / us["notional"]).to_numpy()
    assert np.allclose(fees[True], 1.3 * fees[False], rtol=1e-12, atol=0)


def test_switching_between_leverage_levels_pays_on_both_legs():
    t = flat_table(40)
    run = sim(t, {t.index[0]: {"US2": 1.0}, t.index[10]: {"US3": 1.0}})
    tr = run.result.trades
    sell = tr[(tr["ticker"] == "US2") & (tr["side"] == "sell")]
    buy = tr[(tr["ticker"] == "US3") & (tr["side"] == "buy")]
    assert len(sell) == 1 and len(buy) == 1
    assert sell["fee"].iloc[0] == pytest.approx(0.0015 * sell["notional"].iloc[0], abs=1e-9)
    assert buy["fee"].iloc[0] == pytest.approx(0.0015 * buy["notional"].iloc[0], abs=1e-9)
    assert sell["date"].iloc[0] == buy["date"].iloc[0] == t.index[11]


def test_m2_charges_k_times_the_cfd_cost_on_leveraged_legs_and_c_on_level_one():
    t = flat_table(50)
    sc = core.Scenario("M2")
    run = sim(t, {t.index[0]: {"US1": 1.0}, t.index[10]: {"US2": 1.0}, t.index[20]: {"US3": 1.0}},
              scenario=sc)
    tr = run.result.trades
    expect = {"US1": 0.0015, "US2": 2 * 0.0003, "US3": 3 * 0.0003}
    for ticker, pct in expect.items():
        rows = tr[tr["ticker"] == ticker]
        assert len(rows) >= 1
        assert (rows["fee"] - pct * rows["notional"]).abs().max() < 1e-9


def test_rebalancing_is_not_free_and_weights_drift_with_the_price_ratio():
    n = 60
    t = flat_table(n)
    t["INTL"] = 100.0 * 1.01 ** np.arange(n)            # INTL grows 1% a day, US flat
    rows = {t.index[0]: {"US1": 0.5, "INTL1": 0.5}, t.index[20]: {"US1": 0.5, "INTL1": 0.5}}
    run = sim(t, rows)
    w = run.weights
    g = (t["INTL"].iloc[19] / t["INTL"].iloc[1])
    assert w["INTL1"].iloc[19] == pytest.approx(0.5 * g / (0.5 * g + 0.5), abs=1e-9)
    units = run.result.units.iloc[20]
    prices = pd.Series({"US1": t["US"].iloc[21], "INTL1": t["INTL"].iloc[21]})
    value = units[["US1", "INTL1"]] * prices
    nav = float(value.sum())
    drift = abs(value["INTL1"] / nav - 0.5)
    tr = run.result.trades
    day = tr[tr["date"] == t.index[21]]
    sell = day[day["side"] == "sell"]
    buy = day[day["side"] == "buy"]
    c = 0.0015
    # the overweight leg is sold by exactly |target - drifted| * NAV; the fee is c on what was traded
    assert sell["notional"].sum() == pytest.approx(drift * nav, abs=1e-9 * nav)
    assert day["fee"].sum() == pytest.approx(c * (sell["notional"].sum() + buy["notional"].sum()),
                                             abs=1e-9 * nav)
    assert day["fee"].sum() > 0
    # first order, the fee is c * sum |target - drifted| * NAV (the buy is smaller by c^2 terms)
    assert abs(day["fee"].sum() - c * 2 * drift * nav) < 4 * c * c * drift * nav


# --------------------------------------------------------------------------- audit 1: lookahead


def _perturb_future(table: pd.DataFrame, cut: pd.Timestamp, rng) -> pd.DataFrame:
    out = table.copy()
    later = out.index > cut
    for col in ("US", "INTL", "BOND"):
        factors = np.cumprod(rng.uniform(0.8, 1.25, later.sum()))
        out.loc[later, col] = out.loc[later, col].to_numpy() * factors
    out.loc[later, "IRX"] = rng.uniform(0.5, 6.0, later.sum())
    out["TBILL"] = core.tbill_index(out["IRX"])
    return out


def test_instruments_and_simulation_up_to_t_do_not_depend_on_later_data():
    rng = np.random.default_rng(SEED)
    t = make_table(260, seed=7)
    rows = {t.index[0]: {"US2": 1.0}, t.index[40]: {"INTL1": 0.5, "BOND3": 0.3},
            t.index[90]: {"US1": 0.2, "TBILL": 0.8}, t.index[150]: {"US3": 1.0}}
    for _ in range(5):
        cut_pos = int(rng.integers(60, 200))
        cut = t.index[cut_pos]
        shocked = _perturb_future(t, cut, rng)
        for sc in (core.Scenario("M1"), core.Scenario("M2")):
            a, b = core.build_instruments(t, sc), core.build_instruments(shocked, sc)
            pd.testing.assert_frame_equal(a.prices.loc[:cut], b.prices.loc[:cut])
            trunc = core.build_instruments(t.loc[:cut], sc)
            pd.testing.assert_frame_equal(a.prices.loc[:cut], trunc.prices)
            ra = core.simulate_targets(a, core.targets_frame(rows), start=t.index[0])
            rb = core.simulate_targets(b, core.targets_frame(rows), start=t.index[0])
            pd.testing.assert_series_equal(ra.returns.loc[:cut], rb.returns.loc[:cut])


def test_decision_days_do_not_change_when_the_table_is_truncated():
    rng = np.random.default_rng(SEED)
    index = pd.bdate_range("1998-01-02", "2003-12-31")
    full = {n: core.decision_dates(index, n) for n in core.DECISION_DAYS}
    for pos in rng.integers(300, len(index) - 5, 20):
        t_day = index[int(pos)]
        cut = index[: int(pos) + 1]
        for n, dates in full.items():
            got = core.decision_dates(cut, n)
            # the base rule needs the next row to know the month is over: a month-end t is not yet decided
            want = dates[dates < t_day] if n is None else dates[dates <= t_day]
            assert list(got) == list(want), (n, t_day)


def test_walk_forward_choice_for_year_y_uses_only_data_before_y():
    t = make_table(2800, seed=3)
    mk = core.market_of(t)
    idx = t.index[1:]
    r_us = mk.r["US"].reindex(idx)
    early = idx.year <= 2002
    a = fake_run(pd.Series(r_us + np.where(early, 0.0005, -0.0005), index=idx), {"US1": 1.0})
    b = fake_run(pd.Series(r_us + np.where(early, -0.0005, 0.0005), index=idx), {"BOND1": 1.0})
    sc = core.Scenario()
    base = core.walk_forward_family({"A1": a, "A2": b}, mk, sc, 2003, 2006)
    shock = idx.year >= 2005
    a2 = fake_run(pd.Series(np.where(shock, r_us - 0.004, a.returns), index=idx), {"US1": 1.0})
    b2 = fake_run(pd.Series(np.where(shock, r_us + 0.004, b.returns), index=idx), {"BOND1": 1.0})
    shocked = core.walk_forward_family({"A1": a2, "A2": b2}, mk, sc, 2003, 2006)
    for y in (2003, 2004, 2005):
        assert shocked.picks[y] == base.picks[y]
        assert shocked.scores[y] == base.scores[y]
    assert base.picks[2003] == "A1"
    assert shocked.picks[2006] == "A2"


def test_walk_forward_switch_cost_is_paid_once_on_the_first_day_of_the_year():
    t = make_table(2800, seed=4)
    mk = core.market_of(t)
    idx = t.index[1:]
    r_us = mk.r["US"].reindex(idx)
    year = idx.year
    a = pd.Series(r_us + np.where(year <= 2002, 0.0005, -0.01), index=idx)
    b = pd.Series(r_us + np.where(year <= 2002, -0.0005, 0.01), index=idx)
    runs = {"A1": fake_run(a, {"US1": 1.0}), "A2": fake_run(b, {"BOND1": 1.0})}
    wf = core.walk_forward_family(runs, mk, core.Scenario(), 2003, 2005)
    assert wf.picks == {2003: "A1", 2004: "A2", 2005: "A2"}
    assert wf.switch_cost[2003] == 0.0 and wf.switch_cost[2005] == 0.0
    assert wf.switch_cost[2004] == pytest.approx(2 * 0.0015, abs=1e-15)     # c * sum |delta w| = 2c
    y04 = wf.returns[wf.returns.index.year == 2004]
    expected = b[b.index.year == 2004].copy()
    expected.iloc[0] -= 2 * 0.0015
    pd.testing.assert_series_equal(y04, expected)
    y05 = wf.returns[wf.returns.index.year == 2005]
    pd.testing.assert_series_equal(y05, b[b.index.year == 2005])
    assert len(wf.returns) == (year.isin([2003, 2004, 2005])).sum()


def test_walk_forward_switch_cost_in_m2_uses_each_legs_own_cost():
    t = make_table(2800, seed=4)
    mk = core.market_of(t)
    idx = t.index[1:]
    r_us = mk.r["US"].reindex(idx)
    year = idx.year
    a = pd.Series(r_us + np.where(year <= 2002, 0.0005, -0.01), index=idx)
    b = pd.Series(r_us + np.where(year <= 2002, -0.0005, 0.01), index=idx)
    sc = core.Scenario("M2")
    runs = {"B1": fake_run(a, {"US2": 1.0}, sc), "B2": fake_run(b, {"US3": 1.0}, sc)}
    wf = core.walk_forward_family(runs, mk, sc, 2003, 2004)
    assert wf.switch_cost[2004] == pytest.approx(2 * 0.0003 + 3 * 0.0003, abs=1e-15)


def test_walk_forward_ties_go_to_the_lowest_id_in_natural_order():
    t = make_table(2800, seed=5)
    mk = core.market_of(t)
    idx = t.index[1:]
    same = pd.Series(mk.r["US"].reindex(idx) + 0.0001, index=idx)
    runs = {"A10": fake_run(same, {"US1": 1.0}), "A2": fake_run(same.copy(), {"US1": 1.0}),
            "A1": fake_run(same.copy(), {"US1": 1.0})}
    wf = core.walk_forward_family(runs, mk, core.Scenario(), 2003, 2004)
    assert set(wf.picks.values()) == {"A1"}
    assert wf.switch_cost == {2003: 0.0, 2004: 0.0}
    runs.pop("A1")
    assert set(core.walk_forward_family(runs, mk, core.Scenario(), 2003, 2004).picks.values()) == {"A2"}


# --------------------------------------------------------------------------- audit 9: calendar


def test_calendar_gap_longer_than_five_rows_is_not_filled():
    raw = make_raw("2010-01-01", "2010-12-31")
    days = raw.index
    raw.loc[days[100:108], "INTL"] = np.nan
    table = core.assemble_table(raw)
    assert set(days[100:105]).issubset(table.index) and not set(days[105:108]).intersection(table.index)
    assert (table.loc[days[100:105], "INTL"] == raw["INTL"].iloc[99]).all()
    assert table.index.is_monotonic_increasing and table.index.is_unique
    assert set(table.index).issubset(set(days))


def test_table_calendar_is_the_us_trading_days_on_the_real_snapshot(real):
    us_days = real.raw["US"].dropna().index
    want = us_days[us_days >= real.table.index[0]]
    gaps = want.difference(real.table.index)
    assert len(gaps) == 0 or len(gaps) < 5
    assert set(real.table.index).issubset(set(us_days))
    assert real.table.index[0] == pd.Timestamp("1996-04-29")


def test_base_decision_is_the_last_trading_day_of_each_finished_month():
    index = pd.bdate_range("2001-01-01", "2001-06-29")
    got = core.decision_dates(index)
    assert list(got) == list(index[core.st.period_ends(index, "monthly")])
    assert got[0] == pd.Timestamp("2001-01-31") and got[-1] == pd.Timestamp("2001-05-31")
    assert pd.Timestamp("2001-06-29") not in got            # the last month is not finished


@pytest.mark.parametrize("n", [3, 7, 11, 15])
def test_nth_trading_day_decision(n):
    index = pd.bdate_range("2001-01-01", "2001-06-29")
    got = core.decision_dates(index, n)
    firsts = pd.Series(index, index=index).groupby([index.year, index.month])
    for (_, _), days in firsts:
        assert days.iloc[n - 1] in got


def test_month_shorter_than_n_uses_its_last_trading_day():
    index = pd.bdate_range("2001-01-01", "2001-03-30")
    short = index[~((index >= "2001-02-13") & (index <= "2001-02-28"))]      # February: 8 days left
    feb = short[short.month == 2]
    assert len(feb) == 8
    assert core.decision_dates(short, 11)[1] == feb[-1]
    assert core.decision_dates(short, 7)[1] == feb[6]
    with pytest.raises(ValueError):
        core.decision_rows(short, 0)


def test_open_month_is_decided_only_once_the_nth_day_exists():
    index = pd.bdate_range("2001-01-01", "2001-02-09")        # February has 7 days so far
    assert len(core.decision_dates(index, 7)) == 2
    assert len(core.decision_dates(index, 8)) == 1


def test_real_calendar_has_at_least_15_trading_days_every_month(real):
    idx = real.table.index[real.table.index >= core.SIM_START]
    counts = pd.Series(1, index=idx).groupby([idx.year, idx.month]).sum()
    assert counts.min() == 15 and counts.idxmin() == (2001, 9)
    base = core.decision_dates(idx)
    var15 = core.decision_dates(idx, 15)
    sept = var15[(var15.year == 2001) & (var15.month == 9)]
    assert sept[0] == idx[(idx.year == 2001) & (idx.month == 9)][-1]
    assert len(var15) == len(counts) or len(var15) == len(counts) - 1
    assert len(base) == len(counts) - 1


def test_p5_blocks_are_six_of_611_and_one_of_613_on_the_real_validation(real):
    days = real.table.index[(real.table.index >= core.VALID_START) & (real.table.index <= core.VALID_END)]
    blocks = core.p5_blocks(days)
    sizes = [int(((days >= a) & (days <= z)).sum()) for a, z in blocks]
    assert sizes == [611] * 6 + [613] and sum(sizes) == 4279
    assert blocks[0][0] == days[0] and blocks[-1][1] == days[-1]
    for (_, z), (a, _) in zip(blocks[:-1], blocks[1:], strict=True):
        assert days.get_loc(a) == days.get_loc(z) + 1


# --------------------------------------------------------------------------- audit 10: benchmark


def test_benchmark_b_for_k_below_one_is_k_us_plus_one_minus_k_tbill_every_day():
    t = make_table(300, seed=9)
    mk = core.market_of(t)
    idx = t.index[1:]
    r_s = 0.4 * mk.r["US"].reindex(idx)                    # k = 0.4
    out = core.compare(r_s, mk, core.Scenario())
    assert out["k"] == pytest.approx(0.4, abs=1e-12)
    by_price = 0.4 * t["US"].pct_change() + 0.6 * t["TBILL"].pct_change()
    ours = core.benchmark_b(mk.r["US"].reindex(idx), mk, core.Scenario(), out["k"])
    assert (ours - by_price.reindex(idx)).abs().max() < 1e-12


def test_benchmark_b_with_leverage_pays_financing_on_the_borrowed_part():
    t = make_table(80, seed=10, irx=3.0)
    mk = core.market_of(t)
    idx = t.index[1:]
    r_us = mk.r["US"].reindex(idx)
    sc = core.Scenario("M1")
    b = core.benchmark_b(r_us, mk, sc, 2.0)
    expected = 2.0 * r_us - 1.0 * (mk.rf.reindex(idx) + 0.01 * mk.dd.reindex(idx) / 365.0)
    assert (b - expected).abs().max() < 1e-12
    m2 = core.benchmark_b(r_us, mk, core.Scenario("M2"), 2.0)
    expected_m2 = 2.0 * r_us - 2.0 * (0.03 + 0.0468) * mk.dd.reindex(idx) / 365.0
    assert (m2 - expected_m2).abs().max() < 1e-12
    low = core.benchmark_b(r_us, mk, core.Scenario("M2"), 0.5)
    assert (low - 0.5 * r_us).abs().max() < 1e-15          # k < 1 in M2: cash earns nothing


# ---- benchmark (b) in M2, protocol v1.1 section 6: same mix as the strategy's instruments (review point 1)

BENCH_KS = [0.5, 1.0, 1.0001, 1.5, 2.0, 2.5, 3.0]


def _instrument_mix(table, scenario, k):
    """Daily-rebalanced mix of section 3 built from the instruments (US1/US2/US3 and TBILL)."""
    inst = core.build_instruments(table, scenario)
    ret = inst.prices.pct_change().iloc[1:]
    return (ret * core.exposure_weights(k, "US")).sum(axis=1)


@pytest.mark.parametrize("model", ["M1", "M2"])
@pytest.mark.parametrize("k", BENCH_KS)
def test_benchmark_b_equals_the_instrument_mix_of_section_3(model, k, monkeypatch):
    monkeypatch.setattr(core, "C_CFD_BASE", 0.0)       # (b) has no trading costs: remove the CFD re-zeroing term
    t = make_table(120, seed=31, irx=4.0)
    mk = core.market_of(t)
    sc = core.Scenario(model)
    idx = t.index[1:]
    bench = core.benchmark_b(mk.r["US"].reindex(idx), mk, sc, k)
    mix = _instrument_mix(t, sc, k)
    assert (bench - mix.reindex(idx)).abs().max() < 1e-12, (model, k)


@pytest.mark.parametrize("k, notional", [(0.5, 0.0), (1.0, 0.0), (1.0001, 0.0002), (1.5, 1.0),
                                         (2.0, 2.0), (2.5, 2.5), (3.0, 3.0)])
def test_benchmark_b_m2_known_values_on_a_flat_market(k, notional):
    t = flat_table(40, irx=4.0)                          # r = 0, IRX 4%: only the financing is left
    mk = core.market_of(t)
    idx = t.index[1:]
    b = core.benchmark_b(mk.r["US"].reindex(idx), mk, core.Scenario("M2"), k)
    expected = -notional * (0.04 + 0.0468) * mk.dd.reindex(idx) / 365.0
    assert (b - expected).abs().max() < 1e-15


def test_benchmark_b_m2_has_no_jump_at_k_one_and_is_continuous_at_two():
    t = flat_table(260, irx=4.0)
    mk = core.market_of(t)
    idx = t.index[1:]
    r_us = mk.r["US"].reindex(idx)
    years = (idx[-1] - t.index[0]).days / 365.25
    sc = core.Scenario("M2")

    def cost(k):                                          # annual financing cost of (b), fraction of NAV
        return -float(core.benchmark_b(r_us, mk, sc, k).sum()) / years

    old_formula_at_one = 1.0001 * (0.04 + 0.0468)         # v1.0 charged the whole notional once k > 1
    assert cost(1.0) == 0.0 and cost(0.99) == 0.0
    assert cost(1.0001) < 1e-4 < 0.01 * old_formula_at_one   # no 8.4 pt/year step any more
    assert abs(cost(2.0001) - cost(1.9999)) < 1e-3
    grid = [0.5, 1.0, 1.0001, 1.2, 1.5, 1.8, 2.0, 2.0001, 2.5, 3.0]
    costs = [cost(k) for k in grid]
    assert costs == sorted(costs)                         # more exposure never costs less


def test_benchmark_b_m1_is_untouched_by_the_v1_1_correction():
    t = make_table(100, seed=32, irx=3.0)
    mk = core.market_of(t)
    idx = t.index[1:]
    r_us = mk.r["US"].reindex(idx)
    sc = core.Scenario("M1", stress=True)
    for k in (0.4, 1.0, 1.0001, 1.5, 2.0, 2.5):
        expected = (k * r_us + (1.0 - k) * mk.rf.reindex(idx)
                    - max(k - 1.0, 0.0) * sc.s * mk.dd.reindex(idx) / 365.0)
        assert (core.benchmark_b(r_us, mk, sc, k) - expected).abs().max() < 1e-15


def test_compare_cagr_uses_calendar_days_from_the_prior_close():
    t = make_table(260, seed=11)
    mk = core.market_of(t)
    idx = t.index[1:]
    r_s = 0.5 * mk.r["US"].reindex(idx)
    out = core.compare(r_s, mk, core.Scenario())
    days = (idx[-1] - t.index[0]).days
    assert out["base"] == str(t.index[0].date()) and out["n"] == len(idx)
    assert out["cagr_s"] == pytest.approx(math.exp(np.log1p(r_s).sum() * 365.25 / days) - 1, abs=1e-12)
    r_a = mk.r["US"].reindex(idx).copy()
    r_a.iloc[0] = (1 + r_a.iloc[0]) / 1.0015 - 1
    assert out["cagr_a"] == pytest.approx(math.exp(np.log1p(r_a).sum() * 365.25 / days) - 1, abs=1e-12)
    assert out["d_cagr_a_pt"] == pytest.approx((out["cagr_s"] - out["cagr_a"]) * 100, abs=1e-12)
    assert out["beats"] == (out["d_cagr_a_pt"] > 0 and out["d_cagr_b_pt"] > 0)


def test_compare_beats_needs_both_benchmarks():
    t = make_table(500, seed=12, mu=0.0008)
    mk = core.market_of(t)
    idx = t.index[1:]
    r_us = mk.r["US"].reindex(idx)
    assert core.compare(r_us + 0.0005, mk, core.Scenario())["beats"]
    assert not core.compare(r_us - 0.0005, mk, core.Scenario())["beats"]
    zero = core.compare(r_us * 0.0 + 1e-9 * np.arange(len(idx)), mk, core.Scenario())
    assert np.isfinite(zero["k"])


def test_construction_controls_on_synthetic_data_pass_and_report_numbers():
    raw = make_raw("1996-04-29", "2019-12-31", seed=5, sigma=0.002)
    data = core.build_data(raw)
    out = core.check_construction_controls(data)
    assert set(out) >= {"CC1", "CC2", "CC3", "G1", "thresholds"}
    assert 1.98 <= out["CC1"]["k"] <= 2.02 and abs(out["CC1"]["d_cagr_b_pt"]) <= 0.10
    assert abs(out["CC2"]["k"] - 1) <= 0.001 and abs(out["CC2"]["d_cagr_a_pt"]) <= 0.02
    assert out["CC3"]["k"] < 1 and out["CC3"]["identity_max_err"] < 1e-12
    assert out["G1"] is True and all(out[c]["pass"] for c in ("CC1", "CC2", "CC3"))


def test_construction_controls_fail_when_the_benchmark_ignores_financing(monkeypatch):
    raw = make_raw("1996-04-29", "2019-12-31", seed=5, sigma=0.002)
    data = core.build_data(raw)

    def no_financing(r_us, mk, scenario, k):
        return k * r_us

    monkeypatch.setattr(core, "benchmark_b", no_financing)
    out = core.check_construction_controls(data)
    assert out["CC1"]["pass"] is False and out["G1"] is False


def test_construction_controls_on_the_real_snapshot_are_green(real):
    out = core.check_construction_controls(real)
    assert out["G1"] is True
    assert 1.98 <= out["CC1"]["k"] <= 2.02
    assert abs(out["CC1"]["d_cagr_b_pt"]) <= 0.10
    assert abs(out["CC2"]["k"] - 1.0) <= 0.001 and abs(out["CC2"]["d_cagr_a_pt"]) <= 0.02
    assert out["CC3"]["k"] < 1.0 and out["CC3"]["identity_max_err"] < 1e-12
    assert out["CC1"]["first"] == "1998-01-05" and out["CC1"]["last"] == "2019-12-31"
    assert not out["CC1"]["ruined"]


# --------------------------------------------------------------------------- section 13 metrics, P5, P6


def test_metrics_on_a_known_path():
    t = make_table(60, seed=13)
    mk = core.market_of(t)
    idx = t.index[1:]
    r = pd.Series(0.01, index=idx)
    r.iloc[10] = -0.05
    out = core.metrics(r, mk)
    level = np.r_[1.0, np.cumprod(1 + r.to_numpy())]
    assert out["max_dd"] == pytest.approx((level / np.maximum.accumulate(level) - 1).min(), abs=1e-12)
    assert out["worst_day"] == -0.05 and out["n_days"] == len(idx)
    assert out["vol"] == pytest.approx(r.std(ddof=1) * math.sqrt(252), abs=1e-12)
    ex = r - mk.rf.reindex(idx)
    assert out["sharpe"] == pytest.approx(ex.mean() / ex.std(ddof=1) * math.sqrt(252), abs=1e-12)
    months = (1 + r).groupby([idx.year, idx.month]).prod() - 1
    assert out["worst_month"] == pytest.approx(months.min(), abs=1e-12)


def test_longest_underwater_months_counts_peak_to_first_recovery():
    days = pd.DatetimeIndex(["2020-01-01", "2020-01-31", "2020-03-01", "2020-04-01", "2020-06-30",
                             "2020-07-31"])
    level = pd.Series([1.0, 1.1, 1.0, 0.9, 1.1, 1.05], index=days)
    # peak 2020-01-31 (1.1); back at 1.1 on 2020-06-30 = 151 days; then a new dip to the end = 31 days
    assert core.longest_underwater_months(level) == pytest.approx(151 / 30.44, abs=1e-12)
    up = pd.Series([1.0, 1.1, 1.2], index=days[:3])
    assert core.longest_underwater_months(up) == 0.0
    open_end = pd.Series([1.0, 1.1, 1.0], index=days[:3])
    assert core.longest_underwater_months(open_end) == pytest.approx((days[2] - days[1]).days / 30.44)


def test_monthly_compound_is_close_to_close_with_the_first_month_from_the_base():
    t = make_table(80, seed=14, start="2003-01-02")
    mk = core.market_of(t)
    idx = t.index[1:]
    r = mk.r["US"].reindex(idx)
    m = core.monthly_compound(r)
    closes = t["US"].groupby([t.index.year, t.index.month]).last()
    assert m.iloc[1] == pytest.approx(closes.iloc[1] / closes.iloc[0] - 1, abs=1e-12)
    assert m.iloc[0] == pytest.approx(closes.iloc[0] / t["US"].iloc[0] - 1, abs=1e-12)
    assert m.index[0] == t.index[t.index.month == 1][-1]


def test_gross_exposure_weights_each_instrument_by_its_leverage():
    w = pd.DataFrame({"US2": [0.5], "US3": [0.25], "BOND1": [0.1], "TBILL": [0.15]})
    assert core.gross_exposure(w).iloc[0] == pytest.approx(0.5 * 2 + 0.25 * 3 + 0.1)


def test_run_activity_counts_executions_fees_and_financing():
    n = 6
    t = flat_table(5 * 2 * n + 10)
    rows = {t.index[5 * i]: ({"US1": 1.0} if i % 2 == 0 else {"TBILL": 1.0}) for i in range(2 * n)}
    act = core.run_activity(sim(t, rows))
    assert act["executions"] == 2 * n and act["fees"] > 0
    assert act["executions_py"] == pytest.approx(act["executions"] / act["years"])
    assert act["financing_py"] == 0.0                           # level 1 pays no financing
    long = flat_table(400)
    run = sim(long, {long.index[0]: {"US2": 1.0}})
    fin = core.run_activity(run)["financing_py"]
    assert fin == pytest.approx(0.01, rel=0.03)                 # (k-1) * s on the whole capital
    assert core.run_activity(run)["gross_exposure"] == pytest.approx(2.0, rel=0.01)


def test_p5_counts_blocks_with_positive_delta_cagr_b():
    t = make_table(700, seed=15)
    mk = core.market_of(t)
    idx = t.index[1:]
    r_us = mk.r["US"].reindex(idx)
    good = core.p5_check(r_us + 0.0006, mk, core.Scenario())
    assert good["n_positive"] == 7 and good["passes"]
    sizes = [b["n"] for b in good["blocks"]]
    assert sum(sizes) == len(idx) and sizes[:-1] == [len(idx) // 7] * 6
    bad = core.p5_check(r_us - 0.0006, mk, core.Scenario())
    assert bad["n_positive"] == 0 and not bad["passes"]
    mixed = r_us + np.where(np.arange(len(idx)) < 4 * (len(idx) // 7), 0.0008, -0.0008)
    out = core.p5_check(pd.Series(mixed, index=idx), mk, core.Scenario())
    assert out["n_positive"] == 4 and not out["passes"]
    assert 0.0 <= out["abs_positive_share"] <= 1.0


def test_p6_flags_a_single_dominant_year_and_a_ruin():
    t = make_table(4300, seed=16, start="2003-01-02")
    mk = core.market_of(t)
    idx = t.index[1:]
    r_us = mk.r["US"].reindex(idx)
    even = core.p6_check(r_us + 0.0004, mk, core.Scenario(), first_year=2003, last_year=2018)
    assert even["passes"] and even["sum_a"] > 0 and even["max_a"] <= 0.5 * even["sum_a"]
    lumpy = pd.Series(np.where(idx.year == 2008, r_us + 0.004, r_us), index=idx)
    out = core.p6_check(lumpy, mk, core.Scenario(), first_year=2003, last_year=2018)
    assert out["max_year"] == 2008 and not out["share_ok"] and not out["passes"]
    assert not core.p6_check(r_us + 0.0004, mk, core.Scenario(), ruined=True, first_year=2003,
                             last_year=2018)["passes"]


def test_monthly_active_is_strategy_minus_benchmark_b_by_month():
    t = make_table(300, seed=17, start="2003-01-02")
    mk = core.market_of(t)
    idx = t.index[1:]
    r_us = mk.r["US"].reindex(idx)
    r_s = 0.8 * r_us + 0.0002
    a = core.monthly_active(r_s, mk, core.Scenario())
    k = r_s.std(ddof=1) / r_us.std(ddof=1)
    r_b = core.benchmark_b(r_us, mk, core.Scenario(), k)
    want = core.monthly_compound(r_s) - core.monthly_compound(r_b)
    pd.testing.assert_series_equal(a, want)
    assert len(a) == len(set(zip(idx.year, idx.month, strict=True)))


# --------------------------------------------------------------------------- audit 12: deflated Sharpe


def _two_point(mean, sd, t=204):
    """Series with exact mean, skew 0 and (biased) kurtosis 1: half mean+sd, half mean-sd."""
    return np.where(np.arange(t) % 2 == 0, mean + sd, mean - sd)


def test_dsr_is_one_half_when_sr_hat_equals_sr0():
    n_eff, v = 10, 1e-4
    trials = np.array([0.01 * (-1) ** i * (1 + i % 3) for i in range(78)])
    trials = trials - trials.mean()
    trials = trials / trials.std(ddof=1) * math.sqrt(v)           # variance exactly 1e-4
    sd = 0.04
    sr0 = core.deflated_sharpe(_two_point(0.0, sd), trials, n_eff)["sr0"]
    assert sr0 == pytest.approx(0.015745983013449715, abs=1e-12)
    mean = sr0 * sd * math.sqrt(204 / 203)                         # SR_hat = mean / std(ddof=1) = SR0
    out = core.deflated_sharpe(_two_point(mean, sd), trials, n_eff)
    assert out["sr_hat"] == pytest.approx(sr0, abs=1e-12)
    assert out["dsr"] == pytest.approx(0.5, abs=1e-9)
    assert out["skew"] == pytest.approx(0.0, abs=1e-12) and out["kurtosis"] == pytest.approx(1.0, abs=1e-12)


def test_dsr_hand_computed_case_with_symmetric_two_point_returns():
    raw_trials = np.array([0.0, 0.02, 0.0, 0.02])
    trials = np.sqrt(1e-4 / float(np.var(raw_trials, ddof=1))) * raw_trials     # variance exactly 1e-4
    assert np.var(trials, ddof=1) == pytest.approx(1e-4, abs=1e-18)
    a = _two_point(0.01, 0.04)
    out = core.deflated_sharpe(a, trials, 10)
    sr = 0.01 / (0.04 * math.sqrt(204 / 203))
    sr0 = 0.015745983013449715                                         # sqrt(V)(...) by erf bisection
    z = (sr - sr0) * math.sqrt(203)                                    # g3 = 0, g4 = 1: denominator 1
    assert out["dsr"] == pytest.approx(0.5 * math.erfc(-z / math.sqrt(2)), abs=1e-12)
    n78 = core.deflated_sharpe(a, trials, 78)
    assert n78["sr0"] == pytest.approx(0.024419146302147844, abs=1e-12)
    assert n78["dsr"] < out["dsr"]


def test_dsr_denominator_uses_skew_and_kurtosis():
    a = np.array([0.03, 0.01, 0.0, -0.01, -0.02, 0.05, 0.0, 0.01, -0.03, 0.02], dtype=float)
    trials = np.array([0.1, 0.2, 0.3, 0.05])
    out = core.deflated_sharpe(a, trials, 10)
    d = a - a.mean()
    g3 = (d ** 3).mean() / (d ** 2).mean() ** 1.5
    g4 = (d ** 4).mean() / (d ** 2).mean() ** 2
    sr = a.mean() / a.std(ddof=1)
    z = (sr - out["sr0"]) * 3.0 / math.sqrt(1 - g3 * sr + (g4 - 1) / 4 * sr ** 2)
    assert out["dsr"] == pytest.approx(0.5 * math.erfc(-z / math.sqrt(2)), abs=1e-12)
    assert out["skew"] == pytest.approx(g3, abs=1e-12) and out["kurtosis"] == pytest.approx(g4, abs=1e-12)


def test_n_eff_is_n_for_independent_trials_and_the_floor_for_identical_ones():
    assert core.n_eff_from_corr(np.eye(78)) == 78
    assert core.n_eff_from_corr(np.ones((78, 78))) == 10
    blocks = np.kron(np.eye(13), np.ones((6, 6)))                      # 13 groups of 6 identical trials
    assert core.n_eff_from_corr(blocks) == 13
    assert core.n_eff_from_corr(np.eye(5)) == 5 and core.n_eff_from_corr(np.eye(150), cap=78) == 78
    half = np.kron(np.eye(39), np.ones((2, 2)))
    assert core.n_eff_from_corr(half) == 39


def test_sr0_grows_with_n_eff():
    trials = np.array([0.05, 0.1, -0.02, 0.07, 0.03, 0.0])
    a = _two_point(0.01, 0.04)
    sr0 = [core.deflated_sharpe(a, trials, n)["sr0"] for n in (10, 20, 40, 78)]
    assert sr0 == sorted(sr0) and len(set(sr0)) == 4


def test_dsr_report_end_to_end_on_independent_trials():
    rng = np.random.default_rng(SEED)
    trials = pd.DataFrame(rng.normal(0.003, 0.03, (204, 40)))
    a = pd.Series(trials[0].to_numpy())
    out = core.dsr_report(a, trials)
    assert 10 <= out["n_eff"] <= 40 and out["n_trials"] == 40
    assert out["dsr_n78_info"] <= out["dsr"] + 1e-12
    with pytest.raises(ValueError):
        core.dsr_report(a.iloc[:100], trials)
    bad = trials.copy()
    bad[3] = 0.0
    with pytest.raises(ValueError):
        core.dsr_report(a, bad)
    assert core.N_TRIALS == 78 and core.N_EFF_FLOOR == 10


# --------------------------------------------------------------------------- audit 13: holdout guard


@pytest.fixture
def sandbox(tmp_path):
    folder = tmp_path / "ricerca"
    folder.mkdir()
    proto = tmp_path / "proto.md"
    proto.write_text("protocollo di prova v1", encoding="utf-8")
    make_raw().to_csv(folder / "snap.csv")
    sha = hashlib.sha256((folder / "snap.csv").read_bytes()).hexdigest()
    return SimpleNamespace(folder=folder, proto=proto, sha=sha)


def _load(sb, **kw):
    return core.load_snapshot(folder=sb.folder, name="snap.csv", expected_sha256=sb.sha,
                              protocol_path=sb.proto, **kw)


GOOD_FINALIST = {"family": "A", "frozen_config": "A1", "dsr": 0.97, "gross_exposure": 1.1, "rank": 1}


def _finalists(sb):
    """The finalists file as the protocol wants it: written once by ``write_finalists``."""
    return core.write_finalists([dict(GOOD_FINALIST)], sb.folder, sb.proto)


def _handmade(sb, **body):
    """A file named like the finalists file but written by hand (what the guard must not trust)."""
    (sb.folder / core.FINALISTE_NAME).write_text(json.dumps(body), encoding="utf-8")


def test_base_loader_never_returns_dates_after_2019_12_31(sandbox):
    data = _load(sandbox)
    assert data.table.index.max() <= pd.Timestamp("2019-12-31")
    assert data.raw.index.max() <= pd.Timestamp("2019-12-31") and not data.holdout
    _finalists(sandbox)
    assert _load(sandbox).table.index.max() <= pd.Timestamp("2019-12-31")     # even when allowed


def test_loader_stops_when_the_snapshot_hash_is_wrong(sandbox):
    with pytest.raises(core.SnapshotHashError):
        core.load_snapshot(folder=sandbox.folder, name="snap.csv")        # default is the protocol hash
    with pytest.raises(core.SnapshotHashError):
        core.load_snapshot(folder=sandbox.folder, name="snap.csv", expected_sha256="0" * 64)
    with (sandbox.folder / "snap.csv").open("a", encoding="utf-8") as fh:
        fh.write("2021-07-01,1,1,1,1\n")
    with pytest.raises(core.SnapshotHashError):
        _load(sandbox)


def test_holdout_is_refused_without_finalists(sandbox):
    with pytest.raises(core.HoldoutRefused, match="manca"):
        _load(sandbox, holdout=True)


def test_holdout_is_refused_with_a_wrong_or_missing_protocol_hash(sandbox):
    _handmade(sandbox, finalists=[GOOD_FINALIST], **{core.FINALISTE_HASH_KEY: "0" * 64})
    with pytest.raises(core.HoldoutRefused, match="hash"):
        _load(sandbox, holdout=True)
    _handmade(sandbox, finalists=[GOOD_FINALIST])
    with pytest.raises(core.HoldoutRefused, match="hash"):
        _load(sandbox, holdout=True)
    (sandbox.folder / core.FINALISTE_NAME).write_text("non json", encoding="utf-8")
    with pytest.raises(core.HoldoutRefused, match="illeggibile"):
        _load(sandbox, holdout=True)
    (sandbox.folder / core.FINALISTE_NAME).write_text("[1, 2]", encoding="utf-8")      # valid JSON, not an object
    with pytest.raises(core.HoldoutRefused, match="illeggibile"):
        _load(sandbox, holdout=True)
    (sandbox.folder / core.FINALISTE_NAME).unlink()
    _finalists(sandbox)
    sandbox.proto.write_text("protocollo modificato", encoding="utf-8")        # protocol changed since
    with pytest.raises(core.HoldoutRefused, match="hash"):
        _load(sandbox, holdout=True)
    assert not (sandbox.folder / core.HOLDOUT_NAME).exists()


def test_holdout_is_refused_when_the_holdout_file_exists(sandbox):
    _finalists(sandbox)
    (sandbox.folder / core.HOLDOUT_NAME).write_text("{}", encoding="utf-8")
    with pytest.raises(core.HoldoutRefused, match="esiste"):
        _load(sandbox, holdout=True)
    assert _load(sandbox).table.index.max() <= pd.Timestamp("2019-12-31")   # the base path is unaffected


def test_holdout_is_readable_only_once_and_the_marker_is_made_at_the_moment_of_access(sandbox):
    _finalists(sandbox)
    marker_path = sandbox.folder / core.HOLDOUT_NAME
    assert not marker_path.exists()
    data = _load(sandbox, holdout=True)
    assert data.holdout and data.table.index.max() > pd.Timestamp("2020-12-31")
    on_disk = json.loads(marker_path.read_text(encoding="utf-8"))      # written by the loader, not by the caller
    assert on_disk["protocol_sha256"] == core.protocol_sha256(sandbox.proto) and "opened_at" in on_disk
    with pytest.raises(core.HoldoutRefused, match="esiste"):           # second read: refused, no marker call needed
        _load(sandbox, holdout=True)
    with pytest.raises(core.HoldoutRefused):
        core.write_holdout_marker({"note": "giro 2"}, sandbox.folder, sandbox.proto)
    assert _load(sandbox).table.index.max() <= pd.Timestamp("2019-12-31")   # the base path stays open


def test_the_marker_is_created_exclusively_even_if_the_precheck_is_stale(sandbox, monkeypatch):
    _finalists(sandbox)
    monkeypatch.setattr(core, "check_holdout_access", lambda *a, **k: None)   # another process won the race
    (sandbox.folder / core.HOLDOUT_NAME).write_text("{}", encoding="utf-8")
    with pytest.raises(core.HoldoutRefused, match="esiste"):
        _load(sandbox, holdout=True)
    assert (sandbox.folder / core.HOLDOUT_NAME).read_text(encoding="utf-8") == "{}"   # not overwritten


def test_a_bad_snapshot_hash_does_not_burn_the_holdout(sandbox):
    _finalists(sandbox)
    with pytest.raises(core.SnapshotHashError):
        core.load_snapshot(True, folder=sandbox.folder, name="snap.csv", expected_sha256="0" * 64,
                           protocol_path=sandbox.proto)
    assert not (sandbox.folder / core.HOLDOUT_NAME).exists()
    assert _load(sandbox, holdout=True).holdout                          # still readable, once


def test_the_authorised_holdout_data_can_be_used_by_the_core(sandbox):
    _finalists(sandbox)
    data = _load(sandbox, holdout=True)
    inst = data.instruments()
    run = core.simulate_targets(inst, core.targets_frame({data.table.index[0]: {"US1": 1.0}}),
                                start=data.table.index[0])
    assert run.returns.index[-1] > pd.Timestamp("2021-01-01") and data.market.index[-1] == data.table.index[-1]


# ---- finalists file (review point 3)


def test_write_finalists_writes_once_with_the_protocol_hash_computed_from_the_file(sandbox):
    body = core.write_finalists([dict(GOOD_FINALIST)], sandbox.folder, sandbox.proto)
    path = sandbox.folder / core.FINALISTE_NAME
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk == body and body[core.FINALISTE_HASH_KEY] == core.protocol_sha256(sandbox.proto)
    assert body["finalists"] == [GOOD_FINALIST] and body["finalists_digest"]
    first = path.read_bytes()
    with pytest.raises(core.HoldoutRefused, match="esiste"):
        core.write_finalists([dict(GOOD_FINALIST, family="B")], sandbox.folder, sandbox.proto)
    assert path.read_bytes() == first                                       # never touched again


@pytest.mark.parametrize("bad", [
    [],
    [GOOD_FINALIST, dict(GOOD_FINALIST, family="B"), dict(GOOD_FINALIST, family="D")],      # more than 2
    [dict(GOOD_FINALIST, dsr=0.949)],                                                        # DSR below 0.95
    [dict(GOOD_FINALIST, dsr=float("nan"))],
    [{"family": "A", "dsr": 0.97}],                                                          # no frozen config
    [dict(GOOD_FINALIST, frozen_config="")],
    [dict(GOOD_FINALIST), dict(GOOD_FINALIST, frozen_config="A2")],                          # same family twice
    ["A"],
], ids=["empty", "three", "dsr-low", "dsr-nan", "no-config", "blank-config", "same-family", "not-a-dict"])
def test_write_finalists_refuses_an_empty_or_malformed_list_and_writes_nothing(sandbox, bad):
    with pytest.raises(core.HoldoutRefused):
        core.write_finalists(bad, sandbox.folder, sandbox.proto)
    assert not (sandbox.folder / core.FINALISTE_NAME).exists()


def test_a_handmade_finalists_file_with_the_right_hash_and_zero_finalists_is_refused(sandbox):
    good_hash = {core.FINALISTE_HASH_KEY: core.protocol_sha256(sandbox.proto)}
    _handmade(sandbox, finalists=[], esito="nullo", **good_hash)
    with pytest.raises(core.HoldoutRefused, match="finalist"):
        _load(sandbox, holdout=True)
    _handmade(sandbox, finalists=[GOOD_FINALIST], **good_hash)             # finalists but not from write_finalists
    with pytest.raises(core.HoldoutRefused, match="finalist"):
        _load(sandbox, holdout=True)
    _handmade(sandbox, **good_hash)                                          # no list at all
    with pytest.raises(core.HoldoutRefused, match="finalist"):
        _load(sandbox, holdout=True)
    assert not (sandbox.folder / core.HOLDOUT_NAME).exists()


def test_a_finalists_file_edited_after_writing_is_refused(sandbox):
    _finalists(sandbox)
    path = sandbox.folder / core.FINALISTE_NAME
    body = json.loads(path.read_text(encoding="utf-8"))
    body["finalists"][0]["frozen_config"] = "A9"                             # swapped after the fact
    path.write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(core.HoldoutRefused, match="finalist"):
        _load(sandbox, holdout=True)
    body["finalists"].append(dict(GOOD_FINALIST, family="B"))
    body["finalists"].append(dict(GOOD_FINALIST, family="D"))                # 3 finalists, even with a fresh digest
    body["finalists_digest"] = core.canonical_hash({"finalists": body["finalists"],
                                                    core.FINALISTE_HASH_KEY: body[core.FINALISTE_HASH_KEY]})
    path.write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(core.HoldoutRefused, match="finalist"):
        _load(sandbox, holdout=True)


def test_write_output_cannot_produce_a_valid_finalists_file(sandbox):
    target = sandbox.folder / core.FINALISTE_NAME
    with pytest.raises(core.HoldoutRefused):
        core.write_output(target, {"finalists": [GOOD_FINALIST]}, protocol_path=sandbox.proto)
    assert not target.exists()
    other = sandbox.folder / "altro.json"                                    # written elsewhere, then renamed
    core.write_output(other, {"finalists": [GOOD_FINALIST]}, protocol_path=sandbox.proto)
    other.rename(target)
    with pytest.raises(core.HoldoutRefused, match="finalist"):
        _load(sandbox, holdout=True)


# ---- date guard on every path (review point 4)


def _table_past_the_base_end():
    t = make_table(300, seed=41, start="2019-06-03")
    assert t.index[-1] > pd.Timestamp(core.BASE_END)
    return t


def test_data_built_by_hand_cannot_hold_dates_after_the_base_end():
    t = _table_past_the_base_end()
    with pytest.raises(core.HoldoutRefused):
        core.Data(t, False)
    with pytest.raises(core.HoldoutRefused):
        core.Data(table=t, holdout=True)                                     # self-declared holdout, no authorisation
    with pytest.raises(core.HoldoutRefused):
        core.Data(t, True, None, None, object())                             # a made-up authorisation
    ok = t.loc[: core.BASE_END]
    assert core.Data(ok, False).table.index[-1] <= pd.Timestamp(core.BASE_END)
    with pytest.raises(core.HoldoutRefused):                                 # raw rows past the end, table fine
        core.Data(ok, False, None, make_raw("2019-06-03", "2020-03-31"))


def test_build_data_with_holdout_is_refused_without_authorisation():
    raw = make_raw("2019-06-03", "2020-06-30")
    with pytest.raises(core.HoldoutRefused):
        core.build_data(raw, holdout=True)
    with pytest.raises(core.HoldoutRefused):
        core.build_data(raw, holdout=True, snapshot_sha256=core.SNAPSHOT_SHA256)
    with pytest.raises(core.HoldoutRefused):
        core.build_data(raw, holdout=True, _grant=object())
    assert core.build_data(raw).table.index[-1] == pd.Timestamp(core.BASE_END)      # the cut still works


def test_instruments_and_simulation_refuse_dates_after_the_base_end_without_authorisation():
    t = _table_past_the_base_end()
    with pytest.raises(core.HoldoutRefused):
        core.build_instruments(t, core.Scenario())
    idx = pd.bdate_range("2019-11-01", "2020-02-28")
    px = pd.DataFrame(1.0, index=idx, columns=core.INSTRUMENTS)
    drag = pd.DataFrame(0.0, index=idx, columns=core.RISKY)
    by_hand = core.Instruments(px, drag, {}, core.Scenario())                 # no authorisation
    with pytest.raises(core.HoldoutRefused):
        core.simulate_targets(by_hand, core.targets_frame({idx[0]: {"US1": 1.0}}), start=idx[0])


RESEARCH_DIR = Path(__file__).resolve().parents[1] / "research"


def _bypass_violations(source: str) -> list[str]:
    """Calls and names that would open the holdout or build data outside the core's guarded paths."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
            if name == "Data":
                found.append(f"riga {node.lineno}: Data(...)")
            if name == "load_snapshot" and node.args:
                found.append(f"riga {node.lineno}: load_snapshot con argomento posizionale")
            for kw in node.keywords:
                closed = isinstance(kw.value, ast.Constant) and kw.value.value is False
                if kw.arg is None and name in ("build_data", "load_snapshot", "build_instruments"):
                    found.append(f"riga {node.lineno}: {name}(**...)")
                if kw.arg == "holdout" and not closed:
                    found.append(f"riga {node.lineno}: {name}(holdout=...)")
                if kw.arg == "_grant":
                    found.append(f"riga {node.lineno}: {name}(_grant=...)")
        if (isinstance(node, ast.Name) and node.id == "_HOLDOUT_GRANT") or (
                isinstance(node, ast.Attribute) and node.attr == "_HOLDOUT_GRANT"):
            found.append(f"riga {node.lineno}: _HOLDOUT_GRANT")
    return found


def test_the_static_check_catches_the_bypasses_it_is_meant_to_catch():
    for bad in ("core.build_data(raw, holdout=True)", "build_data(raw, holdout=flag)", "Data(t, False)",
                "core.Data(table=t, holdout=True)", "core.load_snapshot(holdout=True)",
                "core.load_snapshot(True)", "core.build_data(raw, **kw)", "x = core._HOLDOUT_GRANT",
                "core.build_instruments(t, _grant=g)"):
        assert _bypass_violations(bad), bad
    for fine in ("core.build_data(raw)", "core.build_data(raw, holdout=False)", "core.load_snapshot()",
                 "core.load_snapshot(folder=f)", "isinstance(x, core.Data)", "d: core.Data = load()"):
        assert not _bypass_violations(fine), fine


def test_no_research_file_outside_the_core_builds_data_or_opens_the_holdout():
    files = sorted(p for p in RESEARCH_DIR.glob("bot2_*.py") if p.name != "bot2_core.py")
    assert {p.name for p in files} >= {"bot2_run.py", "bot2_fam_ab.py", "bot2_fam_d.py", "bot2_fam_eh.py"}
    for path in files:
        assert _bypass_violations(path.read_text(encoding="utf-8")) == [], path.name


def test_real_holdout_is_closed_while_no_finalists_exist():
    real_dir = core.paths.home() / "ricerca"
    if (real_dir / core.FINALISTE_NAME).exists() or (real_dir / core.HOLDOUT_NAME).exists():
        pytest.skip("la fase 4 ha gia' scritto i file delle finaliste")
    with pytest.raises(core.HoldoutRefused):
        core.load_snapshot(holdout=True)


def test_build_data_cuts_before_computing_anything():
    raw = make_raw("2019-06-03", "2020-06-30")
    cut = core.build_data(raw)
    assert cut.table.index.max() == pd.Timestamp("2019-12-31") and len(cut.raw) == len(cut.table)
    full = core.build_data(raw, holdout=True, _grant=core._HOLDOUT_GRANT)    # what load_snapshot does after the checks
    assert full.table.index.max() == pd.Timestamp("2020-06-30") and full.holdout
    with pytest.raises(ValueError):
        core.build_data(raw[["US", "INTL", "BOND"]])


# --------------------------------------------------------------------------- audit 14: determinism and output files


def _full_run_digest(seed):
    t = make_table(260, seed=seed)
    mk = core.market_of(t)
    rows = {t.index[0]: {"US2": 1.0}, t.index[70]: {"INTL1": 0.5, "BOND2": 0.5}, t.index[150]: {"TBILL": 1.0}}
    run = sim(t, rows)
    return core.canonical_hash({"cmp": core.compare(run.returns, mk, core.Scenario()),
                                "met": core.metrics(run.returns, mk),
                                "act": core.run_activity(run),
                                "ret": run.returns.round(15).tolist()})


def test_two_identical_runs_give_the_same_result_hash():
    assert _full_run_digest(21) == _full_run_digest(21)
    assert _full_run_digest(21) != _full_run_digest(22)


def test_canonical_hash_ignores_key_order_and_non_finite_floats():
    assert core.canonical_hash({"a": 1.0, "b": [1, 2]}) == core.canonical_hash({"b": [1, 2], "a": 1.0})
    assert core.canonical_hash({"x": float("nan")}) == core.canonical_hash({"x": None})


def test_output_files_carry_the_protocol_and_snapshot_hash(tmp_path):
    proto = tmp_path / "p.md"
    proto.write_text("v1", encoding="utf-8")
    out = tmp_path / "sub" / "bot2_test.json"
    body = core.write_output(out, {"x": 1.5, "nan": float("nan")}, protocol_path=proto)
    on_disk = json.loads(out.read_text(encoding="utf-8"))
    assert on_disk == body
    assert on_disk["protocol_sha256"] == hashlib.sha256(b"v1").hexdigest()
    assert on_disk["snapshot_sha256"] == core.SNAPSHOT_SHA256 and on_disk["nan"] is None
    first = out.read_bytes()
    core.write_output(out, {"x": 1.5, "nan": float("nan")}, protocol_path=proto)
    assert out.read_bytes() == first                                    # deterministic bytes
    with pytest.raises(FileExistsError):
        core.write_output(out, {}, protocol_path=proto, overwrite=False)
    proto.write_text("v2", encoding="utf-8")
    assert core.protocol_sha256(proto) == hashlib.sha256(b"v2").hexdigest()


def test_protocol_hash_is_computed_on_the_fly_and_matches_the_frozen_version():
    assert core.protocol_sha256() == FROZEN_PROTOCOL_SHA


def test_decision_day_constants_follow_the_protocol():
    assert core.DECISION_DAYS == (None, 3, 7, 11, 15)
    assert core.SEED_TESTS == 20261127
    assert (core.C_BASE, core.S_BASE, core.M_BASE, core.C_CFD_BASE) == (0.0015, 0.01, 0.0468, 0.0003)
    assert core.STRESS_FACTOR == 1.3 and core.INITIAL == 10_000.0
