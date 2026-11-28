"""Famiglia F5 e controlli C1/C2 della ricerca swing (docs/PREREG_SWING.md 2.6, 2.7, 3.6, 6.4, 10.6).

Solo calcolo: nessuna rete, nessun LLM, nessun import da ``tradingagents/broker/``. Il prereg e'
congelato: griglie, ID e definizioni sono quelli del documento, senza aggiunte. Il motore
(``research/swing_engine.py``) e le statistiche (``research/swing_stats.py``) si usano cosi' come
sono: qui non si riscrive nessuna utilita'.

F5, inversione di breve sulle azioni nel trend lungo (U_S = G1, lista chiusa di 1.1)
    Stessa meccanica di ribilanciamento di F4 (modo "rebalance" del motore). Ogni H sedute, tra le
    azioni ammissibili con Close_t > SMA200_t si ordinano per C_t / C_{t-L} - 1 CRESCENTE e
    l'insieme obiettivo sono i k peggiori. Nessuno stop, nessun target, solo lungo.

Controlli (2.7), NON sono prove: non entrano nel conteggio N = 40 e non servono a scegliere.
    C1: lo stesso registro di trade spostato in blocco (algoritmo esatto di 6.4, in
        ``swing_stats.c1_shift_test``), con il seme di 10.6: scopo 1, famiglia 5, configurazione
        1-8, blocco 1-4.
    C2: compra e tieni a pesi uguali sull'universo (ribilanciamento a fine mese, senza costi), a
        pari esposizione media della strategia.

AMBIGUITA (decisioni prudenti, ognuna dichiarata nel punto in cui vale):
    A1 solo le barre valide dello strumento contano per C_t, C_{t-L} e SMA200 (10.5);
    A2 confronti stretti: Close_t > SMA200_t, e uno strumento con SMA200 o rendimento non definiti
       e' escluso (nessun riempimento);
    A3 se gli strumenti in trend sono meno di k, l'insieme obiettivo ne contiene meno di k;
    A4 a parita' di rendimento decide l'ordine alfabetico del ticker (2.1);
    A5 l'universo della regola e' G1 per costruzione: un ticker fuori da U_S passato per errore
       (per esempio SPY, che serve solo al calendario) non entra mai nell'insieme obiettivo.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from typing import Any

import pandas as pd

from research import swing_engine as se, swing_stats as ss

FAMILY = "F5"
FAMILY_NUMBER = 5  # 10.6: famiglia 1-5
SMA_WINDOW = 200  # condizione di trend: Close_t > SMA200_t
U_S: tuple[str, ...] = tuple(se.G1_TICKERS)  # 1.1: G1 (il testo dice n = 50, la lista ha 51 nomi)
COUNTS_AS_TRIAL = False  # 2.7 e 2.8: i controlli non sono prove

# 2.6, ESATTAMENTE: (ID, L, k, H)
F5_GRID: tuple[tuple[str, int, int, int], ...] = (
    ("F5-1", 5, 3, 5),
    ("F5-2", 5, 3, 10),
    ("F5-3", 5, 5, 5),
    ("F5-4", 5, 5, 10),
    ("F5-5", 10, 3, 5),
    ("F5-6", 10, 3, 10),
    ("F5-7", 10, 5, 5),
    ("F5-8", 10, 5, 10),
)


# --------------------------------------------------------------------------------------
# F5 (2.6)
# --------------------------------------------------------------------------------------


class F5Rule:
    """Una configurazione F5: ``SwingRule`` in modo "rebalance" compatibile con ``simulate_swing``.

    ``universe``: insieme dei ticker ammessi (A5). ``None`` = nessun filtro, solo per i test con
    ticker sintetici; ``all_configs()`` usa U_S.
    """

    family = FAMILY
    mode = "rebalance"

    def __init__(
        self, config_id: str, lookback: int, k: int, hold: int,
        universe: Collection[str] | None = None,
        *,
        sma_window: int = SMA_WINDOW,
    ) -> None:
        if lookback < 1 or k < 1 or hold < 1 or sma_window < 1:
            raise ValueError("L, k, H e sma_window devono essere >= 1")
        if any(int(x) != x for x in (lookback, k, hold, sma_window)):
            raise ValueError("L, k, H e sma_window devono essere interi")
        self.config_id = config_id
        self.params: dict[str, float | str] = {"L": int(lookback), "k": int(k), "H": int(hold)}
        if int(sma_window) != SMA_WINDOW:  # non esposto dal prereg: in ``params`` solo se diverso (8.4)
            self.params["sma_window"] = int(sma_window)
        self.sma_window = int(sma_window)
        self.universe = None if universe is None else frozenset(universe)
        self._mom_col = f"mom{int(lookback)}"

    def __repr__(self) -> str:
        return f"F5Rule({self.config_id}, L={self.params['L']}, k={self.params['k']}, H={self.params['H']})"

    # -- indicatori (10.5), solo colonne causali: il valore in t dipende da righe <= t --
    def prepare(self, ohlcv: pd.DataFrame, aux: Mapping[str, pd.Series]) -> pd.DataFrame:
        out = ohlcv.copy()
        out["sma200"] = se.sma(out["Close"], self.sma_window)  # nome colonna = quello del prereg
        out[self._mom_col] = se.momentum(out["Close"], int(self.params["L"]))
        return out

    # -- F5 e' a ribilanciamento: nessun segnale per-strumento, nessuna uscita di regola --
    def entries(
        self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp
    ) -> list[tuple[str, float, float | None]]:
        return []

    def exit_flag(self, row: pd.Series, bars_held: int) -> str | None:
        return None

    def target_set(self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp) -> list[str]:
        """I k peggiori per C_t / C_{t-L} - 1 tra le azioni con Close_t > SMA200_t, dal peggiore.

        Usa solo l'ultima riga di ogni frame (data <= ``date``). ``frames`` contiene gli strumenti
        ammissibili con barra valida in ``date`` (anche quelli gia' in posizione).
        """
        date = pd.Timestamp(date)
        k = int(self.params["k"])
        ranked: list[tuple[float, str]] = []
        for tk, f in frames.items():
            if self.universe is not None and tk not in self.universe:
                continue
            if f.empty or f.index[-1] != date:  # nessuna barra valida in t: non si decide su dati vecchi
                continue
            row = f.iloc[-1]
            close, trend, rev = float(row["Close"]), float(row["sma200"]), float(row[self._mom_col])
            if not (math.isfinite(close) and math.isfinite(trend) and math.isfinite(rev)):
                continue  # A2
            if close > trend:  # A2: stretto
                ranked.append((rev, tk))
        ranked.sort()  # crescente per rendimento, a parita' ordine alfabetico (A4)
        return [tk for _, tk in ranked[:k]]  # A3: meno di k se gli strumenti in trend sono meno


F5_OVERRIDES: tuple[str, ...] = ("L", "k", "H", "sma_window")


def make_rule(
    config_id: str, universe: Collection[str] | None = U_S, **override: float
) -> F5Rule:
    """La configurazione F5 di ID dato ("F5-1" ... "F5-8"), con override opzionali (8.4, G9).

    ``override``: uno o piu' parametri sostituiti (``F5_OVERRIDES``), per i vicini a +-20% un
    parametro alla volta. Senza override la regola e' quella del prereg. Un override non cambia
    ``config_id``, non e' una prova (non entra in N = 40) e compare in ``params`` solo se diverso
    dal valore del prereg (``sma_window`` solo se diversa da 200).
    """
    for cid, lookback, k, hold in F5_GRID:
        if cid == config_id:
            unknown = sorted(set(override) - set(F5_OVERRIDES))
            if unknown:
                raise ValueError(f"override sconosciuti {unknown}: ammessi {list(F5_OVERRIDES)}")
            return F5Rule(
                cid, override.get("L", lookback), override.get("k", k), override.get("H", hold),
                universe, sma_window=override.get("sma_window", SMA_WINDOW),
            )
    raise KeyError(f"configurazione sconosciuta: {config_id!r}")


def all_configs(universe: Collection[str] | None = U_S) -> list[F5Rule]:
    """Le 8 configurazioni F5 nell'ordine del prereg."""
    return [F5Rule(cid, lookback, k, hold, universe) for cid, lookback, k, hold in F5_GRID]


def offsets_for(hold: int) -> tuple[int, ...]:
    """3.6: sfasamenti di robustezza (non sono prove). Decisivo: o = 0."""
    if hold == 5:
        return (0, 1, 2, 3, 4)
    if hold == 10:
        return (0, 2, 4, 6, 8)
    raise ValueError(f"H non prevista da 3.6: {hold}")


# --------------------------------------------------------------------------------------
# C1 (2.7, 6.4, 10.6)
# --------------------------------------------------------------------------------------


def c1_seed_key(config_id: str, block: str) -> tuple[int, int, int, int]:
    """10.6: (scopo 1 = C1, famiglia 5, configurazione 1-8, blocco 1-4). Il prefisso e' del motore."""
    ids = [cid for cid, *_ in F5_GRID]
    if config_id not in ids:
        raise KeyError(f"{config_id!r} non e' una configurazione F5")
    if block not in se.BLOCK_ID:
        raise KeyError(f"blocco sconosciuto: {block!r} (validi: {sorted(se.BLOCK_ID)})")
    return (1, FAMILY_NUMBER, ids.index(config_id) + 1, se.BLOCK_ID[block])


def c1_control(
    result: se.SwingResult,
    data: Mapping[str, pd.DataFrame],
    costs: se.SwingCosts,
    block: str | None = None,
) -> dict[str, Any]:
    """C1 della configurazione di ``result``: stesso registro, stessa durata, stesso calendario.

    Il registro dei trade, il calendario e la dimensione (P) vengono dal giro stesso; lo
    spostamento e' quello di 6.4 con il seme di 10.6. Il controllo NON e' una prova.
    """
    cfg = result.meta["config_id"]
    blk = block if block is not None else result.meta.get("block", "")
    key = c1_seed_key(cfg, blk)
    return ss.c1_shift_test(
        result.trades, result.calendar, data, costs, key,
        size_eur=float(result.meta.get("size_eur", 200.0)),
    )


# --------------------------------------------------------------------------------------
# C2 (2.7)
# --------------------------------------------------------------------------------------


def c2_universe(groups: Mapping[str, str], tickers: Collection[str] | None = None) -> list[str]:
    """U_S: gli strumenti di G1 tra ``tickers`` (o tra tutti quelli di ``groups``)."""
    pool = groups if tickers is None else tickers
    return sorted(tk for tk in pool if groups.get(tk) == "G1")


def mean_exposure(daily: pd.DataFrame, capital_eur: float = 1000.0) -> float:
    """ē: esposizione media della strategia in frazione del capitale (stessa formula di ``benchmarks``)."""
    return float((daily["exposure_eur"] / capital_eur).mean())


def c2_equal_exposure_returns(
    c2_ret: pd.Series, exposure_mean: float
) -> pd.Series:
    """C2 a pari esposizione: rendimento giornaliero x ē, senza costi (lo favorisce)."""
    if not math.isfinite(exposure_mean) or exposure_mean < 0:
        raise ValueError("esposizione media non valida")
    return (c2_ret * float(exposure_mean)).rename("c2_equal_exposure")


def c2_matched_exposure(
    result: se.SwingResult,
    data: Mapping[str, pd.DataFrame],
    groups: Mapping[str, str],
    universe: Sequence[str] | None = None,
) -> pd.Series:
    """C2 buy&hold equiripartito su U_S a pari esposizione media della strategia di ``result``.

    Riusa ``c2_equal_weight_returns`` del motore (ribilanciamento all'ultima seduta del mese, un
    ingresso al primo fine mese dopo l'ammissibilita', senza costi) sul calendario del giro.
    """
    uni = list(universe) if universe is not None else c2_universe(groups, list(data))
    base = se.c2_equal_weight_returns(data, groups, result.calendar, uni, "U_S")  # A1: universo dichiarato
    capital = float(result.meta.get("capital_eur", 1000.0))
    return c2_equal_exposure_returns(base, mean_exposure(result.daily, capital))


def run_controls(
    result: se.SwingResult,
    data: Mapping[str, pd.DataFrame],
    groups: Mapping[str, str],
    costs: se.SwingCosts,
    block: str | None = None,
) -> dict[str, Any]:
    """C1 e C2 (a pari esposizione) di un giro. Restituisce le due uscite, senza interpretarle."""
    return {
        "c1": c1_control(result, data, costs, block),
        "c2_equal_exposure": c2_matched_exposure(result, data, groups),
        "counts_as_trial": COUNTS_AS_TRIAL,
    }
