"""Tests of family D of the "bot 2" research (research/bot2_fam_d.py, protocol PREREG_BOT2.md 4.3).

Synthetic series only (no network, no broker, no LLM). The single test that touches the real price
snapshot reads it read-only through the loader, which cuts it at 2019-12-31 (holdout closed), and checks
only the shape, columns and dates of the target weights: never returns or metrics. Each test names the
audit item of section 12 it covers.
"""

from __future__ import annotations

import hashlib
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_RESEARCH = Path(__file__).resolve().parents[1] / "research"
if str(_RESEARCH) not in sys.path:
    sys.path.insert(0, str(_RESEARCH))

import bot2_fam_d as fam  # noqa: E402

core = fam.core
SEED = core.SEED_TESTS                          # 20261127
EXPECTED = {                                    # section 4.3: id -> (rule, W, sigma*)
    "D1": ("vol_target", 21, 0.15), "D2": ("vol_target", 21, 0.25),
    "D3": ("vol_target", 63, 0.15), "D4": ("vol_target", 63, 0.25),
    "D5": ("risk_parity", 63, 0.10), "D6": ("risk_parity", 63, 0.15),
    "D7": ("risk_parity", 126, 0.10), "D8": ("risk_parity", 126, 0.15),
}
IDS = list(EXPECTED)
NTHS = [None, 3, 7, 11, 15]
SCENARIO = core.Scenario()


# --------------------------------------------------------------------------- helpers


def raw_from_returns(us, intl, bond, start="1996-04-29", irx=3.0) -> pd.DataFrame:
    """Raw snapshot-like table (US, INTL, BOND, IRX) whose daily returns are the given ones."""
    n = len(us)
    idx = pd.bdate_range(start, periods=n)

    def level(r):
        r = np.asarray(r, dtype=float).copy()
        r[0] = 0.0
        return 100.0 * np.cumprod(1.0 + r)

    return pd.DataFrame({"US": level(us), "INTL": level(intl), "BOND": level(bond), "IRX": float(irx)},
                        index=idx)


def random_raw(n=640, seed=3, sigma=0.01, start="1996-04-29") -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    return raw_from_returns(rng.normal(0.0004, sigma, n), rng.normal(0.0003, 1.2 * sigma, n),
                            rng.normal(0.0001, sigma / 3, n), start=start)


@pytest.fixture(scope="module")
def data() -> core.Data:
    return core.build_data(random_raw())


def exposures(targets: pd.DataFrame) -> pd.DataFrame:
    """Exposure per underlying asset (sum of level x weight), one column per asset."""
    return pd.DataFrame({a: sum(targets[f"{a}{k}"] * k for k in core.LEVELS) for a in core.ASSET_NAMES})


def sample_rows(n_rows: int, start: int, count: int = 20) -> np.ndarray:
    """Dates of the anti-lookahead tests: ``count`` rows drawn with the protocol's seed."""
    rng = np.random.default_rng(SEED)
    return np.sort(rng.choice(np.arange(start, n_rows - 1), size=count, replace=False))


# --------------------------------------------------------------------------- audit 15: ids and grid


def test_family_has_exactly_the_eight_configurations_of_section_4_3():
    assert tuple(IDS) == fam.FAMILY_IDS
    assert len(fam.FAMILY_IDS) == 8
    got = {i: (c.rule, c.window, c.sigma) for i, c in fam.CONFIGS.items()}
    assert got == EXPECTED
    assert list(fam.CONFIGS) == IDS


def test_build_family_d_returns_one_frame_per_id_in_order(data):
    out = fam.build_family_d(data, SCENARIO)
    assert list(out) == IDS
    for frame in out.values():
        assert list(frame.columns) == core.INSTRUMENTS


def test_only_the_base_decision_day_and_the_four_variants_are_accepted(data):
    for nth in NTHS:
        fam.build_family_d(data, SCENARIO, nth)
    for bad in (0, 1, 5, 20, 3.5):
        with pytest.raises(ValueError):
            fam.build_family_d(data, SCENARIO, bad)


def test_family_d_is_not_identical_to_any_configuration_of_27_11():
    # Section 4.6: 0 of the 8 D configurations repeat a run of 27/11 (the 6 repeated ones are A1, A4,
    # A7, E1, E4, H1). The n of the multiple-testing correction counts the 8 as new.
    assert fam.IDENTICAL_TO_27_11 == ()


# --------------------------------------------------------------------------- audit 1: lookahead


@pytest.mark.parametrize("nth", NTHS, ids=lambda n: "base" if n is None else f"day{n}")
@pytest.mark.parametrize("cid", IDS)
def test_lookahead_truncation_and_perturbation(data, cid, nth):
    table = data.table
    full = fam.build_config(cid, data, nth)
    window = fam.CONFIGS[cid].window
    ends = core.decision_rows(table.index, nth)
    rows = set(sample_rows(len(table), window + 2).tolist())
    rows |= {int(r) for r in ends[(ends > window + 2) & (ends < len(table) - 2)][:3]}   # month ends too
    rng = np.random.default_rng(SEED)
    for i in sorted(rows):
        t = table.index[i]
        # (1) truncation: decisions dated before t are those of the full table (the last row of a
        # truncated table is never a decision day, hence "< t").
        cut = fam.build_config(cid, core.Data(table.loc[:t], False), nth)
        pd.testing.assert_frame_equal(cut.loc[cut.index < t], full.loc[full.index < t],
                                      check_exact=True, check_freq=False, check_index_type=False)
        # (2) perturbation: random factors on the prices after t leave the decisions dated <= t as they were.
        bumped = table.copy()
        after = bumped.index > t
        bumped.loc[after, ["US", "INTL", "BOND"]] *= rng.uniform(0.5, 2.0, size=(int(after.sum()), 3))
        pert = fam.build_config(cid, core.Data(bumped, False), nth)
        pd.testing.assert_frame_equal(pert.loc[pert.index <= t], full.loc[full.index <= t],
                                      check_exact=True, check_freq=False, check_index_type=False)


@pytest.mark.parametrize("cid", ["D1", "D3", "D5", "D7"])
def test_volatility_window_is_exactly_w_returns_up_to_the_decision_day(data, cid):
    # The window of W returns ends at the decision row i and starts at row i-W+1: the return of row
    # i-W is out, the one of row i-W+1 is in, and nothing after i is looked at.
    cfg = fam.CONFIGS[cid]
    table = data.table
    base = fam.build_config(cid, data)
    i = int(core.decision_rows(table.index)[len(core.decision_rows(table.index)) // 2])
    assert i > cfg.window + 1
    date = table.index[i]

    def changed(k: int) -> pd.Series:
        t2 = table.copy()
        t2.iloc[k:, t2.columns.get_indexer(["US", "INTL", "BOND"])] *= 1.07   # one return changes
        return fam.build_config(cid, core.Data(t2, False)).loc[date]

    # (prices after the bump are rescaled, so the unchanged returns differ only by float rounding)
    np.testing.assert_allclose(changed(i - cfg.window).to_numpy(), base.loc[date].to_numpy(), atol=1e-9)
    inside = changed(i - cfg.window + 1).to_numpy()
    assert np.abs(inside - base.loc[date].to_numpy()).max() > 1e-3


# --------------------------------------------------------------------------- audit 2: execution lag


def test_every_engine_call_has_lag_at_least_one(data, monkeypatch):
    seen = []
    original = core.engine_simulate

    def spy(*args, **kwargs):
        seen.append(kwargs["lag"])
        return original(*args, **kwargs)

    monkeypatch.setattr(core, "engine_simulate", spy)
    runs = fam.run_family(data, SCENARIO)
    assert list(runs) == IDS and len(seen) == 8
    assert all(lag >= 1 for lag in seen)
    assert fam.EXEC_LAG >= 1
    inst = data.instruments(SCENARIO)
    with pytest.raises(ValueError, match="ritardo"):
        core.simulate_targets(inst, fam.build_family_d(data, SCENARIO)["D1"], lag=0)


def test_trades_happen_only_on_the_row_after_a_decision_day(data):
    table = data.table
    sim_index = table.index[table.index >= pd.Timestamp(core.SIM_START)]
    for nth in (None, 7):
        decisions = core.decision_dates(table.index, nth)
        later = {sim_index[sim_index.get_loc(d) + 1] for d in decisions
                 if d >= sim_index[0] and sim_index.get_loc(d) + 1 < len(sim_index)}
        allowed = later | {sim_index[1]}          # the position in force is dated to the first row
        for cid, run in fam.run_family(data, SCENARIO, nth).items():
            tr = run.result.trades
            assert len(tr) > 0, cid
            assert set(pd.DatetimeIndex(tr["date"])) <= allowed, cid


def test_a_jump_on_the_decision_day_is_seen_but_the_new_weights_start_the_day_after():
    # US flat, then a +10% jump on decision day d (a month end after the simulation start): the
    # vol-targeting rule sees it at once (D1 target at d is far below 3), but the old position (US3)
    # is still held at the close of d and the new one is reached only at the close of d+1.
    n = 700
    flat = np.zeros(n)
    raw = raw_from_returns(flat, flat, flat, irx=0.0)
    probe = core.build_data(raw).table
    ends = core.decision_dates(probe.index)
    d = ends[ends >= pd.Timestamp("1998-03-01")][0]
    j = probe.index.get_loc(d)
    us = np.zeros(n)
    us[j] = 0.10
    data = core.build_data(raw_from_returns(us, flat, flat, irx=0.0))
    targets = fam.build_family_d(data, SCENARIO)["D1"]
    before = targets.loc[targets.index < d].iloc[-1]
    assert before["US3"] == pytest.approx(1.0, abs=1e-12)           # zero volatility: leverage cap
    assert targets.loc[d, "US3"] < 0.01 and targets.loc[d, "US1"] > 0.2
    run = fam.run_family(data, SCENARIO)["D1"]
    nxt = data.table.index[j + 1]
    assert run.weights.loc[d, "US3"] > 0.99                          # not yet rebalanced at the close of d
    for name in core.INSTRUMENTS:
        assert run.weights.loc[nxt, name] == pytest.approx(targets.loc[d, name], abs=1e-9)


# --------------------------------------------------------------------------- audit 9: calendar


@pytest.mark.parametrize("cid", IDS)
def test_decision_days_are_the_core_ones_from_row_w_onwards(data, cid):
    table = data.table
    window = fam.CONFIGS[cid].window
    for nth in NTHS:
        rows = core.decision_rows(table.index, nth)
        expected = table.index[rows[rows >= window]]
        got = fam.build_family_d(data, SCENARIO, nth)[cid].index
        assert list(got) == list(expected)
        assert table.index.get_loc(got[0]) >= window         # W returns exist: no decision with a short window
        assert got.is_monotonic_increasing and got.is_unique


def test_month_shorter_than_n_days_is_decided_on_its_last_trading_day():
    raw = random_raw(n=640)
    march = raw.index[(raw.index.year == 1997) & (raw.index.month == 3)]
    raw = raw.drop(march[5:])                                  # March 1997 keeps 5 trading days
    data = core.build_data(raw)
    last = data.table.index[(data.table.index.year == 1997) & (data.table.index.month == 3)][-1]
    assert last == march[4]
    for cid in ("D1", "D7"):
        short = fam.build_family_d(data, SCENARIO, 7)[cid]
        base = fam.build_family_d(data, SCENARIO)[cid]
        assert last in short.index and last in base.index
        month = short.index[(short.index.year == 1997) & (short.index.month == 3)]
        assert list(month) == [last]
        feb = short.index[(short.index.year == 1997) & (short.index.month == 2)]
        assert list(feb) == [data.table.index[(data.table.index.year == 1997)
                                              & (data.table.index.month == 2)][6]]   # 7th day, full month


# --------------------------------------------------------------------------- rule values (by hand)


@pytest.mark.parametrize("sigma_daily", [0.004, 0.01, 0.03], ids=["low", "mid", "high"])
@pytest.mark.parametrize("cid", ["D1", "D2", "D3", "D4"])
def test_vol_targeting_level_matches_a_hand_computation(cid, sigma_daily):
    cfg = fam.CONFIGS[cid]
    data = core.build_data(random_raw(n=520, sigma=sigma_daily, seed=11))
    targets = fam.build_family_d(data, SCENARIO)[cid]
    r = data.table["US"].pct_change()
    seen_levels = []
    for d, row in targets.iterrows():
        window = r.loc[:d].iloc[-cfg.window:]
        assert len(window) == cfg.window
        vol = window.std(ddof=1) * math.sqrt(252)
        level = min(3.0, cfg.sigma / vol)
        seen_levels.append(level)
        pd.testing.assert_series_equal(row, core.exposure_weights(level, "US"), check_names=False,
                                       atol=1e-12, rtol=0)
        assert row[["INTL1", "INTL2", "INTL3", "BOND1", "BOND2", "BOND3"]].abs().max() == 0.0
    if sigma_daily == 0.004 and cfg.sigma == 0.25:
        assert max(seen_levels) > 2.0                  # the 2-3 branch of the mix table is covered


@pytest.mark.parametrize("cid", ["D5", "D6", "D7", "D8"])
def test_risk_parity_matches_a_hand_computation(cid):
    cfg = fam.CONFIGS[cid]
    data = core.build_data(random_raw(n=560, seed=5))
    targets = fam.build_family_d(data, SCENARIO)[cid]
    r = data.table[list(core.ASSET_NAMES)].pct_change()
    assert len(targets) > 3
    for d, row in targets.iterrows():
        win = r.loc[:d].iloc[-cfg.window:]
        vol = win.std(ddof=1) * math.sqrt(252)
        w = (1.0 / vol) / (1.0 / vol).sum()
        vol_p = (win @ w).std(ddof=1) * math.sqrt(252)
        g = min(3.0, cfg.sigma / vol_p)
        expected = core.basket_weights(g, w.to_dict())
        pd.testing.assert_series_equal(row, expected, check_names=False, atol=1e-12, rtol=0)
        np.testing.assert_allclose(exposures(row.to_frame().T).iloc[0].to_numpy(), (g * w).to_numpy(),
                                   atol=1e-12)


# --------------------------------------------------------------------------- "identical to 27/11" parts


@pytest.mark.parametrize("cid", ["D5", "D6", "D7", "D8"])
def test_risk_parity_base_weights_are_those_of_the_27_11_inverse_vol_rule(data, cid):
    # D5-D8 are not repeats (they add the portfolio-vol leverage), but their base weights w_i are the
    # 1/vol weights of `risk_parity` of 27/11 (st "inverse_vol", monthly): exposure_i / sum = w_i.
    cfg = fam.CONFIGS[cid]
    legacy = core.rs.build("risk_parity", data.table, {"window": cfg.window})
    targets = fam.build_family_d(data, SCENARIO)[cid]
    common = targets.index.intersection(legacy.index[1:])   # the first legacy row is the all-cash start
    assert list(common) == list(targets.index)
    exp = exposures(targets)
    shares = exp.div(exp.sum(axis=1), axis=0)
    np.testing.assert_allclose(shares.to_numpy(), legacy.loc[common, list(core.ASSET_NAMES)].to_numpy(),
                               atol=1e-12)


def test_the_27_11_rule_set_is_not_used_by_d1_to_d4(data):
    # D1-D4 hold only US (and its leveraged versions) and T-bills; the 27/11 inverse_vol is not a base.
    for cid in ("D1", "D2", "D3", "D4"):
        t = fam.build_family_d(data, SCENARIO)[cid]
        assert t[["INTL1", "INTL2", "INTL3", "BOND1", "BOND2", "BOND3"]].abs().to_numpy().max() == 0.0


# --------------------------------------------------------------------------- leverage cap, sums, universe


def quiet_data(kind: str) -> core.Data:
    n = 640
    if kind == "flat":
        z = np.zeros(n)
        return core.build_data(raw_from_returns(z, z, z))
    eps = 1e-9 * np.where(np.arange(n) % 2 == 0, 1.0, -1.0)    # volatility almost null, not exactly zero
    return core.build_data(raw_from_returns(eps, 0.7 * eps, 0.3 * eps))


@pytest.mark.parametrize("kind", ["flat", "almost_null"])
@pytest.mark.parametrize("cid", IDS)
def test_leverage_cap_of_three_holds_with_null_or_almost_null_volatility(cid, kind):
    t = fam.build_family_d(quiet_data(kind), SCENARIO)[cid]
    gross = core.gross_exposure(t)
    assert len(t) > 3
    assert (gross <= 3.0 + 1e-12).all()
    assert gross.to_numpy() == pytest.approx(3.0, abs=1e-12)    # the cap binds, no division blow-up
    assert (t[["US1", "INTL1", "BOND1", "TBILL"]].abs().to_numpy() <= 1.0 + 1e-12).all()
    assert np.isfinite(t.to_numpy()).all()


@pytest.mark.parametrize("nth", NTHS, ids=lambda n: "base" if n is None else f"day{n}")
def test_leverage_cap_and_sums_hold_on_noisy_data(data, nth):
    for cid, t in fam.build_family_d(data, SCENARIO, nth).items():
        assert (t.to_numpy() >= -1e-12).all(), cid
        np.testing.assert_allclose(t.sum(axis=1).to_numpy(), 1.0, atol=1e-12)
        gross = core.gross_exposure(t)
        assert (gross <= 3.0 + 1e-12).all(), cid
        assert (gross >= -1e-12).all()
        assert list(t.columns) == core.INSTRUMENTS
        # mixing rule of section 3: at most two adjacent levels of an asset at a time, never TBILL with 2-3x
        for a in core.ASSET_NAMES:
            held = [k for k in core.LEVELS if t[f"{a}{k}"].max() > 0]
            assert set(held) <= {1, 2, 3}
        two_three = t[["US2", "INTL2", "BOND2", "US3", "INTL3", "BOND3"]].sum(axis=1) > 1e-12
        assert (t.loc[two_three, "TBILL"] < 1e-12).all()


def test_low_volatility_case_uses_the_top_of_the_mix_table():
    # Volatility ~6.3% a year: D2 asks 25/6.3 ~ 4 -> capped at 3; D1 asks 15/6.3 ~ 2.4 -> between US2 and US3.
    n = 520
    rng = np.random.default_rng(9)
    us = rng.normal(0.0003, 0.004, n)
    data = core.build_data(raw_from_returns(us, us, us))
    d1 = fam.build_family_d(data, SCENARIO)["D1"]
    assert d1["US3"].max() > 0 and d1["US2"].max() > 0
    assert core.gross_exposure(d1).max() <= 3.0 + 1e-12
    d2 = fam.build_family_d(data, SCENARIO)["D2"]
    assert core.gross_exposure(d2).max() == pytest.approx(3.0, abs=1e-12)


@pytest.mark.parametrize("cid", IDS)
def test_only_us_intl_bond_tbill_and_their_synthetics_are_used(data, cid):
    t = fam.build_family_d(data, SCENARIO)[cid]
    assert set(t.columns) == set(core.INSTRUMENTS) == {f"{a}{k}" for a in ("US", "INTL", "BOND")
                                                      for k in (1, 2, 3)} | {"TBILL"}
    if fam.CONFIGS[cid].rule == "vol_target":
        assert t.drop(columns=["US1", "US2", "US3", "TBILL"]).abs().to_numpy().max() == 0.0
    else:
        assert exposures(t).min().min() > 0           # the three assets are all held


def test_scenario_does_not_change_the_target_weights(data):
    base = fam.build_family_d(data, core.Scenario("M1"))
    for other in (core.Scenario("M1", stress=True), core.Scenario("M2"), core.Scenario("M2", stress=True)):
        again = fam.build_family_d(data, other)
        for cid in IDS:
            pd.testing.assert_frame_equal(base[cid], again[cid], check_exact=True)


# --------------------------------------------------------------------------- run_family (simulation)


def test_run_family_returns_a_run_per_id_with_the_core_simulation(data):
    runs = fam.run_family(data, SCENARIO)
    targets = fam.build_family_d(data, SCENARIO)
    assert list(runs) == IDS
    for cid, run in runs.items():
        assert isinstance(run, core.Run)
        assert run.base_date == pd.Timestamp(core.SIM_START)
        assert run.returns.index[0] == data.table.index[data.table.index >= core.SIM_START][1]
        assert run.scenario == SCENARIO and run.ruined is False
        direct = core.simulate_targets(data.instruments(SCENARIO), targets[cid], start=core.SIM_START)
        pd.testing.assert_series_equal(run.returns, direct.returns, check_exact=True)


def test_run_family_works_in_the_cfd_scenario(data):
    runs = fam.run_family(data, core.Scenario("M2"))
    assert list(runs) == IDS and all(r.scenario.model == "M2" for r in runs.values())


# --------------------------------------------------------------------------- audit 14: determinism


def _digest(frames: dict) -> str:
    h = hashlib.sha256()
    for cid in sorted(frames):
        f = frames[cid]
        h.update(cid.encode())
        h.update(np.ascontiguousarray(f.to_numpy(dtype=float)).tobytes())
        h.update(f.index.to_numpy().tobytes())
        h.update("|".join(f.columns).encode())
    return h.hexdigest()


def test_two_rounds_give_the_same_hash(data):
    a = fam.build_family_d(data, SCENARIO)
    b = fam.build_family_d(core.build_data(random_raw()), SCENARIO)
    assert _digest(a) == _digest(b)
    ra, rb = fam.run_family(data, SCENARIO), fam.run_family(data, SCENARIO)
    assert _digest({k: v.returns.to_frame() for k, v in ra.items()}) == \
        _digest({k: v.returns.to_frame() for k, v in rb.items()})


# --------------------------------------------------------------------------- audit 3: universe and hygiene


def test_module_has_no_broker_llm_or_network_imports():
    src = Path(fam.__file__).read_text(encoding="utf-8")
    for banned in ("tradingagents.broker", "import requests", "import urllib", "import yfinance",
                   "anthropic", "openai", "import socket"):
        assert banned not in src, banned


# --------------------------------------------------------------------------- real snapshot: shape only


@pytest.fixture(scope="module")
def real():
    path = core.paths.home() / "ricerca" / core.SNAPSHOT_NAME
    if not path.is_file():
        pytest.skip("istantanea dei prezzi non presente")
    return core.load_snapshot()


def test_real_snapshot_targets_have_expected_shape_columns_and_dates(real):
    out = fam.build_family_d(real, SCENARIO)
    table = real.table
    assert table.index[-1] <= pd.Timestamp(core.BASE_END)          # holdout closed
    for cid, t in out.items():
        window = fam.CONFIGS[cid].window
        assert list(t.columns) == core.INSTRUMENTS
        assert t.index.is_monotonic_increasing and t.index.is_unique
        assert t.index.isin(table.index).all()
        assert t.index[0] == table.index[core.decision_rows(table.index)[core.decision_rows(
            table.index) >= window][0]]
        assert t.index[0] < pd.Timestamp(core.SIM_START)             # a position is in force at the start
        assert t.index[-1] <= pd.Timestamp(core.BASE_END)
        np.testing.assert_allclose(t.sum(axis=1).to_numpy(), 1.0, atol=1e-12)
        assert (core.gross_exposure(t) <= 3.0 + 1e-12).all()
