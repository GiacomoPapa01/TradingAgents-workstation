# ruff: noqa: E402
"""Orchestratore della ricerca swing (rilievo A4 di docs/REVISIONE_SWING.md; prereg sezioni 5.3, 6, 8).

Quattro sottocomandi (``python -m research.swing_run <comando>``):

* ``addestra-convalida``: le 40 configurazioni F1-1..F5-8 sui SOLI blocchi addestramento,
  convalida e addestramento + convalida (mai oltre 2019-12-31), caso decisivo (P = 200, K = 5,
  costi base, $2); controlli C1 (semi di 10.6, tutte e 40) e C2 (universo della famiglia, A1);
  scelta di UNA variante per famiglia (5.3 punto 2); DSR / reality check / SPA con N = 40
  (A2); cancelli G1-G10 con le soglie ESATTE di 8.1. Se nessuna famiglia li supera scrive
  "ESITO NULLO" e non produce finaliste.
* ``congela``: solo se almeno una famiglia ha superato tutti i cancelli; scrive ``finaliste.json``
  con ``freeze_finalists`` (modalita' "x"), legato a codice, impostazioni, manifest e giro di
  selezione. Rilegge il registro fisso dei giri (2.8): rifiuta un giro non registrato, non
  l'ultimo, o con altri giri di codice/dati diversi. Rifiuta in ogni altro caso.
* ``holdout``: richiede un ``finaliste.json`` valido e legato (codice, impostazioni e manifest uguali
  a quelli del giro); apre l'holdout UNA volta con ``load_snapshot`` (la seconda volta il motore
  rifiuta), valuta H1-H7 (8.2) e calcola nello stesso giro la prova su G4 (5.4, informativa).
* ``report``: tabelle Markdown dai risultati su disco, senza interpretazione.

Nessun LLM, nessuna rete, nessun import da ``tradingagents/broker/``. Il documento
``docs/PREREG_SWING.md`` e' congelato: ogni punto che lascia aperto e' marcato ``AMBIGUITA`` ed e'
risolto nel senso piu' prudente. Determinismo: ogni lavoro e' una funzione pura di (dati, job),
i semi sono quelli di 10.6, i risultati si raccolgono nell'ordine dei lavori; l'esito e' quindi
identico per qualsiasi ``--processi``.

Non toccano il mondo reale i test: percorsi (snapshot, giri, registro, finaliste) sono parametri
oppure costanti del motore sostituibili con monkeypatch.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import math
import sys
from collections.abc import Collection, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

if __package__ in (None, ""):  # esecuzione come script: la radice del repo serve agli import e ai processi figli
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
import pandas as pd

from research import (
    swing_engine as se,
    swing_f1_f2 as f12,
    swing_f3_f4 as f34,
    swing_f5_controls as f5,
    swing_stats as ss,
)

# --------------------------------------------------------------------------------------
# Costanti del prereg
# --------------------------------------------------------------------------------------

N_TRIALS = se.N_TRIALS  # 2.8: N = 40
FAMILIES = ("F1", "F2", "F3", "F4", "F5")
FAMILY_NUMBER = {f: i + 1 for i, f in enumerate(FAMILIES)}
SELECTION_BLOCKS = ("addestramento", "convalida", "addestramento+convalida")
CONT = "addestramento+convalida"
DECISIVE_SIZE, DECISIVE_K = 200.0, 5
SIZE_VARIANTS = ((100.0, 10), (400.0, 2))  # 3.2 (informative)
INFO_SCENARIOS = ("ottimistico", "base-1usd")  # 4.2 (informativi); "stress" serve a G6
BOOT_B, BOOT_L, BOOT_L_SENS = 2000, 20.0, 60.0  # 6.3
BOOT_SEED = (2, 0, 0, 3)  # 10.6: scopo 2, famiglia 0, configurazione 0, blocco 3

SEL_MIN_TRADES, SEL_MIN_WEEKS = 150, 40  # 5.3 punto 2

# 8.1: soglie dei cancelli
G1_TRADES_TRAIN, G1_TRADES_VALID, G1_WEEKS_TRAIN, G1_WEEKS_VALID = 150, 75, 40, 20
G2_MARGIN = 0.10
G3_DSR = 0.95
G4_P_SPA = 0.05
G5_P_C1 = 0.01
G7_NET_MIN, G7_EXC_MIN = 4, 3
G8_TOP_SHARE, G8_YEAR_MAX = 0.05, 0.50
G9_RATIO = 0.75
G10_MIN = 4
# 8.2: soglie dell'holdout
H1_TRADES, H1_WEEKS = 100, 30
H3_PSR = 0.90
H4_P_C1 = 0.025
H6_NET_MIN, H6_EXC_MIN = 5, 4
H7_TOP_SHARE = 0.05

WINDOWS_SEL: dict[str, tuple[str, str]] = {  # 8.1
    "W1": ("2006-01-01", "2008-12-31"), "W2": ("2009-01-01", "2011-12-31"),
    "W3": ("2012-01-01", "2014-12-31"), "W4": ("2015-01-01", "2017-12-31"),
    "W5": ("2018-01-01", "2019-12-31"),
}
WINDOWS_HOLD: dict[str, tuple[str, str]] = {
    "W6": ("2020-01-01", "2022-12-31"), "W7": ("2023-01-01", "2026-11-25"),
}

PICCOLO_TICKERS = (  # giro rapido: pochi strumenti (solo per i test e per le prove di funzionamento)
    "AAPL", "MSFT", "JPM", "XOM", "XLK", "XLF", "XLE", "SPY", "QQQ", "IWM", "TLT", "GLD",
)

_CODE_FILES = ("swing_engine", "swing_stats", "swing_f1_f2", "swing_f3_f4", "swing_f5_controls",
               "swing_run")
_EXTRA_CODE_FILES = {"walkforward": Path("tradingagents") / "quant" / "walkforward.py"}  # N10


class OrchestratorError(RuntimeError):
    """Rifiuto dell'orchestratore (precondizione del prereg non soddisfatta)."""


# --------------------------------------------------------------------------------------
# Griglie: ID, vettori di parametri (vicini di Hamming 1) e universi
# --------------------------------------------------------------------------------------

GRID_VECTORS: dict[str, tuple[str, tuple[Any, ...]]] = {}
for _cid, _trig, _ex, _un in f12.F1_GRID:
    GRID_VECTORS[_cid] = ("F1", (_trig, _ex, _un))
for _cid, _n, _m, _h in f12.F2_GRID:
    GRID_VECTORS[_cid] = ("F2", (_n, _m, _h))
for _cid, _v, _tr, _h in f34.F3_GRID:
    GRID_VECTORS[_cid] = ("F3", (_v, _tr, _h))
for _cid, _l, _k, _h in f34.F4_GRID:
    GRID_VECTORS[_cid] = ("F4", (_l, _k, _h))
for _cid, _l, _k, _h in f5.F5_GRID:
    GRID_VECTORS[_cid] = ("F5", (_l, _k, _h))
CONFIG_IDS: tuple[str, ...] = tuple(GRID_VECTORS)
assert len(CONFIG_IDS) == N_TRIALS and len(set(CONFIG_IDS)) == N_TRIALS


def family_of(config_id: str) -> str:
    return GRID_VECTORS[config_id][0]


def family_ids(family: str) -> list[str]:
    return [c for c in CONFIG_IDS if family_of(c) == family]


def build_rule(config_id: str, *, universe: Collection[str] | None = None, **override: float) -> Any:
    """La regola di un ID del prereg con l'universo di default (U_S, U_E, U_A) e override opzionali.

    ``universe`` (solo la prova su G4, 5.4): sostituisce i ticker ammessi dalla regola senza cambiare
    ``params`` (i parametri congelati restano quelli del prereg).
    """
    fam = family_of(config_id)
    if universe is not None and fam == "F5":
        raise OrchestratorError("F5 (azioni) non si prova su G4 (5.4)")
    if fam in ("F1", "F2"):
        return f12.make_rule(config_id, universe=universe, **override)
    if fam in ("F3", "F4"):
        return f34.make_rule(config_id, **({} if universe is None else {"universe": universe}),
                             **override)
    return f5.make_rule(config_id, **override)


def universe_name_of(rule: Any) -> str:
    return se.family_universe_name(rule.family, rule.params)


def survivorship_label(rule: Any) -> bool:
    """1.6: ogni universo che contiene G1 (U_S, U_A) porta l'etichetta "ottimistico"."""
    return universe_name_of(rule) in ("U_S", "U_A")


def assert_trades_in_universe(trades: pd.DataFrame, rule: Any) -> None:
    """B1: ogni trade deve stare nell'universo della configurazione (per tutte le 40)."""
    if trades.empty:
        return
    allowed = se.UNIVERSES[universe_name_of(rule)]
    outside = sorted(set(trades["ticker"]) - set(allowed))
    if outside:
        raise OrchestratorError(
            f"{rule.config_id}: trade fuori dall'universo {universe_name_of(rule)}: {outside}")


def c1_seed_key(config_id: str, block: str) -> tuple[int, int, int, int]:
    """10.6: (scopo 1 = C1, famiglia 1-5, configurazione 1-8, blocco 1-4), per TUTTE le famiglie."""
    if block not in se.BLOCK_ID:
        raise KeyError(f"blocco sconosciuto: {block!r}")
    fam = family_of(config_id)
    idx = family_ids(fam).index(config_id) + 1
    return (1, FAMILY_NUMBER[fam], idx, se.BLOCK_ID[block])


# --------------------------------------------------------------------------------------
# Impostazioni (picklable: servono anche ai processi figli)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Settings:
    snapshot: str
    tickers: dict[str, str]
    runs_dir: str
    ledger: str
    verify: bool = True
    blocks: dict[str, tuple[str, str]] = field(default_factory=lambda: dict(se.BLOCKS))
    piccolo: bool = False
    n_trials: int = N_TRIALS
    boot_B: int = BOOT_B  # manopola solo per i test: i risultati non conformi non si congelano
    boot_L: float = BOOT_L
    sel_min_trades: int = SEL_MIN_TRADES  # idem
    sel_min_weeks: int = SEL_MIN_WEEKS
    sensibilita_tutte: bool = False

    def __post_init__(self) -> None:
        if int(self.n_trials) != N_TRIALS:
            raise OrchestratorError(
                f"N = {self.n_trials}: la correzione decisiva usa N = {N_TRIALS} (2.8); nessun altro valore")

    def conforme_prereg(self) -> list[str]:
        """Motivi per cui questi risultati NON possono essere congelati (parametri non del prereg)."""
        why = []
        if self.piccolo:
            why.append("giro --piccolo (pochi strumenti)")
        if self.boot_B != BOOT_B or self.boot_L != BOOT_L:
            why.append(f"bootstrap B={self.boot_B}, L={self.boot_L} invece di {BOOT_B}, {BOOT_L:g}")
        if (self.sel_min_trades, self.sel_min_weeks) != (SEL_MIN_TRADES, SEL_MIN_WEEKS):
            why.append("soglie di ammissione alla scelta diverse da 5.3 punto 2")
        want = {k: list(v) for k, v in se.BLOCKS.items()}
        got = {k: list(v) for k, v in self.blocks.items()}
        if any(got.get(k) != want[k] for k in ("addestramento", "convalida", CONT, "holdout")):
            why.append("date dei blocchi diverse da 5.1")
        if not self.piccolo and set(self.tickers) != set(se.default_universe()):  # N3
            why.append("strumenti diversi dall'universo del prereg (1.1)")
        if not self.verify:  # N3
            why.append("verifica sha256 dello snapshot disattivata")
        return why

    def giro_settings(self) -> dict[str, Any]:
        """Le impostazioni che definiscono il giro (N4), senza percorsi: si congelano in finaliste.json
        e il comando ``holdout`` le ritrova identiche. Forma JSON, confrontabile con ``==``."""
        d = {"tickers": dict(sorted(self.tickers.items())),
             "blocks": {k: list(v) for k, v in sorted(self.blocks.items())},
             "n_trials": self.n_trials, "boot_B": self.boot_B, "boot_L": self.boot_L,
             "sel_min_trades": self.sel_min_trades, "sel_min_weeks": self.sel_min_weeks,
             "piccolo": self.piccolo, "verify": self.verify}
        return json.loads(json.dumps(d))


def piccolo_universe() -> dict[str, str]:
    full = se.default_universe()
    return {tk: full[tk] for tk in PICCOLO_TICKERS}


def make_settings(
    *, snapshot: Path | str | None = None, piccolo: bool = False, runs_dir: Path | str | None = None,
    ledger: Path | str | None = None, verify: bool = True, n_trials: int = N_TRIALS,
    **knobs: Any,
) -> Settings:
    base = Path(se.RESEARCH_DIR)
    return Settings(
        snapshot=str(snapshot if snapshot is not None else se.SNAPSHOT_DIR),
        tickers=piccolo_universe() if piccolo else se.default_universe(),
        runs_dir=str(runs_dir if runs_dir is not None
                     else (base / "giri_piccolo" if piccolo else se.RUNS_DIR)),
        ledger=str(ledger if ledger is not None
                   else (base / "registro_giri_piccolo.jsonl" if piccolo else se.LEDGER_PATH)),
        verify=verify, piccolo=piccolo, n_trials=n_trials, **knobs,
    )


def settings_to_dict(st: Settings) -> dict[str, Any]:
    d = asdict(st)
    d["blocks"] = {k: list(v) for k, v in st.blocks.items()}
    return d


def settings_from_dict(d: Mapping[str, Any]) -> Settings:
    d = dict(d)
    d["blocks"] = {k: (v[0], v[1]) for k, v in d["blocks"].items()}
    return Settings(**d)


# --------------------------------------------------------------------------------------
# Hash del prereg e del codice, registro dei giri (audit 15)
# --------------------------------------------------------------------------------------


def code_fingerprint() -> tuple[str, dict[str, str]]:
    """sha256 dei sorgenti swing (motore, statistiche, famiglie, orchestratore) e dei singoli file.

    N10: le righe si normalizzano (CRLF -> LF), cosi' l'hash non cambia tra Windows e Linux o per
    ``core.autocrlf``. Include anche ``tradingagents/quant/walkforward.py`` (``data_fingerprint`` e
    ``freeze_selection`` decidono l'impronta dei dati e il file delle finaliste).
    """
    here = Path(__file__).resolve().parent
    sources = {name: here / f"{name}.py" for name in _CODE_FILES}
    sources.update({name: here.parent / rel for name, rel in _EXTRA_CODE_FILES.items()})
    per_file, h = {}, hashlib.sha256()
    for name, path in sources.items():
        data = se.normalize_eol(path.read_bytes())
        per_file[name] = hashlib.sha256(data).hexdigest()
        h.update(name.encode("utf-8"))
        h.update(data)
    return h.hexdigest(), per_file


def read_ledger(path: Path | str) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.is_file():
        return []
    rows = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def _append_ledger(path: Path | str, row: Mapping[str, Any]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(se._jsonable(row), ensure_ascii=False) + "\n")


ROUND_KINDS = ("giro_selezione_avviato", "giro_selezione")


def registered_rounds(ledger: Path | str, piccolo: bool) -> dict[int, dict[str, Any]]:
    """I giri di selezione del registro, per numero (2.8, audit 15, N2).

    Un giro compare nel registro con la riga ``giro_selezione_avviato``, scritta PRIMA di calcolare
    qualsiasi risultato, e con la riga finale ``giro_selezione``: le due righe dello stesso numero si
    fondono. Un giro interrotto conta quindi come un giro.
    """
    rounds: dict[int, dict[str, Any]] = {}
    for r in read_ledger(ledger):
        n = r.get("numero_giro")
        if (r.get("kind") in ROUND_KINDS and isinstance(n, int) and not isinstance(n, bool)
                and bool(r.get("piccolo", False)) == bool(piccolo)):
            rounds.setdefault(n, {}).update({k: v for k, v in r.items() if v is not None})
    return rounds


def previous_rounds(ledger: Path | str, kind: str, piccolo: bool) -> int:
    if kind == "giro_selezione":
        rounds = registered_rounds(ledger, piccolo)
        return max(len(rounds), max(rounds, default=0))
    return sum(1 for r in read_ledger(ledger)
               if r.get("kind") == kind and bool(r.get("piccolo", False)) == bool(piccolo))


def check_fixed_ledger(settings: Settings) -> None:
    """N2: un giro vero (non ``--piccolo``) usa SOLO il registro fisso ``se.LEDGER_PATH``: un altro
    ``--registro`` o un altro profilo utente farebbe ripartire il conto dei giri da 1."""
    if settings.piccolo:
        return
    if Path(settings.ledger).resolve() != Path(se.LEDGER_PATH).resolve():
        raise OrchestratorError(
            f"registro dei giri {settings.ledger} diverso dal registro fisso {se.LEDGER_PATH}: il conto "
            "dei giri (2.8) si fa in un solo registro; --registro e' ammesso solo con --piccolo.")


def _new_run_dir(root: Path | str, prefix: str = "", now: datetime | None = None) -> Path:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    stamp = prefix + (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    path, k = root / stamp, 1
    while path.exists():
        k += 1
        path = root / f"{stamp}-{k}"
    path.mkdir()
    return path


def check_round_count(run_ledger: Path | str) -> dict[str, int]:
    """Audit 15: nel registro del giro ci sono esattamente 40 giri base per blocco (40 x blocchi)."""
    counts = dict.fromkeys(SELECTION_BLOCKS, 0)
    for r in read_ledger(run_ledger):
        if (r.get("config_id") in CONFIG_IDS and r.get("scenario") == "base"
                and float(r.get("size_eur", 0)) == DECISIVE_SIZE and r.get("offset") == 0
                and r.get("block") in counts):
            counts[r["block"]] += 1
    bad = {b: n for b, n in counts.items() if n != N_TRIALS}
    if bad:
        raise OrchestratorError(f"conteggio dei giri != 40 per blocco (audit 15): {bad}")
    return counts


# --------------------------------------------------------------------------------------
# Lavori (un giro del motore) e contesto dei processi
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Job:
    config_id: str
    block: str
    scenario: str = "base"
    size_eur: float = DECISIVE_SIZE
    max_positions: int = DECISIVE_K
    offset: int = 0
    delay: int = 1
    override: tuple[tuple[str, float], ...] = ()
    tag: str = ""
    c1: bool = False
    g4: bool = False  # prova di trasferibilita' su G4 (5.4, informativa)


@dataclass
class _Ctx:
    settings: Settings
    snap: Any
    c2_cache: dict = field(default_factory=dict)


_CTX: _Ctx | None = None


def _assert_pre_holdout(snap: Any) -> None:
    """Nessuna barra >= 2020-01-02 nei dati della selezione (0.3, audit 11)."""
    bad = [tk for tk, df in snap.data.items() if len(df) and df.index[-1] >= se.HOLDOUT_START]
    bad += [k for k, s in snap.aux.items() if len(s) and s.index[-1] >= se.HOLDOUT_START]
    if bad:
        raise OrchestratorError(f"dati oltre 2019-12-31 nella fase di selezione: {sorted(set(bad))}")


def _load(settings: Settings, *, holdout_unlocked: bool = False) -> Any:
    return se.load_snapshot(settings.snapshot, tickers=settings.tickers, verify=settings.verify,
                            holdout_unlocked=holdout_unlocked)


def _init_worker(settings: Settings) -> None:
    global _CTX
    snap = _load(settings)
    _assert_pre_holdout(snap)
    _CTX = _Ctx(settings, snap)


def _set_ctx(settings: Settings, snap: Any) -> None:
    global _CTX
    _CTX = _Ctx(settings, snap)


def _run_job(job: Job) -> dict[str, Any]:
    """Un giro del motore + metriche + benchmark (+ C1). Funzione pura di (dati, job)."""
    ctx = _CTX
    if ctx is None:
        raise OrchestratorError("contesto non inizializzato")
    st, snap = ctx.settings, ctx.snap
    if job.g4:
        return _run_g4_job(job, ctx)
    rule = build_rule(job.config_id, **dict(job.override))
    name = universe_name_of(rule)
    tks = [tk for tk in sorted(set(se.UNIVERSES[name]) | {"SPY"}) if tk in snap.data]
    sim_data = {tk: snap.data[tk] for tk in tks}
    groups = {tk: snap.groups[tk] for tk in tks}
    costs = se.make_costs(job.scenario)
    start, end = st.blocks[job.block]
    res = se.simulate_swing(
        sim_data, snap.aux, groups, rule, costs, start=start, end=end, size_eur=job.size_eur,
        max_positions=job.max_positions, rebalance_offset=job.offset, entry_delay=job.delay,
        holdout_unlocked=job.block == "holdout", block=job.block,
    )
    assert_trades_in_universe(res.trades, rule)
    key = (name, start, end)
    if key not in ctx.c2_cache:
        ctx.c2_cache[key] = se.c2_for_rule(sim_data, groups, res.calendar, rule)
    bench = se.benchmarks(res.daily, snap.aux["SPY"], ctx.c2_cache[key])
    metrics = se.compute_metrics(res, bench)
    metrics["size_thresholds"] = se.size_thresholds(res.trades, costs)
    c1 = None
    if job.c1:
        if res.trades.empty:
            c1 = {"errore": "nessun trade: C1 non calcolabile", "p": None}
        else:
            try:
                out = ss.c1_shift_test(res.trades, res.calendar, sim_data, costs,
                                       c1_seed_key(job.config_id, job.block), size_eur=job.size_eur)
                c1 = {k: out[k] for k in ("m_real", "p", "R", "T", "discarded_share",
                                          "flag_discard_over_10pct")}
            except ValueError as exc:
                c1 = {"errore": str(exc), "p": None}
    r = pd.Series(res.daily["r_t"].to_numpy(dtype=float), index=pd.DatetimeIndex(res.daily["date"]))
    return {"job": job, "result": res, "metrics": metrics, "r": r, "d": bench["d"], "c1": c1,
            "bench": {k: v for k, v in bench.items() if not isinstance(v, pd.Series)}}


G4_CALENDAR = "CSPX.L"  # 5.4: benchmark e calendario del blocco per la prova su G4


def g4_applicable(config_id: str) -> tuple[bool, str]:
    """5.4: la prova su G4 vale per le finaliste su ETF (F1 su U_E, F2, F3, F4); F5 e F1 su U_S no."""
    fam = family_of(config_id)
    if fam in ("F2", "F3", "F4"):
        return True, ""
    if fam == "F1" and universe_name_of(build_rule(config_id)) == "U_E":
        return True, ""
    return False, "la regola opera su azioni (5.4: solo regole su ETF)"


def _run_g4_job(job: Job, ctx: _Ctx) -> dict[str, Any]:
    """Prova di trasferibilita' su G4 (5.4): la regola CONGELATA sugli UCITS, costi UCITS, CSPX.L come
    benchmark e calendario, C2 sull'universo G4. VIX e SPY entrano come serie ausiliarie (valore <= t).
    Informativa: non produce alcun cancello."""
    st, snap = ctx.settings, ctx.snap
    g4 = sorted(tk for tk in se.UNIVERSES["G4"] if tk in snap.data)
    if G4_CALENDAR not in g4:
        raise OrchestratorError(f"G4: manca {G4_CALENDAR} (benchmark e calendario) tra i dati caricati")
    rule = build_rule(job.config_id, universe=se.UNIVERSES["G4"], **dict(job.override))
    sim_data = {tk: snap.data[tk] for tk in g4}
    groups = {tk: snap.groups[tk] for tk in g4}
    start, end = st.blocks[job.block]
    res = se.simulate_swing(
        sim_data, snap.aux, groups, rule, se.make_costs(job.scenario), start=start, end=end,
        size_eur=job.size_eur, max_positions=job.max_positions, rebalance_offset=job.offset,
        entry_delay=job.delay, holdout_unlocked=job.block == "holdout", block=job.block,
        calendar_key=G4_CALENDAR,
    )
    outside = sorted(set(res.trades["ticker"]) - set(g4)) if len(res.trades) else []
    if outside:
        raise OrchestratorError(f"{rule.config_id}: trade fuori da G4: {outside}")
    c2 = se.c2_equal_weight_returns(sim_data, groups, res.calendar, g4, "G4")
    bench = se.benchmarks(res.daily, snap.aux[G4_CALENDAR], c2)
    metrics = se.compute_metrics(res, bench)
    r = pd.Series(res.daily["r_t"].to_numpy(dtype=float), index=pd.DatetimeIndex(res.daily["date"]))
    return {"job": job, "result": res, "metrics": metrics, "r": r, "d": bench["d"], "c1": None,
            "bench": {k: v for k, v in bench.items() if not isinstance(v, pd.Series)}}


def execute_jobs(jobs: Sequence[Job], settings: Settings, processes: int) -> list[dict[str, Any]]:
    """Esegue i lavori e li restituisce NELL'ORDINE dei lavori: l'esito non dipende da ``processes``."""
    jobs = list(jobs)
    if not jobs:
        return []
    if processes <= 1:
        _init_worker(settings)
        try:
            return [_run_job(j) for j in jobs]
        finally:
            _reset_ctx()
    # il modulo importabile (anche con "python research/swing_run.py"): i processi figli lo importano per nome
    me = importlib.import_module("research.swing_run")

    with ProcessPoolExecutor(max_workers=processes, initializer=me._init_worker,
                             initargs=(settings,)) as ex:
        return list(ex.map(me._run_job, jobs, chunksize=1))


def _reset_ctx() -> None:
    global _CTX
    _CTX = None


def _write_out(out: Mapping[str, Any], run_dir: Path, ledger: str) -> None:
    res, job = out["result"], out["job"]
    if job.tag:  # le prove di sensibilita' non devono sovrascrivere i file del giro base
        res.meta["config_id"] = f"{job.config_id}+{job.tag}"
    se.write_run(res, run_dir, out["metrics"], ledger_path=ledger)


# --------------------------------------------------------------------------------------
# Scelta per famiglia (5.3 punto 2)
# --------------------------------------------------------------------------------------


def _hamming(a: Sequence[Any], b: Sequence[Any]) -> int:
    return sum(1 for x, y in zip(a, b, strict=True) if x != y)


def select_family(
    stats: Mapping[str, Mapping[str, Any]], vectors: Mapping[str, Sequence[Any]],
    min_trades: int = SEL_MIN_TRADES, min_weeks: int = SEL_MIN_WEEKS,
) -> dict[str, Any]:
    """Punteggio S_c = 0,5 x Sharpe_c + 0,5 x media Sharpe dei vicini di Hamming 1 (solo addestramento).

    ``stats[cid]`` = {"sharpe", "n_trades", "weeks"} dell'addestramento, nell'ordine della griglia.
    Ammessa solo la variante con >= ``min_trades`` trade e >= ``min_weeks`` settimane distinte. A
    parita' entro 1e-9 vince l'ID piu' basso (ordine della griglia). Nessuna ammessa: famiglia
    scartata per "prove insufficienti".

    AMBIGUITA 5.3: lo Sharpe di un vicino senza nessun trade (non definito, rendimento sempre 0)
    vale 0; uno Sharpe non finito con trade presenti rende non ammessa la variante.
    """
    ids = list(stats)
    scores: dict[str, dict[str, Any]] = {}
    for cid in ids:
        s = stats[cid]
        neigh = [o for o in ids if o != cid and _hamming(vectors[cid], vectors[o]) == 1]
        nvals, bad = [], False
        for o in neigh:
            so = stats[o]["sharpe"]
            if so is None or not math.isfinite(float(so)):
                if int(stats[o].get("n_trades", 0)) == 0:
                    nvals.append(0.0)
                else:
                    bad = True
            else:
                nvals.append(float(so))
        own = s["sharpe"]
        own_ok = own is not None and math.isfinite(float(own))
        motivo = ""
        if int(s["n_trades"]) < min_trades:
            motivo = f"trade {int(s['n_trades'])} < {min_trades}"
        elif int(s["weeks"]) < min_weeks:
            motivo = f"settimane {int(s['weeks'])} < {min_weeks}"
        elif not own_ok or bad or not nvals:
            motivo = "Sharpe non definito (propria o dei vicini)"
        score = (0.5 * float(own) + 0.5 * float(np.mean(nvals))) if own_ok and nvals else math.nan
        scores[cid] = {
            "sharpe": float(own) if own_ok else None, "n_trades": int(s["n_trades"]),
            "weeks": int(s["weeks"]), "vicini": neigh,
            "media_vicini": float(np.mean(nvals)) if nvals else None,
            "punteggio": score if math.isfinite(score) else None,
            "ammessa": motivo == "", "motivo": motivo,
        }
    eligible = [c for c in ids if scores[c]["ammessa"]]
    if not eligible:
        return {"scelta": None, "scartata": "prove insufficienti", "punteggi": scores}
    best = max(scores[c]["punteggio"] for c in eligible)
    chosen = next(c for c in ids if c in eligible and scores[c]["punteggio"] >= best - 1e-9)
    return {"scelta": chosen, "scartata": None, "punteggi": scores}


# --------------------------------------------------------------------------------------
# Vicini a +-20% (8.4)
# --------------------------------------------------------------------------------------


def neighbor_values(center: float, *, integer: bool) -> list[float]:
    """-20% e +20%; gli interi si arrotondano al piu' vicino diverso dal centro (8.4)."""
    lo, hi = center * 0.8, center * 1.2
    if not integer:
        return [round(lo, 10), round(hi, 10)]
    out = []
    for x, step in ((lo, -1), (hi, +1)):
        v = int(math.floor(x + 0.5))
        if v == int(center):
            v += step
        out.append(max(v, 1))
    return out


def neighbor_overrides(config_id: str) -> list[tuple[str, float]]:
    """Gli override ``(parametro, valore)`` dei vicini di 8.4, un parametro alla volta.

    I parametri che la variante non usa (SMA5 con uscita a tempo in F1, SMA200 dell'SPY senza
    filtro in F3) non si perturbano: il vicino sarebbe identico alla scelta.
    """
    fam, vec = GRID_VECTORS[config_id]
    params: list[tuple[str, float, bool]] = []  # (chiave di override, centro, intero?)
    if fam == "F1":
        trig, exit_kind, _ = vec
        params.append(("rsi_threshold", f12.RSI_THRESHOLD, True) if trig == "rsi2"
                      else ("down_days", f12.DOWN_DAYS, True))
        params.append(("trend_sma", f12.TREND_SMA, True))
        if exit_kind == "sma5":
            params += [("exit_sma", f12.EXIT_SMA, True), ("H", f12.F1_MAX_HOLD, True)]
        else:
            params.append(("H", f12.F1_TIME_HOLD, True))
    elif fam == "F2":
        n, m, h = vec
        params = [("N", n, True), ("m", m, False), ("H", h, True), ("atr_n", f12.ATR_N, True)]
    elif fam == "F3":
        v, trend, h = vec
        params = [("v", v, False), ("vix_sma", f34.VIX_SMA_WINDOW, True),
                  ("low_window", f34.LOW_WINDOW, True), ("H", h, True)]
        if trend == f34.TREND_SPY:
            params.append(("spy_sma", f34.TREND_SMA_WINDOW, True))
        params.append(("stop_mult", f34.STOP_ATR_MULT, False))
    elif fam == "F4":
        lb, k, h = vec
        params = [("L", lb, True), ("k", k, True), ("H", h, True)]
    else:
        lb, k, h = vec
        params = [("L", lb, True), ("k", k, True), ("H", h, True), ("sma_window", f5.SMA_WINDOW, True)]
    out: list[tuple[str, float]] = []
    for key, center, integer in params:
        for val in neighbor_values(center, integer=integer):
            out.append((key, int(val) if integer else float(val)))
    return out


# --------------------------------------------------------------------------------------
# Cancelli G1-G10 (8.1): ognuno restituisce valore, soglia ed esito
# --------------------------------------------------------------------------------------


def _fin(x: Any) -> bool:
    try:
        return x is not None and math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def _gate(gid: str, nome: str, valore: Any, soglia: Any, ok: bool, **extra: Any) -> dict[str, Any]:
    return {"id": gid, "nome": nome, "valore": valore, "soglia": soglia,
            "esito": "PASS" if ok else "FAIL", **extra}


def gate_g1(train: Mapping[str, Any], valid: Mapping[str, Any]) -> dict[str, Any]:
    val = {"trade_addestramento": int(train.get("n_trades", 0)),
           "trade_convalida": int(valid.get("n_trades", 0)),
           "settimane_addestramento": int(train.get("distinct_entry_weeks", 0)),
           "settimane_convalida": int(valid.get("distinct_entry_weeks", 0))}
    thr = {"trade_addestramento": G1_TRADES_TRAIN, "trade_convalida": G1_TRADES_VALID,
           "settimane_addestramento": G1_WEEKS_TRAIN, "settimane_convalida": G1_WEEKS_VALID}
    return _gate("G1", "Numero di trade", val, thr, all(val[k] >= thr[k] for k in thr))


def gate_g2(sharpe_minus_best: Any, sharpe_minus_best_valid: Any, ret_annual: Any,
            c2_ret_equal_exposure: Any) -> dict[str, Any]:
    val = {"sharpe_meno_miglior_benchmark": sharpe_minus_best,
           "sharpe_meno_miglior_benchmark_convalida": sharpe_minus_best_valid,
           "rendimento_annuo": ret_annual, "rendimento_c2_a_pari_esposizione": c2_ret_equal_exposure}
    thr = {"sharpe_meno_miglior_benchmark": f">= {G2_MARGIN}",
           "sharpe_meno_miglior_benchmark_convalida": "> 0",
           "rendimento_annuo": "> rendimento C2 a pari esposizione (e_medio x rendimento C2)"}
    ok = (all(_fin(x) for x in val.values()) and float(sharpe_minus_best) >= G2_MARGIN
          and float(sharpe_minus_best_valid) > 0.0 and float(ret_annual) > float(c2_ret_equal_exposure))
    return _gate("G2", "Batte i benchmark (SPY e C2 a pari volatilita')", val, thr, ok)


def gate_g3(dsr: Any) -> dict[str, Any]:
    return _gate("G3", "Sharpe deflazionato (N = 40)", dsr, f">= {G3_DSR}",
                 _fin(dsr) and float(dsr) >= G3_DSR)


def gate_g4(t_k: Any, crit: Any, p_spa: Any) -> dict[str, Any]:
    ok = _fin(t_k) and _fin(crit) and _fin(p_spa) and float(t_k) > float(crit) and float(p_spa) <= G4_P_SPA
    return _gate("G4", "Reality check max-t (40 prove) e SPA", {"t": t_k, "crit_maxt_95": crit,
                                                                 "p_spa": p_spa},
                 {"t": "> crit_maxt_95", "p_spa": f"<= {G4_P_SPA}"}, ok)


def gate_g5(p_c1: Any) -> dict[str, Any]:
    return _gate("G5", "Batte il caso (C1)", p_c1, f"<= {G5_P_C1}", _fin(p_c1) and float(p_c1) <= G5_P_C1)


def gate_g6(ret_annual_stress: Any, sharpe_stress: Any, sharpe_spy: Any) -> dict[str, Any]:
    ok = (_fin(ret_annual_stress) and _fin(sharpe_stress) and _fin(sharpe_spy)
          and float(ret_annual_stress) > 0.0 and float(sharpe_stress) > float(sharpe_spy))
    return _gate("G6", "Tenuta allo stress", {"rendimento_annuo": ret_annual_stress,
                                              "sharpe": sharpe_stress, "sharpe_spy": sharpe_spy},
                 {"rendimento_annuo": "> 0", "sharpe": "> sharpe_spy"}, ok)


def gate_g7(win_r: Mapping[str, Any], win_d: Mapping[str, Any]) -> dict[str, Any]:
    n_net = sum(1 for w in WINDOWS_SEL if _fin(win_r.get(w)) and float(win_r[w]) > 0.0)
    n_exc = sum(1 for w in WINDOWS_SEL if _fin(win_d.get(w)) and float(win_d[w]) > 0.0)
    return _gate("G7", "Sotto-periodi W1-W5",
                 {"finestre_con_rendimento_netto_positivo": n_net, "finestre_con_eccesso_positivo": n_exc},
                 {"finestre_con_rendimento_netto_positivo": f">= {G7_NET_MIN} su 5",
                  "finestre_con_eccesso_positivo": f">= {G7_EXC_MIN} su 5"},
                 n_net >= G7_NET_MIN and n_exc >= G7_EXC_MIN,
                 finestre_r={k: win_r.get(k) for k in WINDOWS_SEL},
                 finestre_d={k: win_d.get(k) for k in WINDOWS_SEL})


def gate_g8(trades: pd.DataFrame) -> dict[str, Any]:
    """Senza il miglior ceil(5%) dei trade, senza il ticker migliore, e nessun anno > 50% del P&L."""
    n = len(trades)
    thr = {"pnl_senza_miglior_5pct": "> 0", "pnl_senza_ticker_migliore": "> 0",
           "quota_anno_migliore": f"<= {G8_YEAR_MAX}"}
    if n == 0:
        return _gate("G8", "Non dipende da pochi trade", None, thr, False)
    pnl = trades["pnl_eur"].astype(float)
    k = math.ceil(G8_TOP_SHARE * n)
    no_top = float(pnl.sort_values(ascending=False).iloc[k:].sum())
    by_tk = trades.groupby("ticker")["pnl_eur"].sum()
    best = by_tk.idxmax()
    no_best_tk = float(pnl[trades["ticker"] != best].sum())
    total = float(pnl.sum())
    by_year = trades.groupby(pd.to_datetime(trades["exit_date"]).dt.year)["pnl_eur"].sum()
    share = float(by_year.max() / total) if total > 0 else math.inf  # AMBIGUITA: anno di uscita
    val = {"pnl_senza_miglior_5pct": no_top, "pnl_senza_ticker_migliore": no_best_tk,
           "quota_anno_migliore": share if math.isfinite(share) else None,
           "ticker_migliore": str(best), "trade_tolti": int(k)}
    ok = no_top > 0.0 and no_best_tk > 0.0 and total > 0.0 and share <= G8_YEAR_MAX
    return _gate("G8", "Non dipende da pochi trade", val, thr, ok)


def gate_g9(sharpe_choice: Any, neighbors: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Ogni vicino: Sharpe >= 0,75 x quello della scelta e P&L netto > 0."""
    thr = {"sharpe": f">= {G9_RATIO} x sharpe della scelta", "pnl": "> 0"}
    if not neighbors or not _fin(sharpe_choice):
        return _gate("G9", "Stabilita' +-20%", {"vicini": len(neighbors)}, thr, False)
    floor = G9_RATIO * float(sharpe_choice)
    bad = [n["label"] for n in neighbors
           if not (_fin(n.get("sharpe")) and _fin(n.get("pnl"))
                   and float(n["sharpe"]) >= floor and float(n["pnl"]) > 0.0)]
    return _gate("G9", "Stabilita' +-20%",
                 {"vicini": len(neighbors), "vicini_che_falliscono": bad,
                  "sharpe_minimo_richiesto": floor}, thr, not bad)


def gate_g10(family: str, sharpe_by_offset: Mapping[Any, Any], sharpe_spy: Any) -> dict[str, Any]:
    """Solo F4 e F5: Sharpe > Sharpe_SPY in >= 4 dei 5 sfasamenti (3.6)."""
    if family not in ("F4", "F5"):
        g = _gate("G10", "Calendario (solo F4 e F5)", None, "non applicabile", True)
        g["esito"] = "NA"
        return g
    n_ok = sum(1 for v in sharpe_by_offset.values()
               if _fin(v) and _fin(sharpe_spy) and float(v) > float(sharpe_spy))
    ok = len(sharpe_by_offset) == 5 and n_ok >= G10_MIN
    return _gate("G10", "Calendario (solo F4 e F5)",
                 {"sfasamenti_sopra_spy": n_ok, "sfasamenti": len(sharpe_by_offset),
                  "sharpe_per_sfasamento": {str(k): v for k, v in sharpe_by_offset.items()},
                  "sharpe_spy": sharpe_spy}, f">= {G10_MIN} su 5", ok)


def family_passes(gates: Sequence[Mapping[str, Any]]) -> bool:
    return len(gates) == 10 and all(g["esito"] in ("PASS", "NA") for g in gates)


def evaluate_gates(family: str, b: Mapping[str, Any]) -> list[dict[str, Any]]:
    """G1-G10 di una scelta dalla borsa di numeri ``b`` (vedi ``run_selection``)."""
    return [
        gate_g1(b["train"], b["valid"]),
        gate_g2(b["sharpe_minus_best"], b["sharpe_minus_best_valid"], b["ret_annual"],
                b["c2_ret_equal_exposure"]),
        gate_g3(b["dsr"]),
        gate_g4(b["t_k"], b["crit_maxt"], b["p_spa"]),
        gate_g5(b["p_c1"]),
        gate_g6(b["stress_ret_annual"], b["stress_sharpe"], b["stress_spy_sharpe"]),
        gate_g7(b["win_r"], b["win_d"]),
        gate_g8(b["trades"]),
        gate_g9(b["sharpe"], b["neighbors"]),
        gate_g10(family, b["offset_sharpes"], b["spy_sharpe"]),
    ]


# --------------------------------------------------------------------------------------
# Correzione per test multipli sulle 40 serie (6.2, 6.3)
# --------------------------------------------------------------------------------------


def _sr(d: np.ndarray) -> float:
    """SR giornaliero della serie d. AMBIGUITA 6.2: d identicamente nulla (nessun trade) -> 0."""
    sd = float(d.std(ddof=1)) if len(d) > 1 else 0.0
    return float(d.mean() / sd) if sd > 0 else 0.0


def multiple_testing(
    d_by_cfg: Mapping[str, pd.Series], *, n_trials: int = N_TRIALS, B: int = BOOT_B,
    L: float = BOOT_L,
) -> dict[str, Any]:
    """DSR (con sensibilita' N = 54), reality check max-t e SPA su TUTTE le serie d.

    ``stats`` rifiuta N != 40 e un numero di serie != 40 (``TrialCountError``, rilievo A2): non si
    puo' chiamare con le sole 5 scelte per famiglia.
    """
    ids = list(d_by_cfg)
    first = d_by_cfg[ids[0]].index
    for c in ids:
        if not d_by_cfg[c].index.equals(first):
            raise OrchestratorError(f"{c}: la serie d non e' sullo stesso calendario delle altre")
    arr = {c: d_by_cfg[c].to_numpy(dtype=float) for c in ids}
    if not all(np.all(np.isfinite(a)) for a in arr.values()):
        raise OrchestratorError("serie d non finita (SPY a varianza nulla?)")
    srs = np.array([_sr(arr[c]) for c in ids])
    dsr = {c: ss.deflated_sharpe(arr[c], srs, n_trials, sensitivity_N=ss.SENSITIVITY_N) for c in ids}
    D = np.vstack([arr[c] for c in ids])
    rc = ss.reality_check(D, B=B, L=L, seed_key=BOOT_SEED, N=n_trials)
    rc_sens = ss.reality_check(D, B=B, L=BOOT_L_SENS, seed_key=BOOT_SEED, N=n_trials)
    return {"ids": ids, "sr": {c: float(s) for c, s in zip(ids, srs, strict=True)}, "dsr": dsr,
            "rc": rc, "rc_sens": rc_sens}


# --------------------------------------------------------------------------------------
# addestra-convalida
# --------------------------------------------------------------------------------------


def _short(m: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("n_trades", "distinct_entry_weeks", "sharpe", "return_annual", "cagr", "max_drawdown",
            "exposure_mean", "pnl_eur", "ret_net_mean", "excess_ret_mean", "hit_rate",
            "profit_factor", "cost_total_eur", "time_in_market", "hold_median")
    out = {k: m.get(k) for k in keys}
    b = m.get("benchmarks", {})
    for k in ("w_spy", "spy_sharpe", "c2_sharpe", "sharpe_minus_best", "sharpe_minus_spy",
              "c2_ret_annual_equal_exposure", "c2_ret_annual_equal_vol"):
        out[k] = b.get(k)
    out["rejected"] = m.get("rejected", {})
    out["excluded"] = m.get("excluded", {})
    return out


def _windows(r: pd.Series, windows: Mapping[str, tuple[str, str]]) -> dict[str, float]:
    return se.window_sums(r, windows)


def _info_jobs(cid: str, *, delay_too: bool = True) -> list[Job]:
    jobs = [Job(cid, CONT, "stress", tag="stress")]
    jobs += [Job(cid, CONT, sc, tag=sc) for sc in INFO_SCENARIOS]
    jobs += [Job(cid, CONT, "base", size_eur=p, max_positions=k, tag=f"P{p:g}")
             for p, k in SIZE_VARIANTS]
    if delay_too:
        jobs.append(Job(cid, CONT, "base", delay=2, tag="d2"))
    return jobs


def _gate_jobs(cid: str) -> list[Job]:
    """Giri di G9 (vicini) e G10 (sfasamenti): solo per la scelta di una famiglia."""
    jobs = [Job(cid, CONT, override=((k, v),), tag=f"{k}{v:g}") for k, v in neighbor_overrides(cid)]
    if family_of(cid) in ("F4", "F5"):
        hold = int(build_rule(cid).params["H"])
        jobs += [Job(cid, CONT, offset=o, tag=f"o{o}") for o in f5.offsets_for(hold) if o != 0]
    return jobs


def run_selection(
    settings: Settings, *, processes: int = 4, repeat: bool = False, now: datetime | None = None,
) -> dict[str, Any]:
    """Fase A e B del prereg (5.3): addestramento, convalida, scelta per famiglia, cancelli."""
    if len(CONFIG_IDS) != N_TRIALS:
        raise OrchestratorError("le configurazioni non sono 40")
    prereg = se._prereg_sha256()  # verifica anche che il documento non sia stato toccato
    code_sha, code_files = code_fingerprint()
    check_fixed_ledger(settings)  # N2: un solo registro per i giri veri
    ledger = settings.ledger
    prev = previous_rounds(ledger, "giro_selezione", settings.piccolo)
    if prev and not repeat:
        raise OrchestratorError(
            f"esiste gia' {prev} giro di selezione nel registro: ogni altro giro va aggiunto a N e "
            "dichiarato (2.8). Per ripeterlo di proposito usare --giro-ripetuto.")
    if not settings.piccolo and (Path(se.FINALISTS_PATH).exists() or Path(se.HOLDOUT_OPENED_PATH).exists()):
        raise OrchestratorError("finaliste.json o holdout_aperto.json esistono: la selezione e' conclusa")
    number = prev + 1
    snap0 = _load(settings)  # lo snapshot e' valido (manifest compreso) prima di calcolare qualsiasi cosa
    _assert_pre_holdout(snap0)
    manifest_sha = se.manifest_sha256(settings.snapshot) if settings.verify else None
    data_fp = se.data_fingerprint(snap0.data, se.FINGERPRINT_START, str(se.SELECTION_END.date()))
    run_dir = _new_run_dir(settings.runs_dir, now=now)
    run_ledger = run_dir / "registro_giri.jsonl"
    # N2: il giro si registra PRIMA di calcolare un solo risultato. Un giro interrotto lascia questa
    # riga: il giro dopo e' il n. 2 e serve --giro-ripetuto (2.8: ogni giro in piu' va contato).
    _append_ledger(ledger, {
        "kind": "giro_selezione_avviato", "numero_giro": number, "prereg_sha256": prereg,
        "code_sha256": code_sha, "manifest_sha256": manifest_sha, "data_fingerprint": data_fp,
        "data": (now or datetime.now()).isoformat(timespec="seconds"), "piccolo": settings.piccolo,
        "run_dir": str(run_dir), "n_prove": settings.n_trials,
    })

    # ---- fase 1: 40 configurazioni x 3 blocchi, caso decisivo (C1 sul giro continuo) ----
    jobs1 = [Job(c, blk, c1=(blk == CONT)) for blk in SELECTION_BLOCKS for c in CONFIG_IDS]
    outs1 = execute_jobs(jobs1, settings, processes)
    for o in outs1:
        _write_out(o, run_dir, ledger)
    by = {(o["job"].config_id, o["job"].block): o for o in outs1}
    counts = check_round_count(run_ledger)

    # ---- statistiche sulle 40 serie del giro continuo ----
    mt = multiple_testing({c: by[(c, CONT)]["d"] for c in CONFIG_IDS}, n_trials=settings.n_trials,
                          B=settings.boot_B, L=settings.boot_L)
    rc, rc_s = mt["rc"], mt["rc_sens"]
    ix = {c: i for i, c in enumerate(mt["ids"])}

    # ---- scelta per famiglia (solo addestramento) ----
    selection: dict[str, Any] = {}
    for fam in FAMILIES:
        ids = family_ids(fam)
        stats = {c: {"sharpe": by[(c, "addestramento")]["metrics"].get("sharpe"),
                     "n_trades": by[(c, "addestramento")]["metrics"].get("n_trades", 0),
                     "weeks": by[(c, "addestramento")]["metrics"].get("distinct_entry_weeks", 0)}
                 for c in ids}
        selection[fam] = select_family(stats, {c: GRID_VECTORS[c][1] for c in ids},
                                       settings.sel_min_trades, settings.sel_min_weeks)
    chosen = {fam: s["scelta"] for fam, s in selection.items() if s["scelta"]}

    # ---- fase 2: sensibilita' e giri di G6, G9, G10 per le scelte ----
    info_ids = list(CONFIG_IDS) if settings.sensibilita_tutte else list(chosen.values())
    jobs2: list[Job] = []
    for cid in info_ids:
        jobs2 += _info_jobs(cid)
    for cid in chosen.values():
        jobs2 += _gate_jobs(cid)
    # le sensibilita' "stress" di tutte e 40 coprono anche G6 delle scelte: nessun giro doppio
    jobs2 = list(dict.fromkeys(jobs2))
    outs2 = execute_jobs(jobs2, settings, processes)
    for o in outs2:
        _write_out(o, run_dir, ledger)
    by2 = {(o["job"].config_id, o["job"].tag): o for o in outs2}

    # ---- cancelli ----
    famiglie: dict[str, Any] = {}
    for fam, cid in chosen.items():
        base = by[(cid, CONT)]
        m = base["metrics"]
        bn = m["benchmarks"]
        valid_m, train_m = by[(cid, "convalida")]["metrics"], by[(cid, "addestramento")]["metrics"]
        stress = by2[(cid, "stress")]
        nb = []
        for k, v in neighbor_overrides(cid):
            o = by2[(cid, f"{k}{v:g}")]
            nb.append({"label": f"{k}={v:g}", "sharpe": o["metrics"].get("sharpe"),
                       "pnl": o["metrics"].get("pnl_eur")})
        offs: dict[Any, Any] = {}
        if fam in ("F4", "F5"):
            hold = int(build_rule(cid).params["H"])
            for o in f5.offsets_for(hold):
                offs[o] = m.get("sharpe") if o == 0 else by2[(cid, f"o{o}")]["metrics"].get("sharpe")
        bag = {
            "train": train_m, "valid": valid_m,
            "sharpe_minus_best": bn.get("sharpe_minus_best"),
            "sharpe_minus_best_valid": valid_m.get("benchmarks", {}).get("sharpe_minus_best"),
            "ret_annual": m.get("return_annual"), "c2_ret_equal_exposure":
                bn.get("c2_ret_annual_equal_exposure"),
            "dsr": mt["dsr"][cid]["dsr"], "t_k": float(rc["t"][ix[cid]]),
            "crit_maxt": rc["crit_maxt"], "p_spa": rc["p_spa"],
            "p_c1": (base["c1"] or {}).get("p"),
            "stress_ret_annual": stress["metrics"].get("return_annual"),
            "stress_sharpe": stress["metrics"].get("sharpe"),
            "stress_spy_sharpe": stress["bench"].get("spy_sharpe"),
            "win_r": _windows(base["r"], WINDOWS_SEL), "win_d": _windows(base["d"], WINDOWS_SEL),
            "trades": base["result"].trades, "sharpe": m.get("sharpe"), "neighbors": nb,
            "offset_sharpes": offs, "spy_sharpe": bn.get("spy_sharpe"),
        }
        gates = evaluate_gates(fam, bag)
        famiglie[fam] = {
            "config_id": cid, "params": dict(build_rule(cid).params), "gates": gates,
            "passa": family_passes(gates), "dsr": mt["dsr"][cid]["dsr"],
            "dsr_n54": mt["dsr"][cid].get("sensitivity", {}).get("dsr"),
            "rc": {"t": float(rc["t"][ix[cid]]), "significativa": bool(rc["significant"][ix[cid]]),
                   "crit_maxt": rc["crit_maxt"], "p_spa": rc["p_spa"], "p_maxt": rc["p_maxt"],
                   "L60": {"significativa": bool(rc_s["significant"][ix[cid]]),
                           "crit_maxt": rc_s["crit_maxt"], "p_spa": rc_s["p_spa"]}},
            "ottimistico_survivorship": survivorship_label(build_rule(cid)),
            "sensibilita": {tag: _short(by2[(cid, tag)]["metrics"])
                            for tag in ("stress", *INFO_SCENARIOS, *(f"P{p:g}" for p, _ in SIZE_VARIANTS), "d2")
                            if (cid, tag) in by2},
            "esclusi": m.get("excluded", {}),
        }
    promosse = [f for f, v in famiglie.items() if v["passa"]]
    esito = "FAMIGLIE PROMOSSE: " + ", ".join(promosse) if promosse else "ESITO NULLO"

    configs: dict[str, Any] = {}
    for cid in CONFIG_IDS:
        rule = build_rule(cid)
        o = by[(cid, CONT)]
        configs[cid] = {
            "famiglia": family_of(cid), "universo": universe_name_of(rule),
            "params": dict(rule.params), "ottimistico_survivorship": survivorship_label(rule),
            "blocchi": {blk: _short(by[(cid, blk)]["metrics"]) for blk in SELECTION_BLOCKS},
            "c1": o["c1"], "p_c1": (o["c1"] or {}).get("p"),
            "sr_d": mt["sr"][cid], "dsr": mt["dsr"][cid]["dsr"],
            "dsr_n54": mt["dsr"][cid].get("sensitivity", {}).get("dsr"),
            "rc_t": float(rc["t"][ix[cid]]), "rc_significativa": bool(rc["significant"][ix[cid]]),
            "size_thresholds": o["metrics"].get("size_thresholds", {}),
        }

    all_bars = [df.index[-1] for df in snap0.data.values() if len(df)]
    payload = {
        "versione": 1, "kind": "selezione", "esito": esito, "numero_giro": number,
        "n_prove": settings.n_trials, "prereg_sha256": prereg, "code_sha256": code_sha,
        "code_files": code_files, "data": (now or datetime.now()).isoformat(timespec="seconds"),
        "manifest_sha256": manifest_sha, "data_fingerprint": data_fp,
        "piccolo": settings.piccolo, "settings": settings_to_dict(settings),
        "taglio": str(se.SELECTION_END.date()),
        "ultima_barra_letta": str(max(all_bars).date()) if all_bars else None,
        "run_dir": str(run_dir), "conteggio_giri": counts, "configs": configs,
        "selezione": selection, "famiglie": famiglie, "promosse": promosse,
        "statistiche": {"B": settings.boot_B, "L": settings.boot_L, "L_sensibilita": BOOT_L_SENS,
                        "N": settings.n_trials, "N_sensibilita": ss.SENSITIVITY_N,
                        "crit_maxt": rc["crit_maxt"], "p_spa": rc["p_spa"], "t_spa": rc["t_spa"],
                        "p_spa_L60": rc_s["p_spa"], "crit_maxt_L60": rc_s["crit_maxt"],
                        "T": rc["T"], "K": rc["K"]},
    }
    (run_dir / "selezione.json").write_text(
        json.dumps(se._jsonable(payload), indent=2, ensure_ascii=False), encoding="utf-8")
    (run_dir / "ESITO.txt").write_text(esito + "\n", encoding="utf-8")
    _append_ledger(ledger, {
        "kind": "giro_selezione", "numero_giro": number, "prereg_sha256": prereg,
        "code_sha256": code_sha, "manifest_sha256": manifest_sha, "data_fingerprint": data_fp,
        "data": payload["data"], "piccolo": settings.piccolo,
        "run_dir": str(run_dir), "n_prove": settings.n_trials, "esito": esito,
        "famiglie_promosse": promosse,
    })
    return payload


# --------------------------------------------------------------------------------------
# congela
# --------------------------------------------------------------------------------------


def _latest(root: Path | str, filename: str, prefix: str = "") -> Path | None:
    p = Path(root)
    if not p.is_dir():
        return None
    dirs = sorted(d for d in p.iterdir() if d.is_dir() and d.name.startswith(prefix)
                  and (d / filename).is_file())
    return dirs[-1] if dirs else None


def load_selection(giro_dir: Path | str) -> dict[str, Any]:
    f = Path(giro_dir) / "selezione.json"
    if not f.is_file():
        raise OrchestratorError(f"manca selezione.json in {giro_dir}")
    return json.loads(f.read_text(encoding="utf-8"))


def check_ledger_for_freeze(sel: Mapping[str, Any], giro_dir: Path | str, st: Settings) -> None:
    """N2 (2.8: ogni giro in piu' va contato, N non puo' cambiare): ``congela`` rilegge il registro FISSO.

    Rifiuta se il giro non e' registrato li' (con la sua cartella), se non e' l'ultimo, se il codice
    registrato non e' quello del giro, o se un altro giro non ``--piccolo`` (anche interrotto) ha un
    codice, un manifest o un'impronta dei dati diversi: sarebbero prove in piu' non contate in N = 40.
    """
    check_fixed_ledger(st)
    rounds = registered_rounds(se.LEDGER_PATH, piccolo=False)
    n = sel.get("numero_giro")
    mine = rounds.get(n) if isinstance(n, int) else None
    if (mine is None or not mine.get("run_dir")
            or Path(mine["run_dir"]).resolve() != Path(giro_dir).resolve()):
        raise OrchestratorError(
            f"il giro n. {n} ({giro_dir}) non risulta nel registro fisso {se.LEDGER_PATH}: "
            "si congela solo un giro registrato (2.8)")
    if mine.get("code_sha256") != sel.get("code_sha256"):
        raise OrchestratorError(f"il codice registrato per il giro n. {n} non e' quello di selezione.json")
    last = max(rounds)
    if n != last:
        raise OrchestratorError(
            f"il giro n. {n} non e' l'ultimo: nel registro c'e' il giro n. {last}. Ogni giro in piu' va "
            "contato (2.8): si congela solo l'ultimo giro, e solo se gli altri hanno lo stesso codice.")
    keys = ("code_sha256", "manifest_sha256", "data_fingerprint")
    different = sorted(k for k, r in rounds.items()
                       if k != n and any(r.get(x) != sel.get(x) for x in keys))
    if different:
        raise OrchestratorError(
            f"i giri n. {different} hanno un codice, un manifest o un'impronta dei dati diversi da quelli del "
            f"giro n. {n}: sono prove in piu' non contate in N = 40 (2.8). N non puo' cambiare: "
            "il giro non si congela e la ripetizione va dichiarata.")


def freeze_binding(
    st: Settings, *, code_sha: str, code_files: Mapping[str, str], manifest_sha: str | None,
    selezione_sha: str | None = None, run_dir: str | None = None, numero_giro: int | None = None,
) -> dict[str, Any]:
    """I campi che legano ``finaliste.json`` al codice, allo snapshot e al giro di selezione (N3, N4)."""
    extra: dict[str, Any] = {"code_sha256": code_sha, "code_files": dict(code_files),
                             "giro_settings": st.giro_settings()}
    if manifest_sha is not None:
        extra["manifest_sha256"] = manifest_sha
    if selezione_sha is not None:
        extra.update({"selezione_sha256": selezione_sha, "run_dir": run_dir, "numero_giro": numero_giro})
    return extra


def run_congela(giro_dir: Path | str | None = None, *, giri_dir: Path | str | None = None) -> Path:
    """Scrive ``finaliste.json`` solo se almeno una famiglia ha superato TUTTI i cancelli."""
    if giro_dir is None:
        giro_dir = _latest(giri_dir if giri_dir is not None else se.RUNS_DIR, "selezione.json")
        if giro_dir is None:
            raise OrchestratorError("nessun giro di selezione trovato: eseguire prima addestra-convalida")
    sel = load_selection(giro_dir)
    if sel.get("kind") != "selezione":
        raise OrchestratorError("selezione.json non valido")
    st = settings_from_dict(sel["settings"])
    famiglie = sel.get("famiglie", {})
    # i cancelli si ricalcolano dai singoli esiti: "promosse" da solo non basta
    promosse = [f for f, v in famiglie.items() if family_passes(v.get("gates", []))]
    if not promosse:
        raise OrchestratorError(
            "ESITO NULLO: nessuna famiglia ha superato tutti i cancelli G1-G10. Non si congela nulla "
            "e l'holdout resta chiuso (5.3 punto 4).")
    if sorted(promosse) != sorted(sel.get("promosse", [])):
        raise OrchestratorError("selezione.json incoerente: l'elenco delle promosse non coincide con i cancelli")
    why = st.conforme_prereg()
    if why:
        raise OrchestratorError("risultati non conformi al prereg, non si congelano: " + "; ".join(why))
    if sel.get("prereg_sha256") != se._prereg_sha256():
        raise OrchestratorError("lo sha256 del prereg e' cambiato dopo il giro di selezione")
    code_sha, code_files = code_fingerprint()
    if sel.get("code_sha256") != code_sha:
        raise OrchestratorError("il codice swing e' cambiato dopo il giro di selezione: rifare il giro (2.8)")
    check_ledger_for_freeze(sel, giro_dir, st)  # N2
    ranked = sorted(promosse, key=lambda f: (-float(famiglie[f]["dsr"]), famiglie[f]["config_id"]))[:2]
    entries = []
    for fam in ranked:
        cid = famiglie[fam]["config_id"]
        rule = build_rule(cid)
        if se._norm_params(rule.params) != se._norm_params(famiglie[fam]["params"]):
            raise OrchestratorError(f"{cid}: parametri del giro diversi da quelli attuali")
        entries.append({"config_id": cid, "family": fam, "params": dict(rule.params)})
    snap = _load(st)
    _assert_pre_holdout(snap)
    manifest_sha = se.manifest_sha256(st.snapshot)  # N3: lo snapshot e' quello del giro di selezione
    if sel.get("manifest_sha256") != manifest_sha:
        raise OrchestratorError("manifest.json cambiato dopo il giro di selezione: lo snapshot non e' lo stesso")
    data_fp = se.data_fingerprint(snap.data, se.FINGERPRINT_START, str(se.SELECTION_END.date()))
    if sel.get("data_fingerprint") != data_fp:
        raise OrchestratorError("i dati dello snapshot sono cambiati dopo il giro di selezione")
    extra = freeze_binding(
        st, code_sha=code_sha, code_files=code_files, manifest_sha=manifest_sha,
        selezione_sha=se.sha256_text(Path(giro_dir) / "selezione.json"), run_dir=str(Path(giro_dir)),
        numero_giro=sel.get("numero_giro"))
    try:
        return se.freeze_finalists(entries, snap.data, extra=extra)
    except FileExistsError as exc:
        raise OrchestratorError("finaliste.json esiste gia': non si sovrascrive") from exc


# --------------------------------------------------------------------------------------
# holdout
# --------------------------------------------------------------------------------------


def holdout_criteria(
    *, n_trades: Any, weeks: Any, sharpe: Any, sharpe_spy: Any, sharpe_c2: Any, ret_annual: Any,
    c2_ret_equal_exposure: Any, psr: Any, p_c1: Any, stress_ret_annual: Any,
    win_r: Mapping[str, Any], win_d: Mapping[str, Any], trades: pd.DataFrame,
) -> list[dict[str, Any]]:
    """H1-H7 (8.2), con soglie esatte."""
    h1 = _gate("H1", "Numero di trade", {"trade": n_trades, "settimane": weeks},
               {"trade": f">= {H1_TRADES}", "settimane": f">= {H1_WEEKS}"},
               _fin(n_trades) and _fin(weeks) and n_trades >= H1_TRADES and weeks >= H1_WEEKS)
    best = max(float(sharpe_spy), float(sharpe_c2)) if _fin(sharpe_spy) and _fin(sharpe_c2) else math.nan
    h2 = _gate("H2", "Batte i benchmark",
               {"sharpe": sharpe, "miglior_sharpe_benchmark": best, "rendimento_annuo": ret_annual,
                "rendimento_c2_a_pari_esposizione": c2_ret_equal_exposure},
               {"sharpe": "> miglior_sharpe_benchmark", "rendimento_annuo": "> rendimento C2 a pari esposizione"},
               _fin(sharpe) and _fin(best) and _fin(ret_annual) and _fin(c2_ret_equal_exposure)
               and float(sharpe) > best and float(ret_annual) > float(c2_ret_equal_exposure))
    h3 = _gate("H3", "Sharpe credibilmente positivo (PSR)", psr, f">= {H3_PSR}",
               _fin(psr) and float(psr) >= H3_PSR)
    h4 = _gate("H4", "Batte il caso (C1)", p_c1, f"<= {H4_P_C1}", _fin(p_c1) and float(p_c1) <= H4_P_C1)
    h5 = _gate("H5", "Tenuta allo stress", stress_ret_annual, "> 0",
               _fin(stress_ret_annual) and float(stress_ret_annual) > 0.0)
    wins = (*WINDOWS_SEL, *WINDOWS_HOLD)
    n_net = sum(1 for w in wins if _fin(win_r.get(w)) and float(win_r[w]) > 0.0)
    n_exc = sum(1 for w in wins if _fin(win_d.get(w)) and float(win_d[w]) > 0.0)
    h6 = _gate("H6", "Sotto-periodi W1-W7",
               {"finestre_con_rendimento_netto_positivo": n_net, "finestre_con_eccesso_positivo": n_exc},
               {"finestre_con_rendimento_netto_positivo": f">= {H6_NET_MIN} su 7",
                "finestre_con_eccesso_positivo": f">= {H6_EXC_MIN} su 7"},
               n_net >= H6_NET_MIN and n_exc >= H6_EXC_MIN,
               finestre_r={w: win_r.get(w) for w in wins}, finestre_d={w: win_d.get(w) for w in wins})
    n = len(trades)
    if n:
        k = math.ceil(H7_TOP_SHARE * n)
        rest = float(trades["pnl_eur"].astype(float).sort_values(ascending=False).iloc[k:].sum())
    else:
        k, rest = 0, math.nan
    h7 = _gate("H7", "Non dipende da pochi trade", {"pnl_senza_miglior_5pct": rest, "trade_tolti": k},
               "> 0", n > 0 and rest > 0.0)
    return [h1, h2, h3, h4, h5, h6, h7]


def check_finalists_binding(info: Mapping[str, Any], settings: Settings) -> tuple[str, dict[str, str]]:
    """N3, N4: ``finaliste.json`` deve essere legato al codice, alle impostazioni e allo snapshot del
    giro di selezione, e l'holdout li ritrova identici. Tutto prima dell'apertura: se qualcosa non
    torna l'holdout resta chiuso. Restituisce (code_sha256, code_files) del codice attuale."""
    extra = info["extra"]
    missing = [k for k in ("code_sha256", "giro_settings", "manifest_sha256") if k not in extra]
    if missing:
        raise se.HoldoutLocked(
            f"finaliste.json non e' legato al giro di selezione (mancano {missing}): si congela con "
            "il comando congela")
    code_sha, code_files = code_fingerprint()
    if extra["code_sha256"] != code_sha:
        changed = sorted(k for k in code_files if (extra.get("code_files") or {}).get(k) != code_files[k])
        raise se.HoldoutLocked(
            "il codice swing e' cambiato dopo il congelamento di finaliste.json (file diversi: "
            f"{changed or 'non determinabili'}): l'holdout resta chiuso (5.3 punto 5)")
    if extra["giro_settings"] != settings.giro_settings():
        raise se.HoldoutLocked("le impostazioni dell'holdout (strumenti, blocchi, soglie) differiscono "
                               "da quelle del giro congelato in finaliste.json")
    if not settings.verify:
        raise se.HoldoutLocked("l'holdout richiede la verifica sha256 dello snapshot (verify=True)")
    if se.manifest_sha256(settings.snapshot) != extra["manifest_sha256"]:
        raise se.HoldoutLocked("manifest.json diverso da quello congelato in finaliste.json")
    sel_sha = extra.get("selezione_sha256")
    if sel_sha is not None:
        f = Path(str(extra.get("run_dir") or "")) / "selezione.json"
        if not f.is_file() or se.sha256_text(f) != sel_sha:
            raise se.HoldoutLocked("selezione.json del giro congelato manca o e' stato modificato")
    return code_sha, code_files


def _has_g4(snap: Any) -> bool:
    return G4_CALENDAR in snap.data and any(tk in snap.data for tk in se.UNIVERSES["G4"])


def run_holdout(settings: Settings, *, now: datetime | None = None) -> dict[str, Any]:
    """Apre l'holdout UNA volta (``load_snapshot`` con il flag) e valuta H1-H7 delle finaliste.

    Tutti i controlli che non servono l'holdout si fanno PRIMA dell'apertura (finaliste valide,
    legate a codice, impostazioni e manifest del giro, parametri uguali a quelli congelati, impronte
    dei dati, cartelle scrivibili, giri W1-W5 e convalida G4): se qualcosa va storto dopo, l'holdout
    e' gia' aperto e un secondo giro e' ammesso solo per un difetto del motore (5.3 punto 5).
    La prova di trasferibilita' su G4 (5.4, N5) e' INFORMATIVA e si calcola in questo stesso giro:
    convalida 2015-2019 prima dell'apertura, 2020-2026 subito dopo. L'esecuzione e' in un solo processo.
    """
    info = se.load_finalists()  # HoldoutLocked se manca o non e' valido: nessun holdout senza finaliste
    if Path(se.HOLDOUT_OPENED_PATH).exists():
        raise se.HoldoutAlreadyOpened("holdout_aperto.json esiste: l'holdout e' gia' stato aperto (5.3)")
    prereg = se._prereg_sha256()
    code_sha, code_files = check_finalists_binding(info, settings)  # N3, N4
    finalists = list(info["finalists"].values())
    for e in finalists:
        rule = build_rule(e["config_id"])
        if se._norm_params(rule.params) != e["params"]:
            raise se.HoldoutLocked(f"{e['config_id']}: parametri attuali diversi da quelli congelati")
    pre = _load(settings)
    _assert_pre_holdout(pre)
    se._check_data_matches_freeze(pre.data, info, whole=True)
    run_dir = _new_run_dir(settings.runs_dir, prefix="holdout-", now=now)

    # W1-W5 e il w dell'intero blocco: giri sul blocco continuo, ancora pre-holdout
    _set_ctx(settings, pre)
    g4: dict[str, dict[str, Any]] = {}
    try:
        pre_outs = {e["config_id"]: _run_job(Job(e["config_id"], CONT)) for e in finalists}
        # prova su G4, parte di convalida (5.4): prima dell'apertura, cosi' un errore non brucia l'holdout
        for e in finalists:
            cid = e["config_id"]
            ok, why = g4_applicable(cid)
            if not ok:
                g4[cid] = {"applicabile": False, "motivo": why}
            elif not _has_g4(pre):
                g4[cid] = {"applicabile": False,
                           "motivo": f"nessuno strumento G4 (con {G4_CALENDAR}) nel giro"}
            else:
                o = _run_job(Job(cid, "convalida", tag="G4", g4=True))
                _write_out(o, run_dir, settings.ledger)
                g4[cid] = {"applicabile": True, "convalida": _short(o["metrics"])}
    finally:
        _reset_ctx()

    snap = _load(settings, holdout_unlocked=True)  # UNICA apertura: scrive holdout_aperto.json
    results: dict[str, Any] = {}
    try:
        _set_ctx(settings, snap)
        for e in finalists:
            cid, fam = e["config_id"], e["family"]
            jobs = [Job(cid, "holdout", c1=True), Job(cid, "holdout", "stress", tag="stress")]
            jobs += [Job(cid, "holdout", sc, tag=sc) for sc in INFO_SCENARIOS]
            jobs += [Job(cid, "holdout", size_eur=p, max_positions=k, tag=f"P{p:g}")
                     for p, k in SIZE_VARIANTS]
            jobs.append(Job(cid, "holdout", delay=2, tag="d2"))
            if fam in ("F4", "F5"):
                hold = int(build_rule(cid).params["H"])
                jobs += [Job(cid, "holdout", offset=o, tag=f"o{o}") for o in f5.offsets_for(hold) if o != 0]
            outs = {j.tag: _run_job(j) for j in jobs}
            for o in outs.values():
                _write_out(o, run_dir, settings.ledger)
            base, stress = outs[""], outs["stress"]
            m, bn = base["metrics"], base["metrics"]["benchmarks"]
            win_r = {**_windows(pre_outs[cid]["r"], WINDOWS_SEL), **_windows(base["r"], WINDOWS_HOLD)}
            win_d = {**_windows(pre_outs[cid]["d"], WINDOWS_SEL), **_windows(base["d"], WINDOWS_HOLD)}
            psr = ss.probabilistic_sharpe(base["r"].to_numpy(dtype=float))
            crit = holdout_criteria(
                n_trades=m.get("n_trades", 0), weeks=m.get("distinct_entry_weeks", 0),
                sharpe=m.get("sharpe"), sharpe_spy=bn.get("spy_sharpe"), sharpe_c2=bn.get("c2_sharpe"),
                ret_annual=m.get("return_annual"),
                c2_ret_equal_exposure=bn.get("c2_ret_annual_equal_exposure"), psr=psr["psr"],
                p_c1=(base["c1"] or {}).get("p"), stress_ret_annual=stress["metrics"].get("return_annual"),
                win_r=win_r, win_d=win_d, trades=base["result"].trades)
            passa = all(g["esito"] == "PASS" for g in crit)
            g4_cid = dict(g4.get(cid, {"applicabile": False, "motivo": "non eseguita"}))
            if g4_cid.get("applicabile"):  # 5.4: informativa, un errore qui non tocca i criteri H1-H7
                try:
                    og4 = _run_job(Job(cid, "holdout", tag="G4", g4=True))
                    _write_out(og4, run_dir, settings.ledger)
                    g4_cid["holdout"] = _short(og4["metrics"])
                except Exception as exc:  # noqa: BLE001
                    g4_cid["holdout_errore"] = repr(exc)
            results[cid] = {
                "config_id": cid, "family": fam, "criteri": crit, "passa": passa,
                "esito": "PROMOSSA A DEMO" if passa else "SCARTATA NELL'HOLDOUT",
                "psr": psr, "c1": base["c1"], "metriche": _short(m),
                "sensibilita": {t: _short(o["metrics"]) for t, o in outs.items() if t},
                "g4": g4_cid,
            }
    except BaseException as exc:
        (run_dir / "holdout_errore.json").write_text(
            json.dumps({"errore": repr(exc), "nota": "l'holdout e' gia' stato aperto"}, indent=2),
            encoding="utf-8")
        raise
    finally:
        _reset_ctx()
    payload = {
        "versione": 1, "kind": "holdout", "prereg_sha256": prereg, "code_sha256": code_sha,
        "code_files": code_files, "data": (now or datetime.now()).isoformat(timespec="seconds"),
        "finaliste_sha256": info["sha256"], "settings": settings_to_dict(settings),
        "run_dir": str(run_dir), "finaliste": results,
        "nota": "Prova su G4 (5.4): informativa, non decide; calcolata nello stesso giro dell'holdout "
                "(convalida 2015-2019 prima dell'apertura, 2020-2026 dopo).",
    }
    (run_dir / "holdout.json").write_text(
        json.dumps(se._jsonable(payload), indent=2, ensure_ascii=False), encoding="utf-8")
    _append_ledger(settings.ledger, {
        "kind": "giro_holdout", "prereg_sha256": prereg, "code_sha256": code_sha,
        "data": payload["data"], "piccolo": settings.piccolo, "run_dir": str(run_dir),
        "finaliste": sorted(results),
    })
    return payload


# --------------------------------------------------------------------------------------
# report (Markdown, nessuna interpretazione)
# --------------------------------------------------------------------------------------


def _f(x: Any, nd: int = 3) -> str:
    if x is None:
        return "n.d."
    if isinstance(x, bool):
        return "si" if x else "no"
    if isinstance(x, int):
        return str(x)
    if isinstance(x, float):
        return "n.d." if not math.isfinite(x) else f"{x:.{nd}f}"
    if isinstance(x, Mapping):
        return "; ".join(f"{k}={_f(v, nd)}" for k, v in x.items())
    if isinstance(x, (list, tuple)):
        return ", ".join(_f(v, nd) for v in x)
    return str(x).replace("|", "/")


def _table(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(_f(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def render_report(sel: Mapping[str, Any], holdout: Mapping[str, Any] | None = None) -> str:
    L: list[str] = []
    ap = L.append
    ap(f"# Report del giro di selezione n. {sel['numero_giro']} (ricerca swing)")
    ap("")
    ap(f"- Esito: **{sel['esito']}**")
    ap(f"- Prove: N = {sel['n_prove']} (5 famiglie x 8 varianti); numero del giro: {sel['numero_giro']}")
    ap(f"- sha256 prereg: `{sel['prereg_sha256']}`; sha256 codice: `{sel['code_sha256']}`")
    ap(f"- Data del giro: {sel['data']}; taglio dei dati: {sel['taglio']}; ultima barra letta: "
       f"{sel.get('ultima_barra_letta')}")
    if sel.get("piccolo"):
        ap("- **GIRO --piccolo: pochi strumenti, non valido come risultato della ricerca.**")
    ap(f"- Giri base per blocco (audit 15): {_f(sel.get('conteggio_giri'))}")
    ap("")
    ap("## Avvertenze del prereg e della revisione (testo fisso)")
    ap("- **Survivorship (1.6): distorsione OTTIMISTICA, forte su G1.** Ogni riga con universo U_S o "
       "U_A e' marcata \"ottimistico\".")
    ap("- **L7:** il reality check di 6.3 rifiuta un po' piu' del 5% sotto H0 (circa 7% nel caso "
       "decisivo, T = 3523, L = 20). La sensibilita' con L = 60 va letta come MENO severa, non piu' "
       "prudente.")
    ap("- **M2:** il C1 sposta trade in finestre in cui lo strumento potrebbe non essere ancora "
       "ammissibile (primo anno dopo la quotazione): in quei periodi la regola reale non poteva "
       "entrare. La sensibilita' con l'ammissibilita' non e' calcolata in questo giro.")
    ap(f"- DSR: N = {sel['statistiche']['N']} decisivo; sensibilita' N = {sel['statistiche']['N_sensibilita']}. "
       "La prova su G4 (5.4) e' informativa e si calcola solo nel giro dell'holdout.")
    ap("")
    ap("## Le 40 configurazioni (caso decisivo: P = 200, K = 5, costi base, $2)")
    rows = []
    for cid, c in sel["configs"].items():
        b = c["blocchi"]
        rows.append([
            cid, c["universo"] + (" (ottimistico)" if c["ottimistico_survivorship"] else ""),
            b["addestramento"]["n_trades"], b["convalida"]["n_trades"], b[CONT]["n_trades"],
            b["addestramento"]["distinct_entry_weeks"], b["addestramento"]["sharpe"],
            b["convalida"]["sharpe"], b[CONT]["sharpe"], b[CONT]["return_annual"], c["p_c1"],
            c["dsr"], c["dsr_n54"], c["rc_t"], c["rc_significativa"],
        ])
    ap(_table(["ID", "Universo", "Trade add.", "Trade conv.", "Trade tot.", "Sett. add.",
               "Sharpe add.", "Sharpe conv.", "Sharpe tot.", "Rend. annuo", "p_C1", "DSR (N=40)",
               "DSR (N=54)", "t reality check", "max-t sign."], rows))
    st = sel["statistiche"]
    ap("")
    ap(f"Reality check max-t (B = {st['B']}, L = {st['L']:g}): quantile 0,95 = {_f(st['crit_maxt'])}; "
       f"p SPA = {_f(st['p_spa'])}. Sensibilita' L = {st['L_sensibilita']:g}: quantile "
       f"{_f(st['crit_maxt_L60'])}, p SPA {_f(st['p_spa_L60'])}.")
    ap("")
    ap("## Scelta per famiglia (5.3 punto 2, solo addestramento)")
    for fam, s in sel["selezione"].items():
        ap("")
        ap(f"### {fam}: scelta = {s['scelta'] or 'nessuna (' + str(s['scartata']) + ')'}")
        ap(_table(["ID", "Sharpe add.", "Media vicini", "Punteggio", "Trade", "Settimane", "Ammessa",
                   "Motivo"],
                  [[c, p["sharpe"], p["media_vicini"], p["punteggio"], p["n_trades"], p["weeks"],
                    p["ammessa"], p["motivo"]] for c, p in s["punteggi"].items()]))
    ap("")
    ap("## Cancelli G1-G10 (8.1) per la scelta di ogni famiglia")
    if not sel["famiglie"]:
        ap("")
        ap("Nessuna famiglia ha una variante ammessa: nessun cancello da valutare.")
    for fam, v in sel["famiglie"].items():
        ap("")
        tag = " (ottimistico: survivorship)" if v["ottimistico_survivorship"] else ""
        ap(f"### {fam}: {v['config_id']}{tag} - {'TUTTI I CANCELLI SUPERATI' if v['passa'] else 'non promossa'}")
        ap(_table(["Cancello", "Criterio", "Valore", "Soglia", "Esito"],
                  [[g["id"], g["nome"], g["valore"], g["soglia"], g["esito"]] for g in v["gates"]]))
        ap("")
        ap(f"DSR = {_f(v['dsr'])} (N = 40), con N = 54: {_f(v['dsr_n54'])}. Soglie di dimensione: "
           f"{_f(sel['configs'][v['config_id']]['size_thresholds'])}")
        if v["sensibilita"]:
            ap("")
            ap(_table(["Sensibilita'", "Trade", "Sharpe", "Rend. annuo", "P&L netto"],
                      [[t, s_["n_trades"], s_["sharpe"], s_["return_annual"], s_["pnl_eur"]]
                       for t, s_ in v["sensibilita"].items()]))
    ap("")
    if sel["promosse"]:
        ap(f"Famiglie che hanno superato tutti i cancelli: {', '.join(sel['promosse'])}.")
    else:
        ap("**ESITO NULLO**: nessuna famiglia ha superato tutti i cancelli. Nessuna finalista, "
           "l'holdout resta chiuso.")
    if holdout:
        ap("")
        ap("## Holdout (8.2): un solo giro")
        ap(f"- Aperto con finaliste.json sha256 `{holdout['finaliste_sha256']}`; giro del {holdout['data']}.")
        ap(f"- {holdout.get('nota', '')}")
        for cid, h in holdout["finaliste"].items():
            ap("")
            ap(f"### {cid}: {h['esito']}")
            ap(_table(["Criterio", "Descrizione", "Valore", "Soglia", "Esito"],
                      [[g["id"], g["nome"], g["valore"], g["soglia"], g["esito"]] for g in h["criteri"]]))
            g4 = h.get("g4") or {}
            if g4.get("applicabile"):
                ap("")
                ap(f"Prova su G4 di {cid} (5.4, informativa, non decide): regola congelata sugli UCITS, "
                   "costi UCITS, CSPX.L come benchmark (colonna Sharpe CSPX.L), C2 su G4.")
                rows4 = [[blk, s_["n_trades"], s_["sharpe"], s_["return_annual"], s_["spy_sharpe"],
                          s_["c2_sharpe"], s_["pnl_eur"]]
                         for blk, s_ in (("convalida 2015-2019", g4.get("convalida")),
                                         ("holdout 2020-2026", g4.get("holdout"))) if s_]
                ap(_table(["Blocco", "Trade", "Sharpe", "Rend. annuo", "Sharpe CSPX.L", "Sharpe C2 G4",
                           "P&L netto"], rows4))
                if g4.get("holdout_errore"):
                    ap(f"Errore nella parte holdout della prova su G4: {g4['holdout_errore']}")
            elif g4:
                ap("")
                ap(f"Prova su G4 di {cid}: non eseguita ({g4.get('motivo', 'non applicabile')}).")
    return "\n".join(L) + "\n"


def run_report(giro_dir: Path | str | None = None, holdout_dir: Path | str | None = None, *,
               giri_dir: Path | str | None = None) -> str:
    root = giri_dir if giri_dir is not None else se.RUNS_DIR
    if giro_dir is None:
        giro_dir = _latest(root, "selezione.json")
        if giro_dir is None:
            raise OrchestratorError("nessun giro di selezione trovato")
    sel = load_selection(giro_dir)
    if holdout_dir is None:
        holdout_dir = _latest(root, "holdout.json", prefix="holdout-")
    hold = None
    if holdout_dir is not None and (Path(holdout_dir) / "holdout.json").is_file():
        hold = json.loads((Path(holdout_dir) / "holdout.json").read_text(encoding="utf-8"))
    text = render_report(sel, hold)
    (Path(giro_dir) / "report.md").write_text(text, encoding="utf-8")
    return text


# --------------------------------------------------------------------------------------
# Riga di comando
# --------------------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="swing_run", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--snapshot", default=None, help="cartella dello snapshot")
        sp.add_argument("--giri-dir", default=None, help="cartella dei giri")
        sp.add_argument("--registro", default=None, help="registro_giri.jsonl globale")
        sp.add_argument("--piccolo", action="store_true", help="giro rapido su pochi strumenti")

    a = sub.add_parser("addestra-convalida", help="40 configurazioni, scelta e cancelli G1-G10")
    common(a)
    a.add_argument("--processi", type=int, default=4, help="processi paralleli (default 4)")
    a.add_argument("--n-prove", type=int, default=N_TRIALS, help="deve essere 40")
    a.add_argument("--giro-ripetuto", action="store_true",
                   help="ripete un giro gia' fatto (va aggiunto a N e dichiarato, 2.8)")
    a.add_argument("--sensibilita-tutte", action="store_true",
                   help="scenari e dimensioni anche per tutte e 40 le configurazioni")
    c = sub.add_parser("congela", help="scrive finaliste.json se una famiglia ha superato i cancelli")
    common(c)
    c.add_argument("--giro", default=None, help="cartella del giro di selezione (default: l'ultimo)")
    h = sub.add_parser("holdout", help="apre l'holdout una volta e valuta H1-H7")
    common(h)
    r = sub.add_parser("report", help="tabelle Markdown dai risultati su disco")
    common(r)
    r.add_argument("--giro", default=None)
    r.add_argument("--holdout-giro", default=None)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        if args.cmd == "report":
            root = args.giri_dir if args.giri_dir else (
                Path(se.RESEARCH_DIR) / "giri_piccolo" if args.piccolo else se.RUNS_DIR)
            print(run_report(args.giro, args.holdout_giro, giri_dir=root))
            return 0
        st = make_settings(snapshot=args.snapshot, piccolo=args.piccolo, runs_dir=args.giri_dir,
                           ledger=args.registro,
                           n_trials=getattr(args, "n_prove", N_TRIALS))
        if args.cmd == "addestra-convalida":
            st = replace(st, sensibilita_tutte=args.sensibilita_tutte)
            out = run_selection(st, processes=args.processi, repeat=args.giro_ripetuto)
            print(out["esito"])
            print(f"giro n. {out['numero_giro']}, risultati in {out['run_dir']}")
        elif args.cmd == "congela":
            print(f"finaliste congelate in {run_congela(args.giro, giri_dir=st.runs_dir)}")
        else:  # holdout
            out = run_holdout(st)
            for cid, h in out["finaliste"].items():
                print(f"{cid}: {h['esito']}")
        return 0
    except (OrchestratorError, se.HoldoutLocked, ss.TrialCountError) as exc:
        print(f"RIFIUTATO: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
