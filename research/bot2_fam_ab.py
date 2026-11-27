"""Famiglie A e B della ricerca "bot 2" (protocollo `docs/PREREG_BOT2.md`, versione 1.0, sezioni 4.1-4.2).

Solo backtest su dati storici: nessun LLM, nessun broker, nessun ordine, nessuna rete. Il modulo
costruisce i pesi obiettivo con l'API del nucleo (`research/bot2_core.py`) e li simula con
`core.simulate_targets` (decisione sulla chiusura di t, esecuzione alla chiusura di t+1, lag >= 1).

* **A (9 configurazioni, A1..A9):** trend sull'S&P 500 con leva k = 1, 2, 3. Investito: 100% in `USk`,
  fuori: 100% `TBILL`. Segnali (parametri della letteratura, non si cercano): A1-A3 `SMA50 > SMA200`
  (giornaliero), A4-A6 Donchian 55/20 (giornaliero), A7-A9 momentum 12-1 contro i T-bill (mensile).
  A1, A4 e A7 sono identiche a `sma_cross`, `donchian` e `tsmom` del 27/11: i segnali di A1 e A4 sono
  quelli di `tradingagents.quant.strategies` (stessa funzione), A7 e' la regola di `tsmom_targets`
  riscritta sui giorni di decisione del nucleo (e identica a lei sul giorno di decisione base).
* **B (8 configurazioni, B1..B8):** leva k solo sopra la SMA200 dell'S&P 500. Sopra: 100% `USk`.
  Sotto: 100% `US1` oppure 100% `TBILL`. Controllo giornaliero con banda dell'1% (B1, B3, B5, B7) o
  mensile senza banda sul giorno di decisione (B2, B4, B6, B8).

Interfaccia:

* ``FAMILY_IDS`` (17 ID: ``A_IDS`` + ``B_IDS``);
* ``build_family_ab(data, sc, nth=None) -> dict[id, DataFrame]``: pesi obiettivo (10 colonne del
  nucleo, righe >= 0 che sommano a 1) per ogni ID, sulla tabella intera ``data.table``. I segnali non
  dipendono dallo scenario ``sc`` (costi, finanziamento e M1/M2 stanno negli strumenti): ``sc`` c'e'
  per uniformita' con le altre famiglie. ``nth`` in ``core.DECISION_DAYS`` (None = ultimo giorno di
  borsa del mese; 3, 7, 11, 15 = n-esimo giorno di borsa) vale per le regole mensili; le giornaliere
  non cambiano;
* ``build_from_table(table, nth=None)``: lo stesso partendo da una tabella (US, INTL, BOND, IRX, TBILL);
* ``run_family(data, sc, nth=None, *, lag=1, start, end, ids=None) -> dict[id, core.Run]``;
* ``band_state(close, sma, up=1.01, down=0.99)``: stato con banda di B1/B3/B5/B7.

Regole di scrittura (sezione 3): le giornaliere scrivono una riga solo quando lo stato cambia (e la
prima), le mensili una riga a ogni giorno di decisione anche se la scelta non cambia.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bot2_core as core  # noqa: E402

st = core.st

__all__ = [
    "A_IDS", "B_IDS", "FAMILY_IDS", "band_state", "build_family_ab", "build_from_table", "run_family",
]

# --------------------------------------------------------------------------- griglia (sezioni 4.1, 4.2)

SMA_FAST, SMA_SLOW = 50, 200                  # A1-A3
DONCHIAN_ENTRY, DONCHIAN_EXIT = 55, 20        # A4-A6
MOM_LOOKBACK, MOM_SKIP = 12, 1                # A7-A9
SMA_FILTER = 200                              # B1-B8
BAND_UP, BAND_DOWN = 1.01, 0.99               # banda dell'1% dei controlli giornalieri di B

A_IDS = tuple(f"A{i}" for i in range(1, 10))
B_IDS = tuple(f"B{i}" for i in range(1, 9))
FAMILY_IDS = A_IDS + B_IDS

# ID -> (segnale, k): tabella della sezione 4.1.
A_CONFIGS = {
    "A1": ("sma_cross", 1), "A2": ("sma_cross", 2), "A3": ("sma_cross", 3),
    "A4": ("donchian", 1), "A5": ("donchian", 2), "A6": ("donchian", 3),
    "A7": ("momentum", 1), "A8": ("momentum", 2), "A9": ("momentum", 3),
}
# ID -> (k sopra, strumento sotto, controllo): tabella della sezione 4.2.
B_CONFIGS = {
    "B1": (2, "US1", "daily"), "B2": (2, "US1", "monthly"),
    "B3": (2, "TBILL", "daily"), "B4": (2, "TBILL", "monthly"),
    "B5": (3, "US1", "daily"), "B6": (3, "US1", "monthly"),
    "B7": (3, "TBILL", "daily"), "B8": (3, "TBILL", "monthly"),
}


# --------------------------------------------------------------------------- stati e pesi


def _check_table(table: pd.DataFrame) -> None:
    missing = [c for c in ("US", "TBILL") if c not in table.columns]
    if missing:
        raise ValueError(f"colonne mancanti nella tabella: {missing}")
    if not table.index.is_monotonic_increasing or not table.index.is_unique:
        raise ValueError("l'indice della tabella deve essere crescente e senza duplicati")


def _check_nth(nth: int | None) -> None:
    if nth not in core.DECISION_DAYS:
        raise ValueError(f"giorno di decisione {nth!r} non previsto: ammessi {core.DECISION_DAYS}")


def _rows_from_state(index: pd.DatetimeIndex, state: np.ndarray, on: dict, off: dict,
                     *, only_changes: bool) -> pd.DataFrame:
    """Righe di target da uno stato 0/1 (NaN = nessuna riga) con i pesi ``on`` e ``off``.

    ``only_changes``: scrive la prima riga valida e poi solo i cambi di stato (regole giornaliere);
    altrimenti una riga per ogni data con stato valido (regole mensili, ``index`` = giorni di decisione).
    """
    rows, prev = {}, None
    for d, s in zip(index, state, strict=True):
        if not np.isfinite(s):
            continue
        s = bool(s)
        if only_changes and prev is not None and s == prev:
            continue
        rows[d] = on if s else off
        prev = s
    return core.targets_frame(rows)


def band_state(close: np.ndarray, sma: np.ndarray, up: float = BAND_UP, down: float = BAND_DOWN
               ) -> np.ndarray:
    """Stato "sopra" (1) / "sotto" (0) con banda (B1, B3, B5, B7); NaN finche' la SMA non esiste.

    Passa a "sopra" se ``C_t > up * SMA_t``, a "sotto" se ``C_t < down * SMA_t``, altrimenti tiene lo
    stato. Il primo giorno con la SMA lo stato e' "sopra" se ``C > SMA`` (senza banda).
    """
    close = np.asarray(close, dtype=float)
    sma = np.asarray(sma, dtype=float)
    out = np.full(len(close), np.nan)
    valid = np.isfinite(sma)
    if not valid.any():
        return out
    first = int(np.argmax(valid))
    on = bool(close[first] > sma[first])
    out[first] = float(on)
    for i in range(first + 1, len(close)):
        if close[i] > up * sma[i]:
            on = True
        elif close[i] < down * sma[i]:
            on = False
        out[i] = float(on)
    return out


def _signal_state(table: pd.DataFrame, kind: str) -> pd.Series:
    """Stato 0/1 giornaliero di A1/A4 con la stessa funzione del 27/11 (un solo attivo: US)."""
    px = table[["US"]]
    if kind == "sma_cross":
        t = st.build_targets("sma_cross", px, fast=SMA_FAST, slow=SMA_SLOW)
    elif kind == "donchian":
        t = st.build_targets("donchian", px, entry=DONCHIAN_ENTRY, exit=DONCHIAN_EXIT)
    else:
        raise ValueError(f"segnale giornaliero sconosciuto: {kind}")
    return (t["US"] > 0.5).astype(float)       # una sola colonna: peso 0 o 1; solo i cambi di stato


def _momentum_state(table: pd.DataFrame, nth: int | None) -> pd.Series:
    """Stato mensile di A7-A9: ``US(m-1)/US(m-12) - 1 > TBILL(m-1)/TBILL(m-12) - 1`` sui giorni di
    decisione ``m`` (tabella e variante ``nth`` del nucleo). Indicizzato sul giorno di decisione."""
    rows = core.decision_rows(table.index, nth)
    us, tb = table["US"].to_numpy(dtype=float), table["TBILL"].to_numpy(dtype=float)
    dates, vals = [], []
    for k in range(MOM_LOOKBACK, len(rows)):
        a, b = rows[k - MOM_LOOKBACK], rows[k - MOM_SKIP]
        excess = (us[b] / us[a] - 1.0) - (tb[b] / tb[a] - 1.0)
        dates.append(table.index[rows[k]])
        vals.append(float(excess > 0))
    return pd.Series(vals, index=pd.DatetimeIndex(dates), dtype=float)


def _sma_filter_monthly(table: pd.DataFrame, nth: int | None) -> pd.Series:
    """Stato mensile di B2/B4/B6/B8: ``C > SMA200`` al giorno di decisione, senza banda."""
    close = table["US"].astype(float)
    sma = close.rolling(SMA_FILTER).mean()
    rows = core.decision_rows(table.index, nth)
    c, m = close.to_numpy()[rows], sma.to_numpy()[rows]
    state = np.where(np.isfinite(m), (c > m).astype(float), np.nan)
    return pd.Series(state, index=table.index[rows], dtype=float)


def _weights(level_a: str, level_b: str) -> tuple[dict, dict]:
    return {level_a: 1.0}, {level_b: 1.0}


# --------------------------------------------------------------------------- costruzione


def build_from_table(table: pd.DataFrame, nth: int | None = None) -> dict[str, pd.DataFrame]:
    """Pesi obiettivo di A1..A9 e B1..B8 da una tabella (US, INTL, BOND, IRX, TBILL).

    Ogni segnale usa solo righe fino al giorno della decisione: a una tabella troncata a ``t``
    corrispondono gli stessi pesi datati prima di ``t`` (e, per le giornaliere, fino a ``t``).
    """
    _check_table(table)
    _check_nth(nth)
    index = table.index
    out: dict[str, pd.DataFrame] = {}

    daily_state = {kind: _signal_state(table, kind) for kind in ("sma_cross", "donchian")}
    momentum = _momentum_state(table, nth)
    for cid in A_IDS:
        kind, k = A_CONFIGS[cid]
        on, off = _weights(f"US{k}", "TBILL")
        if kind == "momentum":
            out[cid] = _rows_from_state(momentum.index, momentum.to_numpy(), on, off, only_changes=False)
        else:
            state = daily_state[kind]
            out[cid] = _rows_from_state(state.index, state.to_numpy(), on, off, only_changes=True)

    close = table["US"].astype(float)
    sma = close.rolling(SMA_FILTER).mean()
    daily_band = band_state(close.to_numpy(), sma.to_numpy())
    monthly = _sma_filter_monthly(table, nth)
    for cid in B_IDS:
        k, below, control = B_CONFIGS[cid]
        on, off = _weights(f"US{k}", below)
        if control == "daily":
            out[cid] = _rows_from_state(index, daily_band, on, off, only_changes=True)
        else:
            out[cid] = _rows_from_state(monthly.index, monthly.to_numpy(), on, off, only_changes=False)
    return {cid: out[cid] for cid in FAMILY_IDS}


def build_family_ab(data: core.Data, sc: core.Scenario, nth: int | None = None
                    ) -> dict[str, pd.DataFrame]:
    """Pesi obiettivo delle 17 configurazioni di A e B su ``data.table`` (sezioni 4.1 e 4.2).

    ``sc`` non cambia i pesi (vedi la docstring del modulo); ``nth`` seleziona il giorno di
    decisione delle regole mensili (``core.DECISION_DAYS``).
    """
    if not isinstance(sc, core.Scenario):
        raise TypeError("sc deve essere un core.Scenario")
    return build_from_table(data.table, nth)


def run_family(data: core.Data, sc: core.Scenario, nth: int | None = None, *, lag: int = 1,
               start: str = core.SIM_START, end: str | None = None, ids: tuple[str, ...] | None = None
               ) -> dict[str, core.Run]:
    """Simula le configurazioni (tutte, o quelle in ``ids``) dal ``start`` (1998-01-02) col motore.

    Decisione al giorno t, esecuzione alla chiusura di t+``lag``; ``lag`` deve essere >= 1 (il nucleo
    solleva ``ValueError`` altrimenti). Costi e finanziamento sono quelli di ``sc``.
    """
    chosen = tuple(ids) if ids is not None else FAMILY_IDS
    unknown = [i for i in chosen if i not in FAMILY_IDS]
    if unknown:
        raise ValueError(f"ID sconosciuti: {unknown}")
    targets = build_family_ab(data, sc, nth)
    inst = data.instruments(sc)
    return {cid: core.simulate_targets(inst, targets[cid], start=start, lag=lag, end=end)
            for cid in chosen}
