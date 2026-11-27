"""Test dello script di giro della fase 3-4 della ricerca "bot 2" (research/bot2_run.py).

Protocollo `docs/PREREG_BOT2.md` v1.1, sezioni 8 (esiti), 9 (arresto), 10 (holdout), 12 (G1), 13.
Solo dati SINTETICI e corti: nessuna rete, nessun broker, nessun LLM. Non si legge mai l'istantanea
reale ne' dati dopo il 2019-12-31; nessun test esegue il giro sui dati veri. Il caricatore
dell'istantanea e' sostituito da una spia che restituisce la tabella sintetica.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

_ROOT = Path(__file__).resolve().parents[1]
_PATH = _ROOT / "research" / "bot2_run.py"
_SPEC = importlib.util.spec_from_file_location("bot2_run", _PATH)
run = importlib.util.module_from_spec(_SPEC)
sys.modules["bot2_run"] = run
_SPEC.loader.exec_module(run)
core = run.core

FROZEN_PROTOCOL_SHA = "62e75a50fb57b029d8a4b8b460b47542f908dc6bd9b697fc5195851d3afc950f"
SMALL = run.Window(train_end="2002-12-31", valid_start="2003-01-02", valid_end="2004-12-31",
                   first_year=2003, last_year=2004)
ALL_TRUE = dict.fromkeys(run.CRITERIA, True)


# --------------------------------------------------------------------------- aiuti


def make_raw(end="2004-12-31", seed=5, sigma=0.002) -> pd.DataFrame:
    """US/INTL/BOND sintetici (rialzi e ribassi alternati) e IRX costante, dal 1996-04-29."""
    idx = pd.bdate_range("1996-04-29", end)
    n = len(idx)
    rng = np.random.default_rng(seed)

    def walk(drift, sig):
        d = np.where((np.arange(n) // 260) % 2 == 0, drift, -drift)
        return 100.0 * np.cumprod(1.0 + rng.normal(d, sig, n))

    return pd.DataFrame({"US": walk(0.0006, sigma), "INTL": walk(0.0005, sigma * 1.2),
                         "BOND": walk(0.0001, sigma * 0.3), "IRX": 3.0}, index=idx)


def verified(raw: pd.DataFrame, holdout=False) -> core.Data:
    """Come ``load_snapshot`` dopo la verifica dell'hash: dati tagliati e marcati con l'hash vero."""
    return core.build_data(raw, holdout=holdout, snapshot_sha256=core.SNAPSHOT_SHA256)


def crit(**off) -> dict:
    return {**ALL_TRUE, **dict.fromkeys(off, False)}


def fam(eligible=True, promotable=True, dsr=0.97, gross=1.0, outcome="candidata non promossa"):
    return {"eligible": eligible, "promotable": promotable, "dsr": dsr, "gross_exposure": gross,
            "outcome": outcome, "missing": [], "ruin": False}


class Spy:
    """Registra le chiamate al caricatore e ne restituisce i dati sintetici."""

    def __init__(self, raw):
        self.calls, self.raw = [], raw

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return verified(self.raw)


# --------------------------------------------------------------------------- griglia e verifiche iniziali (test 15, 4)


def test_grid_is_the_34_configurations_of_the_protocol():
    assert {f: len(i) for f, i in run.GROUPS.items()} == {"A": 9, "B": 8, "D": 8, "E": 8, "H": 1}
    assert len(run.ALL_IDS) == 34 and len(set(run.ALL_IDS)) == 34
    assert set(run.ALL_IDS) == {f"A{i}" for i in range(1, 10)} | {f"B{i}" for i in range(1, 9)} \
        | {f"D{i}" for i in range(1, 9)} | {f"E{i}" for i in range(1, 9)} | {"H1"}


def test_28_new_and_50_old_trials_make_n_78():
    assert len(run.NEW_IDS) == 28
    assert set(run.IDENTICAL_2711) == {"A1", "A4", "A7", "E1", "E4", "H1"}
    assert not set(run.NEW_IDS) & set(run.IDENTICAL_2711)
    n_old = sum(len(s["grid"]) for s in core.rs.FAMILIES.values()) + len(run.ENSEMBLE_PAIRS)
    assert n_old == 50 and len(run.NEW_IDS) + n_old == core.N_TRIALS == 78
    assert run.ENSEMBLE_PAIRS == (("risk_parity", "sma_cross"), ("risk_parity", "tsmom"),
                                  ("sma_cross", "tsmom"), ("gem", "bollinger"))
    run.check_grid_against_protocol()


def test_daily_rules_are_exactly_the_ones_that_ignore_the_decision_day():
    assert set(run.DAILY_IDS) == {"A1", "A2", "A3", "A4", "A5", "A6", "B1", "B3", "B5", "B7", "H1"}


def test_grid_check_fails_if_the_code_grid_differs(monkeypatch):
    monkeypatch.setattr(run, "IDENTICAL_2711", ("A1",))
    monkeypatch.setattr(run, "NEW_IDS", tuple(i for i in run.ALL_IDS if i != "A1"))
    with pytest.raises(run.ProtocolMismatch):
        run.check_grid_against_protocol()


def test_the_frozen_protocol_file_has_the_frozen_hash():
    assert core.protocol_sha256() == FROZEN_PROTOCOL_SHA == run.EXPECTED_PROTOCOL_SHA256


def test_a_changed_protocol_is_refused(tmp_path):
    other = tmp_path / "PREREG_BOT2.md"
    other.write_text("protocollo modificato", encoding="utf-8")
    with pytest.raises(run.ProtocolMismatch, match="hash del protocollo"):
        run.check_inputs(verified(make_raw("1999-12-31")), other)


def test_data_not_from_the_verified_snapshot_is_refused():
    data = core.build_data(make_raw("1999-12-31"), snapshot_sha256="0" * 64)
    with pytest.raises(core.SnapshotHashError):
        run.check_inputs(data)


# --------------------------------------------------------------------------- esiti (sezione 8)


@pytest.mark.parametrize("crit_in, ruin, outcome, eligible, missing", [
    (ALL_TRUE, False, "candidata non promossa", True, []),                    # idonea a finalista
    (crit(P1b=0), False, "scartata", False, ["P1b"]),
    (crit(P1b=0, P2=0, P3=0, P4=0, P5=0, P6=0, P1a=0), False, "scartata", False,
     ["P1a", "P1b", "P2", "P3", "P4", "P5", "P6"]),
    (ALL_TRUE, True, "scartata", False, []),                                  # rovina anche con tutto vero
    (crit(P1a=0), False, "candidata non promossa", False, ["P1a"]),
    (crit(P2=0), False, "candidata non promossa", False, ["P2"]),
    (crit(P3=0), False, "candidata non promossa", False, ["P3"]),
    (crit(P4=0), False, "candidata non promossa", False, ["P4"]),
    (crit(P5=0), False, "candidata non promossa", False, ["P5"]),
    (crit(P6=0), False, "candidata non promossa", False, ["P6"]),
    (crit(P2=0, P5=0), False, "candidata non promossa", False, ["P2", "P5"]),
], ids=["tutto-vero", "P1b-no", "tutto-no", "rovina", "P1a-no", "P2-no", "P3-no", "P4-no",
        "P5-no", "P6-no", "P2-P5-no"])
def test_outcome_table_of_section_8(crit_in, ruin, outcome, eligible, missing):
    got = run.assess(crit_in, ruin)
    assert (got["outcome"], got["eligible"], got["missing"]) == (outcome, eligible, missing)


def test_final_outcome_names_are_the_ones_of_the_protocol():
    assert (run.SCARTATA, run.CANDIDATA, run.FINALISTA) == (
        "scartata", "candidata non promossa", "finalista")


def test_finalists_are_at_most_two_ranked_by_dsr_then_lowest_gross_exposure():
    fams = {"A": fam(dsr=0.99, gross=1.5), "B": fam(dsr=0.97, gross=0.5),
            "D": fam(dsr=0.99, gross=1.2), "E": fam(eligible=False, outcome="scartata"),
            "H": fam(eligible=False, promotable=False, outcome="scartata")}
    out = run.finalize(fams, True, True)
    assert out["finalists"] == ["D", "A"]                      # parita' di DSR: esposizione piu' bassa
    assert out["outcomes"]["D"]["outcome"] == run.FINALISTA
    assert out["outcomes"]["B"]["outcome"] == run.CANDIDATA    # idonea ma terza
    assert "oltre le 2 finaliste" in out["outcomes"]["B"]["note"]
    assert out["outcomes"]["E"]["outcome"] == run.SCARTATA
    assert out["stop"]["stop"] is False


def test_a_single_eligible_family_is_the_only_finalist():
    out = run.finalize({"A": fam(eligible=False), "D": fam(dsr=0.96)}, True, True)
    assert out["finalists"] == ["D"] and out["stop"]["stop"] is False


def test_the_negative_control_is_never_a_finalist():
    out = run.finalize({"A": fam(eligible=False), "H": fam(promotable=False, dsr=0.99)}, True, True)
    assert out["finalists"] == []
    assert out["outcomes"]["H"]["outcome"] == run.CANDIDATA
    assert "controllo negativo" in out["outcomes"]["H"]["note"]
    assert out["stop"]["rule"] == "9.1"


# --------------------------------------------------------------------------- regola di arresto (sezione 9)


def test_stop_rule_9_1_when_no_family_satisfies_p1_to_p6():
    out = run.finalize({"A": fam(eligible=False), "B": fam(eligible=False, outcome="scartata")},
                       True, True)
    assert out["finalists"] == []
    assert out["stop"] == run.stop_rule([], True, True, False)
    assert out["stop"]["stop"] and out["stop"]["rule"] == "9.1" and out["stop"]["holdout"] == "non aprire"
    assert "RESEARCH_<data>_bot2.md" in out["stop"]["reason"]


def test_stop_rule_9_2_when_g2_fails_and_nothing_is_promoted():
    out = run.finalize({"A": fam(dsr=0.99), "H": fam(promotable=False, dsr=0.97)}, True, False)
    assert out["finalists"] == []
    assert out["stop"]["stop"] and out["stop"]["rule"] == "9.2"
    assert out["outcomes"]["A"]["outcome"] == run.CANDIDATA
    assert "G1 o G2 falliti" in out["outcomes"]["A"]["note"]


def test_stop_rule_9_2_when_g1_fails_even_with_eligible_families():
    out = run.finalize({"A": fam(dsr=0.99)}, False, True)
    assert out["finalists"] == [] and out["stop"]["rule"] == "9.2"
    assert out["stop"]["holdout"] == "non aprire"


def test_stop_rule_does_not_fire_with_a_finalist():
    got = run.stop_rule(["A"], True, True, True)
    assert got["stop"] is False and got["rule"] is None


# --------------------------------------------------------------------------- configurazione congelata (sezione 5.4)


def _market():
    idx = pd.bdate_range("1998-01-02", periods=400)
    rng = np.random.default_rng(3)
    px = pd.DataFrame({"US": 100 * np.cumprod(1 + rng.normal(0.0004, 0.01, 400)),
                       "INTL": 100.0, "BOND": 100.0, "IRX": 3.0}, index=idx)
    px["TBILL"] = core.tbill_index(px["IRX"])
    return core.market_of(px)


def test_freeze_config_picks_best_delta_b_and_lowest_natural_id_on_ties():
    mk = _market()
    r_us = mk.r["US"].iloc[1:]
    runs = {"X1": SimpleNamespace(returns=r_us), "X2": SimpleNamespace(returns=r_us + 0.0005),
            "X10": SimpleNamespace(returns=r_us + 0.0005)}
    best, scores = run.freeze_config(("X10", "X1", "X2"), runs, mk, core.Scenario(), "1999-06-30")
    assert best == "X2"                                        # X2 e X10 pari: ID piu' basso (X2 < X10)
    assert scores["X2"] == pytest.approx(scores["X10"]) and scores["X2"] > scores["X1"]


def test_freeze_config_all_equal_goes_to_the_first_id():
    mk = _market()
    r_us = mk.r["US"].iloc[1:]
    runs = {i: SimpleNamespace(returns=r_us) for i in ("B2", "B10", "B1")}
    best, _ = run.freeze_config(("B2", "B10", "B1"), runs, mk, core.Scenario(), "1999-06-30")
    assert best == "B1"


# --------------------------------------------------------------------------- G1 (sezione 8, test 10)


def _failing_controls():
    bad = {"k": 1.5, "d_cagr_a_pt": 3.0, "d_cagr_b_pt": 2.0, "pass": False}
    return {"CC1": dict(bad), "CC2": {**bad, "pass": True}, "CC3": {**bad, "pass": True},
            "G1": False, "thresholds": {}}


def _forbid(*_a, **_k):
    raise AssertionError("una metrica di strategia e' stata calcolata prima che G1 fosse verde")


def test_failed_g1_stops_before_any_strategy_is_simulated(monkeypatch):
    monkeypatch.setattr(core, "check_construction_controls", lambda *a, **k: _failing_controls())
    for name in ("run_grid", "run_trials_2711", "trials_active", "evaluate_family", "config_report"):
        monkeypatch.setattr(run, name, _forbid)
    logs: list[str] = []
    with pytest.raises(run.G1Failed, match="CC1: k=1.5000") as exc:
        run.run_phase34(verified(make_raw("1999-12-31")), SMALL, log=logs.append)
    assert exc.value.controls["G1"] is False
    assert not any("famiglia" in line or "2711" in line.split("]", 1)[-1] for line in logs)


def test_main_returns_error_and_writes_nothing_when_g1_fails(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(core, "load_snapshot", Spy(make_raw("1999-12-31")))
    monkeypatch.setattr(core, "check_construction_controls", lambda *a, **k: _failing_controls())
    monkeypatch.setattr(run, "run_grid", _forbid)
    code = run.main(["--md", str(tmp_path / "t.md"), "--json", str(tmp_path / "n.json")], window=SMALL)
    assert code == 2
    assert list(tmp_path.iterdir()) == []
    assert "G1 fallita" in capsys.readouterr().err


# --------------------------------------------------------------------------- holdout (sezione 10, test 13)


def test_script_has_no_holdout_argument_and_no_holdout_call_or_broker_import():
    src = _PATH.read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not any("broker" in (m or "") or "tradingagents" in (m or "") for m in imported)
    assert "holdout=True" not in src and "write_holdout_marker" not in src
    assert "FINALISTE_NAME" not in src and "check_holdout_access" not in src
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "attr", "") == "load_snapshot"]
    assert len(calls) == 1 and not any(k.arg == "holdout" for k in calls[0].keywords)
    with pytest.raises(SystemExit):
        run.main(["--md", "a.md", "--json", "b.json", "--holdout"])


def test_data_with_dates_after_2019_12_31_is_refused():
    raw = make_raw("2021-06-30")
    with pytest.raises(core.HoldoutRefused):
        verified(raw, holdout=True)                            # the core refuses to build it without authorisation
    granted = core.build_data(raw, holdout=True, snapshot_sha256=core.SNAPSHOT_SHA256,
                              _grant=core._HOLDOUT_GRANT)      # what the loader would hand out after the checks
    with pytest.raises(core.HoldoutRefused):
        run.check_inputs(granted)                              # this script refuses it anyway


def test_main_uses_the_base_loader_and_never_touches_the_holdout_files(monkeypatch, tmp_path):
    spy = Spy(make_raw())
    monkeypatch.setattr(core, "load_snapshot", spy)
    monkeypatch.setattr(core, "check_holdout_access", _forbid)
    monkeypatch.setattr(core, "write_holdout_marker", _forbid)
    code = run.main(["--md", str(tmp_path / "t.md"), "--json", str(tmp_path / "n.json")], window=SMALL)
    assert code == 0
    assert len(spy.calls) == 1
    (args, kwargs), = spy.calls
    assert not args and kwargs.get("holdout", False) is False
    assert sorted(p.name for p in tmp_path.iterdir()) == ["n.json", "t.md"]    # niente bot2_finaliste.json


# --------------------------------------------------------------------------- giro completo su dati sintetici corti


@pytest.fixture(scope="module")
def phase():
    """Un solo giro su ~8 anni di dati sintetici (finestra di convalida 2003-2004)."""
    data = verified(make_raw())
    logs: list[str] = []
    result = run.run_phase34(data, SMALL, log=logs.append)
    return SimpleNamespace(data=data, result=result, logs=logs)


def test_all_34_configs_5_families_and_78_trials_are_reported(phase):
    r = phase.result
    assert list(r["fase3"]["configs"]) == list(run.ALL_IDS)
    assert list(r["fase4"]["families"]) == ["A", "B", "D", "E", "H"]
    assert r["meta"]["counts"] == {"configs": 34, "new": 28, "trials_2711": 50,
                                   "trials_total": 78, "n_trials": 78}
    ids = r["meta"]["trial_ids"]
    assert len(ids) == len(set(ids)) == 78
    assert ids[:28] == [f"bot2:{i}" for i in run.NEW_IDS]
    assert sum(i.startswith("2711:ens:") for i in ids) == 4 and "2711:ens:gem+bollinger" in ids
    assert sum(i.startswith("2711:") and ":ens:" not in i for i in ids) == 46


def test_every_family_reports_section_13_and_all_criteria(phase):
    for fam_id, fr in phase.result["fase4"]["families"].items():
        assert set(fr["criteria"]) == set(run.CRITERIA)
        assert fr["dsr"]["n_trials"] == 78 and 10 <= fr["dsr"]["n_eff"] <= 78
        assert np.isfinite(fr["dsr"]["dsr_n78_info"])
        assert sorted(fr["walk_forward"]["picks"]) == [2003, 2004]
        assert set(fr["robustness"]["decision_days"]) == {"3", "7", "11", "15"}
        assert fr["robustness"]["stress"]["P1b"] in (True, False)
        assert len(fr["p5"]["blocks"]) == 7
        v = fr["walk_forward"]["valid"]
        for key in ("cagr", "vol", "sharpe", "d_cagr_a_pt", "d_cagr_b_pt", "k", "max_dd",
                    "underwater_months", "worst_month", "worst_day", "gross_exposure",
                    "executions_py", "fees_py", "financing_py"):
            assert key in v, (fam_id, key)
    for cid, cr in phase.result["fase3"]["configs"].items():
        for win in ("train", "valid", "full"):
            assert {"cagr", "d_cagr_a_pt", "d_cagr_b_pt", "k", "max_dd", "gross_exposure",
                    "executions_py", "fees_py", "financing_py"} <= set(cr[win]), (cid, win)
        assert cr["ruined"] is False


def test_outcomes_follow_the_section_8_table_from_the_stored_criteria(phase):
    f4 = phase.result["fase4"]
    for fr in f4["families"].values():
        expect = run.assess(fr["criteria"], fr["ruin"]["any"])
        assert fr["eligible"] == expect["eligible"] and fr["missing"] == expect["missing"]
        if not fr["criteria"]["P1b"]:
            assert fr["outcome"] == run.SCARTATA
        elif not fr["eligible"]:
            assert fr["outcome"] == run.CANDIDATA
        assert fr["outcome"] in (run.SCARTATA, run.CANDIDATA, run.FINALISTA)
    assert "H" not in [f["family"] for f in f4["finalists"]]
    assert len(f4["finalists"]) <= 2
    assert f4["stop"]["stop"] == (not f4["finalists"])
    assert f4["G2"] == (f4["families"]["H"]["dsr"]["dsr"] < 0.95)


def test_p4_needs_p1b_in_the_base_and_in_all_four_decision_day_variants(phase):
    for fr in phase.result["fase4"]["families"].values():
        variants = [v["P1b"] for v in fr["robustness"]["decision_days"].values()]
        assert fr["criteria"]["P4"] == (fr["criteria"]["P1b"] and all(variants))
        s = fr["robustness"]["stress"]
        p3 = s["p3"]                                           # two readings, the stricter one decides
        assert p3["rescelta"]["beats"] == (s["P1a"] and s["P1b"])
        assert p3["congelata_base"]["beats"] == (p3["congelata_base"]["p1a_stress"]["beats"] and s["P1b"])
        assert fr["criteria"]["P3"] == p3["P3"] == (p3["rescelta"]["beats"] and p3["congelata_base"]["beats"])
        assert p3["congelata_base"]["frozen"] == fr["frozen"]["id"]


def _fam_eval(frozen, p1a_beats, p1b_beats):
    return SimpleNamespace(frozen=frozen, p1a={"beats": p1a_beats}, p1b={"beats": p1b_beats})


def _stress_runs():
    r_us = _market().r["US"].iloc[1:]
    return {"WIN": SimpleNamespace(returns=r_us + 0.0005),       # beats (a) and (b) with stress costs
            "LOSE": SimpleNamespace(returns=r_us - 0.0005)}


@pytest.mark.parametrize("base_frozen, stress_frozen, p1b_stress, rescelta, congelata, p3", [
    ("LOSE", "WIN", True, True, False, False),     # another config, chosen by the stress, hides that the real one loses
    ("WIN", "LOSE", True, False, True, False),
    ("WIN", "WIN", True, True, True, True),
    ("WIN", "WIN", False, False, False, False),    # the walk-forward itself fails P1b under stress
    ("LOSE", "LOSE", True, False, False, False),
], ids=["rescelta-ok-base-no", "base-ok-rescelta-no", "both-ok", "p1b-stress-no", "both-no"])
def test_p3_needs_both_readings_the_refrozen_config_and_the_one_frozen_in_the_base(
        base_frozen, stress_frozen, p1b_stress, rescelta, congelata, p3):
    mk, sc_s = _market(), core.Scenario("M1", True)
    win = run.Window(valid_end="1999-06-30")
    fe = _fam_eval(base_frozen, True, True)                   # the base evaluation says nothing about stress
    fe_s = _fam_eval(stress_frozen, stress_frozen == "WIN", p1b_stress)
    fe_s.p1a = core.compare(_stress_runs()[stress_frozen].returns, mk, sc_s, None, win.valid_end)
    got = run.p3_check(fe, fe_s, _stress_runs(), mk, sc_s, win)
    assert (got["rescelta"]["beats"], got["congelata_base"]["beats"], got["P3"]) == (rescelta, congelata, p3)
    assert got["rescelta"]["frozen"] == stress_frozen and got["congelata_base"]["frozen"] == base_frozen
    again = core.compare(_stress_runs()[base_frozen].returns, mk, sc_s, None, win.valid_end)
    assert got["congelata_base"]["p1a_stress"] == again       # the base-frozen config, with stress costs


def test_daily_families_are_identical_across_decision_days(phase):
    h = phase.result["fase4"]["families"]["H"]
    base = h["walk_forward"]["p1b"]["d_cagr_b_pt"]
    for v in h["robustness"]["decision_days"].values():
        assert v["d_cagr_b_pt"] == pytest.approx(base, abs=1e-12)     # H1 e' giornaliera
    assert set(h["walk_forward"]["picks"].values()) == {"H1"}
    assert all(c == 0 for c in h["walk_forward"]["switch_cost"].values())


def test_frozen_config_is_consistent_with_the_config_table(phase):
    r = phase.result
    for fr in r["fase4"]["families"].values():
        fz = fr["frozen"]
        scores = fz["scores_d_cagr_b_pt"]
        assert fz["id"] == max(sorted(scores, key=run.id_key), key=lambda i: round(scores[i], 10))
        full = r["fase3"]["configs"][fz["id"]]["full"]
        assert fz["p1a"]["d_cagr_b_pt"] == pytest.approx(full["d_cagr_b_pt"], abs=1e-12)
        assert fz["p1a"]["d_cagr_a_pt"] == pytest.approx(full["d_cagr_a_pt"], abs=1e-12)


def test_g1_is_reported_before_any_strategy_progress_line(phase):
    lines = [x.split("]", 1)[-1] for x in phase.logs]
    g1 = next(i for i, x in enumerate(lines) if "G1 verde" in x)
    first_strategy = next(i for i, x in enumerate(lines) if "34 configurazioni, M1" in x)
    assert g1 < first_strategy
    assert not any("famiglia" in x for x in lines[:g1])


def test_the_data_stay_inside_the_base_window(phase):
    assert pd.Timestamp(phase.result["meta"]["table_last"]) <= pd.Timestamp(core.BASE_END)
    assert phase.result["meta"]["holdout_opened"] is False
    assert phase.result["meta"]["finalists_file_written"] is False


def test_outputs_contain_both_hashes_and_no_finalists_file(phase, tmp_path):
    body = run.write_outputs(phase.result, tmp_path / "sub" / "t.md", tmp_path / "n.json")
    on_disk = json.loads((tmp_path / "n.json").read_text(encoding="utf-8"))
    assert on_disk["protocol_sha256"] == body["protocol_sha256"] == FROZEN_PROTOCOL_SHA
    assert on_disk["snapshot_sha256"] == core.SNAPSHOT_SHA256
    md = (tmp_path / "sub" / "t.md").read_text(encoding="utf-8")
    assert FROZEN_PROTOCOL_SHA in md and core.SNAPSHOT_SHA256 in md
    assert "Letture del protocollo adottate" in md and "Regola di arresto" in md
    assert "P3: le due letture" in md and "Congelata della base" in md
    assert not (tmp_path / "bot2_finaliste.json").exists()
    assert on_disk["fase4"]["families"]["A"]["dsr"]["n_trials"] == 78


def test_decision_day_variants_reuse_the_daily_base_runs(phase):
    sc = core.Scenario()
    base = run.run_grid(phase.data, sc)
    nth = run.run_grid(phase.data, sc, 7, base)
    for cid in run.DAILY_IDS:
        assert nth[cid] is base[cid]
    assert nth["D1"] is not base["D1"] and list(nth) == list(run.ALL_IDS)
