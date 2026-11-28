"""Famiglie F3 e F4 della ricerca swing (docs/PREREG_SWING.md, sezioni 2.1, 2.4, 2.5, 3.6, 10.5).

Solo calcolo: nessuna rete, nessun LLM, nessun import da ``tradingagents/broker/``. Le regole
seguono il protocollo ``SwingRule`` di ``research/swing_engine.py`` (10.2):

- **F3** (rimbalzo da ipervenduto sugli ETF, U_E = G2 + G3), modo ``"signal"``: ``entries`` +
  ``exit_flag``. Otto varianti F3-1..F3-8 = v x filtro di trend x H.
- **F4** (rotazione per momentum sugli ETF, U_E), modo ``"rebalance"``: ``target_set`` con passo
  ``params["H"]``. Otto varianti F4-1..F4-8 = L x k x H. Il calendario (j - o) mod H = 0 e'
  del motore (``simulate_swing(..., rebalance_offset=o)``), non di queste regole.

Nessun parametro in piu' rispetto al prereg: lo stop di emergenza di F3 (3 x ATR14) e' una costante
uguale per tutte le varianti e non e' una dimensione della griglia.

Universo (1.1, rilievo B1 della revisione): ENTRAMBE le regole filtrano da sole su U_E (27 ETF,
G2 + G3), come fanno F1, F2 e F5. Il motore passa a ``entries`` / ``target_set`` tutti gli strumenti
ammissibili dello snapshot (azioni G1 e UCITS G4 compresi): senza il filtro si comprerebbero i
sopravvissuti G1. ``universe=None`` (nessun filtro) esiste solo per i test con ticker sintetici.

Override per i vicini a +-20% (8.4, G9, rilievo A3): ``make_rule(config_id, **override)`` cambia UN
parametro alla volta (chiavi in ``F3_OVERRIDES`` / ``F4_OVERRIDES``). Il default riproduce il
prereg alla lettera; un override non e' una prova (non entra in N = 40), non cambia ``config_id`` e
compare in ``params`` solo se diverso dal valore del prereg. La priorita' di F3 (rendimento a 5
sedute) resta fissa: l'8.4 non la perturba.

Ogni scelta che il documento congelato lascia aperta e' marcata ``AMBIGUITA`` ed e' sempre
l'interpretazione piu' prudente (meno ingressi, mai un valore inventato).

Niente lookahead: ``prepare`` aggiunge solo colonne con valore in t calcolato da righe <= t; il VIX
e l'SPY entrano con ``aux_asof`` (ultimo valore con data <= t), dopo aver calcolato la SMA sulla
serie ausiliaria stessa.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from typing import Any

import pandas as pd

from research.swing_engine import (
    G2_TICKERS,
    G3_TICKERS,
    atr_wilder,
    aux_asof,
    momentum,
    sma,
)

# U_E = G2 + G3 (1.1): 27 ETF USA. Le regole F3 e F4 lo applicano da sole (default di ``universe``).
UNIVERSE_E: tuple[str, ...] = (*G2_TICKERS, *G3_TICKERS)

STOP_ATR_MULT = 3.0  # 2.4: stop di emergenza fisso a 3 x ATR14_t, uguale per tutte le varianti F3
ATR_N = 14  # 2.4 / 10.5: periodo dell'ATR dello stop di F3
LOW_WINDOW = 5  # 2.4: "la chiusura piu' bassa di 5 sedute"
VIX_SMA_WINDOW = 10  # 10.5: SMA10 delle chiusure del VIX <= t
TREND_SMA_WINDOW = 200  # 2.4: SPY Close > SMA200
TREND_SPY = "SPY>SMA200"
TREND_NONE = "nessuno"

# --------------------------------------------------------------------------------------
# Griglie (2.4 e 2.5): ESATTAMENTE quelle del prereg, nell'ordine del prereg
# --------------------------------------------------------------------------------------

F3_GRID: tuple[tuple[str, float, str, int], ...] = (  # (ID, v, filtro di trend, H)
    ("F3-1", 0.05, TREND_SPY, 5),
    ("F3-2", 0.05, TREND_SPY, 10),
    ("F3-3", 0.05, TREND_NONE, 5),
    ("F3-4", 0.05, TREND_NONE, 10),
    ("F3-5", 0.10, TREND_SPY, 5),
    ("F3-6", 0.10, TREND_SPY, 10),
    ("F3-7", 0.10, TREND_NONE, 5),
    ("F3-8", 0.10, TREND_NONE, 10),
)
F4_GRID: tuple[tuple[str, int, int, int], ...] = (  # (ID, L, k, H)
    ("F4-1", 20, 3, 5),
    ("F4-2", 20, 3, 10),
    ("F4-3", 20, 5, 5),
    ("F4-4", 20, 5, 10),
    ("F4-5", 60, 3, 5),
    ("F4-6", 60, 3, 10),
    ("F4-7", 60, 5, 5),
    ("F4-8", 60, 5, 10),
)


def _int_param(name: str, value: Any, minimum: int = 1) -> int:
    """Intero >= ``minimum`` (accetta anche un float intero, per esempio 8.0)."""
    if isinstance(value, bool) or int(value) != value or int(value) < minimum:
        raise ValueError(f"{name} deve essere un intero >= {minimum}, non {value!r}")
    return int(value)


def _pos_float(name: str, value: Any) -> float:
    v = float(value)
    if not 0.0 < v < float("inf"):
        raise ValueError(f"{name} deve essere > 0 e finito, non {value!r}")
    return v


def _universe(universe: Collection[str] | None) -> frozenset[str] | None:
    return None if universe is None else frozenset(universe)


def n_session_low(close: pd.Series, window: int) -> pd.Series:
    """C_t < min(C_{t-1}, ..., C_{t-window+1}), stretto. Con window = 5 e' ``five_day_low``."""
    prev_min = close.shift(1).rolling(window - 1, min_periods=window - 1).min()
    return (close < prev_min).fillna(False)


def _check_overrides(override: Mapping[str, Any], allowed: tuple[str, ...]) -> None:
    unknown = sorted(set(override) - set(allowed))
    if unknown:
        raise ValueError(f"override sconosciuti {unknown}: ammessi {list(allowed)}")


def _aux_series(aux: Mapping[str, pd.Series], name: str) -> pd.Series:
    if name not in aux:
        raise KeyError(f"manca la serie ausiliaria {name!r}: serve a questa regola")
    s = aux[name].dropna()
    s = s[~s.index.duplicated(keep="last")].sort_index()
    return s


def _last_row(frame: pd.DataFrame, date: pd.Timestamp) -> pd.Series | None:
    """Ultima riga se e' proprio la barra di ``date``; altrimenti None.

    AMBIGUITA 10.2: i frame del motore hanno solo righe <= date e barra valida in date. Una riga
    piu' vecchia non genera mai un segnale (scelta prudente: niente decisioni su dati stantii).
    """
    if frame.empty or frame.index[-1] != date:
        return None
    return frame.iloc[-1]


# --------------------------------------------------------------------------------------
# F3: rimbalzo da ipervenduto con filtro VIX e trend
# --------------------------------------------------------------------------------------


class F3Rule:
    """Entrata alla chiusura t se valgono insieme (2.4):

    1. Close_t < min(Close_{t-1}, ..., Close_{t-4})  (minimo a 5 sedute, stretto);
    2. VIX_t >= (1 + v) x SMA10(VIX)_t;
    3. il filtro di trend della griglia: SPY Close_t > SMA200(SPY)_t, oppure nessuno.

    Uscita a tempo dopo H chiusure. Stop = 3 x ATR14_t / Close_t. Priorita': Close_t / Close_{t-5} - 1
    crescente (il piu' negativo per primo); a parita' decide il ticker (il motore).

    AMBIGUITA 2.4 / 10.5 (tutte nel senso di meno ingressi):
    - la SMA10 del VIX comprende VIX_t (10.5: da t-n+1 a t);
    - il confronto con la soglia e' ">=" come scritto, senza tolleranza;
    - SMA200 dell'SPY non definita (meno di 200 barre) o VIX/SMA10 mancanti: nessun ingresso;
    - ATR14 non definita o nulla (sl_pct = 0 sarebbe rifiutato dal motore): nessun ingresso;
    - per i titoli senza barra in t (festivita' diverse) non c'e' segnale: lo garantisce il motore.
    """

    family = "F3"
    mode = "signal"

    def __init__(
        self,
        config_id: str,
        v: float,
        trend: str,
        H: int,
        *,
        universe: Collection[str] | None = UNIVERSE_E,
        vix_sma: int = VIX_SMA_WINDOW,
        low_window: int = LOW_WINDOW,
        spy_sma: int = TREND_SMA_WINDOW,
        stop_mult: float = STOP_ATR_MULT,
        atr_n: int = ATR_N,
    ):
        if trend not in (TREND_SPY, TREND_NONE):
            raise ValueError(f"filtro di trend sconosciuto: {trend!r}")
        self.config_id = config_id
        self.v, self.trend, self.H = _pos_float("v", v), trend, _int_param("H", H)
        self.vix_sma = _int_param("vix_sma", vix_sma)
        self.low_window = _int_param("low_window", low_window, minimum=2)
        self.spy_sma = _int_param("spy_sma", spy_sma)
        self.stop_mult = _pos_float("stop_mult", stop_mult)
        self.atr_n = _int_param("atr_n", atr_n)
        self.universe_name = "U_E"
        self.universe = _universe(universe)  # None = nessun filtro: solo per i test sintetici
        self.params: dict[str, float | str] = {"v": self.v, "trend": trend, "H": self.H}
        # Parametri non esposti dal prereg: in ``params`` solo se diversi dal valore congelato.
        for key, value, default in (
            ("vix_sma", self.vix_sma, VIX_SMA_WINDOW),
            ("low_window", self.low_window, LOW_WINDOW),
            ("spy_sma", self.spy_sma, TREND_SMA_WINDOW),
            ("stop_mult", self.stop_mult, STOP_ATR_MULT),
            ("atr_n", self.atr_n, ATR_N),
        ):
            if value != default:
                self.params[key] = value

    def prepare(self, ohlcv: pd.DataFrame, aux: Mapping[str, pd.Series]) -> pd.DataFrame:
        out = ohlcv.copy()
        idx = out.index
        close = out["Close"]
        vix = _aux_series(aux, "VIX")
        # La SMA10 si calcola sulla serie del VIX stessa (chiusure <= t), poi si allinea con asof.
        out["vix"] = aux_asof(vix, idx)
        out["vix_sma10"] = aux_asof(sma(vix, self.vix_sma), idx)  # nomi colonna = quelli del prereg
        if self.trend == TREND_SPY:
            spy = _aux_series(aux, "SPY")
            spy_c = aux_asof(spy, idx)
            spy_s = aux_asof(sma(spy, self.spy_sma), idx)
            trend_ok = (spy_c > spy_s).fillna(False)
        else:
            trend_ok = pd.Series(True, index=idx)
        out["low5"] = n_session_low(close, self.low_window)
        out["ret5"] = momentum(close, 5)  # priorita' 2.4: fissa a 5 sedute
        out["atr14"] = atr_wilder(out["High"], out["Low"], close, self.atr_n)
        vix_hot = (out["vix"] >= (1.0 + self.v) * out["vix_sma10"]).fillna(False)
        atr_ok = (out["atr14"] > 0).fillna(False)
        out["f3_signal"] = (out["low5"] & vix_hot & trend_ok & atr_ok & out["ret5"].notna()).astype(bool)
        return out

    def entries(
        self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp
    ) -> list[tuple[str, float, float | None]]:
        res: list[tuple[str, float, float | None]] = []
        for tk, f in frames.items():
            if self.universe is not None and tk not in self.universe:
                continue  # B1: solo U_E (G2 + G3), mai azioni G1 ne' UCITS G4
            row = _last_row(f, date)
            if row is None or not bool(row["f3_signal"]):
                continue
            sl = self.stop_mult * float(row["atr14"]) / float(row["Close"])
            if not (math.isfinite(sl) and sl > 0):
                continue
            res.append((tk, float(row["ret5"]), sl))
        return sorted(res, key=lambda e: (e[1], e[0]))

    def exit_flag(self, row: pd.Series, bars_held: int) -> str | None:
        return "tempo" if bars_held >= self.H else None

    def target_set(self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp) -> list[str]:
        return []


# --------------------------------------------------------------------------------------
# F4: rotazione per momentum
# --------------------------------------------------------------------------------------


class F4Rule:
    """Ribilanciamento ogni H sedute del calendario (2.5, 3.6): si ordinano gli ETF ammissibili per
    Close_t / Close_{t-L} - 1 decrescente, si tengono solo quelli con valore > 0 e l'insieme
    obiettivo sono i primi k. Nessuno stop. Se i positivi sono meno di k, i posti restano liberi.

    AMBIGUITA 2.5:
    - a parita' di momentum decide il ticker in ordine alfabetico (regola comune 2.1);
    - momentum non definito (NaN) o esattamente 0: escluso (il filtro e' "> 0", stretto);
    - il calendario (j - o) mod H = 0 e' applicato dal motore tramite ``rebalance_offset``;
      la regola non decide se oggi e' un giorno di ribilanciamento;
    - l'insieme obiettivo contiene k nomi (anche se k > K posizioni): il taglio ai primi K e'
      del motore (3.2).
    """

    family = "F4"
    mode = "rebalance"

    def __init__(
        self,
        config_id: str,
        L: int,
        k: int,
        H: int,
        *,
        universe: Collection[str] | None = UNIVERSE_E,
    ):
        self.config_id = config_id
        self.L, self.k, self.H = _int_param("L", L), _int_param("k", k), _int_param("H", H)
        self.universe_name = "U_E"
        self.universe = _universe(universe)  # None = nessun filtro: solo per i test sintetici
        self.params: dict[str, float | str] = {"L": self.L, "k": self.k, "H": self.H}

    def prepare(self, ohlcv: pd.DataFrame, aux: Mapping[str, pd.Series]) -> pd.DataFrame:
        out = ohlcv.copy()
        out["mom"] = momentum(out["Close"], self.L)
        return out

    def entries(
        self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp
    ) -> list[tuple[str, float, float | None]]:
        return []

    def exit_flag(self, row: pd.Series, bars_held: int) -> str | None:
        return None

    def target_set(self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp) -> list[str]:
        scored: list[tuple[float, str]] = []
        for tk, f in frames.items():
            if self.universe is not None and tk not in self.universe:
                continue  # B1: solo U_E (G2 + G3), mai azioni G1 ne' UCITS G4
            row = _last_row(f, date)
            if row is None:
                continue
            m = float(row["mom"])
            if math.isfinite(m) and m > 0.0:
                scored.append((m, tk))
        scored.sort(key=lambda s: (-s[0], s[1]))
        return [tk for _, tk in scored[: self.k]]


# --------------------------------------------------------------------------------------
# Elenco delle 16 configurazioni
# --------------------------------------------------------------------------------------


F3_OVERRIDES: tuple[str, ...] = (
    "v", "H", "vix_sma", "low_window", "spy_sma", "stop_mult", "atr_n",
)
F4_OVERRIDES: tuple[str, ...] = ("L", "k", "H")


def make_rule(
    config_id: str,
    *,
    universe: Collection[str] | None = UNIVERSE_E,
    **override: float,
) -> F3Rule | F4Rule:
    """Costruisce la regola di un ID del prereg (F3-1..F3-8, F4-1..F4-8), con override (8.4).

    ``override``: uno o piu' parametri sostituiti (``F3_OVERRIDES`` per F3, ``F4_OVERRIDES`` per
    F4). Senza override la regola e' quella del prereg. Un override non cambia ``config_id`` e non
    e' una prova (non entra in N = 40). ``universe`` e' U_E: ``None`` solo per i test sintetici.
    """
    for cid, v, trend, h in F3_GRID:
        if cid == config_id:
            _check_overrides(override, F3_OVERRIDES)
            ov = dict(override)
            return F3Rule(cid, ov.pop("v", v), trend, ov.pop("H", h), universe=universe, **ov)
    for cid, lookback, k, h in F4_GRID:
        if cid == config_id:
            _check_overrides(override, F4_OVERRIDES)
            return F4Rule(
                cid, override.get("L", lookback), override.get("k", k), override.get("H", h),
                universe=universe,
            )
    raise KeyError(f"configurazione sconosciuta: {config_id!r}")


def all_configs(universe: Collection[str] | None = UNIVERSE_E) -> list[dict[str, Any]]:
    """Le 16 configurazioni in ordine (F3-1..F3-8, F4-1..F4-8): config_id, family, params."""
    out = []
    for cid, *_ in (*F3_GRID, *F4_GRID):
        rule = make_rule(cid, universe=universe)
        out.append({"config_id": rule.config_id, "family": rule.family, "params": dict(rule.params)})
    return out


def all_rules(universe: Collection[str] | None = UNIVERSE_E) -> list[F3Rule | F4Rule]:
    """Le stesse 16 configurazioni come oggetti regola pronti per ``simulate_swing``."""
    return [make_rule(c["config_id"], universe=universe) for c in all_configs(universe)]
