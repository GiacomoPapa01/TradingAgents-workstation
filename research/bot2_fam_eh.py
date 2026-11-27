"""Famiglie E (dual momentum aggressivo, GEM con leva) e H (controllo negativo) della ricerca "bot 2".

Protocollo `docs/PREREG_BOT2.md` versione 1.0 (SHA-256 in ``PROTOCOL_SHA256``), sezioni 4.4 e 4.5.
Solo backtest su dati storici: nessun LLM, nessun broker, nessun ordine, nessuna rete. Questo file
costruisce i pesi obiettivo delle 9 configurazioni e li passa al nucleo `research/bot2_core.py`
(non modificato) per la simulazione. Non esegue nessuna griglia e non stampa metriche: la griglia vera
e' la fase 3.

Interfaccia::

    build_family_eh(data, sc, nth=None) -> {id: DataFrame di pesi target}   # 10 colonne del nucleo
    run_family(data, sc, nth=None)      -> {id: core.Run}
    FAMILY_IDS                          # ("E1", ..., "E8", "H1")
    CONFIGS, NON_PROMOTABLE, is_promotable(id)

* E1-E8 (regola mensile, J = 12 mesi sul giorno di decisione): se il rendimento di ``US`` a 12 mesi
  supera quello di ``TBILL``, tutto il capitale nel migliore a 12 mesi tra ``US`` e ``INTL`` (parita':
  ``US``) con il livello k (``USk`` o ``INTLk``); altrimenti nel ripiego (``BOND1``, ``TBILL``,
  ``BOND2`` o ``BOND3``). I rendimenti sono quelli dei sottostanti, non dei livelli a leva. Una riga a
  ogni giorno di decisione, anche se la scelta non cambia. E1 ed E4 sono identiche al 27/11
  (``robustezza_strategie.gem_targets``).
* H1 (regola giornaliera, una riga solo quando lo stato cambia): rimbalzo di Bollinger nel trend su
  ``US``, leva 1, come ``st.build_targets("bollinger_bounce", ...)`` del 27/11. **Non promuovibile**:
  e' il controllo negativo (condizione G2). Non dipende dal giorno di decisione ``nth``.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import bot2_core as core  # noqa: E402

__all__ = ["CONFIGS", "FAMILY_IDS", "H1_PARAMS", "LOOKBACK_MONTHS", "NON_PROMOTABLE",
           "PROTOCOL_SHA256", "build_family_eh", "is_promotable", "run_family"]

PROTOCOL_SHA256 = "62e75a50fb57b029d8a4b8b460b47542f908dc6bd9b697fc5195851d3afc950f"
LOOKBACK_MONTHS = 12
H1_PARAMS = {"bb_period": 20, "bb_width": 2.0, "trend_period": 200, "exit_period": 20,
             "max_hold": 15}

# Tabella della sezione 4.4: id -> (livello k delle azioni, ripiego, uguale al 27/11).
_E_GRID = {
    "E1": (1, "BOND1", True), "E2": (2, "BOND1", False), "E3": (3, "BOND1", False),
    "E4": (1, "TBILL", True), "E5": (2, "TBILL", False), "E6": (3, "TBILL", False),
    "E7": (2, "BOND2", False), "E8": (3, "BOND3", False),
}

CONFIGS: dict[str, dict] = {
    **{i: {"family": "E", "rule": "gem", "frequency": "monthly", "lookback": LOOKBACK_MONTHS,
           "k": k, "fallback": fb, "same_as_2711": same, "promotable": True, "role": "candidate"}
       for i, (k, fb, same) in _E_GRID.items()},
    "H1": {"family": "H", "rule": "bollinger_bounce", "frequency": "daily", "k": 1,
           "params": dict(H1_PARAMS), "same_as_2711": True, "promotable": False,
           "role": "negative_control"},
}
FAMILY_IDS: tuple[str, ...] = tuple(CONFIGS)
NON_PROMOTABLE = frozenset(i for i, c in CONFIGS.items() if not c["promotable"])


def is_promotable(ident: str) -> bool:
    """Falso per H1 (controllo negativo, sezione 4.5); ``KeyError`` per un ID sconosciuto."""
    return bool(CONFIGS[ident]["promotable"])


def _single(name: str) -> dict[str, float]:
    """Tutto il capitale in un solo strumento del nucleo (le 10 colonne, pesi esatti)."""
    if name not in core.INSTRUMENTS:
        raise ValueError(f"strumento sconosciuto: {name}")
    w = pd.Series(0.0, index=core.INSTRUMENTS)
    w[name] = 1.0
    return w.to_dict()


def _equity_weights(asset: str, k: int) -> dict[str, float]:
    """Capitale intero in ``asset`` al livello intero k, dalla mescola della sezione 3."""
    return core.exposure_weights(float(k), asset).to_dict()


def _gem_rows(table: pd.DataFrame, nth: int | None, k: int, fallback: str) -> dict:
    """Pesi del GEM a ogni giorno di decisione con 12 mesi di storia (``{data: pesi}``).

    La finestra va dal giorno di decisione del mese m-12 a quello del mese m (stessa variante).
    Una decisione la cui finestra ha un valore mancante o non finito non si prende (riscaldamento).
    """
    rows = core.decision_rows(table.index, nth)
    vals = table[["US", "INTL", "TBILL"]].to_numpy(dtype=float)
    stay = _single(fallback)
    out = {}
    for j in range(LOOKBACK_MONTHS, len(rows)):
        with np.errstate(divide="ignore", invalid="ignore"):
            r = vals[rows[j]] / vals[rows[j - LOOKBACK_MONTHS]] - 1.0
        if not np.isfinite(r).all():
            continue
        r_us, r_intl, r_tb = r
        if r_us > r_tb:
            out[table.index[rows[j]]] = _equity_weights("US" if r_us >= r_intl else "INTL", k)
        else:
            out[table.index[rows[j]]] = stay
    return out


def _h1_targets(table: pd.DataFrame) -> pd.DataFrame:
    """Rimbalzo di Bollinger nel trend su US, leva 1, costruito sull'intera storia (regola causale)."""
    raw = core.st.build_targets("bollinger_bounce", table[["US"]], **H1_PARAMS)
    return core.legacy_to_core(core.rs.complete(raw))


def build_family_eh(data: core.Data, sc: core.Scenario | None = None, nth: int | None = None
                    ) -> dict[str, pd.DataFrame]:
    """Pesi obiettivo di E1-E8 e H1: ``{id: DataFrame}`` con le 10 colonne del nucleo.

    ``data``: ``core.Data`` (tabella comune dal 1996-04-29). ``sc``: scenario; i pesi non ne
    dipendono (costi e leva stanno nella simulazione), e' accettato per uniformita' con le altre
    famiglie. ``nth``: ``None`` = ultimo giorno di borsa del mese, oppure 3, 7, 11, 15 (criterio P4);
    H1 e' giornaliera e non lo usa. Solleva ``HoldoutRefused`` se la tabella supera il 2019-12-31
    senza che ``data`` sia stata caricata con l'holdout, e ``ValueError`` se il GEM non ha nessuna
    decisione (tabella troppo corta).
    """
    if sc is not None and not isinstance(sc, core.Scenario):
        raise TypeError("sc deve essere un Scenario del nucleo")
    table = data.table
    if not data.holdout and table.index[-1] > pd.Timestamp(core.BASE_END):
        raise core.HoldoutRefused("la tabella contiene date dopo il 2019-12-31 senza accesso "
                                  "all'holdout (sezione 10)")
    out: dict[str, pd.DataFrame] = {}
    for ident, (k, fallback, _) in _E_GRID.items():
        rows = _gem_rows(table, nth, k, fallback)
        if not rows:
            raise ValueError(f"{ident}: nessuna decisione con {LOOKBACK_MONTHS} mesi di storia "
                             "(tabella troppo corta o dati mancanti)")
        out[ident] = core.targets_frame(rows)
    out["H1"] = _h1_targets(table)
    return {i: out[i] for i in FAMILY_IDS}


def run_family(data: core.Data, sc: core.Scenario | None = None, nth: int | None = None, *,
               lag: int = 1, start: str = core.SIM_START, end: str | None = None
               ) -> dict[str, core.Run]:
    """Simula le 9 configurazioni dal ``start`` (di base 1998-01-02, prima riga della finestra).

    Decisione alla chiusura di t, esecuzione alla chiusura di t+``lag`` (``lag`` >= 1: il nucleo
    rifiuta 0). Restituisce ``{id: core.Run}``. Non calcola metriche.
    """
    sc = sc or core.Scenario()
    targets = build_family_eh(data, sc, nth)
    inst = data.instruments(sc)
    return {i: core.simulate_targets(inst, t, start=start, lag=lag, end=end)
            for i, t in targets.items()}
