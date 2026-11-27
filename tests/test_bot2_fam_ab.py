"""Tests of the families A and B of the "bot 2" research (research/bot2_fam_ab.py, PREREG_BOT2.md 4.1-4.2).

Synthetic prices only: no network, no broker, no LLM. One test reads the real price snapshot through
the loader (cut at 2019-12-31, holdout closed) and only checks the shape, columns and dates of the
target weights, never returns or metrics; it skips when the snapshot is absent. Each test names the
audit item of section 12 it covers (anti-lookahead, execution lag, costs/leverage per section 4,
weight limits, determinism, grid count).
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_RESEARCH = Path(__file__).resolve().parents[1] / "research"
if str(_RESEARCH) not in sys.path:
    sys.path.insert(0, str(_RESEARCH))

import bot2_core as core  # noqa: E402
import bot2_fam_ab as fam  # noqa: E402

A_IDS = [f"A{i}" for i in range(1, 10)]
B_IDS = [f"B{i}" for i in range(1, 9)]
DAILY_IDS = ["A1", "A2", "A3", "A4", "A5", "A6", "B1", "B3", "B5", "B7"]
MONTHLY_IDS = ["A7", "A8", "A9", "B2", "B4", "B6", "B8"]
# (k above, below instrument, control) exactly as the table of section 4.2
B_SPEC = {
    "B1": (2, "US1", "daily"), "B2": (2, "US1", "monthly"),
    "B3": (2, "TBILL", "daily"), "B4": (2, "TBILL", "monthly"),
    "B5": (3, "US1", "daily"), "B6": (3, "US1", "monthly"),
    "B7": (3, "TBILL", "daily"), "B8": (3, "TBILL", "monthly"),
}
A_K = {"A1": 1, "A2": 2, "A3": 3, "A4": 1, "A5": 2, "A6": 3, "A7": 1, "A8": 2, "A9": 3}
NTHS = [None, 3, 7, 11, 15]


# --------------------------------------------------------------------------- helpers


def wavy_table(n=1100, seed=3, start="1996-04-29", irx=3.0, amp=0.002, period=360) -> pd.DataFrame:
    """US with a slow sinusoidal drift plus noise (several trend changes), INTL/BOND random walks."""
    idx = pd.bdate_range(start, periods=n)
    rng = np.random.default_rng(seed)
    drift = amp * np.sin(2 * np.pi * np.arange(n) / period)
    us = 100.0 * np.cumprod(1.0 + drift + rng.normal(0.0, 0.01, n))
    intl = 100.0 * np.cumprod(1.0 + rng.normal(0.0003, 0.012, n))
    bond = 100.0 * np.cumprod(1.0 + rng.normal(0.0001, 0.003, n))
    t = pd.DataFrame({"US": us, "INTL": intl, "BOND": bond, "IRX": float(irx)}, index=idx)
    t["TBILL"] = core.tbill_index(t["IRX"])
    return t


@pytest.fixture(scope="module")
def table() -> pd.DataFrame:
    return wavy_table()


@pytest.fixture(scope="module")
def built(table):
    return fam.build_from_table(table)


def held(w: pd.DataFrame, index: pd.DatetimeIndex) -> pd.DataFrame:
    """Weights in force on each day (a row stays until the next one)."""
    return w.reindex(w.index.union(index)).ffill().reindex(index)


def us_level(w: pd.DataFrame) -> pd.Series:
    """Leverage of the US instrument held (0 when out), assuming at most one US level at a time."""
    return w["US1"] * 1 + w["US2"] * 2 + w["US3"] * 3


def expected_sma_cross(us: pd.Series, fast=50, slow=200) -> pd.Series:
    return (us.rolling(fast).mean() > us.rolling(slow).mean()).astype(float)


def expected_donchian(us: pd.Series, entry=55, exit_=20) -> pd.Series:
    upper = us.rolling(entry).max().shift(1)
    lower = us.rolling(exit_).min().shift(1)
    on, out = False, []
    for c, u, lo in zip(us.to_numpy(), upper.to_numpy(), lower.to_numpy(), strict=True):
        if on and c < lo:
            on = False
        elif not on and c > u:
            on = True
        out.append(float(on))
    return pd.Series(out, index=us.index)


# --------------------------------------------------------------------------- audit 15: grid and ids


def test_ids_and_counts_match_the_protocol(built):
    assert tuple(A_IDS) == fam.A_IDS and len(fam.A_IDS) == 9
    assert tuple(B_IDS) == fam.B_IDS and len(fam.B_IDS) == 8
    assert tuple(A_IDS + B_IDS) == fam.FAMILY_IDS and len(fam.FAMILY_IDS) == 17
    assert list(built) == A_IDS + B_IDS


def test_build_family_ab_takes_data_and_scenario_and_matches_build_from_table(table, built):
    data = core.Data(table, False)
    out = fam.build_family_ab(data, core.Scenario())
    assert list(out) == list(built)
    for i in built:
        pd.testing.assert_frame_equal(out[i], built[i])


def test_targets_do_not_depend_on_the_scenario(table):
    data = core.Data(table, False)
    base = fam.build_family_ab(data, core.Scenario("M1"))
    for sc in (core.Scenario("M1", stress=True), core.Scenario("M2"), core.Scenario("M2", True)):
        other = fam.build_family_ab(data, sc)
        for i in base:
            pd.testing.assert_frame_equal(base[i], other[i])


def test_invalid_decision_day_is_refused(table):
    with pytest.raises(ValueError):
        fam.build_from_table(table, nth=5)
    with pytest.raises(ValueError):
        fam.build_from_table(table, nth=0)


# --------------------------------------------------------------------------- leverage and filter per section 4


@pytest.mark.parametrize("cid", A_IDS)
def test_family_a_invests_all_capital_in_usk_or_all_in_tbill(built, cid):
    w = built[cid]
    k = A_K[cid]
    nonzero_cols = {c for c in core.INSTRUMENTS if (w[c] != 0).any()}
    assert nonzero_cols <= {f"US{k}", "TBILL"}
    assert f"US{k}" in nonzero_cols and "TBILL" in nonzero_cols        # both states occur here
    on = w[f"US{k}"] == 1.0
    off = w["TBILL"] == 1.0
    assert (on | off).all() and not (on & off).any()


@pytest.mark.parametrize("cid", ["A1", "A2", "A3"])
def test_a1_a3_signal_is_sma50_over_sma200_on_closes_up_to_t(table, built, cid):
    state = expected_sma_cross(table["US"])
    got = (held(built[cid], table.index)[f"US{A_K[cid]}"] > 0.5).astype(float)
    pd.testing.assert_series_equal(got, state, check_names=False)


@pytest.mark.parametrize("cid", ["A4", "A5", "A6"])
def test_a4_a6_signal_is_donchian_55_20_with_hold_between(table, built, cid):
    state = expected_donchian(table["US"])
    got = (held(built[cid], table.index)[f"US{A_K[cid]}"] > 0.5).astype(float)
    pd.testing.assert_series_equal(got, state, check_names=False)
    assert 0 < state.sum() < len(state) and state.diff().abs().sum() > 2   # several entries/exits


@pytest.mark.parametrize("cid", ["A7", "A8", "A9"])
def test_a7_a9_momentum_12_1_against_tbill_on_decision_days(table, built, cid):
    rows = core.decision_rows(table.index)
    us, tb = table["US"].to_numpy(), table["TBILL"].to_numpy()
    exp = {}
    for k in range(12, len(rows)):
        a, b = rows[k - 12], rows[k - 1]
        exp[table.index[rows[k]]] = float((us[b] / us[a] - 1) > (tb[b] / tb[a] - 1))
    w = built[cid]
    kk = A_K[cid]
    assert list(w.index) == list(exp)                      # a row at every decision day from the 13th
    assert (w[f"US{kk}"].to_numpy() == np.array(list(exp.values()))).all()
    assert 0 < sum(exp.values()) < len(exp)


@pytest.mark.parametrize("cid", B_IDS)
def test_family_b_above_below_instruments_and_leverage(built, cid):
    k, below, _ = B_SPEC[cid]
    w = built[cid]
    on = w[f"US{k}"] == 1.0
    off = w[below] == 1.0
    assert (on | off).all() and not (on & off).any()
    assert on.any() and off.any()
    nonzero_cols = {c for c in core.INSTRUMENTS if (w[c] != 0).any()}
    assert nonzero_cols == {f"US{k}", below}


def test_band_state_hand_checked():
    sma = np.full(8, 100.0)
    close = np.array([100.5, 99.5, 98.9, 100.5, 101.1, 101.0, 99.0, 98.9])
    #                  init1  keep1  ->0    keep0  ->1    keep1  keep1  ->0
    got = fam.band_state(close, sma)
    assert got.tolist() == [1, 1, 0, 0, 1, 1, 1, 0]
    # initial state has no band: below the average at the first valid day means "sotto"
    got = fam.band_state(np.array([99.9, 100.5, 101.5, 100.0]), np.full(4, 100.0))
    assert got.tolist() == [0, 0, 1, 1]


def test_band_state_is_nan_until_the_average_exists_and_starts_there():
    sma = np.array([np.nan, np.nan, 100.0, 100.0])
    got = fam.band_state(np.array([50.0, 150.0, 101.2, 99.5]), sma)
    assert np.isnan(got[:2]).all() and got[2] == 1.0 and got[3] == 1.0


@pytest.mark.parametrize("cid", ["B1", "B3", "B5", "B7"])
def test_b_daily_uses_sma200_with_a_1_percent_band(table, built, cid):
    k, below, _ = B_SPEC[cid]
    close = table["US"]
    sma = close.rolling(200).mean()
    first = int(np.argmax(sma.notna().to_numpy()))
    state, on = {}, bool(close.iloc[first] > sma.iloc[first])
    for i in range(first, len(close)):
        c, m = close.iloc[i], sma.iloc[i]
        if i > first:
            if c > 1.01 * m:
                on = True
            elif c < 0.99 * m:
                on = False
        state[close.index[i]] = on
    exp = pd.Series(state, dtype=float)
    w = built[cid]
    assert w.index[0] == table.index[first]                # starts at the first day with SMA200
    got = (held(w, exp.index)[f"US{k}"] > 0.5).astype(float)
    pd.testing.assert_series_equal(got, exp, check_names=False)
    plain = (close > sma).loc[exp.index].astype(float)
    assert (got != plain).any()                            # the band does change something here
    assert (held(w, exp.index)[below].where(got == 0, 1.0) == 1.0).all()


@pytest.mark.parametrize("cid", ["B2", "B4", "B6", "B8"])
def test_b_monthly_uses_sma200_without_band_on_decision_days(table, built, cid):
    k, below, _ = B_SPEC[cid]
    sma = table["US"].rolling(200).mean()
    rows = core.decision_rows(table.index)
    rows = np.array([r for r in rows if np.isfinite(sma.iloc[r])])
    dates = table.index[rows]
    w = built[cid]
    assert list(w.index) == list(dates)                    # a row at every decision day
    exp_on = (table["US"].iloc[rows] > sma.iloc[rows]).to_numpy()
    assert ((w[f"US{k}"] == 1.0).to_numpy() == exp_on).all()
    assert (w.loc[~exp_on, below] == 1.0).all()


# --------------------------------------------------------------------------- audit 3 and 6: universe and rows


def test_universe_is_us_levels_and_tbill_only_and_frames_are_complete(built):
    for cid, w in built.items():
        assert list(w.columns) == core.INSTRUMENTS, cid
        for c in ("INTL1", "INTL2", "INTL3", "BOND1", "BOND2", "BOND3"):
            assert (w[c] == 0).all(), (cid, c)
        assert isinstance(w.index, pd.DatetimeIndex) and w.index.is_monotonic_increasing
        assert w.index.is_unique


@pytest.mark.parametrize("cid", DAILY_IDS)
def test_daily_rules_write_a_row_only_when_the_state_changes(built, cid):
    w = built[cid]
    assert len(w) > 3
    changed = (w.diff().abs().sum(axis=1).iloc[1:] > 1e-12)
    assert changed.all()


@pytest.mark.parametrize("cid", MONTHLY_IDS)
def test_monthly_rules_write_a_row_at_every_decision_day_even_if_unchanged(built, table, cid):
    w = built[cid]
    dates = set(core.decision_dates(table.index))
    assert set(w.index) <= dates
    same = (w.diff().abs().sum(axis=1).iloc[1:] < 1e-12)
    assert same.any()                                      # unchanged choices are still written


# --------------------------------------------------------------------------- identical to 27/11


def _legacy(table, family, cfg):
    px = table[["US", "INTL", "BOND", "TBILL"]]
    return core.legacy_to_core(core.rs.build(family, px, cfg))


@pytest.mark.parametrize("cid,family,cfg", [
    ("A1", "sma_cross", {"fast": 50, "slow": 200}),
    ("A4", "donchian", {"entry": 55, "exit": 20}),
    ("A7", "tsmom", {"lookback": 12, "skip": 1}),
])
def test_configs_declared_identical_to_the_27_11_ones_give_the_same_weights(table, built, cid, family, cfg):
    old = _legacy(table, family, cfg)
    new = built[cid]
    pd.testing.assert_frame_equal(new, old)


def test_leveraged_variants_have_the_same_dates_and_states_as_their_level_one_version(built):
    for base, ks in (("A1", ("A2", "A3")), ("A4", ("A5", "A6")), ("A7", ("A8", "A9"))):
        w1 = built[base]
        for cid in ks:
            k = A_K[cid]
            w = built[cid]
            assert w.index.equals(w1.index)
            assert (w[f"US{k}"] == w1["US1"]).all() and (w["TBILL"] == w1["TBILL"]).all()
    for b1, b2 in (("B1", "B5"), ("B2", "B6"), ("B3", "B7"), ("B4", "B8")):
        assert built[b1].index.equals(built[b2].index)
        assert (built[b1]["US2"] == built[b2]["US3"]).all()


# --------------------------------------------------------------------------- audit 9: decision days


@pytest.mark.parametrize("nth", [3, 7, 11, 15])
def test_decision_day_variants_move_monthly_rows_and_keep_daily_ones(table, built, nth):
    var = fam.build_from_table(table, nth=nth)
    for cid in DAILY_IDS:
        pd.testing.assert_frame_equal(var[cid], built[cid])
    dates = set(core.decision_dates(table.index, nth))
    for cid in MONTHLY_IDS:
        assert set(var[cid].index) <= dates
        assert not var[cid].index.equals(built[cid].index)
    # the 3rd business day of a month is what the rows are dated on
    d = var["A7"].index[5]
    month_days = table.index[(table.index.year == d.year) & (table.index.month == d.month)]
    assert d == month_days[nth - 1]


def test_momentum_window_uses_decision_days_of_the_same_variant(table):
    nth = 7
    var = fam.build_from_table(table, nth=nth)["A7"]
    rows = core.decision_rows(table.index, nth)
    us, tb = table["US"].to_numpy(), table["TBILL"].to_numpy()
    for k in range(12, len(rows)):
        a, b = rows[k - 12], rows[k - 1]
        want = float((us[b] / us[a] - 1) > (tb[b] / tb[a] - 1))
        assert var.loc[table.index[rows[k]], "US1"] == want


# --------------------------------------------------------------------------- audit 1: lookahead


def _test_dates(table, n=20):
    rng = np.random.default_rng(core.SEED_TESTS)
    pos = rng.choice(np.arange(420, len(table) - 1), size=n, replace=False)
    picks = list(table.index[np.sort(pos)])
    # month ends and 3rd/7th business days too, where the truncated table drops its last row
    picks += list(core.decision_dates(table.index)[-6:-1])
    picks += list(core.decision_dates(table.index, 3)[-4:-1]) + list(core.decision_dates(table.index, 7)[-4:-1])
    return picks


@pytest.mark.parametrize("nth", NTHS)
def test_truncation_does_not_change_past_targets(table, nth):
    full = fam.build_from_table(table, nth=nth)
    for t in _test_dates(table):
        cut = fam.build_from_table(table.loc[:t], nth=nth)
        for cid in fam.FAMILY_IDS:
            # strictly before t: with t a decision day the truncated table's last row is excluded
            a, b = full[cid], cut[cid]
            pd.testing.assert_frame_equal(a.loc[a.index < t], b.loc[b.index < t], obj=f"{cid} t={t.date()}")
            assert b.index.max() <= t                           # nothing dated after t
            if cid in DAILY_IDS:
                pd.testing.assert_frame_equal(a.loc[a.index <= t], b.loc[b.index <= t])


@pytest.mark.parametrize("nth", [None, 3])
def test_perturbing_future_prices_does_not_change_past_targets(table, nth):
    full = fam.build_from_table(table, nth=nth)
    rng = np.random.default_rng(core.SEED_TESTS)
    changed_after = False
    for t in _test_dates(table):
        alt = table.copy()
        after = alt.index > t
        alt.loc[after, ["US", "INTL", "BOND", "TBILL"]] *= rng.uniform(0.5, 2.0, (int(after.sum()), 4))
        pert = fam.build_from_table(alt, nth=nth)
        for cid in fam.FAMILY_IDS:
            a, b = full[cid], pert[cid]
            pd.testing.assert_frame_equal(a.loc[a.index <= t], b.loc[b.index <= t], obj=f"{cid} t={t.date()}")
            tail_a, tail_b = a.loc[a.index > t], b.loc[b.index > t]
            if not tail_a.equals(tail_b):
                changed_after = True
    assert changed_after                                          # the perturbation is not vacuous


# --------------------------------------------------------------------------- audit 2: execution lag


def test_run_family_always_calls_the_engine_with_lag_one(table, monkeypatch):
    data = core.Data(table, False)
    seen = []
    real = core.engine_simulate

    def spy(*args, **kwargs):
        seen.append(kwargs.get("lag"))
        return real(*args, **kwargs)

    monkeypatch.setattr(core, "engine_simulate", spy)
    runs = fam.run_family(data, core.Scenario())
    assert list(runs) == list(fam.FAMILY_IDS)
    assert seen == [1] * 17


def test_lag_below_one_is_refused(table):
    data = core.Data(table, False)
    with pytest.raises(ValueError):
        fam.run_family(data, core.Scenario(), lag=0, ids=("A1",))


def test_a_jump_on_the_signal_day_and_the_next_day_is_not_earned():
    # flat prices, +10% on day j that triggers the Donchian entry; +1% two days after the signal
    n, j = 700, 300
    idx = pd.bdate_range("1997-06-02", periods=n)
    us = np.full(n, 100.0)
    us[j:] = 110.0
    us[j + 2:] = 111.1
    t = pd.DataFrame({"US": us, "INTL": 100.0, "BOND": 100.0, "IRX": 0.0}, index=idx)
    t["TBILL"] = core.tbill_index(t["IRX"])
    assert idx[j] > pd.Timestamp(core.SIM_START)
    runs = fam.run_family(core.Data(t, False), core.Scenario(), ids=("A4", "A5"))
    for cid, k in (("A4", 1), ("A5", 2)):
        r, w = runs[cid].returns, runs[cid].weights
        assert w.loc[idx[j], f"US{k}"] == 0.0                     # still out at the close of j
        assert abs(r.loc[idx[j]]) < 1e-12                          # the jump of day j is not earned
        assert w.loc[idx[j + 1], f"US{k}"] > 0.99                  # exposure starts at the close of j+1
        assert -0.01 < r.loc[idx[j + 1]] < 0                       # only the entry cost, no jump
        assert r.loc[idx[j + 2]] > 0.005 * k * 0.9                 # first return earned is day j+2's


def test_first_return_day_is_the_one_after_the_start_close(table):
    runs = fam.run_family(core.Data(table, False), core.Scenario(), ids=("A1",))
    assert runs["A1"].returns.index[0] == table.index[table.index > core.SIM_START][0]
    assert runs["A1"].base_date == pd.Timestamp(core.SIM_START)


# --------------------------------------------------------------------------- audit 5, 7: weights and limits


def test_weights_are_non_negative_sum_to_one_and_respect_the_leverage_limit(built):
    for cid, w in built.items():
        arr = w.to_numpy()
        assert np.isfinite(arr).all() and (arr >= 0).all()
        assert np.abs(w.sum(axis=1) - 1.0).max() < 1e-12
        max_k = A_K[cid] if cid.startswith("A") else B_SPEC[cid][0]
        assert core.gross_exposure(w).max() <= max_k + 1e-12
        assert core.gross_exposure(w).max() >= 1.0                 # it does get invested
        assert core.gross_exposure(w).max() <= 3.0


def test_run_family_runs_all_ids_without_ruin_and_with_weights_that_sum_to_one(table):
    runs = fam.run_family(core.Data(table, False), core.Scenario())
    assert list(runs) == list(fam.FAMILY_IDS)
    for cid, run in runs.items():
        assert not run.ruined, cid
        assert np.abs(run.weights.sum(axis=1).iloc[1:] - 1.0).max() < 1e-9, cid   # day 1: engine cash
        assert run.returns.index[0] == pd.Timestamp("1998-01-05")


def test_run_family_runs_in_m2_and_with_a_subset_of_ids(table):
    runs = fam.run_family(core.Data(table, False), core.Scenario("M2", stress=True), ids=("A2", "B8"))
    assert list(runs) == ["A2", "B8"]
    with pytest.raises(ValueError):
        fam.run_family(core.Data(table, False), core.Scenario(), ids=("A1", "Z9"))


# --------------------------------------------------------------------------- audit 14: determinism


def test_two_builds_are_identical_and_hash_equal(table):
    a = fam.build_from_table(table)
    b = fam.build_from_table(table.copy())
    for cid in a:
        pd.testing.assert_frame_equal(a[cid], b[cid])
    payload = {cid: {str(d.date()): row.to_dict() for d, row in w.iterrows()} for cid, w in a.items()}
    payload2 = {cid: {str(d.date()): row.to_dict() for d, row in w.iterrows()} for cid, w in b.items()}
    assert core.canonical_hash(payload) == core.canonical_hash(payload2)


def test_input_table_is_not_modified(table):
    before = table.copy()
    fam.build_from_table(table)
    pd.testing.assert_frame_equal(table, before)


# --------------------------------------------------------------------------- constraints on the module


def test_module_imports_nothing_from_broker_network_or_llm():
    src = Path(fam.__file__).read_text(encoding="utf-8")
    for bad in ("tradingagents.broker", "tradingagents/broker", "requests", "yfinance", "urllib",
                "socket", "openai", "anthropic", "langchain", "etoro"):
        assert bad not in src, bad
    assert "lag=0" not in src


# --------------------------------------------------------------------------- real snapshot: shape only


@pytest.fixture(scope="module")
def real():
    path = core.paths.home() / "ricerca" / core.SNAPSHOT_NAME
    if not path.is_file():
        pytest.skip("istantanea dei prezzi non presente")
    return core.load_snapshot()                                   # cut at 2019-12-31


def test_real_snapshot_weights_have_the_right_shape_columns_and_dates(real):
    out = fam.build_family_ab(real, core.Scenario())
    assert list(out) == list(fam.FAMILY_IDS)
    decisions = set(core.decision_dates(real.table.index))
    for cid, w in out.items():
        assert list(w.columns) == core.INSTRUMENTS
        assert w.index.max() <= pd.Timestamp(core.BASE_END)
        assert w.index.min() <= pd.Timestamp(core.SIM_START)       # a position in force at the start
        assert np.abs(w.sum(axis=1) - 1.0).max() < 1e-12
        if cid in MONTHLY_IDS:
            assert set(w.index) <= decisions
        else:
            assert len(w) > 2
