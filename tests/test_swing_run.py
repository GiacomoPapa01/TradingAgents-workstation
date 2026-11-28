"""Test dell'orchestratore (research/swing_run.py, rilievo A4 di docs/REVISIONE_SWING.md).

Solo dati SINTETICI (passeggiate casuali con seme fisso) in cartelle temporanee: nessuna rete, nessun
broker, nessun LLM, nessun dato reale. Il prereg (docs/PREREG_SWING.md, 8.1 e 8.2) e' la fonte delle
soglie: ogni cancello G1-G10 ha un test che lo fa passare e uno che lo fa fallire con numeri
costruiti a mano. I percorsi reali (finaliste.json, holdout_aperto.json, registro, giri) sono
sostituiti con cartelle temporanee, quindi i test non toccano mai ``~/.tradingagents``.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from research import (
    swing_engine as se,
    swing_f5_controls as f5,
    swing_run as sr,
    swing_stats as ss,
)

REAL_FINALISTS, REAL_OPENED = Path(se.FINALISTS_PATH), Path(se.HOLDOUT_OPENED_PATH)
REAL_BEFORE = (REAL_FINALISTS.exists(), REAL_OPENED.exists())

# Blocchi corti: stesse regole del prereg, ma abbastanza piccoli per un giro completo in pochi secondi.
# Il continuo ha ~520 sedute (C1 vuole almeno 504).
SHORT_BLOCKS = {
    **se.BLOCKS,
    "addestramento": ("2006-01-03", "2006-12-29"),
    "convalida": ("2007-01-02", "2007-12-31"),
    "addestramento+convalida": ("2006-01-03", "2007-12-31"),
    "holdout": ("2020-01-02", "2021-12-31"),
}
TINY_BLOCKS = {
    **se.BLOCKS,
    "addestramento": ("2006-01-03", "2006-03-31"),
    "convalida": ("2006-04-03", "2006-06-30"),
    "addestramento+convalida": ("2006-01-03", "2006-06-30"),
}


# --------------------------------------------------------------------------------------
# Dati sintetici
# --------------------------------------------------------------------------------------


def _ohlcv(rng: np.random.Generator, idx: pd.DatetimeIndex, drift: float) -> pd.DataFrame:
    ret = rng.normal(drift, 0.012, len(idx))
    close = 100.0 * np.exp(np.cumsum(ret))
    gap = rng.normal(0.0, 0.003, len(idx))
    open_ = np.concatenate([[100.0], close[:-1]]) * (1.0 + gap)
    high = np.maximum(open_, close) * (1.0 + np.abs(rng.normal(0, 0.004, len(idx))))
    low = np.minimum(open_, close) * (1.0 - np.abs(rng.normal(0, 0.004, len(idx))))
    return pd.DataFrame({"Open": open_, "High": high, "Low": low, "Close": close,
                         "Volume": 1e7}, index=idx)


def _write_csv(df: pd.DataFrame, path: Path) -> None:
    out = df.copy()
    out.index = out.index.strftime("%Y-%m-%d")
    out.index.name = "Date"
    out.to_csv(path, lineterminator="\n")


def build_snapshot(root: Path, last: str = "2021-12-31") -> Path:
    """Snapshot sintetico con i NOMI REALI dello strumento (cosi' valgono gli universi veri)."""
    root.mkdir(parents=True, exist_ok=True)
    idx = pd.bdate_range("2005-01-03", last)
    manifest: dict[str, dict[str, str]] = {}
    for k, tk in enumerate(sr.PICCOLO_TICKERS):
        df = _ohlcv(np.random.default_rng(1000 + k), idx, 0.0003)
        _write_csv(df, root / f"{tk}.csv")
        manifest[tk] = {"sha256": hashlib.sha256((root / f"{tk}.csv").read_bytes()).hexdigest()}
    rng = np.random.default_rng(7)
    lv = np.zeros(len(idx))
    for i in range(1, len(idx)):
        lv[i] = 0.9 * lv[i - 1] + rng.normal(0, 0.12)
    vix = 20.0 * np.exp(lv)
    vdf = pd.DataFrame({"Open": vix, "High": vix, "Low": vix, "Close": vix, "Volume": 0.0}, index=idx)
    _write_csv(vdf, root / "_VIX.csv")
    manifest["_VIX"] = {"sha256": hashlib.sha256((root / "_VIX.csv").read_bytes()).hexdigest()}
    (root / "manifest.json").write_text(json.dumps({"ticker": manifest}), encoding="utf-8")
    return root


@pytest.fixture(scope="module")
def synth_root(tmp_path_factory) -> Path:
    return build_snapshot(tmp_path_factory.mktemp("snapshot-sintetico"))


def _isolate(mp: pytest.MonkeyPatch, base: Path) -> None:
    """Nessun test deve toccare i file reali di ~/.tradingagents."""
    res = base / "ricerca"
    res.mkdir(parents=True, exist_ok=True)
    mp.setattr(se, "RESEARCH_DIR", res)
    mp.setattr(se, "FINALISTS_PATH", res / "finaliste.json")
    mp.setattr(se, "HOLDOUT_OPENED_PATH", res / "holdout_aperto.json")
    mp.setattr(se, "LEDGER_PATH", res / "registro_giri.jsonl")
    mp.setattr(se, "RUNS_DIR", res / "giri")


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    # l'"universo del prereg" dei test sintetici e' quello piccolo: cosi' un giro non --piccolo
    # su questi dati e' conforme (conforme_prereg controlla gli strumenti) e si puo' congelare
    small = {tk: g for tk, g in se.default_universe().items() if tk in sr.PICCOLO_TICKERS}
    monkeypatch.setattr(se, "default_universe", lambda: dict(small))


def settings_for(base: Path, root: Path, blocks=SHORT_BLOCKS, **kw) -> sr.Settings:
    knobs = {"boot_B": 100, "sel_min_trades": 3, "sel_min_weeks": 2, **kw}
    return sr.make_settings(snapshot=root, piccolo=True, runs_dir=base / "giri",
                            ledger=base / "registro.jsonl", blocks=dict(blocks), **knobs)


class Spy:
    """Registra i dati che arrivano a simulatore, C1 e C2 (nessuna barra >= 2020-01-02)."""

    def __init__(self, mp: pytest.MonkeyPatch):
        self.sim, self.c1, self.c2 = [], [], []
        orig_sim, orig_c1, orig_c2 = se.simulate_swing, ss.c1_shift_test, se.c2_equal_weight_returns

        def sim(data, aux, groups, rule, costs, **kw):
            last = max(df.index[-1] for df in data.values())
            self.sim.append({"cid": rule.config_id, "tickers": set(data), "last": last,
                             "aux_last": max(s.index[-1] for s in aux.values()), "end": kw["end"],
                             "unlocked": kw.get("holdout_unlocked", False)})
            return orig_sim(data, aux, groups, rule, costs, **kw)

        def c1(trades, calendar, data, costs, seed_key, **kw):
            self.c1.append({"seed": tuple(seed_key), "last": calendar[-1]})
            return orig_c1(trades, calendar, data, costs, seed_key, **kw)

        def c2(data, groups, calendar, universe, universe_name=None):
            self.c2.append({"name": universe_name, "tickers": set(universe), "last": calendar[-1]})
            return orig_c2(data, groups, calendar, universe, universe_name)

        mp.setattr(se, "simulate_swing", sim)
        mp.setattr(ss, "c1_shift_test", c1)
        mp.setattr(se, "c2_equal_weight_returns", c2)


@pytest.fixture(scope="module")
def e2e(synth_root, tmp_path_factory):
    """Un giro completo di selezione su dati sintetici (1 processo), con le spie attive."""
    base = tmp_path_factory.mktemp("e2e")
    with pytest.MonkeyPatch.context() as mp:
        _isolate(mp, base)
        spy = Spy(mp)
        st = settings_for(base, synth_root, blocks=TINY_BLOCKS, sel_min_trades=9)
        payload = sr.run_selection(st, processes=1)
    return {"payload": payload, "spy": spy, "settings": st, "base": base,
            "run_dir": Path(payload["run_dir"])}


# --------------------------------------------------------------------------------------
# N = 40, semi, griglie, universo per configurazione
# --------------------------------------------------------------------------------------


def test_the_orchestrator_has_exactly_the_40_preregistered_configurations():
    assert len(sr.CONFIG_IDS) == 40 == se.N_TRIALS
    assert list(sr.CONFIG_IDS) == [f"F{f}-{i}" for f in range(1, 6) for i in range(1, 9)]
    assert [sr.family_of(c) for c in sr.CONFIG_IDS[::8]] == ["F1", "F2", "F3", "F4", "F5"]


@pytest.mark.parametrize("n", [39, 41, 54, 5])
def test_settings_refuse_a_number_of_trials_different_from_40(n, tmp_path, synth_root):
    with pytest.raises(sr.OrchestratorError, match="N = "):
        sr.make_settings(snapshot=synth_root, piccolo=True, runs_dir=tmp_path, n_trials=n)


def test_cli_refuses_n_other_than_40(tmp_path, synth_root, capsys):
    rc = sr.main(["addestra-convalida", "--piccolo", "--snapshot", str(synth_root),
                  "--giri-dir", str(tmp_path / "g"), "--registro", str(tmp_path / "r.jsonl"),
                  "--n-prove", "54", "--processi", "1"])
    assert rc == 2 and "N = 54" in capsys.readouterr().err
    assert not (tmp_path / "g").exists()  # nessun giro e' partito


def _d_series(k: int, T: int = 300) -> dict[str, pd.Series]:
    idx = pd.bdate_range("2006-01-03", periods=T)
    rng = np.random.default_rng(5)
    return {f"c{i}": pd.Series(rng.normal(0, 0.01, T), index=idx) for i in range(k)}


def test_multiple_testing_runs_on_exactly_40_series_and_refuses_fewer_or_a_wrong_n():
    out = sr.multiple_testing(_d_series(40), B=50)
    assert len(out["dsr"]) == 40 and out["rc"]["K"] == 40 and out["rc"]["B"] == 50
    assert len(out["rc"]["t"]) == 40 and out["rc"]["crit_maxt"] == out["rc"]["crit_maxt"]
    with pytest.raises(ss.TrialCountError):  # le sole 5 scelte per famiglia (A2)
        sr.multiple_testing(_d_series(5), B=50)
    with pytest.raises(ss.TrialCountError):
        sr.multiple_testing(_d_series(39), B=50)
    with pytest.raises(ss.TrialCountError):  # N = 54 non e' la correzione decisiva
        sr.multiple_testing(_d_series(40), n_trials=54, B=50)


def test_multiple_testing_uses_the_bootstrap_seed_of_the_prereg_and_is_repeatable():
    a = sr.multiple_testing(_d_series(40), B=50)
    b = sr.multiple_testing(_d_series(40), B=50)
    assert sr.BOOT_SEED == (2, 0, 0, 3)
    assert np.array_equal(a["rc"]["t"], b["rc"]["t"]) and a["rc"]["p_spa"] == b["rc"]["p_spa"]


def test_c1_seed_keys_cover_all_five_families_per_prereg_10_6():
    assert sr.c1_seed_key("F1-1", "addestramento+convalida") == (1, 1, 1, 3)
    assert sr.c1_seed_key("F2-5", "addestramento") == (1, 2, 5, 1)
    assert sr.c1_seed_key("F3-8", "convalida") == (1, 3, 8, 2)
    assert sr.c1_seed_key("F4-2", "holdout") == (1, 4, 2, 4)
    for cid in (f"F5-{i}" for i in range(1, 9)):  # coincide con quello di F5
        assert sr.c1_seed_key(cid, "addestramento+convalida") == f5.c1_seed_key(
            cid, "addestramento+convalida")
    keys = {sr.c1_seed_key(c, "addestramento+convalida") for c in sr.CONFIG_IDS}
    assert len(keys) == 40  # un seme diverso per ogni configurazione
    with pytest.raises(KeyError):
        sr.c1_seed_key("F1-1", "riscaldamento")


def test_every_rule_uses_the_universe_of_its_family_and_g1_universes_are_optimistic():
    names = {c: sr.universe_name_of(sr.build_rule(c)) for c in sr.CONFIG_IDS}
    assert {names[f"F1-{i}"] for i in (1, 3, 5, 7)} == {"U_S"}
    assert {names[f"F1-{i}"] for i in (2, 4, 6, 8)} == {"U_E"}
    assert {names[f"F2-{i}"] for i in range(1, 9)} == {"U_A"}
    assert {names[f"F3-{i}"] for i in range(1, 9)} == {"U_E"} == {names[f"F4-{i}"] for i in range(1, 9)}
    assert {names[f"F5-{i}"] for i in range(1, 9)} == {"U_S"}
    assert [c for c in sr.CONFIG_IDS if sr.survivorship_label(sr.build_rule(c))] == [
        *(f"F1-{i}" for i in (1, 3, 5, 7)), *(f"F2-{i}" for i in range(1, 9)),
        *(f"F5-{i}" for i in range(1, 9))]


def test_assert_trades_in_universe_rejects_a_ticker_outside_the_configuration_universe():
    rule = sr.build_rule("F4-1")  # U_E: SPY si, AAPL (G1) no
    sr.assert_trades_in_universe(pd.DataFrame({"ticker": ["SPY", "XLK"]}), rule)
    with pytest.raises(sr.OrchestratorError, match="AAPL"):
        sr.assert_trades_in_universe(pd.DataFrame({"ticker": ["SPY", "AAPL"]}), rule)
    sr.assert_trades_in_universe(pd.DataFrame({"ticker": []}), rule)


# --------------------------------------------------------------------------------------
# Scelta per famiglia (5.3 punto 2)
# --------------------------------------------------------------------------------------

VEC8 = {  # griglia 2x2x2 di una famiglia: i vicini di Hamming 1 sono 3
    f"V{i}": ((i - 1) // 4, ((i - 1) // 2) % 2, (i - 1) % 2) for i in range(1, 9)
}


def _stats(sharpes, trades=200, weeks=50):
    return {c: {"sharpe": s, "n_trades": trades, "weeks": weeks} for c, s in zip(VEC8, sharpes, strict=True)}


def test_select_family_scores_half_the_variant_and_half_the_mean_of_its_three_neighbours():
    # V1 ha 3 vicini (V2, V3, V5); il suo punteggio: 0,5*1,0 + 0,5*mean(0,2; 0,4; 0,6) = 0,7
    sharpes = [1.0, 0.2, 0.4, 0.0, 0.6, 0.0, 0.0, 0.0]
    out = sr.select_family(_stats(sharpes), VEC8)
    p = out["punteggi"]["V1"]
    assert p["vicini"] == ["V2", "V3", "V5"]
    assert p["media_vicini"] == pytest.approx(0.4) and p["punteggio"] == pytest.approx(0.7)
    assert out["scelta"] == "V1"


def test_select_family_prefers_a_good_neighbourhood_to_an_isolated_peak():
    # V1 e' il picco isolato (1,0 con vicini a 0); V8 ha 0,8 e vicini a 0,8: 0,8 > 0,5
    sharpes = [1.0, 0.0, 0.0, 0.8, 0.0, 0.8, 0.8, 0.8]
    out = sr.select_family(_stats(sharpes), VEC8)
    assert out["scelta"] == "V8" and out["punteggi"]["V1"]["punteggio"] == pytest.approx(0.5)


def test_select_family_tie_within_1e9_goes_to_the_lowest_id():
    out = sr.select_family(_stats([0.5] * 8), VEC8)
    assert out["scelta"] == "V1"
    s = [0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5 + 5e-10, 0.5 + 5e-10]  # entro 1e-9 dal massimo
    out2 = sr.select_family(_stats(s), VEC8)
    assert out2["scelta"] == "V1"


def test_select_family_requires_150_trades_and_40_distinct_weeks():
    st = _stats([0.9, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1])
    st["V1"]["n_trades"] = 149
    assert sr.select_family(st, VEC8)["scelta"] != "V1"
    assert "149" in sr.select_family(st, VEC8)["punteggi"]["V1"]["motivo"]
    st = _stats([0.9, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1])
    st["V1"]["weeks"] = 39
    assert sr.select_family(st, VEC8)["punteggi"]["V1"]["ammessa"] is False
    st["V1"]["weeks"], st["V1"]["n_trades"] = 40, 150  # i limiti esatti sono ammessi
    assert sr.select_family(st, VEC8)["scelta"] == "V1"


def test_select_family_with_no_admissible_variant_is_discarded_for_insufficient_evidence():
    out = sr.select_family(_stats([0.5] * 8, trades=10), VEC8)
    assert out["scelta"] is None and out["scartata"] == "prove insufficienti"


def test_select_family_neighbour_without_trades_counts_zero_not_nan():
    st = _stats([0.4, math.nan, 0.2, 0.0, 0.2, 0.0, 0.0, 0.0])
    st["V2"]["n_trades"] = 0
    out = sr.select_family(st, VEC8)
    assert out["punteggi"]["V1"]["media_vicini"] == pytest.approx((0.0 + 0.2 + 0.2) / 3)


# --------------------------------------------------------------------------------------
# Vicini a +-20% (8.4)
# --------------------------------------------------------------------------------------


def _ov(cid):
    out: dict[str, list] = {}
    for k, v in sr.neighbor_overrides(cid):
        out.setdefault(k, []).append(v)
    return out


def test_neighbour_values_follow_the_rounding_rule_of_8_4():
    assert sr.neighbor_values(10, integer=True) == [8, 12]
    assert sr.neighbor_values(3, integer=True) == [2, 4]
    assert sr.neighbor_values(5, integer=True) == [4, 6]
    assert sr.neighbor_values(55, integer=True) == [44, 66]
    assert sr.neighbor_values(14, integer=True) == [11, 17]
    assert sr.neighbor_values(0.05, integer=False) == [0.04, 0.06]
    assert sr.neighbor_values(3.0, integer=False) == [2.4, 3.6]


def test_neighbours_match_the_table_of_section_8_4_by_hand():
    assert _ov("F1-1") == {"rsi_threshold": [8, 12], "trend_sma": [160, 240], "exit_sma": [4, 6],
                           "H": [8, 12]}
    assert _ov("F1-3") == {"rsi_threshold": [8, 12], "trend_sma": [160, 240], "H": [4, 6]}
    assert _ov("F1-5") == {"down_days": [2, 4], "trend_sma": [160, 240], "exit_sma": [4, 6],
                           "H": [8, 12]}
    assert _ov("F2-1") == {"N": [16, 24], "m": [1.6, 2.4], "H": [8, 12], "atr_n": [11, 17]}
    assert _ov("F2-8") == {"N": [44, 66], "m": [2.4, 3.6], "H": [16, 24], "atr_n": [11, 17]}
    assert _ov("F3-1") == {"v": [0.04, 0.06], "vix_sma": [8, 12], "low_window": [4, 6], "H": [4, 6],
                           "spy_sma": [160, 240], "stop_mult": [2.4, 3.6]}
    assert "spy_sma" not in _ov("F3-3")  # senza filtro di trend non c'e' SMA200 dell'SPY da perturbare
    assert _ov("F3-8")["v"] == [0.08, 0.12] and _ov("F3-8")["H"] == [8, 12]
    assert _ov("F4-1") == {"L": [16, 24], "k": [2, 4], "H": [4, 6]}
    assert _ov("F4-8") == {"L": [48, 72], "k": [4, 6], "H": [8, 12]}
    assert _ov("F5-1") == {"L": [4, 6], "k": [2, 4], "H": [4, 6], "sma_window": [160, 240]}
    assert _ov("F5-8") == {"L": [8, 12], "k": [4, 6], "H": [8, 12], "sma_window": [160, 240]}


@pytest.mark.parametrize("cid", sr.CONFIG_IDS)
def test_every_neighbour_override_builds_a_valid_rule_differing_from_the_centre(cid):
    centre = sr.build_rule(cid).params
    for key, val in sr.neighbor_overrides(cid):
        rule = sr.build_rule(cid, **{key: val})
        assert rule.config_id == cid  # un override non cambia l'ID e non e' una prova
        assert rule.params != centre, (cid, key, val)


# --------------------------------------------------------------------------------------
# Cancelli G1-G10: uno che passa e uno che fallisce, con numeri a mano (8.1)
# --------------------------------------------------------------------------------------


def _ok(g):
    return g["esito"]


def test_every_gate_reports_value_threshold_and_outcome():
    g = sr.gate_g3(0.97)
    assert set(g) >= {"id", "nome", "valore", "soglia", "esito"} and g["esito"] == "PASS"


@pytest.mark.parametrize("train,valid,expect", [
    ({"n_trades": 150, "distinct_entry_weeks": 40}, {"n_trades": 75, "distinct_entry_weeks": 20}, "PASS"),
    ({"n_trades": 149, "distinct_entry_weeks": 40}, {"n_trades": 75, "distinct_entry_weeks": 20}, "FAIL"),
    ({"n_trades": 150, "distinct_entry_weeks": 39}, {"n_trades": 75, "distinct_entry_weeks": 20}, "FAIL"),
    ({"n_trades": 150, "distinct_entry_weeks": 40}, {"n_trades": 74, "distinct_entry_weeks": 20}, "FAIL"),
    ({"n_trades": 150, "distinct_entry_weeks": 40}, {"n_trades": 75, "distinct_entry_weeks": 19}, "FAIL"),
    ({"n_trades": 0}, {"n_trades": 0}, "FAIL"),
])
def test_g1_number_of_trades(train, valid, expect):
    g = sr.gate_g1(train, valid)
    assert _ok(g) == expect and g["id"] == "G1"
    assert g["soglia"] == {"trade_addestramento": 150, "trade_convalida": 75,
                           "settimane_addestramento": 40, "settimane_convalida": 20}


@pytest.mark.parametrize("args,expect", [
    ((0.10, 0.01, 0.20, 0.10), "PASS"),
    ((0.0999, 0.01, 0.20, 0.10), "FAIL"),   # margine sotto +0,10
    ((0.10, 0.0, 0.20, 0.10), "FAIL"),      # convalida non > 0
    ((0.10, 0.01, 0.10, 0.10), "FAIL"),     # rendimento non > e_medio x C2
    ((0.10, 0.01, 0.20, math.nan), "FAIL"),
    ((None, 0.01, 0.20, 0.10), "FAIL"),
])
def test_g2_beats_the_benchmarks(args, expect):
    assert _ok(sr.gate_g2(*args)) == expect


@pytest.mark.parametrize("dsr,expect", [(0.95, "PASS"), (0.9499, "FAIL"), (0.999, "PASS"),
                                        (math.nan, "FAIL"), (None, "FAIL")])
def test_g3_deflated_sharpe(dsr, expect):
    assert _ok(sr.gate_g3(dsr)) == expect and sr.gate_g3(0.9)["soglia"] == ">= 0.95"


@pytest.mark.parametrize("t,crit,p,expect", [
    (3.0, 2.5, 0.05, "PASS"),
    (2.5, 2.5, 0.01, "FAIL"),    # t_k deve essere > del quantile, non uguale
    (3.0, 2.5, 0.0501, "FAIL"),  # p_SPA oltre 0,05
    (math.nan, 2.5, 0.01, "FAIL"),
])
def test_g4_reality_check_and_spa(t, crit, p, expect):
    assert _ok(sr.gate_g4(t, crit, p)) == expect


@pytest.mark.parametrize("p,expect", [(0.01, "PASS"), (0.0101, "FAIL"), (0.0009, "PASS"),
                                      (None, "FAIL"), (math.nan, "FAIL")])
def test_g5_beats_chance_c1(p, expect):
    assert _ok(sr.gate_g5(p)) == expect


@pytest.mark.parametrize("ret,sh,spy,expect", [
    (0.05, 0.8, 0.5, "PASS"),
    (0.0, 0.8, 0.5, "FAIL"),     # rendimento netto non > 0
    (0.05, 0.5, 0.5, "FAIL"),    # Sharpe non > SPY
    (0.05, math.nan, 0.5, "FAIL"),
])
def test_g6_stress(ret, sh, spy, expect):
    assert _ok(sr.gate_g6(ret, sh, spy)) == expect


def _win(vals):
    return dict(zip(sr.WINDOWS_SEL, vals, strict=True))


@pytest.mark.parametrize("net,exc,expect", [
    ([1, 1, 1, 1, -1], [1, 1, 1, -1, -1], "PASS"),    # 4 su 5 e 3 su 5
    ([1, 1, 1, -1, -1], [1, 1, 1, 1, 1], "FAIL"),     # solo 3 finestre nette positive
    ([1, 1, 1, 1, 1], [1, 1, -1, -1, -1], "FAIL"),    # solo 2 con eccesso positivo
    ([1, 1, 1, 1, 0], [1, 1, 1, 0, 0], "PASS"),       # zero non conta, ma 4 e 3 bastano
    ([1, 1, 1, 0, 0], [1, 1, 1, 0, 0], "FAIL"),
])
def test_g7_subperiods(net, exc, expect):
    assert _ok(sr.gate_g7(_win(net), _win(exc))) == expect
    assert list(sr.WINDOWS_SEL) == ["W1", "W2", "W3", "W4", "W5"]


def _trades(pnl, tickers=None, years=None):
    n = len(pnl)
    tickers = tickers or [f"T{i}" for i in range(n)]
    years = years or [2006 + i % 2 for i in range(n)]
    return pd.DataFrame({"pnl_eur": pnl, "ticker": tickers,
                         "exit_date": [pd.Timestamp(f"{y}-06-01") for y in years]})


def test_g8_passes_when_profit_is_spread_over_trades_tickers_and_years():
    # 20 trade da +1, 10 ticker (2 trade ciascuno), meta' per anno: il miglior anno vale 50%
    t = _trades([1.0] * 20, [f"T{i // 2}" for i in range(20)], [2006] * 10 + [2007] * 10)
    g = sr.gate_g8(t)
    assert _ok(g) == "PASS" and g["valore"]["trade_tolti"] == 1
    assert g["valore"]["pnl_senza_miglior_5pct"] == 19.0 and g["valore"]["quota_anno_migliore"] == 0.5


def test_g8_fails_when_one_trade_carries_the_result():
    t = _trades([100.0] + [-1.0] * 19)  # senza il miglior 5% (1 trade) resta -19
    g = sr.gate_g8(t)
    assert _ok(g) == "FAIL" and g["valore"]["pnl_senza_miglior_5pct"] == -19.0


def test_g8_fails_when_the_best_ticker_carries_the_result():
    pnl = [5.0] * 10 + [-1.0] * 10  # totale 40; senza il miglior 5% resta 35; senza A resta -10
    t = _trades(pnl, ["A"] * 10 + [f"B{i}" for i in range(10)], [2006 + i % 2 for i in range(20)])
    g = sr.gate_g8(t)
    assert g["valore"]["pnl_senza_miglior_5pct"] == 35.0 and g["valore"]["pnl_senza_ticker_migliore"] == -10.0
    assert _ok(g) == "FAIL"


def test_g8_fails_when_one_calendar_year_carries_more_than_half():
    t = _trades([8.0] * 10 + [1.0] * 10, years=[2006] * 10 + [2007] * 10)  # 80 di 90 nel 2006
    g = sr.gate_g8(t)
    assert g["valore"]["quota_anno_migliore"] == pytest.approx(80 / 90) and _ok(g) == "FAIL"
    assert _ok(sr.gate_g8(_trades([]))) == "FAIL"


def _nb(*sharpes, pnl=10.0):
    return [{"label": f"n{i}", "sharpe": s, "pnl": pnl} for i, s in enumerate(sharpes)]


def test_g9_neighbours_keep_75_percent_of_the_sharpe_and_a_positive_pnl():
    assert _ok(sr.gate_g9(1.0, _nb(0.75, 1.2, 0.9))) == "PASS"          # il limite esatto passa
    assert _ok(sr.gate_g9(1.0, _nb(0.7499, 1.2))) == "FAIL"
    assert _ok(sr.gate_g9(1.0, _nb(0.9, 1.0, pnl=0.0))) == "FAIL"       # P&L netto non > 0
    assert _ok(sr.gate_g9(1.0, _nb(0.9, math.nan))) == "FAIL"
    assert _ok(sr.gate_g9(1.0, [])) == "FAIL"
    g = sr.gate_g9(1.0, _nb(0.5, 0.9))
    assert g["valore"]["vicini_che_falliscono"] == ["n0"]


def test_g10_calendar_applies_only_to_f4_and_f5():
    spy = 0.5
    four = {0: 0.9, 2: 0.8, 4: 0.7, 6: 0.6, 8: 0.4}
    assert _ok(sr.gate_g10("F4", four, spy)) == "PASS"                  # 4 su 5
    assert _ok(sr.gate_g10("F5", {**four, 6: 0.3}, spy)) == "FAIL"      # 3 su 5
    assert _ok(sr.gate_g10("F5", {0: 0.9, 2: 0.8}, spy)) == "FAIL"      # servono tutti e 5
    for fam in ("F1", "F2", "F3"):
        assert _ok(sr.gate_g10(fam, {}, spy)) == "NA"
    assert sr.family_passes([{"esito": "PASS"}] * 9 + [{"esito": "NA"}])
    assert not sr.family_passes([{"esito": "PASS"}] * 9 + [{"esito": "FAIL"}])
    assert not sr.family_passes([{"esito": "PASS"}] * 9)  # servono tutti e 10


def _bag(**over):
    base = {
        "train": {"n_trades": 200, "distinct_entry_weeks": 50},
        "valid": {"n_trades": 100, "distinct_entry_weeks": 30},
        "sharpe_minus_best": 0.2, "sharpe_minus_best_valid": 0.1, "ret_annual": 0.3,
        "c2_ret_equal_exposure": 0.1, "dsr": 0.97, "t_k": 4.0, "crit_maxt": 3.0, "p_spa": 0.01,
        "p_c1": 0.005, "stress_ret_annual": 0.1, "stress_sharpe": 0.9, "stress_spy_sharpe": 0.5,
        "win_r": _win([1] * 5), "win_d": _win([1] * 5),
        "trades": _trades([1.0] * 20, [f"T{i // 2}" for i in range(20)], [2006] * 10 + [2007] * 10),
        "sharpe": 1.0, "neighbors": _nb(0.9, 1.1), "offset_sharpes": dict.fromkeys((0, 1, 2, 3, 4), 0.9),
        "spy_sharpe": 0.5,
    }
    return {**base, **over}


def test_evaluate_gates_returns_g1_to_g10_in_order_and_all_pass_with_good_numbers():
    gates = sr.evaluate_gates("F4", _bag())
    assert [g["id"] for g in gates] == [f"G{i}" for i in range(1, 11)]
    assert all(g["esito"] == "PASS" for g in gates) and sr.family_passes(gates)
    assert sr.evaluate_gates("F1", _bag())[-1]["esito"] == "NA"


@pytest.mark.parametrize("gate,over", [
    ("G1", {"train": {"n_trades": 10, "distinct_entry_weeks": 50}}),
    ("G2", {"sharpe_minus_best": 0.05}),
    ("G3", {"dsr": 0.5}),
    ("G4", {"t_k": 1.0}),
    ("G5", {"p_c1": 0.2}),
    ("G6", {"stress_ret_annual": -0.1}),
    ("G7", {"win_r": _win([1, 1, 0, 0, 0])}),
    ("G8", {"trades": _trades([100.0] + [-1.0] * 19)}),
    ("G9", {"neighbors": _nb(0.1)}),
    ("G10", {"offset_sharpes": dict.fromkeys((0, 1, 2, 3, 4), 0.1)}),
])
def test_one_failing_gate_stops_the_family_and_only_that_gate_fails(gate, over):
    gates = sr.evaluate_gates("F4", _bag(**over))
    failed = [g["id"] for g in gates if g["esito"] == "FAIL"]
    assert failed == [gate] and not sr.family_passes(gates)


# --------------------------------------------------------------------------------------
# Criteri dell'holdout H1-H7 (8.2)
# --------------------------------------------------------------------------------------


def _h_args(**over):
    wins = (*sr.WINDOWS_SEL, *sr.WINDOWS_HOLD)
    base = {
        "n_trades": 100, "weeks": 30, "sharpe": 1.0, "sharpe_spy": 0.5, "sharpe_c2": 0.6,
        "ret_annual": 0.3, "c2_ret_equal_exposure": 0.1, "psr": 0.90, "p_c1": 0.025,
        "stress_ret_annual": 0.1, "win_r": dict.fromkeys(wins, 1.0),
        "win_d": dict.fromkeys(wins, 1.0), "trades": _trades([1.0] * 20),
    }
    return {**base, **over}


def test_holdout_criteria_pass_exactly_at_the_thresholds():
    crit = sr.holdout_criteria(**_h_args())
    assert [c["id"] for c in crit] == [f"H{i}" for i in range(1, 8)]
    assert all(c["esito"] == "PASS" for c in crit)


@pytest.mark.parametrize("hid,over", [
    ("H1", {"n_trades": 99}), ("H1", {"weeks": 29}),
    ("H2", {"sharpe": 0.6}),                      # non > max(SPY, C2): 0,6 = 0,6
    ("H2", {"ret_annual": 0.1}),
    ("H3", {"psr": 0.8999}),
    ("H4", {"p_c1": 0.0251}),
    ("H5", {"stress_ret_annual": 0.0}),
    ("H6", {"win_r": {**dict.fromkeys((*sr.WINDOWS_SEL, *sr.WINDOWS_HOLD), 1.0), "W1": -1.0,
                      "W2": -1.0, "W3": -1.0}}),   # 4 su 7: servono 5
    ("H6", {"win_d": {**dict.fromkeys((*sr.WINDOWS_SEL, *sr.WINDOWS_HOLD), 1.0), "W1": -1.0,
                      "W2": -1.0, "W3": -1.0, "W4": -1.0}}),  # 3 su 7: ne servono 4
    ("H7", {"trades": _trades([100.0] + [-1.0] * 19)}),
])
def test_each_holdout_criterion_fails_when_its_threshold_is_missed(hid, over):
    crit = sr.holdout_criteria(**_h_args(**over))
    assert [c["id"] for c in crit if c["esito"] == "FAIL"] == [hid]


# --------------------------------------------------------------------------------------
# Giro completo di selezione su dati sintetici (--piccolo)
# --------------------------------------------------------------------------------------


def test_selection_never_reads_bars_from_2020_onwards(e2e):
    spy = e2e["spy"]
    cut = pd.Timestamp("2019-12-31")
    assert spy.sim and spy.c1 and spy.c2
    assert all(s["last"] <= cut and s["aux_last"] <= cut and not s["unlocked"] for s in spy.sim)
    assert all(pd.Timestamp(s["end"]) <= cut for s in spy.sim)
    assert all(c["last"] <= cut for c in spy.c1) and all(c["last"] <= cut for c in spy.c2)
    assert pd.Timestamp(e2e["payload"]["ultima_barra_letta"]) <= cut
    for f in e2e["run_dir"].glob("trades_*.csv"):
        t = pd.read_csv(f, usecols=["exit_date"])
        assert t.empty or pd.to_datetime(t["exit_date"]).max() <= cut
    for f in e2e["run_dir"].glob("daily_*.csv"):
        assert pd.to_datetime(pd.read_csv(f, usecols=["date"])["date"]).max() <= cut


def test_selection_only_hands_each_rule_instruments_of_its_own_universe(e2e):
    by_cfg: dict[str, set] = {}
    for s in e2e["spy"].sim:
        by_cfg.setdefault(s["cid"], set()).update(s["tickers"])
    assert set(by_cfg) == set(sr.CONFIG_IDS)
    for cid, tickers in by_cfg.items():
        allowed = se.UNIVERSES[sr.universe_name_of(sr.build_rule(cid))] | {"SPY"}
        assert tickers <= allowed, cid
    for f in e2e["run_dir"].glob("trades_*.csv"):  # B1: nessun trade fuori dall'universo
        cid = f.name.split("_")[1]
        if cid in sr.CONFIG_IDS:
            t = pd.read_csv(f, usecols=["ticker"])
            allowed = se.UNIVERSES[sr.universe_name_of(sr.build_rule(cid))]
            assert set(t["ticker"]) <= allowed


def test_c2_is_computed_on_the_universe_of_each_configuration(e2e):
    by_universe: dict[str, set] = {}
    for c in e2e["spy"].c2:  # il C2 e' in cache per (universo, blocco): una chiamata per universo
        assert c["tickers"] <= se.UNIVERSES[c["name"]], c["name"]  # A1: mai "tutti i dati"
        by_universe.setdefault(c["name"], set()).update(c["tickers"])
    assert set(by_universe) == {"U_S", "U_E", "U_A"}
    # U_S (G1) non vede mai gli ETF (SPY compreso), U_E non vede mai le azioni, U_A le vede tutte
    assert by_universe["U_S"] == {"AAPL", "MSFT", "JPM", "XOM"}
    assert not (by_universe["U_E"] & {"AAPL", "MSFT", "JPM", "XOM"}) and "SPY" in by_universe["U_E"]
    assert by_universe["U_A"] == set(sr.PICCOLO_TICKERS)


def test_c1_uses_the_seeds_of_10_6_for_all_40_configurations(e2e):
    seeds = {c["seed"] for c in e2e["spy"].c1}
    assert seeds == {sr.c1_seed_key(c, sr.CONT) for c in sr.CONFIG_IDS}
    cfg = e2e["payload"]["configs"]
    assert all("c1" in cfg[c] for c in sr.CONFIG_IDS)
    # il blocco continuo del giro rapido (130 sedute) e' troppo corto per C1: lo dichiara, non lo salta in silenzio
    assert all(cfg[c]["p_c1"] is None and "troppo corto" in (cfg[c]["c1"] or {}).get("errore", "")
               for c in sr.CONFIG_IDS if cfg[c]["blocchi"][sr.CONT]["n_trades"] > 0)


def test_c1_runs_on_a_long_enough_block_with_the_prereg_algorithm(synth_root, tmp_path):
    st = settings_for(tmp_path, synth_root)  # blocco continuo di ~520 sedute: S = {252..268}
    out = sr.execute_jobs([sr.Job("F2-1", sr.CONT, c1=True)], st, processes=1)[0]
    c1 = out["c1"]
    assert c1["T"] == len(out["result"].calendar) and c1["R"] == c1["T"] - 2 * 252 + 1
    assert 1.0 / (c1["R"] + 1) <= c1["p"] <= 1.0 and "errore" not in c1


def test_selection_runs_all_40_configurations_on_three_blocks_and_counts_the_rounds(e2e):
    p = e2e["payload"]
    assert p["conteggio_giri"] == dict.fromkeys(sr.SELECTION_BLOCKS, 40)  # audit 15: 40 x blocchi
    assert p["n_prove"] == 40 and p["statistiche"]["N"] == 40 and p["statistiche"]["K"] == 40
    assert set(p["configs"]) == set(sr.CONFIG_IDS)
    rows = sr.read_ledger(e2e["run_dir"] / "registro_giri.jsonl")
    base = [r for r in rows if r["config_id"] in sr.CONFIG_IDS and r["scenario"] == "base"
            and r["size_eur"] == 200.0 and r["offset"] == 0]
    assert len(base) == 120


def test_each_selected_family_has_ten_gates_with_the_exact_prereg_thresholds(e2e):
    fams = e2e["payload"]["famiglie"]
    assert fams, "il giro sintetico deve avere almeno una famiglia con una variante ammessa"
    for fam, v in fams.items():
        gates = v["gates"]
        assert [g["id"] for g in gates] == [f"G{i}" for i in range(1, 11)]
        assert all({"valore", "soglia", "esito"} <= set(g) for g in gates)
        by = {g["id"]: g for g in gates}
        assert by["G1"]["soglia"] == {"trade_addestramento": 150, "trade_convalida": 75,
                                      "settimane_addestramento": 40, "settimane_convalida": 20}
        assert by["G3"]["soglia"] == ">= 0.95" and by["G5"]["soglia"] == "<= 0.01"
        assert by["G4"]["soglia"]["p_spa"] == "<= 0.05"
        assert (by["G10"]["esito"] == "NA") == (fam not in ("F4", "F5"))
        assert by["G9"]["valore"]["vicini"] == len(sr.neighbor_overrides(v["config_id"]))
        assert v["passa"] == sr.family_passes(gates)


def test_with_nothing_promoted_the_outcome_is_null_and_no_finalists_exist(e2e):
    p = e2e["payload"]
    assert p["esito"] == "ESITO NULLO" and p["promosse"] == []
    assert (e2e["run_dir"] / "ESITO.txt").read_text(encoding="utf-8").strip() == "ESITO NULLO"
    on_disk = json.loads((e2e["run_dir"] / "selezione.json").read_text(encoding="utf-8"))
    assert on_disk["esito"] == "ESITO NULLO"
    assert not Path(se.FINALISTS_PATH).exists() and not Path(se.HOLDOUT_OPENED_PATH).exists()


def test_the_round_writes_a_ledger_row_with_number_prereg_hash_code_hash_and_date(e2e):
    rows = [r for r in sr.read_ledger(e2e["settings"].ledger) if r.get("kind") == "giro_selezione"]
    assert len(rows) == 1
    r = rows[0]
    assert r["numero_giro"] == 1 and r["n_prove"] == 40 and r["piccolo"] is True
    assert r["prereg_sha256"] == se._prereg_sha256() and r["code_sha256"] == sr.code_fingerprint()[0]
    assert pd.Timestamp(r["data"]) and r["esito"] == "ESITO NULLO"
    # le righe per simulazione di write_run stanno nello stesso registro
    assert any(x.get("config_id") == "F1-1" for x in sr.read_ledger(e2e["settings"].ledger))


def test_result_is_identical_with_one_and_two_processes_and_the_ledger_number_increases(e2e, synth_root):
    st1 = e2e["settings"]
    with pytest.raises(sr.OrchestratorError, match="2.8"):  # ogni altro giro va aggiunto a N
        sr.run_selection(st1, processes=2)
    st2 = dataclasses.replace(st1, runs_dir=str(e2e["base"] / "giri2"))  # stesso registro, altra cartella
    second = sr.run_selection(st2, processes=2, repeat=True)
    assert second["numero_giro"] == 2 and second["run_dir"] != e2e["payload"]["run_dir"]
    nums = [r["numero_giro"] for r in sr.read_ledger(st1.ledger) if r.get("kind") == "giro_selezione"]
    assert nums == [1, 2]

    def canon(p):
        d = json.loads((Path(p["run_dir"]) / "selezione.json").read_text(encoding="utf-8"))
        for k in ("data", "run_dir", "settings", "numero_giro"):
            d.pop(k)
        return d

    assert canon(e2e["payload"]) == canon(second)
    files = []
    for p in (e2e["payload"], second):
        rd = Path(p["run_dir"])
        files.append({f.name: f.read_bytes() for f in sorted(rd.glob("*.csv"))})
    a, b = files
    assert a.keys() == b.keys() and len(a) >= 240
    assert all(a[k] == b[k] for k in a)  # trade e registri giornalieri identici byte per byte


def test_report_has_tables_counts_and_the_fixed_notes(e2e):
    text = sr.run_report(e2e["run_dir"])
    assert (e2e["run_dir"] / "report.md").read_text(encoding="utf-8") == text
    assert "N = 40" in text and "numero del giro: 1" in text
    assert "ESITO NULLO" in text and "(ottimistico)" in text
    assert "L7" in text and "M2" in text and "reality check" in text.lower()
    assert all(f"| F{f}-1 |" in text for f in range(1, 6)) and "G10" in text
    assert "GIRO --piccolo" in text


# --------------------------------------------------------------------------------------
# congela
# --------------------------------------------------------------------------------------


def _fake_selection(
    base: Path, root: Path, *, promoted: dict[str, float], tamper=None, number: int = 1,
    registered: bool = True, ledger_code: str | None = None,
) -> Path:
    """Un selezione.json costruito a mano (conforme al prereg) con le famiglie in ``promoted``.

    Scrive anche la riga ``giro_selezione_avviato`` nel registro fisso (``registered=False`` la
    omette; ``ledger_code`` registra un altro codice), come farebbe ``run_selection``.
    """
    st = sr.make_settings(snapshot=root, piccolo=False, runs_dir=base / "giri")
    gates = [{"id": f"G{i}", "esito": "PASS"} for i in range(1, 11)]
    fams = {}
    for fam, dsr in promoted.items():
        cid = f"{fam}-1"
        fams[fam] = {"config_id": cid, "params": dict(sr.build_rule(cid).params), "gates": gates,
                     "passa": True, "dsr": dsr}
    d = base / "giri" / f"20261127-12000{number}"
    snap = sr._load(st)
    code = sr.code_fingerprint()[0]
    ident = {"manifest_sha256": se.manifest_sha256(root),
             "data_fingerprint": se.data_fingerprint(snap.data, se.FINGERPRINT_START, "2019-12-31")}
    payload = {"kind": "selezione", "numero_giro": number, "esito": "FAMIGLIE PROMOSSE",
               "prereg_sha256": se._prereg_sha256(), "code_sha256": code, "run_dir": str(d), **ident,
               "settings": sr.settings_to_dict(st), "famiglie": fams, "promosse": sorted(fams)}
    if tamper:
        tamper(payload)
    d.mkdir(parents=True)
    (d / "selezione.json").write_text(json.dumps(payload), encoding="utf-8")
    if registered:
        sr._append_ledger(se.LEDGER_PATH, {
            "kind": "giro_selezione_avviato", "numero_giro": number, "piccolo": False, "run_dir": str(d),
            "code_sha256": ledger_code or code, **ident})
    return d


def _freeze_for_holdout(base: Path, root: Path, st: sr.Settings, ids=("F4-1", "F1-1")) -> Path:
    """finaliste.json legato a codice, impostazioni, manifest e selezione.json (come ``congela``) per
    le impostazioni ``st``, che nei test dell'holdout hanno blocchi corti: ``congela`` non le
    accetterebbe (5.1), qui si congela direttamente con ``freeze_binding``."""
    entries = [{"config_id": c, "family": sr.family_of(c), "params": dict(sr.build_rule(c).params)}
               for c in ids]
    sel_dir = base / "giri" / "selezione-congelata"
    sel_dir.mkdir(parents=True, exist_ok=True)
    (sel_dir / "selezione.json").write_text("{}", encoding="utf-8")
    code, files = sr.code_fingerprint()
    extra = sr.freeze_binding(st, code_sha=code, code_files=files, manifest_sha=se.manifest_sha256(root),
                              selezione_sha=se.sha256_text(sel_dir / "selezione.json"),
                              run_dir=str(sel_dir), numero_giro=1)
    return se.freeze_finalists(entries, sr._load(st).data, extra=extra)


def test_congela_refuses_when_no_family_passed_all_gates(e2e):
    with pytest.raises(sr.OrchestratorError, match="ESITO NULLO"):
        sr.run_congela(e2e["run_dir"])
    assert not Path(se.FINALISTS_PATH).exists()


def test_congela_refuses_without_any_round_and_via_the_cli(tmp_path, capsys):
    with pytest.raises(sr.OrchestratorError, match="nessun giro"):
        sr.run_congela(giri_dir=tmp_path / "vuota")
    rc = sr.main(["congela", "--giri-dir", str(tmp_path / "vuota")])
    assert rc == 2 and "RIFIUTATO" in capsys.readouterr().err


def test_congela_refuses_when_the_promoted_list_disagrees_with_the_gates(tmp_path, synth_root):
    def tamper(p):
        p["famiglie"]["F1"]["gates"][4]["esito"] = "FAIL"  # un cancello fallito ma "promosse" dice F1

    d = _fake_selection(tmp_path, synth_root, promoted={"F1": 0.97}, tamper=tamper)
    with pytest.raises(sr.OrchestratorError, match="ESITO NULLO"):
        sr.run_congela(d)
    d2 = tmp_path / "altro"
    d2 = _fake_selection(d2, synth_root, promoted={"F1": 0.97},
                         tamper=lambda p: p.update(promosse=["F1", "F4"]))
    with pytest.raises(sr.OrchestratorError, match="incoerente"):
        sr.run_congela(d2)
    assert not Path(se.FINALISTS_PATH).exists()


def test_congela_refuses_piccolo_nonconforming_and_stale_code_results(tmp_path, synth_root):
    def piccolo(p):
        p["settings"]["piccolo"] = True

    def boot(p):
        p["settings"]["boot_B"] = 100

    def code(p):
        p["code_sha256"] = "0" * 64

    def tickers(p):  # N3: un giro non --piccolo con un sottoinsieme di strumenti non e' conforme
        p["settings"]["tickers"] = dict(list(p["settings"]["tickers"].items())[:5])

    cases = [(piccolo, "piccolo"), (boot, "bootstrap"), (code, "codice"), (tickers, "strumenti")]
    for k, (fn, msg) in enumerate(cases):
        d = _fake_selection(tmp_path / f"c{k}", synth_root, promoted={"F1": 0.97}, tamper=fn)
        with pytest.raises(sr.OrchestratorError, match=msg):
            sr.run_congela(d)
    assert not Path(se.FINALISTS_PATH).exists()


def test_congela_freezes_the_two_highest_dsr_families_and_never_overwrites(tmp_path, synth_root):
    d = _fake_selection(tmp_path, synth_root, promoted={"F1": 0.97, "F4": 0.99, "F2": 0.96})
    path = sr.run_congela(d)
    assert Path(path) == Path(se.FINALISTS_PATH) and Path(path).is_file()
    info = se.load_finalists()
    assert sorted(info["finalists"]) == ["F1-1", "F4-1"]  # le 2 con il DSR piu' alto
    assert info["finalists"]["F4-1"]["params"] == se._norm_params(sr.build_rule("F4-1").params)
    with pytest.raises(sr.OrchestratorError, match="esiste gia'"):
        sr.run_congela(d)
    assert not Path(se.HOLDOUT_OPENED_PATH).exists()  # congelare non apre l'holdout


def test_congela_binds_finaliste_to_manifest_code_settings_and_the_selection_round(tmp_path, synth_root):
    """N3, N4: finaliste.json congela manifest, codice, impostazioni del giro e selezione.json."""
    d = _fake_selection(tmp_path, synth_root, promoted={"F4": 0.99})
    sr.run_congela(d)
    extra = se.load_finalists()["extra"]
    code, files = sr.code_fingerprint()
    assert extra["manifest_sha256"] == se.manifest_sha256(synth_root)
    assert extra["code_sha256"] == code and extra["code_files"] == files
    assert extra["giro_settings"] == sr.make_settings(snapshot=synth_root).giro_settings()
    assert extra["selezione_sha256"] == se.sha256_text(d / "selezione.json")
    assert extra["numero_giro"] == 1 and Path(extra["run_dir"]) == d


@pytest.mark.parametrize(("field", "msg"), [("manifest_sha256", "manifest"),
                                            ("data_fingerprint", "dati")])
def test_congela_recomputes_manifest_and_data_fingerprint_of_the_round(tmp_path, synth_root, field, msg):
    """N3: selezione.json salva manifest e impronta dei dati e congela li ricalcola sullo snapshot."""
    d = _fake_selection(tmp_path, synth_root, promoted={"F4": 0.99},
                        tamper=lambda p: p.update({field: "0" * 64}))
    with pytest.raises(sr.OrchestratorError, match=msg):
        sr.run_congela(d)
    assert not Path(se.FINALISTS_PATH).exists()


# --------------------------------------------------------------------------------------
# Conteggio dei giri (2.8, audit 15): registro unico e giro registrato all'avvio (N2)
# --------------------------------------------------------------------------------------


def _interrupt(monkeypatch):
    def boom(*args, **kwargs):
        raise KeyboardInterrupt("giro interrotto prima di qualsiasi risultato")

    monkeypatch.setattr(sr, "execute_jobs", boom)


def test_a_round_is_registered_before_any_result_so_an_interrupted_round_counts(
        tmp_path, synth_root, monkeypatch):
    """N2 (E2 a): il giro lascia la riga ``giro_selezione_avviato`` PRIMA di calcolare un risultato."""
    st = settings_for(tmp_path, synth_root, blocks=TINY_BLOCKS)
    _interrupt(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        sr.run_selection(st, processes=1)
    rows = sr.read_ledger(st.ledger)
    assert [r["kind"] for r in rows] == ["giro_selezione_avviato"]  # nessuna riga per simulazione
    r = rows[0]
    assert r["numero_giro"] == 1 and r["piccolo"] is True and r["run_dir"]
    assert r["code_sha256"] == sr.code_fingerprint()[0] and r["prereg_sha256"] == se._prereg_sha256()
    assert r["manifest_sha256"] == se.manifest_sha256(synth_root) and len(r["data_fingerprint"]) == 64
    with pytest.raises(sr.OrchestratorError, match="2.8"):  # il giro dopo NON e' piu' il n. 1
        sr.run_selection(st, processes=1)
    with pytest.raises(KeyboardInterrupt):
        sr.run_selection(st, processes=1, repeat=True)
    assert sorted(sr.registered_rounds(st.ledger, piccolo=True)) == [1, 2]
    assert sr.previous_rounds(st.ledger, "giro_selezione", True) == 2


def test_real_rounds_count_in_the_fixed_ledger_only(tmp_path, synth_root, monkeypatch, capsys):
    """N2 (E2 b): un altro --registro o un'altra cartella dei giri non fa ripartire il conto da 1."""
    st = sr.make_settings(snapshot=synth_root, runs_dir=tmp_path / "giri")  # non --piccolo
    assert Path(st.ledger) == Path(se.LEDGER_PATH)
    other = dataclasses.replace(st, ledger=str(tmp_path / "altro.jsonl"))
    with pytest.raises(sr.OrchestratorError, match="registro fisso"):
        sr.run_selection(other, processes=1)
    rc = sr.main(["addestra-convalida", "--snapshot", str(synth_root), "--giri-dir", str(tmp_path / "g"),
                  "--registro", str(tmp_path / "altro.jsonl")])
    assert rc == 2 and "registro fisso" in capsys.readouterr().err
    assert not (tmp_path / "altro.jsonl").exists() and not (tmp_path / "giri").exists()
    _interrupt(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        sr.run_selection(st, processes=1)
    st2 = dataclasses.replace(st, runs_dir=str(tmp_path / "altra-cartella"))
    with pytest.raises(sr.OrchestratorError, match="2.8"):
        sr.run_selection(st2, processes=1)
    with pytest.raises(KeyboardInterrupt):
        sr.run_selection(st2, processes=1, repeat=True)
    assert sorted(sr.registered_rounds(se.LEDGER_PATH, piccolo=False)) == [1, 2]
    assert not sr.registered_rounds(se.LEDGER_PATH, piccolo=True)  # i giri --piccolo sono un'altra cosa


def test_congela_refuses_a_round_that_is_not_in_the_fixed_ledger(tmp_path, synth_root):
    d = _fake_selection(tmp_path, synth_root, promoted={"F1": 0.97}, registered=False)
    with pytest.raises(sr.OrchestratorError, match="non risulta nel registro"):
        sr.run_congela(d)
    ok = _fake_selection(tmp_path / "x", synth_root, promoted={"F1": 0.97})  # registrato
    copy = tmp_path / "copia" / ok.name  # stessa selezione.json ma in una cartella che il registro non conosce
    copy.mkdir(parents=True)
    (copy / "selezione.json").write_text((ok / "selezione.json").read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(sr.OrchestratorError, match="non risulta nel registro"):
        sr.run_congela(copy)
    assert not Path(se.FINALISTS_PATH).exists()


def test_congela_refuses_when_the_ledger_has_another_code_for_the_round(tmp_path, synth_root):
    d = _fake_selection(tmp_path, synth_root, promoted={"F1": 0.97}, ledger_code="a" * 64)
    with pytest.raises(sr.OrchestratorError, match="codice registrato"):
        sr.run_congela(d)


def test_congela_refuses_a_round_that_is_not_the_last_one(tmp_path, synth_root):
    d = _fake_selection(tmp_path, synth_root, promoted={"F1": 0.97})
    ident = {k: json.loads((d / "selezione.json").read_text(encoding="utf-8"))[k]
             for k in ("code_sha256", "manifest_sha256", "data_fingerprint")}
    sr._append_ledger(se.LEDGER_PATH, {"kind": "giro_selezione_avviato", "numero_giro": 2, "piccolo": False,
                                       "run_dir": str(tmp_path / "giri" / "dopo"), **ident})
    with pytest.raises(sr.OrchestratorError, match="non e' l'ultimo"):
        sr.run_congela(d)
    assert not Path(se.FINALISTS_PATH).exists()


def test_congela_refuses_when_an_earlier_round_had_other_code_or_data(tmp_path, synth_root):
    """N2 (E2 c) e 2.8: N non puo' cambiare. Un giro n. 2 con un codice diverso dal n. 1 non si congela."""
    d = _fake_selection(tmp_path, synth_root, promoted={"F1": 0.97}, number=2)
    ident = {k: json.loads((d / "selezione.json").read_text(encoding="utf-8"))[k]
             for k in ("code_sha256", "manifest_sha256", "data_fingerprint")}
    for field in ident:
        ledger = se.LEDGER_PATH
        ledger.unlink(missing_ok=True)
        sr._append_ledger(ledger, {"kind": "giro_selezione_avviato", "numero_giro": 2, "piccolo": False,
                                   "run_dir": str(d), **ident})
        sr._append_ledger(ledger, {"kind": "giro_selezione", "numero_giro": 1, "piccolo": False,
                                   "run_dir": "x", **{**ident, field: "b" * 64}})
        with pytest.raises(sr.OrchestratorError, match="non contate in N"):
            sr.run_congela(d)
    assert not Path(se.FINALISTS_PATH).exists()


def test_congela_accepts_a_repeat_with_the_same_code_and_data_and_ignores_piccolo_rounds(
        tmp_path, synth_root):
    d = _fake_selection(tmp_path, synth_root, promoted={"F1": 0.97}, number=2)
    ident = {k: json.loads((d / "selezione.json").read_text(encoding="utf-8"))[k]
             for k in ("code_sha256", "manifest_sha256", "data_fingerprint")}
    sr._append_ledger(se.LEDGER_PATH, {"kind": "giro_selezione", "numero_giro": 1, "piccolo": False,
                                       "run_dir": "x", **ident})  # stesso codice e stessi dati: identico
    sr._append_ledger(se.LEDGER_PATH, {"kind": "giro_selezione", "numero_giro": 1, "piccolo": True,
                                       "code_sha256": "c" * 64})  # un giro --piccolo non conta
    assert Path(sr.run_congela(d)) == Path(se.FINALISTS_PATH)
    assert se.load_finalists()["extra"]["numero_giro"] == 2


def test_congela_refuses_a_round_run_with_another_ledger(tmp_path, synth_root):
    d = _fake_selection(tmp_path, synth_root, promoted={"F1": 0.97},
                        tamper=lambda p: p["settings"].update(ledger=str(tmp_path / "altro.jsonl")))
    with pytest.raises(sr.OrchestratorError, match="registro fisso"):
        sr.run_congela(d)


# --------------------------------------------------------------------------------------
# holdout
# --------------------------------------------------------------------------------------


def test_holdout_refuses_without_finalists_and_opens_nothing(tmp_path, synth_root, capsys):
    st = settings_for(tmp_path, synth_root)
    with pytest.raises(se.HoldoutLocked, match="finaliste"):
        sr.run_holdout(st)
    assert not Path(se.HOLDOUT_OPENED_PATH).exists() and not Path(se.FINALISTS_PATH).exists()
    rc = sr.main(["holdout", "--piccolo", "--snapshot", str(synth_root), "--giri-dir",
                  str(tmp_path / "g"), "--registro", str(tmp_path / "r.jsonl")])
    assert rc == 2 and "RIFIUTATO" in capsys.readouterr().err
    assert not Path(se.HOLDOUT_OPENED_PATH).exists()


def _other_snapshot(tmp_path, *, close=False, volume=False):
    """Un altro snapshot coerente con se stesso (CSV e manifest rifatti): prezzi o volumi cambiati."""
    other = build_snapshot(tmp_path / "altro-snapshot")
    df = pd.read_csv(other / "SPY.csv")
    if close:
        df.loc[10, "Close"] *= 1.5
    if volume:
        df["Volume"] *= 2.0
    df.to_csv(other / "SPY.csv", index=False, lineterminator="\n")
    man = json.loads((other / "manifest.json").read_text(encoding="utf-8"))
    man["ticker"]["SPY"]["sha256"] = hashlib.sha256((other / "SPY.csv").read_bytes()).hexdigest()
    (other / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    return other


@pytest.mark.parametrize("what", [{"close": True}, {"volume": True}])
def test_holdout_refuses_another_self_consistent_snapshot(tmp_path, synth_root, what):
    """N3 (E4 a): prezzi o SOLO volumi cambiati con il manifest rifatto: il manifest congelato lo vede."""
    st = settings_for(tmp_path, synth_root)
    _freeze_for_holdout(tmp_path, synth_root, st)
    other = _other_snapshot(tmp_path, **what)
    with pytest.raises(se.HoldoutLocked, match="manifest"):
        sr.run_holdout(dataclasses.replace(st, snapshot=str(other)))
    assert not Path(se.HOLDOUT_OPENED_PATH).exists()


def test_holdout_refuses_finaliste_not_bound_to_a_round(tmp_path, synth_root):
    """N4: un finaliste.json senza codice, impostazioni e manifest del giro non apre l'holdout."""
    st = settings_for(tmp_path, synth_root)
    entries = [{"config_id": "F4-1", "family": "F4", "params": dict(sr.build_rule("F4-1").params)}]
    se.freeze_finalists(entries, sr._load(st).data)
    with pytest.raises(se.HoldoutLocked, match="non e' legato"):
        sr.run_holdout(st)
    assert not Path(se.HOLDOUT_OPENED_PATH).exists()


def test_holdout_refuses_code_changed_after_the_freeze(tmp_path, synth_root, monkeypatch):
    """N4 (E4 b): il codice dopo ``congela`` deve essere quello congelato."""
    st = settings_for(tmp_path, synth_root)
    _freeze_for_holdout(tmp_path, synth_root, st)
    real = sr.code_fingerprint()
    monkeypatch.setattr(sr, "code_fingerprint",
                        lambda: ("c" * 64, {**real[1], "swing_run": "c" * 64}))  # un file e' cambiato
    with pytest.raises(se.HoldoutLocked, match="codice swing e' cambiato.*swing_run"):
        sr.run_holdout(st)
    assert not Path(se.HOLDOUT_OPENED_PATH).exists()
    assert not (Path(st.runs_dir)).exists() or not list(Path(st.runs_dir).glob("holdout-*"))


@pytest.mark.parametrize("change", [
    {"boot_B": 7}, {"sel_min_trades": 99}, {"blocks": {**SHORT_BLOCKS, "holdout": ("2020-01-02", "2021-06-30")}},
    {"tickers": dict(list(sr.piccolo_universe().items())[:9])},
])
def test_holdout_refuses_settings_different_from_the_frozen_round(tmp_path, synth_root, change):
    """N4: blocchi (holdout compreso), soglie e strumenti sono quelli del giro congelato."""
    st = settings_for(tmp_path, synth_root)
    _freeze_for_holdout(tmp_path, synth_root, st)
    with pytest.raises(se.HoldoutLocked, match="impostazioni"):
        sr.run_holdout(dataclasses.replace(st, **change))
    assert not Path(se.HOLDOUT_OPENED_PATH).exists()


def test_holdout_refuses_a_selection_file_that_was_edited(tmp_path, synth_root):
    st = settings_for(tmp_path, synth_root)
    _freeze_for_holdout(tmp_path, synth_root, st)
    sel = tmp_path / "giri" / "selezione-congelata" / "selezione.json"
    sel.write_text('{"modificato": true}', encoding="utf-8")
    with pytest.raises(se.HoldoutLocked, match="selezione.json"):
        sr.run_holdout(st)
    assert not Path(se.HOLDOUT_OPENED_PATH).exists()


def test_holdout_opens_once_evaluates_h1_h7_and_a_second_opening_is_refused(
        tmp_path, synth_root, monkeypatch, e2e):
    st = settings_for(tmp_path, synth_root)
    _freeze_for_holdout(tmp_path, synth_root, st)
    spy = Spy(monkeypatch)
    out = sr.run_holdout(st)
    assert Path(se.HOLDOUT_OPENED_PATH).is_file()
    assert sorted(out["finaliste"]) == ["F1-1", "F4-1"]
    for h in out["finaliste"].values():
        assert [c["id"] for c in h["criteri"]] == [f"H{i}" for i in range(1, 8)]
        assert all({"valore", "soglia", "esito"} <= set(c) for c in h["criteri"])
        assert h["esito"] in ("PROMOSSA A DEMO", "SCARTATA NELL'HOLDOUT")
        assert h["passa"] == all(c["esito"] == "PASS" for c in h["criteri"])
    sims = [s for s in spy.sim if s["unlocked"]]
    assert sims and all(pd.Timestamp(s["end"]) >= se.HOLDOUT_START for s in sims)
    trades = pd.read_csv(next(Path(out["run_dir"]).glob("trades_F4-1_holdout_base_P200_o0.csv")))
    assert pd.to_datetime(trades["entry_date"]).min() >= se.HOLDOUT_START
    assert (Path(out["run_dir"]) / "holdout.json").is_file()
    rows = sr.read_ledger(st.ledger)
    assert [r["kind"] for r in rows if r.get("kind") == "giro_holdout"] == ["giro_holdout"]
    with pytest.raises(se.HoldoutAlreadyOpened):  # il motore rifiuta la seconda apertura
        sr.run_holdout(st)
    sel = json.loads((e2e["run_dir"] / "selezione.json").read_text(encoding="utf-8"))
    hold = json.loads((Path(out["run_dir"]) / "holdout.json").read_text(encoding="utf-8"))
    text = sr.render_report(sel, hold)
    assert "## Holdout" in text and "| H1 |" in text and "| H7 |" in text
    # snapshot senza UCITS: la prova su G4 e' dichiarata non eseguita, mai omessa in silenzio
    assert all(h["g4"]["applicabile"] is False for h in out["finaliste"].values())
    assert "Prova su G4 di F4-1: non eseguita" in text


# --------------------------------------------------------------------------------------
# Prova di trasferibilita' su G4 (5.4, N5): informativa, nello stesso giro dell'holdout
# --------------------------------------------------------------------------------------

G4_NAMES = ("CSPX.L", "EXS1.DE", "IWDA.AS")


def _snapshot_with_g4(root: Path) -> Path:
    build_snapshot(root)
    idx = pd.bdate_range("2005-01-03", "2021-12-31")
    man = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    (root / "ucits").mkdir()
    for k, name in enumerate(G4_NAMES):
        _write_csv(_ohlcv(np.random.default_rng(5000 + k), idx, 0.0004), root / "ucits" / f"{name}.csv")
        man["ticker"][name] = {"sha256": hashlib.sha256((root / "ucits" / f"{name}.csv").read_bytes()).hexdigest()}
    (root / "manifest.json").write_text(json.dumps(man), encoding="utf-8")
    return root


def test_g4_transfer_runs_in_the_single_holdout_round_and_never_decides(tmp_path, monkeypatch):
    root = _snapshot_with_g4(tmp_path / "snap-g4")
    st0 = settings_for(tmp_path, root)
    st = dataclasses.replace(st0, tickers={**st0.tickers, **dict.fromkeys(G4_NAMES, "G4")})
    _freeze_for_holdout(tmp_path, root, st, ids=("F4-1", "F1-1"))  # F4-1 su ETF, F1-1 su azioni
    spy = Spy(monkeypatch)
    out = sr.run_holdout(st)
    assert json.loads(Path(se.HOLDOUT_OPENED_PATH).read_text(encoding="utf-8"))["config_ids"] == ["F1-1", "F4-1"]
    # F1-1 e' sulle azioni (U_S): 5.4 dice solo regole su ETF
    f1, f4 = out["finaliste"]["F1-1"]["g4"], out["finaliste"]["F4-1"]["g4"]
    assert f1["applicabile"] is False and "azioni" in f1["motivo"]
    assert f4["applicabile"] is True and "holdout_errore" not in f4
    for blk in ("convalida", "holdout"):
        assert {"n_trades", "sharpe", "return_annual", "spy_sharpe", "c2_sharpe"} <= set(f4[blk])
    run_dir = Path(out["run_dir"])
    for blk, lo, hi in (("convalida", "2007-01-02", "2007-12-31"), ("holdout", "2020-01-02", "2021-12-31")):
        t = pd.read_csv(run_dir / f"trades_F4-1+G4_{blk}_base_P200_o0.csv")
        assert len(t) > 0 and set(t["ticker"]) <= set(G4_NAMES) and set(t["group"]) == {"G4"}
        assert pd.to_datetime(t["entry_date"]).between(lo, hi).all()
    # costi UCITS (spread per strumento, tabella 4.3) e calendario/benchmark CSPX.L
    g4_sims = [s for s in spy.sim if s["tickers"] <= set(G4_NAMES)]
    assert g4_sims and all(s["unlocked"] == (s["end"] >= "2020-01-02") for s in g4_sims)
    assert [c for c in spy.c2 if c["name"] == "G4"]  # C2 sull'universo G4
    # la prova e' informativa: i criteri H1-H7 e l'esito non la leggono
    for h in out["finaliste"].values():
        assert h["passa"] == all(c["esito"] == "PASS" for c in h["criteri"])
        assert [c["id"] for c in h["criteri"]] == [f"H{i}" for i in range(1, 8)]
    # un solo giro dell'holdout: un solo record di apertura e una sola riga nel registro
    assert [r["kind"] for r in sr.read_ledger(st.ledger) if r.get("kind") == "giro_holdout"] == ["giro_holdout"]
    sel = {"numero_giro": 1, "esito": "x", "n_prove": 40, "prereg_sha256": "p", "code_sha256": "c",
           "data": "d", "taglio": "t", "configs": {}, "selezione": {}, "famiglie": {}, "promosse": [],
           "statistiche": {"N": 40, "N_sensibilita": 54, "B": 1, "L": 1.0, "crit_maxt": 1.0, "p_spa": 1.0,
                           "L_sensibilita": 60.0, "crit_maxt_L60": 1.0, "p_spa_L60": 1.0}}
    text = sr.render_report(sel, json.loads((run_dir / "holdout.json").read_text(encoding="utf-8")))
    assert "Prova su G4 di F4-1 (5.4, informativa, non decide)" in text and "convalida 2015-2019" in text


def test_g4_job_refuses_f5_and_the_applicability_follows_5_4():
    assert sr.g4_applicable("F4-1")[0] and sr.g4_applicable("F2-1")[0] and sr.g4_applicable("F3-1")[0]
    assert sr.g4_applicable("F1-2")[0]  # F1 su U_E
    for cid in ("F1-1", "F5-1"):  # F1 su U_S e F5: azioni
        ok, why = sr.g4_applicable(cid)
        assert not ok and "azioni" in why
    with pytest.raises(sr.OrchestratorError, match="F5"):
        sr.build_rule("F5-1", universe=se.UNIVERSES["G4"])
    for cid in ("F1-2", "F2-1", "F3-1", "F4-1"):  # l'universo G4 non cambia i parametri congelati
        rule = sr.build_rule(cid, universe=se.UNIVERSES["G4"])
        assert rule.universe == se.UNIVERSES["G4"]
        assert se._norm_params(rule.params) == se._norm_params(sr.build_rule(cid).params)


# --------------------------------------------------------------------------------------
# Riga di comando e cartelle
# --------------------------------------------------------------------------------------


def test_cli_report_and_congela_work_on_disk_results_and_addestra_passes_its_options(
        e2e, synth_root, tmp_path, monkeypatch, capsys):
    giri = str(e2e["base"] / "giri")
    base = ["--piccolo", "--snapshot", str(synth_root), "--giri-dir", giri,
            "--registro", str(tmp_path / "r.jsonl")]
    assert sr.main(["report", *base]) == 0
    assert "Report del giro di selezione n. 1" in capsys.readouterr().out
    assert sr.main(["congela", *base]) == 2  # giro --piccolo, ESITO NULLO: nulla da congelare
    assert "RIFIUTATO" in capsys.readouterr().err and not Path(se.FINALISTS_PATH).exists()

    seen = {}

    def fake_run(st, *, processes, repeat, now=None):
        seen.update(st=st, processes=processes, repeat=repeat)
        return {"esito": "ESITO NULLO", "numero_giro": 1, "run_dir": "x"}

    monkeypatch.setattr(sr, "run_selection", fake_run)
    assert sr.main(["addestra-convalida", *base, "--processi", "3", "--giro-ripetuto",
                    "--sensibilita-tutte"]) == 0
    st = seen["st"]
    assert seen["processes"] == 3 and seen["repeat"] is True and st.sensibilita_tutte is True
    assert st.piccolo is True and set(st.tickers) == set(sr.PICCOLO_TICKERS) and st.n_trials == 40
    assert st.blocks == dict(se.BLOCKS)  # da riga di comando le date sono quelle del prereg
    assert sr.main(["addestra-convalida", *base]) == 0 and seen["processes"] == 4  # default 4


def test_code_fingerprint_covers_the_swing_sources_and_walkforward():
    total, files = sr.code_fingerprint()
    assert len(total) == 64 and "swing_run" in files
    assert set(files) == {*sr._CODE_FILES, *sr._EXTRA_CODE_FILES} and "walkforward" in files


def _copy_sources(dest: Path, eol: str) -> Path:
    """Copia i sorgenti del codice (con la stessa struttura di cartelle) con i terminatori ``eol``."""
    here = Path(sr.__file__).resolve().parent
    for name, src in [*((n, here / f"{n}.py") for n in sr._CODE_FILES),
                      *((n, here.parent / rel) for n, rel in sr._EXTRA_CODE_FILES.items())]:
        target = dest / (src.relative_to(here.parent))
        target.parent.mkdir(parents=True, exist_ok=True)
        text = se.normalize_eol(src.read_bytes()).decode("utf-8")
        target.write_bytes(text.replace(chr(10), eol).encode("utf-8"))
        assert name
    return dest / "research" / "swing_run.py"


def test_code_fingerprint_ignores_line_endings_but_not_content(tmp_path, monkeypatch):
    """N10: stessa fonte con LF o CRLF (Windows, core.autocrlf) = stesso hash; un carattere cambiato no."""
    lf = _copy_sources(tmp_path / "lf", chr(10))
    crlf = _copy_sources(tmp_path / "crlf", chr(13) + chr(10))
    crlf_bytes = (chr(13) + chr(10)).encode()
    assert crlf_bytes not in lf.read_bytes() and crlf_bytes in crlf.read_bytes()
    monkeypatch.setattr(sr, "__file__", str(lf))
    a = sr.code_fingerprint()
    monkeypatch.setattr(sr, "__file__", str(crlf))
    b = sr.code_fingerprint()
    assert a == b  # stesso totale e stessi hash per file
    edited = tmp_path / "lf" / "research" / "swing_engine.py"
    edited.write_bytes(edited.read_bytes() + b"# x" + chr(10).encode())
    monkeypatch.setattr(sr, "__file__", str(lf))
    c = sr.code_fingerprint()
    assert c[0] != a[0] and c[1]["swing_engine"] != a[1]["swing_engine"]
    assert {k: v for k, v in c[1].items() if k != "swing_engine"} == {
        k: v for k, v in a[1].items() if k != "swing_engine"}


def test_code_fingerprint_of_the_real_sources_is_the_normalized_one():
    total, files = sr.code_fingerprint()
    here = Path(sr.__file__).resolve().parent
    raw = (here / "swing_engine.py").read_bytes()
    assert files["swing_engine"] == hashlib.sha256(raw.replace(chr(13).encode() + chr(10).encode(),
                                                                chr(10).encode())).hexdigest()
    assert total == sr.code_fingerprint()[0]


def test_the_module_does_not_import_the_broker_and_uses_no_llm():
    tree = ast.parse(Path(sr.__file__).read_text(encoding="utf-8"))
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            mods.add(node.module or "")
    assert not any("broker" in m or m.startswith("tradingagents") for m in mods), mods
    assert not any(m.split(".")[0] in ("langchain", "anthropic", "openai", "requests", "urllib")
                   for m in mods), mods


def test_zz_the_tests_left_the_real_finalists_and_holdout_files_alone():
    assert (REAL_FINALISTS.exists(), REAL_OPENED.exists()) == REAL_BEFORE
