"""Famiglie F1 (pullback nel trend) e F2 (rottura di Donchian) della ricerca swing.

Definizioni da ``docs/PREREG_SWING.md`` (congelato): 2.1 regole comuni, 2.2 F1, 2.3 F2, 10.5
indicatori. Le regole rispettano il protocollo ``SwingRule`` di ``research/swing_engine.py``
(10.2) e si passano a ``simulate_swing`` / ``snapshot_signals``.

Solo calcolo: nessuna rete, nessun LLM, nessun import da ``tradingagents/broker/``. Gli indicatori
sono quelli del motore (``sma``, ``rsi_wilder``, ``atr_wilder``, ``donchian_upper``, ``three_down``).
``prepare`` riceve solo barre VALIDE dello strumento e aggiunge colonne causali (il valore in t
dipende da righe <= t); ``entries`` guarda solo l'ultima riga di ogni frame (la barra ``date``).

AMBIGUITA del prereg e interpretazione adottata (sempre la piu' prudente):

* A1 (2.2) "Close > SMA5, al piu' tardi dopo 10 chiusure": SMA5_t include Close_t (10.5) e il
  confronto e' stretto. Il motore chiama ``exit_flag`` solo da 2 chiusure in posizione (2.1).
  Con ``bars_held >= 10`` si esce comunque ("tempo"); se vale anche Close > SMA5 prevale "sma5"
  (etichetta soltanto: l'esecuzione, all'apertura successiva, e' la stessa).
* A2 (2.2) "calo percentuale a 3 giorni piu' forte": C_t / C_{t-3} - 1, il piu' negativo per
  primo (priorita' crescente = prima, quindi la priorita' e' il valore stesso, negativo).
* A3 (2.2) "RSI(2) < 10": confronto stretto; RSI non definito (NaN) = nessun segnale.
  Priorita' = RSI(2), il piu' basso per primo.
* A4 (2.2) Trend: Close_t > SMA200_t stretto; SMA200 non definita = nessun segnale.
* A5 (2.2) "a tempo, H = 5" e (2.3) "H chiusure": ``exit_flag`` restituisce "tempo" quando
  ``bars_held >= H`` (non ``==``: con barre mancanti il contatore non si perde il passaggio).
* A6 (2.3) "massimo degli High da t-N a t-1": e' ``donchian_upper`` (10.5), U_t esclude la barra
  di oggi; segnale Close_t > U_t stretto (un Close uguale al canale non entra).
* A7 (2.3) Stop: sl_pct = m x ATR14_t / Close_t (10.5), cioe' lo stop sta a fill x (1 - sl_pct).
  Il prereg dice "sotto il prezzo d'ingresso" ma 10.5 fissa la formula con il Close del segnale;
  si segue 10.5, che e' la definizione esatta, e lo stop si applica al fill come dice 3.1.
* A8 (2.3) Con ATR14_t non definita o <= 0 il segnale non si da' (lo stop sarebbe nullo e il
  motore rifiuta sl_pct <= 0; la priorita' dividerebbe per zero).
* A9 (2.3) Priorita' = -(Close_t - U_t) / ATR14_t: il motore ordina in modo crescente, quindi il
  segno cambiato mette per primo il valore piu' alto (10.2).
* A10 (1.1) Gli universi sono insiemi di ticker fissi (U_S = G1, U_E = G2+G3, U_A = G1+G2+G3);
  il motore passa a ``entries`` tutti gli strumenti ammissibili, quindi il filtro di universo e'
  della regola. Il costruttore accetta ``universe`` solo per i test con ticker sintetici: non e'
  un parametro della griglia e non compare in ``params``.

Override per i vicini a +-20% (8.4, G9): ``make_rule(config_id, **override)`` costruisce la stessa
configurazione cambiando UN parametro alla volta (chiavi in ``F1_OVERRIDES`` / ``F2_OVERRIDES``).
Il default riproduce il prereg alla lettera; un override non e' una prova (non entra in N = 40),
non cambia ``config_id`` e compare in ``params`` solo se diverso dal valore del prereg.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

import pandas as pd

from research import swing_engine as se

# --------------------------------------------------------------------------------------
# Universi (1.1)
# --------------------------------------------------------------------------------------

U_S: frozenset[str] = frozenset(se.G1_TICKERS)
U_E: frozenset[str] = frozenset(se.G2_TICKERS) | frozenset(se.G3_TICKERS)
U_A: frozenset[str] = U_S | U_E
UNIVERSES: dict[str, frozenset[str]] = {"U_S": U_S, "U_E": U_E, "U_A": U_A}

# --------------------------------------------------------------------------------------
# Griglie (2.2 e 2.3): ESATTAMENTE quelle del prereg
# --------------------------------------------------------------------------------------

RSI_THRESHOLD = 10.0  # 2.2: RSI(2) < 10
RSI_PERIOD = 2  # 2.2: periodo dell'RSI (8.4: un +-20% non da' un intero diverso)
DOWN_DAYS = 3  # 2.2: "3 chiusure consecutive in calo"
TREND_SMA = 200  # 2.2: Close > SMA200
EXIT_SMA = 5  # 2.2: Close > SMA5
F1_MAX_HOLD = 10  # 2.2: "al piu' tardi dopo 10 chiusure"
F1_TIME_HOLD = 5  # 2.2: "a tempo, H = 5"
ATR_N = 14  # 10.5

# (id, trigger, uscita, universo): tabella 2.2, nell'ordine del prereg.
F1_GRID: tuple[tuple[str, str, str, str], ...] = (
    ("F1-1", "rsi2", "sma5", "U_S"),
    ("F1-2", "rsi2", "sma5", "U_E"),
    ("F1-3", "rsi2", "tempo", "U_S"),
    ("F1-4", "rsi2", "tempo", "U_E"),
    ("F1-5", "3ribassi", "sma5", "U_S"),
    ("F1-6", "3ribassi", "sma5", "U_E"),
    ("F1-7", "3ribassi", "tempo", "U_S"),
    ("F1-8", "3ribassi", "tempo", "U_E"),
)

# (id, N, m, H): tabella 2.3, nell'ordine del prereg. Universo U_A per tutte.
F2_GRID: tuple[tuple[str, int, float, int], ...] = (
    ("F2-1", 20, 2.0, 10),
    ("F2-2", 20, 2.0, 20),
    ("F2-3", 20, 3.0, 10),
    ("F2-4", 20, 3.0, 20),
    ("F2-5", 55, 2.0, 10),
    ("F2-6", 55, 2.0, 20),
    ("F2-7", 55, 3.0, 10),
    ("F2-8", 55, 3.0, 20),
)


def _last_row(frame: pd.DataFrame, date: pd.Timestamp) -> pd.Series | None:
    """Ultima riga se e' proprio la barra ``date``, altrimenti None (nessun segnale)."""
    if len(frame) == 0 or frame.index[-1] != date:
        return None
    return frame.iloc[-1]


def _resolve_universe(name: str, universe: Collection[str] | None) -> frozenset[str]:
    return frozenset(universe) if universe is not None else UNIVERSES[name]


def _int_param(name: str, value: Any) -> int:
    """Intero >= 1 (accetta anche un float intero, per esempio 8.0)."""
    if isinstance(value, bool) or int(value) != value or int(value) < 1:
        raise ValueError(f"{name} deve essere un intero >= 1, non {value!r}")
    return int(value)


def _pos_float(name: str, value: Any) -> float:
    v = float(value)
    if not 0.0 < v < float("inf"):
        raise ValueError(f"{name} deve essere > 0 e finito, non {value!r}")
    return v


def n_down(close: pd.Series, n: int) -> pd.Series:
    """C_t < C_{t-1} < ... < C_{t-n}: ``n`` ribassi consecutivi stretti. Con n = 3 e' ``three_down``."""
    ok = pd.Series(True, index=close.index)
    for i in range(n):
        ok &= close.shift(i) < close.shift(i + 1)  # NaN -> False
    return ok.astype(bool)


# --------------------------------------------------------------------------------------
# F1: pullback nel trend (2.2)
# --------------------------------------------------------------------------------------


class F1Rule:
    """Una variante di F1. Trend fisso Close > SMA200, nessuno stop (sl_pct = None)."""

    family = "F1"
    mode = "signal"

    def __init__(
        self,
        config_id: str,
        trigger: str,
        exit_kind: str,
        universe_name: str,
        *,
        universe: Collection[str] | None = None,
        rsi_threshold: float = RSI_THRESHOLD,
        rsi_period: int = RSI_PERIOD,
        down_days: int = DOWN_DAYS,
        trend_sma: int = TREND_SMA,
        exit_sma: int = EXIT_SMA,
        hold: int | None = None,
    ) -> None:
        if trigger not in ("rsi2", "3ribassi"):
            raise ValueError(f"trigger sconosciuto: {trigger!r}")
        if exit_kind not in ("sma5", "tempo"):
            raise ValueError(f"uscita sconosciuta: {exit_kind!r}")
        if universe_name not in ("U_S", "U_E"):
            raise ValueError(f"universo F1 sconosciuto: {universe_name!r}")
        self.config_id = config_id
        self.trigger, self.exit_kind, self.universe_name = trigger, exit_kind, universe_name
        default_hold = F1_MAX_HOLD if exit_kind == "sma5" else F1_TIME_HOLD
        self.hold = _int_param("H", default_hold if hold is None else hold)
        self.rsi_threshold = _pos_float("rsi_threshold", rsi_threshold)
        self.rsi_period = _int_param("rsi_period", rsi_period)
        self.down_days = _int_param("down_days", down_days)
        self.trend_sma = _int_param("trend_sma", trend_sma)
        self.exit_sma = _int_param("exit_sma", exit_sma)
        self.universe = _resolve_universe(universe_name, universe)
        self.params: dict[str, float | str] = {
            "trigger": (f"RSI({self.rsi_period}) < {self.rsi_threshold:g}" if trigger == "rsi2"
                        else f"{self.down_days} chiusure in calo"),
            "exit": (f"Close > SMA{self.exit_sma} o {self.hold} chiusure" if exit_kind == "sma5"
                     else "tempo"),
            "H": self.hold,
            "universe": universe_name,
        }
        # Parametri non esposti dal prereg: in ``params`` solo se diversi dal valore congelato.
        for key, value, default in (
            ("rsi_threshold", self.rsi_threshold, RSI_THRESHOLD),
            ("rsi_period", self.rsi_period, RSI_PERIOD),
            ("down_days", self.down_days, DOWN_DAYS),
            ("trend_sma", self.trend_sma, TREND_SMA),
            ("exit_sma", self.exit_sma, EXIT_SMA),
        ):
            if value != default:
                self.params[key] = value

    def prepare(self, ohlcv: pd.DataFrame, aux: Mapping[str, pd.Series]) -> pd.DataFrame:
        out = ohlcv.copy()
        close = out["Close"]
        out["sma5"] = se.sma(close, self.exit_sma)  # i nomi delle colonne restano quelli del prereg
        out["sma200"] = se.sma(close, self.trend_sma)
        trend = (close > out["sma200"]).fillna(False)  # SMA non definita -> False
        if self.trigger == "rsi2":
            out["rsi2"] = se.rsi_wilder(close, self.rsi_period)
            trig = (out["rsi2"] < self.rsi_threshold).fillna(False)
            out["f1_prio"] = out["rsi2"]
        else:
            trig = n_down(close, self.down_days)
            out["f1_prio"] = close / close.shift(self.down_days) - 1.0  # A2: piu' negativo = piu' forte
        out["f1_signal"] = (trend & trig).astype(bool)
        return out

    def entries(
        self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp
    ) -> list[tuple[str, float, float | None]]:
        res: list[tuple[str, float, float | None]] = []
        for tk, f in frames.items():
            if tk not in self.universe:
                continue
            row = _last_row(f, date)
            if row is None or not bool(row["f1_signal"]):
                continue
            res.append((tk, float(row["f1_prio"]), None))
        return res

    def exit_flag(self, row: pd.Series, bars_held: int) -> str | None:
        if self.exit_kind == "sma5":
            if row["Close"] > row["sma5"]:  # NaN -> False
                return "sma5"
            return "tempo" if bars_held >= self.hold else None
        return "tempo" if bars_held >= self.hold else None

    def target_set(self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp) -> list[str]:
        return []  # modalita' "signal": non usata


# --------------------------------------------------------------------------------------
# F2: rottura di Donchian (2.3)
# --------------------------------------------------------------------------------------


class F2Rule:
    """Una variante di F2. Nessun filtro di trend, stop m x ATR14, uscita a tempo H."""

    family = "F2"
    mode = "signal"

    def __init__(
        self,
        config_id: str,
        n: int,
        m: float,
        hold: int,
        *,
        universe: Collection[str] | None = None,
        atr_n: int = ATR_N,
    ) -> None:
        self.config_id = config_id
        self.n, self.m = _int_param("N", n), _pos_float("m", m)
        self.hold, self.atr_n = _int_param("H", hold), _int_param("atr_n", atr_n)
        self.universe = _resolve_universe("U_A", universe)
        self.params: dict[str, float | str] = {
            "N": self.n, "m": self.m, "H": self.hold, "universe": "U_A",
        }
        if self.atr_n != ATR_N:  # parametro non esposto dal prereg: solo se diverso (8.4)
            self.params["atr_n"] = self.atr_n

    def prepare(self, ohlcv: pd.DataFrame, aux: Mapping[str, pd.Series]) -> pd.DataFrame:
        out = ohlcv.copy()
        out["atr14"] = se.atr_wilder(out["High"], out["Low"], out["Close"], self.atr_n)
        out["donchian"] = se.donchian_upper(out["High"], self.n)
        brk = (out["Close"] > out["donchian"]).fillna(False)
        ok_atr = (out["atr14"] > 0).fillna(False)  # A8
        out["f2_signal"] = (brk & ok_atr).astype(bool)
        out["f2_prio"] = -(out["Close"] - out["donchian"]) / out["atr14"].where(ok_atr)  # A9
        out["f2_sl"] = self.m * out["atr14"] / out["Close"]  # A7 (10.5)
        return out

    def entries(
        self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp
    ) -> list[tuple[str, float, float | None]]:
        res: list[tuple[str, float, float | None]] = []
        for tk, f in frames.items():
            if tk not in self.universe:
                continue
            row = _last_row(f, date)
            if row is None or not bool(row["f2_signal"]):
                continue
            res.append((tk, float(row["f2_prio"]), float(row["f2_sl"])))
        return res

    def exit_flag(self, row: pd.Series, bars_held: int) -> str | None:
        return "tempo" if bars_held >= self.hold else None

    def target_set(self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp) -> list[str]:
        return []  # modalita' "signal": non usata


# --------------------------------------------------------------------------------------
# Elenco delle configurazioni
# --------------------------------------------------------------------------------------


F1_OVERRIDES: tuple[str, ...] = (
    "rsi_threshold", "rsi_period", "down_days", "trend_sma", "exit_sma", "H",
)
F2_OVERRIDES: tuple[str, ...] = ("N", "m", "H", "atr_n")


def _check_overrides(override: Mapping[str, Any], allowed: tuple[str, ...]) -> None:
    unknown = sorted(set(override) - set(allowed))
    if unknown:
        raise ValueError(f"override sconosciuti {unknown}: ammessi {list(allowed)}")


def make_rule(
    config_id: str,
    *,
    universe: Collection[str] | None = None,
    **override: float,
) -> F1Rule | F2Rule:
    """La regola di un ID del prereg (F1-1..F1-8, F2-1..F2-8), con override opzionali (8.4).

    ``override``: uno o piu' parametri sostituiti (``F1_OVERRIDES`` per F1, ``F2_OVERRIDES`` per
    F2; ``H`` = tetto di F1 oppure uscita a tempo). Senza override la regola e' quella del prereg.
    Un override non cambia ``config_id`` e non e' una prova (non entra in N = 40). ``universe``
    serve solo ai test con ticker sintetici.
    """
    for cid, trigger, exit_kind, un in F1_GRID:
        if cid == config_id:
            _check_overrides(override, F1_OVERRIDES)
            ov = dict(override)
            hold = ov.pop("H", None)
            return F1Rule(cid, trigger, exit_kind, un, universe=universe, hold=hold, **ov)
    for cid, n, m, h in F2_GRID:
        if cid == config_id:
            _check_overrides(override, F2_OVERRIDES)
            return F2Rule(
                cid, override.get("N", n), override.get("m", m), override.get("H", h),
                universe=universe, atr_n=override.get("atr_n", ATR_N),
            )
    raise KeyError(f"configurazione sconosciuta: {config_id!r}")


def all_configs(universes: Mapping[str, Collection[str]] | None = None) -> list[Any]:
    """Le 16 regole in ordine F1-1..F1-8, F2-1..F2-8 (ognuna con ``config_id``, ``family``, ``params``).

    ``universes`` (opzionale, solo per i test con ticker sintetici) sostituisce i ticker di
    "U_S", "U_E", "U_A"; di norma si chiama senza argomenti.
    """
    uni = universes or {}
    rules: list[Any] = [
        F1Rule(cid, trig, ex, un, universe=uni.get(un)) for cid, trig, ex, un in F1_GRID
    ]
    rules += [F2Rule(cid, n, m, h, universe=uni.get("U_A")) for cid, n, m, h in F2_GRID]
    return rules
