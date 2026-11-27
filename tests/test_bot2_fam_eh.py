"""Test delle famiglie E (dual momentum con leva) e H (controllo negativo) della ricerca "bot 2".

Modulo sotto test: research/bot2_fam_eh.py (protocollo docs/PREREG_BOT2.md, sezioni 4.4 e 4.5).
Solo serie sintetiche: nessuna rete, nessun broker, nessun LLM. L'unico test che tocca l'istantanea
reale la legge in sola lettura tramite il caricatore (tagliata al 2019-12-31) e controlla soltanto
forma, colonne e date dei pesi, mai rendimenti o metriche. Ogni test dichiara la voce della lista di
audit (sezione 12) che copre.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_ROOT = Path(__file__).resolve().parents[1]
_PATH = _ROOT / "research" / "bot2_fam_eh.py"
_SPEC = importlib.util.spec_from_file_location("bot2_fam_eh", _PATH)
fam = importlib.util.module_from_spec(_SPEC)
sys.modules["bot2_fam_eh"] = fam
_SPEC.loader.exec_module(fam)
core = fam.core                      # lo stesso modulo che usa la famiglia (niente doppioni di classi)

SEED = core.SEED_TESTS               # 20261127
FROZEN_PROTOCOL_SHA = "62e75a50fb57b029d8a4b8b460b47542f908dc6bd9b697fc5195851d3afc950f"
E_IDS = [f"E{i}" for i in range(1, 9)]
NTHS = (None, 3, 7, 11, 15)


# --------------------------------------------------------------------------- aiuti


def make_table(n=1100, seed=5, start="1996-04-29", short_month=True) -> pd.DataFrame:
    """US/INTL/BOND con regimi di rialzo e ribasso diversi (le due rami del GEM si presentano),
    IRX costante, TBILL con la formula del progetto. ``short_month`` lascia 5 giorni a marzo 1998."""
    idx = pd.bdate_range(start, periods=n)
    rng = np.random.default_rng(seed)

    def walk(drift, sigma):
        d = np.where((np.arange(n) // 260) % 2 == 0, drift, -drift)
        return 100.0 * np.cumprod(1.0 + rng.normal(d, sigma, n))

    t = pd.DataFrame({"US": walk(0.0012, 0.01), "INTL": walk(0.0010, 0.012),
                      "BOND": 100.0 * np.cumprod(1.0 + rng.normal(0.0001, 0.003, n)),
                      "IRX": 3.0}, index=idx)
    if short_month:
        month = (idx.year == 1998) & (idx.month == 3)
        keep = ~month | (pd.Series(idx.day, index=idx) <= 7).to_numpy()
        t = t.loc[keep]
    t["TBILL"] = core.tbill_index(t["IRX"])
    return t


def data_of(table: pd.DataFrame) -> core.Data:
    return core.Data(table=table, holdout=False)


def legacy_px(table: pd.DataFrame) -> pd.DataFrame:
    return table[core.rs.ASSETS]


@pytest.fixture(scope="module")
def table() -> pd.DataFrame:
    return make_table()


@pytest.fixture(scope="module")
def sc() -> core.Scenario:
    return core.Scenario()


@pytest.fixture(scope="module")
def built(table, sc):
    return fam.build_family_eh(data_of(table), sc)


@pytest.fixture(scope="module")
def real():
    """L'istantanea reale tramite il caricatore (tagliata al 2019-12-31); saltato se manca."""
    path = core.paths.home() / "ricerca" / core.SNAPSHOT_NAME
    if not path.is_file():
        pytest.skip("istantanea dei prezzi non presente")
    return core.load_snapshot()


def nonzero_cols(frame: pd.DataFrame) -> set[str]:
    return {c for c in frame.columns if (frame[c].to_numpy() != 0).any()}


# --------------------------------------------------------------------------- audit 15: griglia e ID


def test_family_ids_are_exactly_e1_to_e8_and_h1():
    assert tuple(fam.FAMILY_IDS) == (*E_IDS, "H1")
    assert len(fam.FAMILY_IDS) == 9


def test_build_returns_one_frame_per_id_with_core_columns(built):
    assert list(built) == list(fam.FAMILY_IDS)
    for i, df in built.items():
        assert list(df.columns) == core.INSTRUMENTS, i
        assert isinstance(df.index, pd.DatetimeIndex) and df.index.is_monotonic_increasing, i
        assert np.isfinite(df.to_numpy()).all(), i
        assert (df.to_numpy() >= 0).all(), i
        assert np.abs(df.sum(axis=1) - 1.0).max() < 1e-9, i


PREREG_E = {"E1": (1, "BOND1"), "E2": (2, "BOND1"), "E3": (3, "BOND1"), "E4": (1, "TBILL"),
            "E5": (2, "TBILL"), "E6": (3, "TBILL"), "E7": (2, "BOND2"), "E8": (3, "BOND3")}


def test_grid_matches_section_4_4_of_the_protocol():
    for i, (k, fallback) in PREREG_E.items():
        c = fam.CONFIGS[i]
        assert (c["family"], c["k"], c["fallback"], c["lookback"]) == ("E", k, fallback, 12), i
        assert c["rule"] == "gem" and c["frequency"] == "monthly"
    assert fam.CONFIGS["H1"]["family"] == "H"
    assert set(fam.CONFIGS) == set(fam.FAMILY_IDS)


def test_grid_matches_the_markdown_table_of_the_frozen_protocol():
    text = (_ROOT / "docs" / "PREREG_BOT2.md").read_text(encoding="utf-8")
    section = text.split("### 4.4", 1)[1].split("### 4.5", 1)[0]
    parsed = {}
    for m in re.finditer(r"^\| (E\d) \| (\d) \| (\w+) \| (sì|–)", section, flags=re.M):
        fb = "TBILL" if m.group(3) == "TBILL" else f"BOND{m.group(3)[4:] or 1}"
        parsed[m.group(1)] = (int(m.group(2)), fb, m.group(4) == "sì")
    assert len(parsed) == 8
    for i, (k, fb, same) in parsed.items():
        got = (fam.CONFIGS[i]["k"], fam.CONFIGS[i]["fallback"], fam.CONFIGS[i]["same_as_2711"])
        assert got == (k, fb, same), i


def test_same_as_2711_flags_follow_the_protocol():
    same = {i for i, c in fam.CONFIGS.items() if c["same_as_2711"]}
    assert same == {"E1", "E4", "H1"}


def test_protocol_hash_constant_is_the_frozen_one():
    assert fam.PROTOCOL_SHA256 == FROZEN_PROTOCOL_SHA
    assert core.protocol_sha256() == FROZEN_PROTOCOL_SHA


# --------------------------------------------------------------------------- H1 non promuovibile (audit 16)


def test_h1_is_flagged_as_not_promotable_in_the_metadata():
    assert fam.CONFIGS["H1"]["promotable"] is False
    assert fam.CONFIGS["H1"]["role"] == "negative_control"
    assert fam.is_promotable("H1") is False
    assert set(fam.NON_PROMOTABLE) == {"H1"}
    for i in E_IDS:
        assert fam.CONFIGS[i]["promotable"] is True
        assert fam.is_promotable(i) is True


def test_is_promotable_rejects_unknown_ids():
    with pytest.raises(KeyError):
        fam.is_promotable("E9")


# --------------------------------------------------------------------------- identiche al 27/11 (audit 15)


@pytest.mark.parametrize("ident,fallback", [("E1", "BOND"), ("E4", "TBILL")])
def test_e1_and_e4_have_the_same_weights_as_the_existing_gem(built, table, ident, fallback):
    old = core.legacy_to_core(core.rs.build("gem", legacy_px(table),
                                            {"lookback": 12, "fallback": fallback}))
    pd.testing.assert_frame_equal(built[ident], old, check_exact=True, check_freq=False)


def test_h1_has_the_same_weights_as_the_central_bollinger_of_2711(built, table):
    old = core.legacy_to_core(core.rs.build("bollinger", legacy_px(table),
                                            {"bb_period": 20, "bb_width": 2.0}))
    pd.testing.assert_frame_equal(built["H1"], old, check_exact=True, check_freq=False)
    assert fam.H1_PARAMS == {"bb_period": 20, "bb_width": 2.0, "trend_period": 200,
                             "exit_period": 20, "max_hold": 15}


def test_e1_run_returns_equal_the_existing_engine_path(table, sc):
    """Con gli stessi pesi e gli stessi prezzi il motore del 27/11 e quello del nucleo coincidono."""
    runs = fam.run_family(data_of(table), sc)
    px = legacy_px(table)
    old = core.rs.simulate(px, core.rs.build("gem", px, {"lookback": 12, "fallback": "BOND"}),
                           core.C_BASE, core.SIM_START)
    old_r = core.rs.returns_of(old).iloc[1:]
    np.testing.assert_allclose(runs["E1"].returns.to_numpy(), old_r.to_numpy(), atol=1e-12)


# --------------------------------------------------------------------------- leva (audit 7, sezione 4.4)


@pytest.mark.parametrize("ident", E_IDS)
def test_e_rows_are_a_single_instrument_at_the_level_of_section_4_4(built, ident):
    k, fallback = PREREG_E[ident]
    df = built[ident]
    allowed = {f"US{k}", f"INTL{k}", fallback}
    assert nonzero_cols(df) <= allowed
    for _, row in df.iterrows():
        nz = row[row != 0]
        assert len(nz) == 1 and nz.iloc[0] == 1.0     # tutto il capitale in un solo strumento
    gross = core.gross_exposure(df)
    fb_level = core.LEVEL[fallback]
    assert set(np.unique(gross.to_numpy())) <= {float(k), float(fb_level)}
    assert nonzero_cols(df) & {f"US{k}", f"INTL{k}"}, "il ramo azionario non si e' mai presentato"
    assert fallback in nonzero_cols(df), "il ramo di ripiego non si e' mai presentato"


def test_levered_gem_chooses_like_the_unlevered_one_on_the_same_dates(built):
    """Il segnale e' sui sottostanti: E2, E3 ed E1 scelgono lo stesso attivo negli stessi giorni."""
    def pick(df):
        out = []
        for _, r in df.iterrows():
            name = r[r != 0].index[0]
            out.append(name[:-1] if name[:-1] in ("US", "INTL") else "FALLBACK")
        return out

    for a, b in (("E1", "E2"), ("E1", "E3")):
        assert list(built[a].index) == list(built[b].index)
        assert pick(built[a]) == pick(built[b])
    assert list(built["E4"].index) == list(built["E5"].index) == list(built["E6"].index)
    assert pick(built["E4"]) == pick(built["E1"])


def test_h1_is_unlevered_us_only(built):
    assert nonzero_cols(built["H1"]) <= {"US1", "TBILL"}
    assert core.gross_exposure(built["H1"]).max() <= 1.0 + 1e-12


# --------------------------------------------------------------------------- regola GEM (sezione 4.4)


def test_gem_rule_by_hand_on_a_constructed_table():
    """12 mesi: US supera i T-bill e INTL fa meglio -> INTL con il livello k; US sotto -> ripiego."""
    idx = pd.bdate_range("1996-04-29", periods=520)
    t = pd.DataFrame({"US": 100.0, "INTL": 100.0, "BOND": 100.0, "IRX": 0.0}, index=idx)
    t["TBILL"] = 1.0
    # da meta' indice: INTL sale piu' di US (entrambi sopra i T-bill fermi)
    half = 300
    ramp = np.r_[np.ones(half), np.linspace(1.0, 1.5, len(idx) - half)]
    t["INTL"] = 100.0 * ramp
    t["US"] = 100.0 * np.r_[np.ones(half), np.linspace(1.0, 1.2, len(idx) - half)]
    last = fam.build_family_eh(core.Data(table=t, holdout=False), core.Scenario())
    e3 = last["E3"]
    assert e3.index[-1] > idx[half]
    final = e3.iloc[-1]
    assert final["INTL3"] == 1.0 and final.drop("INTL3").abs().sum() == 0.0
    assert last["E1"].iloc[-1]["INTL1"] == 1.0
    assert last["E7"].iloc[-1]["INTL2"] == 1.0
    # primi mesi: US a 12 mesi non supera i T-bill (rendimento 0 contro 0) -> ripiego
    assert last["E8"].iloc[0]["BOND3"] == 1.0 and last["E6"].iloc[0]["TBILL"] == 1.0
    assert last["E2"].iloc[0]["BOND1"] == 1.0


def test_gem_tie_between_us_and_intl_goes_to_us():
    idx = pd.bdate_range("1996-04-29", periods=420)
    ramp = np.linspace(100.0, 130.0, len(idx))
    t = pd.DataFrame({"US": ramp, "INTL": ramp, "BOND": 100.0, "IRX": 0.0}, index=idx)
    t["TBILL"] = 1.0
    out = fam.build_family_eh(core.Data(table=t, holdout=False), core.Scenario())
    assert (out["E1"]["US1"] == 1.0).all() and (out["E3"]["US3"] == 1.0).all()


def test_monthly_rules_write_a_row_every_decision_day(built, table):
    """Audit 5/6: anche se la scelta non cambia, la riga c'e' (cosi' la deriva paga il suo costo)."""
    dates = core.decision_dates(table.index)[12:]
    for i in E_IDS:
        assert list(built[i].index) == list(dates), i
        same = (built[i].diff().abs().sum(axis=1) == 0).sum()
        assert same > 0, "serve almeno una scelta invariata per il test"


# --------------------------------------------------------------------------- giorni di decisione (audit 9)


@pytest.mark.parametrize("nth", NTHS)
def test_decision_days_are_core_decision_days(table, sc, nth):
    out = fam.build_family_eh(data_of(table), sc, nth)
    want = core.decision_dates(table.index, nth)[12:]
    for i in E_IDS:
        assert list(out[i].index) == list(want), (i, nth)


def test_short_month_uses_its_last_trading_day(table, sc):
    march = table.index[(table.index.year == 1998) & (table.index.month == 3)]
    assert len(march) == 5
    out = fam.build_family_eh(data_of(table), sc, 7)
    in_march = [d for d in out["E1"].index if d.year == 1998 and d.month == 3]
    assert in_march == [march[-1]]


def test_h1_does_not_depend_on_the_decision_day_variant(table, sc):
    base = fam.build_family_eh(data_of(table), sc)["H1"]
    for nth in (3, 7, 11, 15):
        pd.testing.assert_frame_equal(fam.build_family_eh(data_of(table), sc, nth)["H1"], base,
                                      check_exact=True, check_freq=False)


def test_bad_decision_day_is_rejected(table, sc):
    with pytest.raises(ValueError):
        fam.build_family_eh(data_of(table), sc, 0)


# --------------------------------------------------------------------------- audit 1: anti-lookahead


def _sample_dates(table, nth):
    rng = np.random.default_rng(SEED)
    pos = np.sort(rng.choice(np.arange(300, len(table) - 1), size=20, replace=False))
    dates = list(table.index[pos])
    # piu' i giorni di decisione stessi (fine mese e n-esimo giorno), il caso che il troncamento tocca
    dec = core.decision_dates(table.index, nth)
    dec = dec[(dec > table.index[300]) & (dec < table.index[-2])]
    dates += list(dec[[0, len(dec) // 3, len(dec) // 2, -1]])
    return sorted(set(dates))


@pytest.mark.parametrize("nth", NTHS)
def test_lookahead_truncation_leaves_earlier_weights_unchanged(table, sc, nth):
    """Pesi datati < t su ``px.loc[:t]`` = pesi datati < t sulla tabella intera. Si confronta con
    date < t perche' ``period_ends`` esclude l'ultima riga della tabella troncata (e il giorno
    n-esimo di un mese corto non e' ancora l'ultimo)."""
    full = fam.build_family_eh(data_of(table), sc, nth)
    for t in _sample_dates(table, nth):
        cut = fam.build_family_eh(data_of(table.loc[:t]), sc, nth)
        for i in fam.FAMILY_IDS:
            want = full[i].loc[full[i].index < t]
            got = cut[i].loc[cut[i].index < t]
            pd.testing.assert_frame_equal(got, want, check_exact=True, check_freq=False)


@pytest.mark.parametrize("nth", NTHS)
def test_lookahead_perturbing_future_prices_leaves_weights_up_to_t_unchanged(table, sc, nth):
    full = fam.build_family_eh(data_of(table), sc, nth)
    rng = np.random.default_rng(SEED)
    for t in _sample_dates(table, nth)[:10]:
        shaken = table.copy()
        after = shaken.index > t
        for col in ("US", "INTL", "BOND", "IRX"):
            shaken.loc[after, col] = shaken.loc[after, col] * rng.uniform(0.5, 1.5, int(after.sum()))
        shaken["TBILL"] = core.tbill_index(shaken["IRX"])
        got = fam.build_family_eh(data_of(shaken), sc, nth)
        for i in fam.FAMILY_IDS:
            pd.testing.assert_frame_equal(got[i].loc[:t], full[i].loc[:t], check_exact=True,
                                          check_freq=False)


def test_lookahead_a_decision_never_uses_the_row_after_it(table, sc):
    """Cambiare solo l'ultima riga della tabella non tocca nessun peso gia' deciso prima."""
    full = fam.build_family_eh(data_of(table), sc)
    bumped = table.copy()
    bumped.iloc[-1, bumped.columns.get_indexer(["US", "INTL", "BOND"])] *= 3.0
    got = fam.build_family_eh(data_of(bumped), sc)
    last = table.index[-1]
    for i in fam.FAMILY_IDS:
        pd.testing.assert_frame_equal(got[i].loc[got[i].index < last],
                                      full[i].loc[full[i].index < last],
                                      check_exact=True, check_freq=False)


# --------------------------------------------------------------------------- warm-up e INTL dal 1996-04-29


def test_warmup_with_intl_starting_later_uses_no_missing_data(sc):
    idx = pd.bdate_range("1995-06-01", periods=1000)
    rng = np.random.default_rng(3)
    n = len(idx)
    raw = pd.DataFrame({"US": 100 * np.cumprod(1 + rng.normal(0.0004, 0.01, n)),
                        "INTL": 100 * np.cumprod(1 + rng.normal(0.0003, 0.01, n)),
                        "BOND": 100 * np.cumprod(1 + rng.normal(0.0001, 0.003, n)),
                        "IRX": 3.0}, index=idx)
    raw.loc[raw.index < "1996-04-29", "INTL"] = np.nan
    data = core.build_data(raw)
    assert data.table.index[0] == pd.Timestamp("1996-04-29")
    out = fam.build_family_eh(data, sc)
    first_ok = core.decision_dates(data.table.index)[12]      # 12 mesi interi dopo la prima fine mese
    for i in E_IDS:
        assert out[i].index[0] == first_ok, i
        assert out[i].index[0] >= pd.Timestamp("1997-04-01")
        assert np.isfinite(out[i].to_numpy()).all()


def test_gem_skips_decisions_whose_window_has_missing_data(sc):
    """Se INTL manca all'inizio della finestra la decisione non si prende (niente dato mancante)."""
    t = make_table(700, short_month=False)
    t.loc[t.index[:150], "INTL"] = np.nan
    out = fam.build_family_eh(core.Data(table=t, holdout=False), sc)
    rows = core.decision_rows(t.index)
    ok = [j for j in range(12, len(rows)) if np.isfinite(t["INTL"].iloc[rows[j - 12]])]
    assert list(out["E1"].index) == list(t.index[rows[ok]])
    assert out["E1"].index[0] > t.index[150]
    assert np.isfinite(out["E1"].to_numpy()).all()


def test_table_too_short_for_any_decision_raises(sc):
    t = make_table(200, short_month=False)
    with pytest.raises(ValueError):
        fam.build_family_eh(data_of(t), sc)


# --------------------------------------------------------------------------- audit 2: ritardo


def test_lag_is_one_in_every_engine_call_and_zero_is_refused(table, sc, monkeypatch):
    seen = []
    original = core.simulate_targets

    def spy(instruments, targets, **kwargs):
        seen.append(kwargs.get("lag", "assente"))
        return original(instruments, targets, **kwargs)

    monkeypatch.setattr(core, "simulate_targets", spy)
    fam.run_family(data_of(table), sc)
    assert seen == [1] * len(fam.FAMILY_IDS)
    with pytest.raises(ValueError):
        fam.run_family(data_of(table), sc, lag=0)
    with pytest.raises(ValueError):
        fam.run_family(data_of(table), sc, lag=-1)


def test_jump_on_the_signal_day_is_not_earned(sc):
    """Serie piatta con +10% di US al giorno j (fine mese) che fa scattare E2: il NAV dei giorni j
    e j+1 non contiene il salto e la posizione si apre alla chiusura di j+1."""
    idx = pd.bdate_range("1996-04-29", periods=800)
    t = pd.DataFrame({"US": 100.0, "INTL": 100.0, "BOND": 100.0, "IRX": 0.0}, index=idx)
    j = core.decision_dates(idx)[core.decision_dates(idx) >= "1998-09-01"][0]
    t.loc[t.index >= j, "US"] = 110.0
    t["TBILL"] = 1.0
    data = core.Data(table=t, holdout=False)
    run = fam.run_family(data, sc)["E2"]
    pos = list(idx).index(j)
    d_j, d_j1, d_j2 = idx[pos], idx[pos + 1], idx[pos + 2]
    assert fam.build_family_eh(data, sc)["E2"].loc[j]["US2"] == 1.0
    assert abs(run.returns.loc[d_j]) < 1e-2                  # il salto del +10% (o +20% con k=2)
    assert abs(run.returns.loc[d_j1]) < 1e-2                 # non e' ancora guadagnato (solo i costi)
    assert run.weights.loc[d_j, "US2"] == 0.0               # esposizione assente a j
    assert run.weights.loc[d_j1, "US2"] > 0.99              # parte alla chiusura di j+1
    assert abs(run.returns.loc[d_j2]) < 1e-3                 # dopo il salto la serie e' piatta


# --------------------------------------------------------------------------- run_family


def test_run_family_returns_one_run_per_id(table, sc):
    runs = fam.run_family(data_of(table), sc)
    assert list(runs) == list(fam.FAMILY_IDS)
    for i, r in runs.items():
        assert isinstance(r, core.Run), i
        assert r.ruined is False, i
        assert r.base_date == pd.Timestamp("1998-01-02"), i
        assert r.returns.index[0] == pd.Timestamp("1998-01-05"), i
        assert r.scenario == sc


def test_run_family_accepts_the_stress_and_m2_scenarios(table):
    for scenario in (core.Scenario("M1", True), core.Scenario("M2", False)):
        runs = fam.run_family(data_of(table), scenario, 3)
        assert set(runs) == set(fam.FAMILY_IDS)
        assert all(r.scenario == scenario for r in runs.values())


# --------------------------------------------------------------------------- audit 3: universo


def test_only_the_snapshot_instruments_are_used(built):
    for i, df in built.items():
        assert set(df.columns) <= set(core.INSTRUMENTS), i
    for i in E_IDS:
        assert nonzero_cols(built[i]) <= set(core.INSTRUMENTS)
    assert nonzero_cols(built["H1"]) <= {"US1", "TBILL"}


def test_module_has_no_broker_network_or_llm_imports():
    src = _PATH.read_text(encoding="utf-8")
    for banned in ("tradingagents.broker", "tradingagents.agents", "yfinance", "import requests",
                   "urllib", "socket", "langchain", "anthropic", "openai"):
        assert banned not in src.lower(), banned


# --------------------------------------------------------------------------- audit 13: holdout


def test_a_table_beyond_the_base_end_is_refused_without_holdout(sc):
    t = make_table(300, start="2019-06-03", short_month=False)
    assert t.index[-1] > pd.Timestamp(core.BASE_END)
    with pytest.raises(core.HoldoutRefused):
        fam.build_family_eh(core.Data(table=t, holdout=False), sc)


# --------------------------------------------------------------------------- audit 14: determinismo


def _digest(frames: dict) -> str:
    h = hashlib.sha256()
    for i, df in frames.items():
        h.update(i.encode())
        h.update(df.to_csv().encode())
    return h.hexdigest()


def test_two_builds_give_the_same_weights_and_the_same_hash(table, sc):
    a = fam.build_family_eh(data_of(table), sc)
    b = fam.build_family_eh(data_of(table.copy()), sc)
    assert _digest(a) == _digest(b)
    for i in a:
        pd.testing.assert_frame_equal(a[i], b[i], check_exact=True, check_freq=False)


def test_two_runs_give_identical_returns(table, sc):
    a = fam.run_family(data_of(table), sc)
    b = fam.run_family(data_of(table), sc)
    for i in a:
        pd.testing.assert_series_equal(a[i].returns, b[i].returns, check_exact=True)


def test_build_does_not_modify_its_input(table, sc):
    before = table.copy()
    fam.build_family_eh(data_of(table), sc)
    pd.testing.assert_frame_equal(table, before, check_exact=True)


# --------------------------------------------------------------------------- istantanea reale: solo forma


def test_real_snapshot_shape_columns_and_dates_only(real, sc):
    out = fam.build_family_eh(real, sc)
    assert list(out) == list(fam.FAMILY_IDS)
    first_e = core.decision_dates(real.table.index)[12]
    assert first_e == pd.Timestamp("1997-04-30")
    for i in E_IDS:
        df = out[i]
        assert list(df.columns) == core.INSTRUMENTS
        assert df.index[0] == first_e, i
        assert df.index[-1] <= pd.Timestamp(core.BASE_END), i
        assert np.isfinite(df.to_numpy()).all()
        assert np.abs(df.sum(axis=1) - 1.0).max() < 1e-9
    h1 = out["H1"]
    assert h1.index[0] == real.table.index[0] == pd.Timestamp("1996-04-29")
    assert h1.index[-1] <= pd.Timestamp(core.BASE_END)
    assert nonzero_cols(h1) <= {"US1", "TBILL"}


def test_real_snapshot_e1_e4_h1_have_the_same_weights_as_2711(real, sc):
    out = fam.build_family_eh(real, sc)
    px = legacy_px(real.table)
    for ident, cfg in (("E1", {"lookback": 12, "fallback": "BOND"}),
                       ("E4", {"lookback": 12, "fallback": "TBILL"})):
        pd.testing.assert_frame_equal(out[ident], core.legacy_to_core(core.rs.build("gem", px, cfg)),
                                      check_exact=True, check_freq=False)
    pd.testing.assert_frame_equal(
        out["H1"],
        core.legacy_to_core(core.rs.build("bollinger", px, {"bb_period": 20, "bb_width": 2.0})),
        check_exact=True, check_freq=False)
