"""Script di giro della fase 3-4 della ricerca "bot 2" (protocollo `docs/PREREG_BOT2.md`, v1.1).

Solo backtest su dati storici: nessun LLM, nessun broker, nessun ordine, nessuna rete. Legge
l'istantanea dei prezzi tagliata al 2019-12-31 (``core.load_snapshot()`` senza ``holdout``): **non
apre mai l'holdout** e **non scrive** ``bot2_finaliste.json`` (lo scrive Opus a mano). Non c'e'
nemmeno un argomento ``--holdout``: l'holdout e' fuori da questo script.

Uso (dalla cartella del progetto)::

    .venv/Scripts/python.exe research/bot2_run.py --md tabelle.md --json numeri.json

Passi, nell'ordine del protocollo (sezione 12, "Ordine della fase 3"):

1. verifica dell'hash del protocollo (SHA-256 congelato) e dell'istantanea (lo fa il caricatore);
2. controlli di costruzione CC1-CC3 (condizione G1). Se G1 fallisce lo script si ferma con
   ``G1Failed`` PRIMA di calcolare e stampare qualunque metrica di strategia;
3. le 34 configurazioni (A, B, D, E, H) in M1 con costi base, simulazione continua dal 1998-01-02;
4. le 50 prove del 27/11 (46 di ``FAMILIES`` + 4 ensemble) con lo stesso codice di
   ``research/robustezza_strategie.py`` (sezione 4.6) e le serie attive mensili di tutte le 78 prove;
5. walk-forward ancorato per famiglia (sezione 5), configurazione congelata, P1a, P1b;
6. P3 (tutto rifatto con costi di stress, in due letture: vale la piu' severa), P4 (giorni di decisione 3o, 7o, 11o, 15o), P5, P6, P2 (DSR
   con N effettivo dalla matrice di correlazione delle 78 prove, sezione 7; il DSR con N = 78 e' solo
   informativo);
7. esiti per famiglia (sezione 8), G2, finaliste (al massimo 2) e regola di arresto (sezione 9);
8. metriche della sezione 13 per ogni configurazione e famiglia.

Uscite: ``--md`` (tabelle in Markdown) e ``--json`` (numeri), entrambe con l'hash del protocollo e
quello dell'istantanea. I numeri stanno solo li': il testo non ne contiene scritti a mano.

Letture del protocollo adottate dove il testo non fissa tutto (riportate nell'uscita, chiave
``letture``): vedi ``READINGS``.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from itertools import chain
from pathlib import Path

import numpy as np
import pandas as pd

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import bot2_core as core  # noqa: E402
import bot2_fam_ab as fam_ab  # noqa: E402
import bot2_fam_d as fam_d  # noqa: E402
import bot2_fam_eh as fam_eh  # noqa: E402

__all__ = [
    "ALL_IDS", "CANDIDATA", "DAILY_IDS", "EXPECTED_PROTOCOL_SHA256", "FINALISTA", "G1Failed",
    "GROUPS", "IDENTICAL_2711", "NEW_IDS", "ProtocolMismatch", "SCARTATA", "Window", "assess",
    "check_grid_against_protocol", "finalize", "freeze_config", "main", "p3_check", "render_markdown",
    "run_phase34", "stop_rule",
]

# --------------------------------------------------------------------------- costanti del protocollo

EXPECTED_PROTOCOL_SHA256 = "62e75a50fb57b029d8a4b8b460b47542f908dc6bd9b697fc5195851d3afc950f"
DSR_LEVEL = 0.95                    # sezione 7: supera la correzione se DSR >= 0,95
MAX_FINALISTS = 2                   # sezione 8
NTH_VARIANTS = (3, 7, 11, 15)       # criterio P4
CRITERIA = ("P1a", "P1b", "P2", "P3", "P4", "P5", "P6")

SCARTATA = "scartata"
CANDIDATA = "candidata non promossa"
FINALISTA = "finalista"

# Famiglie (sezione 4): ID in ordine di griglia.
GROUPS: dict[str, tuple[str, ...]] = {
    "A": tuple(fam_ab.A_IDS),
    "B": tuple(fam_ab.B_IDS),
    "D": tuple(fam_d.FAMILY_IDS),
    "E": tuple(i for i in fam_eh.FAMILY_IDS if i.startswith("E")),
    "H": tuple(i for i in fam_eh.FAMILY_IDS if i.startswith("H")),
}
ALL_IDS: tuple[str, ...] = tuple(chain.from_iterable(GROUPS.values()))
FAMILY_OF = {i: f for f, ids in GROUPS.items() for i in ids}
# Sezione 4.6: le 6 configurazioni identiche a una prova del 27/11 (contate tra le 50, non tra le 28).
IDENTICAL_2711: tuple[str, ...] = ("A1", "A4", "A7", "E1", "E4", "H1")
NEW_IDS: tuple[str, ...] = tuple(i for i in ALL_IDS if i not in IDENTICAL_2711)
# Le 4 coppie fisse di ensemble del 27/11 (sezione 4.6).
ENSEMBLE_PAIRS = (("risk_parity", "sma_cross"), ("risk_parity", "tsmom"),
                  ("sma_cross", "tsmom"), ("gem", "bollinger"))
N_2711, N_NEW = 50, 28
# Regole giornaliere: non cambiano con il giorno di decisione (sezione 3, criterio P4).
DAILY_IDS: tuple[str, ...] = (
    *(i for i, (kind, _) in fam_ab.A_CONFIGS.items() if kind != "momentum"),
    *(i for i, (_, _, ctl) in fam_ab.B_CONFIGS.items() if ctl == "daily"),
    "H1",
)

READINGS = {
    "esiti": "Il protocollo definisce P1-P6 solo a livello di famiglia (serie walk-forward e "
             "configurazione congelata): per le singole configurazioni si riportano metriche, "
             "rovina e se battono (a) e (b) da ferme, ma l'esito formale e' della famiglia.",
    "P3": "Con i costi di stress si rifanno griglia (tutte le configurazioni), walk-forward e "
          "benchmark. Due letture, si riportano entrambe e P3 vale solo se valgono tutte e due: "
          "(1) configurazione congelata riscelta con lo stress, P1a e P1b in stress; (2) "
          "configurazione congelata nella base (quella che andrebbe all'holdout) con costi e benchmark "
          "di stress su 1998 -> fine convalida (P1a e P1b), piu' P1b del walk-forward in stress.",
    "P4": "P4 = P1b nella base e nelle 4 varianti (3o, 7o, 11o, 15o giorno), costi base M1; le "
          "configurazioni giornaliere (A1-A6, B1, B3, B5, B7, H1) riusano la simulazione di base.",
    "P6_rovina": "P6(i) 'nessuna rovina in nessuna esecuzione': si guardano la configurazione "
                 "congelata e tutte quelle scelte dal walk-forward, in ogni esecuzione "
                 "(base, stress, varianti P4). La rovina di altre configurazioni della griglia si "
                 "riporta solo come informazione.",
    "finaliste": "Idonea = P1-P6 veri, nessuna rovina, famiglia promuovibile (H no) e G1/G2 veri. "
                 "Si prendono al massimo 2 famiglie con DSR piu' alto; a parita' quella con "
                 "esposizione lorda media (convalida, dal walk-forward) piu' bassa.",
    "P2": "DSR della serie walk-forward di ogni famiglia contro le 78 prove (28 nuove non "
          "identiche al 27/11 + 50 del 27/11), N effettivo dalla correlazione di Pearson.",
    "non_calcolati": "Solo informativi e non criteri (ritardo +1, liquidita' a 0%, tassa 26%, M2, 7 "
                     "regimi, 4 cali) e criterio I: non sono in questo script.",
}


class ProtocolMismatch(RuntimeError):
    """L'hash del protocollo non e' quello congelato, oppure la griglia non e' quella del protocollo."""


class G1Failed(RuntimeError):
    """I controlli di costruzione CC1-CC3 non rispettano le soglie (condizione G1, sezione 8)."""

    def __init__(self, controls: dict):
        self.controls = controls
        super().__init__("G1 fallita: " + describe_controls(controls))


@dataclass(frozen=True)
class Window:
    """Finestre del protocollo (sezione 5). I valori di base sono quelli congelati; l'unico motivo
    per cambiarli e' un test su dati sintetici corti: la riga di comando non li espone."""

    train_end: str = core.TRAIN_END
    valid_start: str = core.VALID_START
    valid_end: str = core.VALID_END
    first_year: int = core.FIRST_TEST_YEAR
    last_year: int = core.LAST_VALID_YEAR


# --------------------------------------------------------------------------- verifiche iniziali


def check_grid_against_protocol() -> None:
    """Sezione 4.6 e test 15: le 34 configurazioni, le 28 nuove, le 50 del 27/11 e N = 78."""
    problems = []
    if len(ALL_IDS) != 34 or len(set(ALL_IDS)) != 34:
        problems.append(f"configurazioni nel codice: {len(ALL_IDS)} invece di 34")
    counts = {f: len(ids) for f, ids in GROUPS.items()}
    if counts != {"A": 9, "B": 8, "D": 8, "E": 8, "H": 1}:
        problems.append(f"famiglie {counts}")
    if len(NEW_IDS) != N_NEW:
        problems.append(f"configurazioni nuove: {len(NEW_IDS)} invece di {N_NEW}")
    n_2711 = sum(len(s["grid"]) for s in core.rs.FAMILIES.values()) + len(ENSEMBLE_PAIRS)
    if n_2711 != N_2711:
        problems.append(f"prove del 27/11: {n_2711} invece di {N_2711}")
    if N_NEW + n_2711 != core.N_TRIALS:
        problems.append(f"N = {N_NEW + n_2711} invece di {core.N_TRIALS}")
    flagged = tuple(i for i in ALL_IDS
                    if (i in fam_eh.CONFIGS and fam_eh.CONFIGS[i]["same_as_2711"]))
    if tuple(i for i in IDENTICAL_2711 if i.startswith(("E", "H"))) != flagged:
        problems.append("le identiche E/H non coincidono con quelle di bot2_fam_eh")
    if fam_d.IDENTICAL_TO_27_11:
        problems.append("D non ha configurazioni identiche al 27/11")
    if problems:
        raise ProtocolMismatch("; ".join(problems))


def check_inputs(data: core.Data, protocol_path: Path | str | None = None) -> None:
    """Hash del protocollo, hash dell'istantanea, nessun dato oltre il 2019-12-31, griglia."""
    got = core.protocol_sha256(protocol_path)
    if got != EXPECTED_PROTOCOL_SHA256:
        raise ProtocolMismatch(f"hash del protocollo {got} diverso dal congelato "
                               f"{EXPECTED_PROTOCOL_SHA256}")
    if data.snapshot_sha256 != core.SNAPSHOT_SHA256:
        raise core.SnapshotHashError("i dati non vengono dall'istantanea verificata "
                                     f"(hash {data.snapshot_sha256!r})")
    if data.holdout or data.table.index[-1] > pd.Timestamp(core.BASE_END):
        raise core.HoldoutRefused("questo script non apre l'holdout (sezione 10): i dati "
                                  "contengono date dopo il 2019-12-31")
    check_grid_against_protocol()


# --------------------------------------------------------------------------- simulazioni


def run_grid(data: core.Data, sc: core.Scenario, nth: int | None = None,
             base: dict[str, core.Run] | None = None) -> dict[str, core.Run]:
    """Le 34 simulazioni continue dal 1998-01-02 (lag=1). Con ``base`` le configurazioni giornaliere
    non si rifanno (non dipendono dal giorno di decisione) e si prendono da li'."""
    ab_ids = tuple(i for i in fam_ab.FAMILY_IDS if base is None or i not in DAILY_IDS)
    runs: dict[str, core.Run] = {}
    runs.update(fam_ab.run_family(data, sc, nth, ids=ab_ids))
    runs.update(fam_d.run_family(data, sc, nth))
    runs.update({i: r for i, r in fam_eh.run_family(data, sc, nth).items()
                 if base is None or i not in DAILY_IDS})
    if base is not None:
        runs.update({i: base[i] for i in DAILY_IDS})
    return {i: runs[i] for i in ALL_IDS}


def run_trials_2711(data: core.Data, sc: core.Scenario) -> dict[str, core.Run]:
    """Le 50 prove del 27/11 come simulazioni continue a configurazione fissa (sezione 4.6): le 46
    di ``FAMILIES`` con ``rs.build`` e le 4 coppie con ``ensemble_targets`` sulle configurazioni
    centrali, tutte nel nucleo (M1, costi base)."""
    px = data.table
    inst = data.instruments(sc)
    runs: dict[str, core.Run] = {}
    centrals: dict[str, pd.DataFrame] = {}
    for fam, spec in core.rs.FAMILIES.items():
        for cfg in spec["grid"]:
            targets = core.rs.build(fam, px, cfg)
            runs[f"2711:{fam}|{core.rs.cfg_key(cfg)}"] = core.simulate_targets(
                inst, core.legacy_to_core(targets))
            if cfg == spec["central"]:
                centrals[fam] = targets
    for a, b in ENSEMBLE_PAIRS:
        te = core.ensemble_targets(centrals[a], centrals[b], px.index)
        runs[f"2711:ens:{a}+{b}"] = core.simulate_targets(inst, core.legacy_to_core(te))
    if len(runs) != N_2711:
        raise ProtocolMismatch(f"prove del 27/11: {len(runs)} invece di {N_2711}")
    return runs


def trials_active(base: dict[str, core.Run], old: dict[str, core.Run], mk: core.Market,
                  sc: core.Scenario, window: Window) -> pd.DataFrame:
    """Serie attive mensili (convalida) delle 78 prove: 28 nuove + 50 del 27/11 (sezione 7)."""
    cols = {}
    for key, run in chain(((f"bot2:{i}", base[i]) for i in NEW_IDS), old.items()):
        r = run.returns.loc[window.valid_start:window.valid_end]
        cols[key] = core.monthly_active(r, mk, sc)
    df = pd.DataFrame(cols)
    if df.shape[1] != core.N_TRIALS:
        raise ProtocolMismatch(f"prove: {df.shape[1]} colonne invece di {core.N_TRIALS}")
    if df.isna().any().any():
        raise ValueError("le serie attive delle prove contengono valori mancanti")
    return df


# --------------------------------------------------------------------------- scelta e confronti


def id_key(name: str) -> tuple:
    head = name.rstrip("0123456789")
    tail = name[len(head):]
    return (head, int(tail) if tail else 0, name)


def freeze_config(ids: tuple[str, ...], runs: dict[str, core.Run], mk: core.Market,
                  sc: core.Scenario, end: str) -> tuple[str, dict[str, float]]:
    """Configurazione congelata (sezione 5.4): ΔCAGR_b piu' alto su 1998-01-02 -> ``end``, a parita'
    l'ID piu' basso (stessa regola di ``walk_forward_family``). Restituisce anche i punteggi (pt)."""
    ordered = sorted(ids, key=id_key)
    scores = {i: core.compare(runs[i].returns, mk, sc, None, end)["d_cagr_b_pt"] for i in ordered}
    best, best_s = ordered[0], -np.inf
    for i in ordered:
        if np.isfinite(scores[i]) and scores[i] > best_s + 1e-12:
            best, best_s = i, scores[i]
    return best, scores


@dataclass
class FamEval:
    """Walk-forward di una famiglia in uno scenario, con P1b e (sulla congelata) P1a."""

    ids: tuple[str, ...]
    wf: core.WalkForward
    p1b: dict
    frozen: str
    scores: dict
    p1a: dict

    def used(self) -> set[str]:
        return {self.frozen, *self.wf.picks.values()}


def evaluate_family(ids: tuple[str, ...], runs: dict[str, core.Run], mk: core.Market,
                    sc: core.Scenario, window: Window) -> FamEval:
    wf = core.walk_forward_family({i: runs[i] for i in ids}, mk, sc, window.first_year,
                                  window.last_year)
    p1b = core.compare(wf.returns, mk, sc, window.valid_start, window.valid_end)
    frozen, scores = freeze_config(ids, runs, mk, sc, window.valid_end)
    p1a = core.compare(runs[frozen].returns, mk, sc, None, window.valid_end)
    return FamEval(ids, wf, p1b, frozen, scores, p1a)


def p3_check(fe: FamEval, fe_s, stress: dict[str, core.Run], mk: core.Market, sc_s: core.Scenario,
             window: Window) -> dict:
    """P3 (sezione 8): la famiglia regge con i costi di stress, in DUE letture, e vale la piu' severa.

    * ``rescelta``: tutto rifatto con lo stress, configurazione congelata riscelta con lo stress
      (``fe_s.frozen``): P1a e P1b in stress.
    * ``congelata_base``: la configurazione congelata nella base (``fe.frozen``, quella che andrebbe
      all'holdout) con i costi e il benchmark di stress su 1998-01-02 -> fine convalida (P1a e P1b
      della congelata) e il walk-forward di stress (P1b).
    P3 vale solo se valgono entrambe. Si riportano tutte e due.
    """
    cmp_base = core.compare(stress[fe.frozen].returns, mk, sc_s, None, window.valid_end)
    rescelta = bool(fe_s.p1a["beats"] and fe_s.p1b["beats"])
    congelata = bool(cmp_base["beats"] and fe_s.p1b["beats"])
    return {"rescelta": {"frozen": fe_s.frozen, "p1a_stress": fe_s.p1a, "p1b_stress": fe_s.p1b,
                         "beats": rescelta},
            "congelata_base": {"frozen": fe.frozen, "p1a_stress": cmp_base, "p1b_stress": fe_s.p1b,
                               "beats": congelata},
            "P3": bool(rescelta and congelata)}


def ruined_used(fe: FamEval, runs: dict[str, core.Run]) -> list[str]:
    return sorted((i for i in fe.used() if runs[i].ruined), key=id_key)


# --------------------------------------------------------------------------- esiti (sezione 8) e arresto (9)


def assess(crit: dict[str, bool], ruin: bool = False) -> dict:
    """Esito di una famiglia dai criteri (sezione 8).

    * **scartata**: P1b non vale, oppure rovina;
    * **candidata non promossa**: vale P1b ma manca almeno uno tra P1a, P2, P3, P4, P5, P6;
    * **idonea a finalista**: P1-P6 tutti veri (la scelta delle finaliste e' in ``finalize``).
    """
    missing = [c for c in CRITERIA if not crit[c]]
    if ruin or not crit["P1b"]:
        return {"outcome": SCARTATA, "eligible": False, "missing": missing, "ruin": bool(ruin)}
    if missing:
        return {"outcome": CANDIDATA, "eligible": False, "missing": missing, "ruin": False}
    return {"outcome": CANDIDATA, "eligible": True, "missing": [], "ruin": False}


def finalize(families: dict[str, dict], g1: bool, g2: bool) -> dict:
    """Assegna gli esiti finali, sceglie al massimo 2 finaliste e applica la regola di arresto.

    ``families[f]`` ha ``eligible`` (da ``assess``), ``promotable``, ``dsr``, ``gross_exposure`` e
    ``outcome``. Con G1 o G2 falliti nessuna strategia si promuove. Restituisce ``outcomes``,
    ``finalists`` (famiglie, ordinate) e ``stop`` (``stop_rule``).
    """
    outcomes = {f: dict(v) for f, v in families.items()}
    pool = [f for f, v in outcomes.items() if v["eligible"] and v["promotable"]]
    chosen: list[str] = []
    if g1 and g2:
        pool.sort(key=lambda f: (-outcomes[f]["dsr"], outcomes[f]["gross_exposure"], f))
        chosen = pool[:MAX_FINALISTS]
    for f, v in outcomes.items():
        if f in chosen:
            v["outcome"], v["note"] = FINALISTA, "P1-P6 soddisfatti"
        elif v["eligible"]:
            v["outcome"] = CANDIDATA
            if not v["promotable"]:
                v["note"] = "controllo negativo: non promuovibile"
            elif not (g1 and g2):
                v["note"] = "G1 o G2 falliti: nessuna strategia si promuove"
            else:
                v["note"] = "P1-P6 soddisfatti ma oltre le 2 finaliste (DSR piu' basso)"
    stop = stop_rule(chosen, g1, g2, bool(pool))
    return {"outcomes": outcomes, "finalists": chosen, "stop": stop}


def stop_rule(finalists: list[str], g1: bool, g2: bool, any_eligible: bool) -> dict:
    """Regola di arresto (sezione 9). 9.2: G1 o G2 falliti, ci si ferma e si cerca il difetto.
    9.1: nessuna famiglia soddisfa P1-P6, l'holdout non si apre e si scrive il risultato nullo."""
    if not g1:
        return {"stop": True, "rule": "9.2", "holdout": "non aprire",
                "reason": "G1 fallita: cercare il difetto prima di qualunque promozione"}
    if not g2:
        return {"stop": True, "rule": "9.2", "holdout": "non aprire",
                "reason": "G2 fallita (H1 ha DSR >= 0,95): pipeline sospetta, cercare il difetto"}
    if not finalists or not any_eligible:
        return {"stop": True, "rule": "9.1", "holdout": "non aprire",
                "reason": "nessuna famiglia soddisfa P1-P6: risultato nullo da scrivere in "
                          "docs/RESEARCH_<data>_bot2.md; l'holdout resta intatto"}
    return {"stop": False, "rule": None, "holdout": "fuori da questo script",
            "reason": "finaliste da scrivere a mano in bot2_finaliste.json (Opus), poi fase 5"}


# --------------------------------------------------------------------------- metriche (sezione 13)


def _block(r: pd.Series, mk: core.Market, sc: core.Scenario, start: str | None,
           end: str | None) -> dict:
    return {**core.metrics(r, mk, start, end), **core.compare(r, mk, sc, start, end)}


def config_report(run: core.Run, mk: core.Market, sc: core.Scenario, sc_stress: core.Scenario,
                  stress_run: core.Run, window: Window) -> dict:
    """Metriche della sezione 13 di una configurazione: addestramento, convalida, 1998-2019 (base) e,
    come confronto, ΔCAGR in stress su convalida e 1998-2019."""
    wins = {"train": (None, window.train_end), "valid": (window.valid_start, window.valid_end),
            "full": (None, window.valid_end)}
    out: dict = {}
    for name, (a, b) in wins.items():
        out[name] = {**_block(run.returns, mk, sc, a, b), **core.run_activity(run, a, b)}
    out["stress"] = {name: core.compare(stress_run.returns, mk, sc_stress, *wins[name])
                     for name in ("valid", "full")}
    out["ruined"] = bool(run.ruined)
    out["ruin_date"] = None if run.ruin_date is None else str(run.ruin_date.date())
    return out


def wf_exposure(fe: FamEval, runs: dict[str, core.Run]) -> pd.Series:
    parts = []
    for y, cid in fe.wf.picks.items():
        g = core.gross_exposure(runs[cid].weights)
        parts.append(g.loc[g.index.year == y])
    return pd.concat(parts)


def wf_activity(fe: FamEval, runs: dict[str, core.Run]) -> dict:
    """Esecuzioni, costi e finanziamento della serie walk-forward: somma degli anni, ognuno con la
    configurazione scelta; il costo dei cambi si riporta a parte."""
    execs = fees = fin = years = 0.0
    for y, cid in fe.wf.picks.items():
        a = core.run_activity(runs[cid], f"{y}-01-01", f"{y}-12-31")
        execs += a["executions"]
        fees += a["fees_py"] * a["years"]
        fin += a["financing_py"] * a["years"]
        years += a["years"]
    switch = sum(fe.wf.switch_cost.values())
    return {"executions_py": execs / years, "fees_py": fees / years, "financing_py": fin / years,
            "switch_cost_py": switch / years, "n_switches": sum(1 for v in fe.wf.switch_cost.values()
                                                                if v > 0),
            "years": years}


def family_block(fe: FamEval, runs: dict[str, core.Run], mk: core.Market, sc: core.Scenario,
                 window: Window) -> dict:
    r = fe.wf.returns.loc[window.valid_start:window.valid_end]
    return {
        "picks": {int(y): c for y, c in fe.wf.picks.items()},
        "switch_cost": {int(y): float(v) for y, v in fe.wf.switch_cost.items()},
        "valid": {**_block(r, mk, sc, None, None), "gross_exposure": float(wf_exposure(fe, runs).mean()),
                  **wf_activity(fe, runs)},
    }


def variant_block(fe: FamEval, extra: dict | None = None) -> dict:
    return {"P1a": bool(fe.p1a["beats"]), "P1b": bool(fe.p1b["beats"]), "frozen": fe.frozen,
            "d_cagr_a_pt": fe.p1b["d_cagr_a_pt"], "d_cagr_b_pt": fe.p1b["d_cagr_b_pt"],
            "k": fe.p1b["k"], "p1a_d_cagr_a_pt": fe.p1a["d_cagr_a_pt"],
            "p1a_d_cagr_b_pt": fe.p1a["d_cagr_b_pt"],
            "picks": {int(y): c for y, c in fe.wf.picks.items()}, **(extra or {})}


# --------------------------------------------------------------------------- il giro


def describe_controls(c: dict) -> str:
    parts = []
    for name in ("CC1", "CC2", "CC3"):
        x = c[name]
        parts.append(f"{name}: k={x['k']:.4f} dA={x['d_cagr_a_pt']:+.4f}pt "
                     f"dB={x['d_cagr_b_pt']:+.4f}pt {'OK' if x['pass'] else 'FALLITO'}")
    return "; ".join(parts)


def run_phase34(data: core.Data, window: Window | None = None, *,
                log: Callable[[str], None] = print,
                protocol_path: Path | str | None = None) -> dict:
    """Esegue le fasi 3-4 sui dati (gia' tagliati al 2019-12-31) e restituisce i numeri.

    Solleva ``ProtocolMismatch``, ``SnapshotHashError``, ``HoldoutRefused`` o ``G1Failed`` PRIMA di
    calcolare metriche di strategia. Non scrive file.
    """
    window = window or Window()
    t0 = time.time()

    def tick(msg: str) -> None:
        log(f"[{time.time() - t0:6.0f} s] {msg}")

    tick("1/8 verifica hash del protocollo e dell'istantanea, griglia (34 + N = 78)")
    check_inputs(data, protocol_path)
    sc, sc_s = core.Scenario("M1", False), core.Scenario("M1", True)
    mk = data.market

    tick("2/8 controlli di costruzione CC1-CC3 (condizione G1)")
    controls = core.check_construction_controls(data, sc)
    tick("    " + describe_controls(controls))
    if not controls["G1"]:
        raise G1Failed(controls)
    tick("    G1 verde: da qui si calcolano le strategie")

    tick("3/8 34 configurazioni, M1, costi base")
    base = run_grid(data, sc)
    tick("4/8 50 prove del 27/11 e serie attive delle 78 prove")
    old = run_trials_2711(data, sc)
    trials = trials_active(base, old, mk, sc, window)
    tick("5/8 costi di stress (P3)")
    stress = run_grid(data, sc_s)
    tick("6/8 giorni di decisione 3, 7, 11, 15 (P4)")
    nth_runs = {n: run_grid(data, sc, n, base) for n in NTH_VARIANTS}

    tick("7/8 walk-forward, P1-P6, DSR")
    configs, families, fam_in = {}, {}, {}
    for cid in ALL_IDS:
        configs[cid] = {"family": FAMILY_OF[cid], "identical_2711": cid in IDENTICAL_2711,
                        **config_report(base[cid], mk, sc, sc_s, stress[cid], window)}
    for fam, ids in GROUPS.items():
        fe = evaluate_family(ids, base, mk, sc, window)
        fe_s = evaluate_family(ids, stress, mk, sc_s, window)
        fe_n = {n: evaluate_family(ids, nth_runs[n], mk, sc, window) for n in NTH_VARIANTS}
        ruin_events = {"base": ruined_used(fe, base), "stress": ruined_used(fe_s, stress),
                       **{f"nth{n}": ruined_used(fe_n[n], nth_runs[n]) for n in NTH_VARIANTS}}
        ruin = any(ruin_events.values())
        series = fe.wf.returns.loc[window.valid_start:window.valid_end]
        dsr = core.dsr_report(core.monthly_active(series, mk, sc), trials)
        p5 = core.p5_check(fe.wf.returns, mk, sc)
        p6 = core.p6_check(fe.wf.returns, mk, sc, ruined=ruin, first_year=window.first_year,
                           last_year=window.last_year)
        p2 = bool(np.isfinite(dsr["dsr"]) and dsr["dsr"] >= DSR_LEVEL)
        p3 = p3_check(fe, fe_s, stress, mk, sc_s, window)
        crit = {"P1a": bool(fe.p1a["beats"]), "P1b": bool(fe.p1b["beats"]), "P2": p2,
                "P3": p3["P3"],
                "P4": bool(fe.p1b["beats"] and all(v.p1b["beats"] for v in fe_n.values())),
                "P5": bool(p5["passes"]), "P6": bool(p6["passes"])}
        block = family_block(fe, base, mk, sc, window)
        frozen = {"id": fe.frozen, "scores_d_cagr_b_pt": fe.scores, "p1a": fe.p1a,
                  **{w: _block(base[fe.frozen].returns, mk, sc, a, b)
                     for w, (a, b) in {"train": (None, window.train_end),
                                       "valid": (window.valid_start, window.valid_end)}.items()}}
        grid_ruined = sorted((i for i in ids if base[i].ruined), key=id_key)
        families[fam] = {
            "ids": list(ids), "promotable": all(fam_eh.is_promotable(i) for i in ids
                                                if i in fam_eh.CONFIGS),
            "walk_forward": {**block, "p1b": fe.p1b}, "frozen": frozen,
            "criteria": crit, "p5": p5, "p6": p6, "dsr": dsr,
            "robustness": {
                "stress": variant_block(fe_s, {"p3": p3}),
                "decision_days": {str(n): variant_block(v) for n, v in fe_n.items()},
            },
            "ruin": {"events": ruin_events, "any": ruin, "grid_any_info": grid_ruined},
        }
        fam_in[fam] = {**assess(crit, ruin), "promotable": families[fam]["promotable"],
                       "dsr": float(dsr["dsr"]) if np.isfinite(dsr["dsr"]) else -1.0,
                       "gross_exposure": block["valid"]["gross_exposure"]}
        tick(f"    famiglia {fam}: fatta")

    tick("8/8 G2, finaliste, regola di arresto")
    g2 = bool(np.isfinite(families["H"]["dsr"]["dsr"]) and families["H"]["dsr"]["dsr"] < DSR_LEVEL)
    fin = finalize(fam_in, True, g2)
    for fam, v in fin["outcomes"].items():
        families[fam].update({"outcome": v["outcome"], "missing": v["missing"],
                              "eligible": v["eligible"], "note": v.get("note", "")})
    finalists = [{"family": f, "frozen_config": families[f]["frozen"]["id"],
                  "dsr": families[f]["dsr"]["dsr"],
                  "gross_exposure": families[f]["walk_forward"]["valid"]["gross_exposure"],
                  "rank": k + 1} for k, f in enumerate(fin["finalists"])]
    tail = data.table.index
    return {
        "meta": {
            "holdout_opened": False, "finalists_file_written": False,
            "table_first": str(tail[0].date()), "table_last": str(tail[-1].date()),
            "window": {"train_end": window.train_end, "valid_start": window.valid_start,
                       "valid_end": window.valid_end, "first_year": window.first_year,
                       "last_year": window.last_year},
            "n_days": {"train": int(len(base["A1"].returns.loc[:window.train_end])),
                       "valid": int(len(base["A1"].returns.loc[window.valid_start:window.valid_end]))},
            "counts": {"configs": len(ALL_IDS), "new": len(NEW_IDS), "trials_2711": len(old),
                       "trials_total": int(trials.shape[1]), "n_trials": core.N_TRIALS},
            "trial_ids": list(trials.columns),
        },
        "letture": READINGS,
        "controlli": controls,
        "fase3": {"configs": configs, "identical_2711": list(IDENTICAL_2711)},
        "fase4": {"families": families, "G1": True, "G2": g2, "finalists": finalists,
                  "stop": fin["stop"]},
    }


# --------------------------------------------------------------------------- Markdown


def _num(x, d=2) -> str:
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "n/d"
    return f"{x:.{d}f}".replace(".", ",")


def _pct(x, d=2) -> str:
    return "n/d" if x is None or (isinstance(x, float) and not np.isfinite(x)) else _num(x * 100, d) + "%"


def _yes(b) -> str:
    return "SI" if b else "NO"


def render_markdown(result: dict, protocol_sha: str, snapshot_sha: str) -> str:
    """Tabelle del giro in Markdown (decimali con la virgola). Tutti i numeri vengono da ``result``."""
    m, f4, f3 = result["meta"], result["fase4"], result["fase3"]
    L: list[str] = []
    w = L.append
    w("# Giro delle fasi 3-4, ricerca bot 2")
    w("")
    w(f"- SHA-256 del protocollo: `{protocol_sha}`")
    w(f"- SHA-256 dell'istantanea: `{snapshot_sha}`")
    w(f"- Dati: {m['table_first']} -> {m['table_last']} (holdout non aperto, file delle finaliste "
      "non scritto). Modello M1, costi base, salvo dove indicato.")
    w(f"- Giorni di rendimento: addestramento {m['n_days']['train']}, convalida {m['n_days']['valid']}.")
    c = m["counts"]
    w(f"- Configurazioni {c['configs']} (nuove {c['new']}), prove del 27/11 {c['trials_2711']}, "
      f"prove totali {c['trials_total']} (N = {c['n_trials']}).")
    w("")
    w("## Controlli di costruzione (G1)")
    w("")
    w("| Controllo | k | ΔCAGR_a (pt) | ΔCAGR_b (pt) | Esito |")
    w("|---|---|---|---|---|")
    for name in ("CC1", "CC2", "CC3"):
        x = result["controlli"][name]
        w(f"| {name} | {_num(x['k'], 4)} | {_num(x['d_cagr_a_pt'], 4)} | {_num(x['d_cagr_b_pt'], 4)} "
          f"| {_yes(x['pass'])} |")
    w("")
    w(f"G1: **{_yes(f4['G1'])}**. G2 (H1 con DSR < 0,95): **{_yes(f4['G2'])}**.")
    w("")
    for title, key in (("Addestramento iniziale", "train"), ("Convalida", "valid"),
                       ("1998-01-02 -> fine convalida", "full")):
        w(f"## Configurazioni: {title}")
        w("")
        w("| ID | CAGR | Vol | Sharpe | ΔCAGR_a (pt) | ΔCAGR_b (pt) | k | Calo max | Mesi sott'acqua "
          "| Peggior mese | Peggior giorno | Esp. lorda | Esec./anno | Costi/anno | Finanz./anno | Rovina |")
        w("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
        for cid, cr in f3["configs"].items():
            x = cr[key]
            w(f"| {cid} | {_pct(x['cagr'])} | {_pct(x['vol'])} | {_num(x['sharpe'])} | "
              f"{_num(x['d_cagr_a_pt'])} | {_num(x['d_cagr_b_pt'])} | {_num(x['k'], 3)} | "
              f"{_pct(x['max_dd'], 1)} | {_num(x['underwater_months'], 1)} | {_pct(x['worst_month'], 1)} "
              f"| {_pct(x['worst_day'], 1)} | {_num(x['gross_exposure'])} | {_num(x['executions_py'], 1)} "
              f"| {_pct(x['fees_py'])} | {_pct(x['financing_py'])} | {_yes(cr['ruined'])} |")
        w("")
    w("## Famiglie: walk-forward ancorato (convalida)")
    w("")
    w("| Famiglia | CAGR | Vol | Sharpe | ΔCAGR_a (pt) | ΔCAGR_b (pt) | k | Calo max | Mesi sott'acqua "
      "| Peggior mese | Peggior giorno | Esp. lorda | Esec./anno | Costi/anno | Costo cambi/anno "
      "| Finanz./anno | Cambi |")
    w("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for fam, fr in f4["families"].items():
        x = fr["walk_forward"]["valid"]
        w(f"| {fam} | {_pct(x['cagr'])} | {_pct(x['vol'])} | {_num(x['sharpe'])} | "
          f"{_num(x['d_cagr_a_pt'])} | {_num(x['d_cagr_b_pt'])} | {_num(x['k'], 3)} | "
          f"{_pct(x['max_dd'], 1)} | {_num(x['underwater_months'], 1)} | {_pct(x['worst_month'], 1)} | "
          f"{_pct(x['worst_day'], 1)} | {_num(x['gross_exposure'])} | {_num(x['executions_py'], 1)} | "
          f"{_pct(x['fees_py'])} | {_pct(x['switch_cost_py'])} | {_pct(x['financing_py'])} | "
          f"{x['n_switches']} |")
    w("")
    w("### Scelte del walk-forward anno per anno")
    w("")
    years = sorted(next(iter(f4["families"].values()))["walk_forward"]["picks"])
    w("| Anno | " + " | ".join(f4["families"]) + " |")
    w("|---|" + "---|" * len(f4["families"]))
    for y in years:
        w(f"| {y} | " + " | ".join(fr["walk_forward"]["picks"][y] for fr in f4["families"].values())
          + " |")
    w("")
    w("### Configurazione congelata (migliore per ΔCAGR_b su 1998 -> fine convalida)")
    w("")
    w("| Famiglia | Configurazione | ΔCAGR_a (pt) | ΔCAGR_b (pt) | k |")
    w("|---|---|---|---|---|")
    for fam, fr in f4["families"].items():
        p = fr["frozen"]["p1a"]
        w(f"| {fam} | {fr['frozen']['id']} | {_num(p['d_cagr_a_pt'])} | {_num(p['d_cagr_b_pt'])} "
          f"| {_num(p['k'], 3)} |")
    w("")
    w("## Criteri di promozione e DSR (sezione 8)")
    w("")
    w("| Famiglia | P1a | P1b | P2 | P3 | P4 | P5 | P6 | DSR | N_eff | DSR con N=78 (info) | SR0 | "
      "P1b ΔCAGR_b (pt) | Blocchi P5 | Anno max P6 | Esito |")
    w("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for fam, fr in f4["families"].items():
        cr, d = fr["criteria"], fr["dsr"]
        w(f"| {fam} | " + " | ".join(_yes(cr[k]) for k in CRITERIA) + f" | {_num(d['dsr'], 4)} | "
          f"{d['n_eff']} | {_num(d['dsr_n78_info'], 4)} | {_num(d['sr0'], 4)} | "
          f"{_num(fr['walk_forward']['p1b']['d_cagr_b_pt'])} | {fr['p5']['n_positive']}/7 | "
          f"{fr['p6']['max_year']} | {fr['outcome']} |")
    w("")
    w("### Robustezza: stress e giorni di decisione")
    w("")
    w("| Famiglia | Variante | P1a | P1b | ΔCAGR_a (pt) | ΔCAGR_b (pt) | Congelata |")
    w("|---|---|---|---|---|---|---|")
    for fam, fr in f4["families"].items():
        rb = fr["robustness"]
        rows = [("stress +30%", rb["stress"])] + [(f"{n}o giorno", v)
                                                  for n, v in rb["decision_days"].items()]
        for name, v in rows:
            w(f"| {fam} | {name} | {_yes(v['P1a'])} | {_yes(v['P1b'])} | {_num(v['d_cagr_a_pt'])} | "
              f"{_num(v['d_cagr_b_pt'])} | {v['frozen']} |")
    w("")
    w("### P3: le due letture con i costi di stress (vale la piu' severa)")
    w("")
    w("| Famiglia | Congelata riscelta | ΔCAGR_a (pt) | ΔCAGR_b (pt) | Lettura 1 | Congelata della base "
      "| ΔCAGR_a (pt) | ΔCAGR_b (pt) | Lettura 2 | P1b walk-forward in stress | P3 |")
    w("|---|---|---|---|---|---|---|---|---|---|---|")
    for fam, fr in f4["families"].items():
        p3 = fr["robustness"]["stress"]["p3"]
        a, b = p3["rescelta"], p3["congelata_base"]
        w(f"| {fam} | {a['frozen']} | {_num(a['p1a_stress']['d_cagr_a_pt'])} | "
          f"{_num(a['p1a_stress']['d_cagr_b_pt'])} | {_yes(a['beats'])} | {b['frozen']} | "
          f"{_num(b['p1a_stress']['d_cagr_a_pt'])} | {_num(b['p1a_stress']['d_cagr_b_pt'])} | "
          f"{_yes(b['beats'])} | {_yes(b['p1b_stress']['beats'])} | {_yes(p3['P3'])} |")
    w("")
    w("### Blocchi di P5 (ΔCAGR_b per blocco, pt)")
    w("")
    w("| Famiglia | " + " | ".join(f"B{i}" for i in range(1, 8)) + " | Blocchi con rend. assoluto > 0 |")
    w("|---|" + "---|" * 8)
    for fam, fr in f4["families"].items():
        w(f"| {fam} | " + " | ".join(_num(b["d_cagr_b_pt"]) for b in fr["p5"]["blocks"]) + " | "
          f"{_pct(fr['p5']['abs_positive_share'], 0)} |")
    w("")
    w("## Esiti, finaliste e regola di arresto")
    w("")
    w("| Famiglia | Esito | Criteri mancanti | Nota |")
    w("|---|---|---|---|")
    for fam, fr in f4["families"].items():
        w(f"| {fam} | {fr['outcome']} | {', '.join(fr['missing']) or '-'} | {fr['note'] or '-'} |")
    w("")
    if f4["finalists"]:
        for fin in f4["finalists"]:
            w(f"- Finalista {fin['rank']}: famiglia {fin['family']}, configurazione congelata "
              f"{fin['frozen_config']}, DSR {_num(fin['dsr'], 4)}.")
    else:
        w("- Nessuna finalista.")
    stop = f4["stop"]
    w(f"- Regola di arresto: {'SCATTA (' + stop['rule'] + ')' if stop['stop'] else 'non scatta'}: "
      f"{stop['reason']}. Holdout: {stop['holdout']}.")
    w("")
    w("## Letture del protocollo adottate")
    w("")
    for k, v in result["letture"].items():
        w(f"- **{k}**: {v}")
    w("")
    return "\n".join(L)


# --------------------------------------------------------------------------- riga di comando


def write_outputs(result: dict, md_path: Path, json_path: Path,
                  protocol_path: Path | str | None = None) -> dict:
    """Scrive JSON e Markdown, entrambi con l'hash del protocollo e quello dell'istantanea."""
    body = core.write_output(json_path, result, protocol_path=protocol_path)
    md_path = Path(md_path)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(render_markdown(result, body["protocol_sha256"], body["snapshot_sha256"]),
                       encoding="utf-8")
    return body


def main(argv: list[str] | None = None, *, window: Window | None = None) -> int:
    ap = argparse.ArgumentParser(description="Giro delle fasi 3-4 della ricerca bot 2 (solo "
                                             "backtest, holdout escluso).")
    ap.add_argument("--md", type=Path, required=True, help="file Markdown con le tabelle")
    ap.add_argument("--json", type=Path, required=True, help="file JSON con i numeri")
    ap.add_argument("--cartella", type=Path, default=None, help="cartella dell'istantanea")
    args = ap.parse_args(argv)
    t0 = time.time()

    def log(msg: str) -> None:
        print(msg, flush=True)

    try:
        data = core.load_snapshot(folder=args.cartella)      # sempre senza holdout
        result = run_phase34(data, window, log=log)
    except G1Failed as exc:
        print(f"ERRORE: {exc}\nNessuna metrica di strategia calcolata; nessun file scritto.",
              file=sys.stderr)
        return 2
    except (ProtocolMismatch, core.SnapshotHashError, core.HoldoutRefused) as exc:
        print(f"ERRORE: {exc}", file=sys.stderr)
        return 2
    write_outputs(result, args.md, args.json)
    f4 = result["fase4"]
    log("Esiti per famiglia:")
    for fam, fr in f4["families"].items():
        log(f"  {fam}: {fr['outcome']} (DSR {fr['dsr']['dsr']:.4f}, mancano: "
            f"{', '.join(fr['missing']) or '-'})")
    log(f"G1 {_yes(f4['G1'])}, G2 {_yes(f4['G2'])}; finaliste: "
        f"{[f['family'] for f in f4['finalists']] or 'nessuna'}; arresto: {f4['stop']['reason']}")
    log(f"Scritti {args.md} e {args.json} in {time.time() - t0:.0f} s. Holdout non aperto.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
