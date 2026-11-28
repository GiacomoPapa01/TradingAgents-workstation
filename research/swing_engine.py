"""Motore di simulazione per la ricerca swing (docs/PREREG_SWING.md, sezione 10).

Solo calcolo: nessuna rete, nessun LLM, nessun import da ``tradingagents/broker/``.
Il documento ``docs/PREREG_SWING.md`` e' congelato (sha256 in ``PREREG_SWING.sha256``): ogni
scelta di questo modulo che il documento lascia aperta e' dichiarata in un commento marcato
``AMBIGUITA``, ed e' sempre l'interpretazione piu' costosa per la strategia.

Le famiglie F1-F5 NON sono qui: arrivano da altri moduli attraverso il protocollo
``SwingRule`` (10.2). Per i test si usano regole giocattolo.

Convenzioni: frazioni e non percentuali (``0.01`` e' l'1%); importi in EUR salvo dove indicato;
indici di calendario = posizione della seduta nel calendario del blocco (date dell'SPY), da 0.

Le funzioni statistiche di 10.2 (``c1_shift_test``, ``stationary_bootstrap_indices``,
``deflated_sharpe``, ``reality_check``) stanno in ``research/swing_stats.py`` e sono riesportate
da qui in modo pigro (``swing_stats`` importa il motore, non il contrario).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import pandas as pd

from tradingagents.quant.walkforward import data_fingerprint, freeze_selection  # noqa: F401

# --------------------------------------------------------------------------------------
# Costanti (prereg 1, 3, 4, 5, 10.6)
# --------------------------------------------------------------------------------------

SEED_BASE = 20261127
COLUMNS = ["Date", "Open", "High", "Low", "Close", "Volume"]
OHLC = ["Open", "High", "Low", "Close"]
OHLCV = [*OHLC, "Volume"]

RESEARCH_DIR = Path.home() / ".tradingagents" / "ricerca" / "swing"
SNAPSHOT_DIR = RESEARCH_DIR / "snapshot-20261127"
FINALISTS_PATH = RESEARCH_DIR / "finaliste.json"
HOLDOUT_OPENED_PATH = RESEARCH_DIR / "holdout_aperto.json"
PREREG_PATH = Path(__file__).resolve().parent.parent / "docs" / "PREREG_SWING.md"
PREREG_SHA_PATH = PREREG_PATH.with_suffix(".sha256")
RUNS_DIR = RESEARCH_DIR / "giri"
LEDGER_PATH = RESEARCH_DIR / "registro_giri.jsonl"

LAST_BAR = pd.Timestamp("2026-11-25")  # 1.3: nessuna barra oltre questa data
HOLDOUT_START = pd.Timestamp("2020-01-02")
SELECTION_END = pd.Timestamp("2019-12-31")  # 3.5: nella selezione i dati si troncano qui
FINGERPRINT_START = "2005-01-03"  # 5.3 punto 4: impronta dei dati dal 2005-01-03 al 2019-12-31

BLOCKS: dict[str, tuple[str, str]] = {  # 5.1
    "riscaldamento": ("2005-01-03", "2005-12-30"),
    "addestramento": ("2006-01-03", "2014-12-31"),
    "convalida": ("2015-01-02", "2019-12-31"),
    "addestramento+convalida": ("2006-01-03", "2019-12-31"),
    "holdout": ("2020-01-02", "2026-11-25"),
}
BLOCK_ID = {"addestramento": 1, "convalida": 2, "addestramento+convalida": 3, "holdout": 4}

MIN_BARS = 252  # 1.4 punto 1
MIN_DOLLAR_VOLUME = 20_000_000.0  # 1.4 punto 2
DOLLAR_WINDOW = 20
BAR_TOL = 0.001  # 1.5 punto 1
MAX_INVALID_SHARE = 0.005  # 1.5 punto 2
MAX_FLAT_SHARE = 0.05  # 1.5 punto 3
USD_PER_EUR = 1.10  # K_FX, 4.1
MIN_SIZE_FRACTION = 0.5  # 3.2: rifiutato se sotto 0,5 x P
MIN_HOLD_FOR_RULE_EXIT = 2  # 2.1: le uscite di regola contano da 2 chiusure in su

def _tickers(text: str) -> tuple[str, ...]:
    return tuple(text.split())


G1_TICKERS = _tickers(

        "AAPL MSFT NVDA AMZN GOOGL META AVGO TSLA JPM V MA UNH XOM JNJ PG HD COST WMT KO PEP MRK "
        "ABBV LLY CVX BAC CRM ORCL NFLX AMD ADBE CSCO TMO MCD ABT DIS CAT GE IBM QCOM TXN INTU "
        "AMGN HON LOW NKE SBUX BA T VZ PFE INTC"

)
G2_TICKERS = _tickers("XLK XLF XLE XLV XLY XLP XLI XLU XLB XLRE XLC")
G3_TICKERS = _tickers("SPY QQQ IWM DIA EFA EEM VGK EWJ EWG EWZ FXI TLT IEF GLD SLV USO")
G4_TICKERS = _tickers(
    "CSPX.L IWDA.AS EIMI.L CNDX.L EXS1.DE VGWD.DE XY4P.DE EXSA.DE IGLN.L IUSN.DE EUNA.DE"
)
GROUP_TICKERS: dict[str, tuple[str, ...]] = {
    "G1": G1_TICKERS, "G2": G2_TICKERS, "G3": G3_TICKERS, "G4": G4_TICKERS,
}
G4_SPREAD = {  # 4.3, per lato
    "CSPX.L": 0.00011, "IWDA.AS": 0.00017, "CNDX.L": 0.00026, "EIMI.L": 0.00043,
    "EXS1.DE": 0.00026, "EXSA.DE": 0.00031, "IUSN.DE": 0.00034, "VGWD.DE": 0.00026,
    "IGLN.L": 0.00018, "EUNA.DE": 0.00043, "XY4P.DE": 0.00034,
}

# Universi delle famiglie (1.1): U_S = G1, U_E = G2 + G3, U_A = G1 + G2 + G3; G4 solo per 5.4.
# Dizionario volutamente modificabile: i test con ticker sintetici lo sostituiscono con monkeypatch.
UNIVERSES: dict[str, frozenset[str]] = {
    "U_S": frozenset(G1_TICKERS),
    "U_E": frozenset((*G2_TICKERS, *G3_TICKERS)),
    "U_A": frozenset((*G1_TICKERS, *G2_TICKERS, *G3_TICKERS)),
    "G4": frozenset(G4_TICKERS),
}
FAMILY_UNIVERSE = {"F2": "U_A", "F3": "U_E", "F4": "U_E", "F5": "U_S"}  # F1 lo da ``params``
N_TRIALS = 40  # 2.8: le prove della correzione per test multipli

TRADE_COLUMNS = [
    "config_id", "family", "block", "scenario", "size_eur", "offset", "ticker", "group",
    "signal_date", "entry_date", "exit_date", "entry_idx", "exit_idx", "exit_type", "reason",
    "priority", "ref_entry", "fill_entry", "ref_exit", "fill_exit", "units", "notional_eur",
    "gross_pnl_eur", "spread_eur", "slippage_eur", "fee_pct_eur", "fee_fixed_eur",
    "cost_total_eur", "pnl_eur", "ret_gross", "ret_net", "excess_ret", "bars_held", "sl_pct",
    "open_at_end",
]
DAILY_COLUMNS = [
    "date", "equity_eur", "cash_eur", "exposure_eur", "n_positions", "pnl_eur_day",
    "costs_eur_day", "r_t",
]
REJECT_COLUMNS = ["date", "ticker", "reason"]
REJECT_REASONS = ("salto in apertura", "posti", "liquidità", "barra mancante", "duplicato")


class HoldoutLocked(RuntimeError):
    """Si e' chiesto un dato dal 2020-01-02 in poi senza finaliste.json valido e senza il flag."""


class HoldoutAlreadyOpened(HoldoutLocked):
    """``holdout_aperto.json`` esiste gia': l'holdout si apre una volta sola (5.3 punto 5)."""


# --------------------------------------------------------------------------------------
# Costi (sezione 4)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class GroupCost:
    """Costi per lato di un gruppo: frazioni, e la commissione fissa in dollari."""

    spread: float
    slippage: float
    fee_pct: float
    fee_fixed_usd: float


@dataclass(frozen=True)
class SwingCosts:
    by_group: Mapping[str, GroupCost]
    by_ticker_spread: Mapping[str, float] = field(default_factory=dict)  # solo G4 (4.3)
    usd_per_eur: float = USD_PER_EUR
    scenario: str = "base"  # "ottimistico" | "base" | "base-1usd" | "stress"

    def side(self, group: str, ticker: str) -> tuple[float, float, float, float]:
        """(spread, slittamento, commissione proporzionale, commissione fissa in EUR) per lato."""
        try:
            gc = self.by_group[group]
        except KeyError:
            raise KeyError(f"nessun costo per il gruppo {group!r}") from None
        if group == "G4":
            if ticker not in self.by_ticker_spread:
                raise KeyError(f"manca lo spread misurato di {ticker} (tabella 4.3)")
            spread = float(self.by_ticker_spread[ticker])
        else:
            spread = gc.spread
        return spread, gc.slippage, gc.fee_pct, gc.fee_fixed_usd / self.usd_per_eur


SCENARIOS = ("ottimistico", "base", "base-1usd", "stress")
_US_SPREAD = {"ottimistico": 0.0001, "base": 0.0002, "base-1usd": 0.0002, "stress": 0.00026}
_SLIP = {"ottimistico": 0.0, "base": 0.00025, "base-1usd": 0.00025, "stress": 0.000325}
_ETF_FEE = {"ottimistico": 0.0015, "base": 0.0015, "base-1usd": 0.0015, "stress": 0.00195}
_G1_FIXED_USD = {"ottimistico": 1.0, "base": 2.0, "base-1usd": 1.0, "stress": 2.6}
_G4_SPREAD_MULT = {"ottimistico": 0.5, "base": 1.0, "base-1usd": 1.0, "stress": 1.3}
_G4_FEE = {"ottimistico": 0.0, "base": 0.0015, "base-1usd": 0.0015, "stress": 0.00195}


def make_costs(scenario: str = "base") -> SwingCosts:
    """Tabella 4.2 per lo scenario scelto."""
    if scenario not in SCENARIOS:
        raise ValueError(f"scenario sconosciuto: {scenario!r} (validi: {SCENARIOS})")
    s, q = _US_SPREAD[scenario], _SLIP[scenario]
    by_group = {
        "G1": GroupCost(s, q, 0.0, _G1_FIXED_USD[scenario]),
        "G2": GroupCost(s, q, _ETF_FEE[scenario], 0.0),
        "G3": GroupCost(s, q, _ETF_FEE[scenario], 0.0),
        "G4": GroupCost(0.0, q, _G4_FEE[scenario], 0.0),  # lo spread G4 e' per strumento
    }
    mult = _G4_SPREAD_MULT[scenario]
    return SwingCosts(
        by_group=by_group,
        by_ticker_spread={k: v * mult for k, v in G4_SPREAD.items()},
        scenario=scenario,
    )


def trade_economics(
    size: Any, ref_entry: Any, ref_exit: Any, spread: Any, slip: Any, fee_pct: Any, fixed_eur: Any
) -> dict[str, Any]:
    """Formula 4.1 per un trade (scalari o array numpy).

    Il costo totale e' ``lordo - netto``. La parte di prezzo (spread + slittamento) si ripartisce
    tra spread e slittamento in proporzione a s e q, cosi' le componenti sommano esattamente al
    totale. ``entry_cost`` e' la parte di costo gia' pagata al giorno d'ingresso; il resto cade
    nel giorno d'uscita (serve al registro giornaliero, audit 6).
    """
    sq = spread + slip
    fill_entry = ref_entry * (1.0 + sq)
    units = size / fill_entry
    fill_exit = ref_exit * (1.0 - sq)
    proceeds = units * fill_exit
    fee_in, fee_out = size * fee_pct, proceeds * fee_pct
    pnl = proceeds - fee_out - fixed_eur - size - fee_in - fixed_eur
    gross = size * (ref_exit / ref_entry - 1.0)
    cost_total = gross - pnl
    fees = fee_in + fee_out + 2.0 * fixed_eur
    price_cost = cost_total - fees
    safe = np.where(sq > 0, sq, 1.0)
    spread_eur = np.where(sq > 0, price_cost * spread / safe, 0.0)
    slip_eur = np.where(sq > 0, price_cost * slip / safe, 0.0)
    if np.ndim(spread_eur) == 0:
        spread_eur, slip_eur = float(spread_eur), float(slip_eur)
    return {
        "fill_entry": fill_entry, "fill_exit": fill_exit, "units": units, "proceeds": proceeds,
        "fee_pct_in": fee_in, "fee_pct_out": fee_out, "fee_pct": fee_in + fee_out,
        "fee_fixed": 2.0 * fixed_eur, "gross": gross, "pnl": pnl, "cost_total": cost_total,
        "spread_eur": spread_eur, "slippage_eur": slip_eur,
        "entry_cost": fee_in + fixed_eur + size * sq / (1.0 + sq),
    }


# --------------------------------------------------------------------------------------
# Indicatori (10.5): tutti causali, calcolati sulle sole barre valide dello strumento
# --------------------------------------------------------------------------------------


def sma(close: pd.Series, n: int) -> pd.Series:
    """Media semplice di Close da t-n+1 a t; non definita con meno di n barre."""
    return close.rolling(n, min_periods=n).mean()


def rsi_wilder(close: pd.Series, n: int = 2) -> pd.Series:
    """RSI di Wilder: la prima media e' la semplice dei primi n valori, poi (n-1)/n + 1/n."""
    c = close.to_numpy(dtype=float)
    out = np.full(len(c), np.nan)
    if len(c) > n:
        d = np.diff(c)
        up, dn = np.maximum(d, 0.0), np.maximum(-d, 0.0)
        au, ad = up[:n].mean(), dn[:n].mean()
        for k in range(n, len(c)):  # k = indice della barra; d[k-1] = C_k - C_{k-1}
            if k > n:
                au = ((n - 1) * au + up[k - 1]) / n
                ad = ((n - 1) * ad + dn[k - 1]) / n
            if ad == 0.0:
                out[k] = 100.0 if au > 0.0 else 50.0
            else:
                out[k] = 100.0 - 100.0 / (1.0 + au / ad)
    return pd.Series(out, index=close.index, name=f"rsi{n}")


def atr_wilder(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    """ATR di Wilder: TR della prima barra = H-L; la prima ATR e' la media dei primi n TR."""
    h, lo, c = (x.to_numpy(dtype=float) for x in (high, low, close))
    tr = h - lo
    if len(c) > 1:
        prev = c[:-1]
        tr[1:] = np.maximum.reduce([h[1:] - lo[1:], np.abs(h[1:] - prev), np.abs(lo[1:] - prev)])
    out = np.full(len(c), np.nan)
    if len(c) >= n:
        a = tr[:n].mean()
        out[n - 1] = a
        for k in range(n, len(c)):
            a = ((n - 1) * a + tr[k]) / n
            out[k] = a
    return pd.Series(out, index=close.index, name=f"atr{n}")


def donchian_upper(high: pd.Series, n: int) -> pd.Series:
    """U_t = max(H_{t-n}, ..., H_{t-1}): il massimo esclude la barra di oggi."""
    return high.shift(1).rolling(n, min_periods=n).max()


def three_down(close: pd.Series) -> pd.Series:
    """C_t < C_{t-1} < C_{t-2} < C_{t-3}."""
    c1, c2, c3 = close.shift(1), close.shift(2), close.shift(3)
    return ((close < c1) & (c1 < c2) & (c2 < c3)).fillna(False)


def five_day_low(close: pd.Series) -> pd.Series:
    """C_t < min(C_{t-1}, ..., C_{t-4}) (minimo a 5 sedute di F3)."""
    return (close < close.shift(1).rolling(4, min_periods=4).min()).fillna(False)


def momentum(close: pd.Series, lookback: int) -> pd.Series:
    """C_t / C_{t-L} - 1, sulle barre dello strumento."""
    return close / close.shift(lookback) - 1.0


def aux_asof(series: pd.Series, index: pd.DatetimeIndex) -> pd.Series:
    """Valore piu' recente con data <= t per ogni t di ``index`` (audit 14, 5.4).

    Per i segnali USA con VIX e SPY della stessa data e per G4 con l'ultimo valore <= t.
    """
    s = series.dropna()
    s = s[~s.index.duplicated(keep="last")].sort_index()
    return s.reindex(index, method="ffill")


# --------------------------------------------------------------------------------------
# Qualita' dei dati (1.5) e ammissibilita' (1.4)
# --------------------------------------------------------------------------------------


def clean_frame(df: pd.DataFrame, group: str) -> pd.DataFrame:
    """Applica 1.5 punti 1 e 3 a un CSV grezzo.

    Restituisce Open..Volume (float, con le correzioni sotto lo 0,1%) piu' ``valid`` (bool) e
    ``invalid_reason`` ("" se valida; "prezzo", "ohlc", "volume" o "piatta").

    AMBIGUITA 1.5.1: "per piu' dello 0,1% relativo" non dice relativo a cosa. Si misura rispetto
    a min(Open, Close) per il Low e a max(Open, Close) per l'High. Una barra coerente non si
    tocca; tra 0 e 0,1% si corregge; oltre e' non valida.
    AMBIGUITA 1.5.3: la barra piatta (O=H=L=C e Volume=0) si valuta sui valori GREZZI; per G4 il
    solo Volume=0 non basta (nessun filtro di volume), per G1-G3 Volume=0 o mancante e' non valido.
    """
    out = df[OHLCV].astype(float).copy()
    o, h, lo, c, v = (out[k].to_numpy() for k in ("Open", "High", "Low", "Close", "Volume"))
    px = out[OHLC]
    bad_px = (px.isna() | (px <= 0)).any(axis=1).to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        lo_ref, hi_ref = np.minimum(o, c), np.maximum(o, c)
        rel_lo = (lo - lo_ref) / lo_ref
        rel_hi = (hi_ref - h) / hi_ref
    big = ~bad_px & ((rel_lo > BAR_TOL) | (rel_hi > BAR_TOL))
    fixable = ~bad_px & ~big
    out.loc[fixable, "Low"] = np.minimum.reduce([lo, o, c])[fixable]
    out.loc[fixable, "High"] = np.maximum.reduce([h, o, c])[fixable]
    vol_bad = np.isnan(v) | (v == 0)
    reason = np.full(len(out), "", dtype=object)
    if group == "G4":
        flat = ~bad_px & (o == h) & (h == lo) & (lo == c) & vol_bad
        reason[flat] = "piatta"
    else:
        reason[vol_bad] = "volume"
    reason[big] = "ohlc"
    reason[bad_px] = "prezzo"
    out["valid"] = reason == ""
    out["invalid_reason"] = reason
    return out


def block_quality(
    cleaned: Mapping[str, pd.DataFrame], groups: Mapping[str, str], start: Any, end: Any
) -> dict[str, dict[str, Any]]:
    """1.5 punti 2 e 3: quota di barre non valide per strumento nel blocco ed esclusioni.

    AMBIGUITA 1.5.3: per G4 le barre piatte hanno una soglia propria (5%); le altre barre non
    valide di G4 restano sotto la soglia dello 0,5%. Escluso se una delle due e' superata.
    Esclusione solo su criteri di dato, mai sui rendimenti.
    """
    t0, t1 = pd.Timestamp(start), pd.Timestamp(end)
    report = {}
    for tk, df in cleaned.items():
        w = df.loc[(df.index >= t0) & (df.index <= t1)]
        n = len(w)
        flat = int((w["invalid_reason"] == "piatta").sum())
        other = int((~w["valid"]).sum()) - flat
        why = ""
        if n:
            if other / n > MAX_INVALID_SHARE:
                why = f"barre non valide {other}/{n} > 0,5%"
            elif flat / n > MAX_FLAT_SHARE:
                why = f"barre piatte {flat}/{n} > 5%"
        report[tk] = {
            "group": groups.get(tk, ""), "n_bars": n, "n_invalid": other, "n_flat": flat,
            "excluded": bool(why), "why": why,
        }
    return report


def eligibility(valid_frame: pd.DataFrame, group: str) -> pd.Series:
    """1.4: >= 252 barre valide fino a t, e per G1-G3 mediana di Close x Volume (20 barre) >= 20 M$.

    AMBIGUITA 1.4.2: Close e' rettificato (auto_adjust), quindi nel passato il controvalore e'
    sottostimato: il filtro e' piu' severo, il che e' prudente.
    """
    n = np.arange(1, len(valid_frame) + 1)
    ok = pd.Series(n >= MIN_BARS, index=valid_frame.index)
    if group != "G4":
        dv = (valid_frame["Close"] * valid_frame["Volume"]).rolling(
            DOLLAR_WINDOW, min_periods=DOLLAR_WINDOW
        ).median()
        ok &= dv >= MIN_DOLLAR_VOLUME
    return ok.astype(bool)


def suspicious_jumps(df: pd.DataFrame, spy_close: pd.Series) -> pd.DataFrame:
    """1.5 punto 4: solo segnalazione (le correzioni le decide l'agente dei dati).

    ``salto_apertura``: |Open_t / Close_{t-1} - 1| > 8% con SPY che si muove meno del 2% nella
    stessa data. ``salto_25``: |Close_t / Close_{t-1} - 1| > 25%.
    """
    prev = df["Close"].shift(1)
    gap = (df["Open"] / prev - 1.0).abs()
    cc = (df["Close"] / prev - 1.0).abs()
    spy = spy_close.dropna().pct_change().abs().reindex(df.index)
    a = (gap > 0.08) & (spy < 0.02)
    b = cc > 0.25
    rows = [(d, "salto_apertura", float(gap[d]), float(spy[d])) for d in df.index[a.fillna(False)]]
    rows += [(d, "salto_25", float(cc[d]), float(spy[d])) for d in df.index[b.fillna(False)]]
    out = pd.DataFrame(rows, columns=["date", "kind", "jump", "spy_move"])
    return out.sort_values(["date", "kind"]).reset_index(drop=True)


# --------------------------------------------------------------------------------------
# Caricamento (10.1, 5.3 punto 5, audit 11 e 13)
# --------------------------------------------------------------------------------------


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def normalize_eol(data: bytes) -> bytes:
    """Terminatori di riga LF (CRLF e CR isolati diventano LF): N10, l'hash non cambia tra Windows e git."""
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def sha256_text(path: Path | str) -> str:
    """sha256 di un file di TESTO con i terminatori di riga normalizzati (LF), come per il codice (N10)."""
    return hashlib.sha256(normalize_eol(Path(path).read_bytes())).hexdigest()


def manifest_sha256(root: Path | str) -> str:
    """sha256 di ``manifest.json`` (righe normalizzate): congela lo snapshot, volumi compresi (N3)."""
    return sha256_text(Path(root) / "manifest.json")


def read_csv_strict(path: Path) -> pd.DataFrame:
    """CSV con l'intestazione esatta, date ISO crescenti e senza duplicati (10.1)."""
    df = pd.read_csv(path)
    if list(df.columns) != COLUMNS:
        raise ValueError(f"{path}: intestazione inattesa {list(df.columns)}")
    idx = pd.DatetimeIndex(pd.to_datetime(df["Date"], format="%Y-%m-%d"), name="Date")
    if idx.has_duplicates or not idx.is_monotonic_increasing:
        raise ValueError(f"{path}: date duplicate o non crescenti")
    out = df.drop(columns="Date").astype(float)
    out.index = idx
    return out


_CONFIG_RE = re.compile(r"^F([1-5])-\d+$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _norm_params(params: Mapping[str, Any]) -> dict[str, Any]:
    """Parametri in forma confrontabile (numeri come float, il resto come testo)."""
    out: dict[str, Any] = {}
    for k, v in dict(params).items():
        if isinstance(v, (bool, np.bool_)):
            out[str(k)] = bool(v)
        elif isinstance(v, (int, float, np.integer, np.floating)):
            out[str(k)] = float(v)
        else:
            out[str(k)] = str(v)
    return out


def _prereg_sha256() -> str:
    """sha256 di PREREG_SWING.md, verificato contro PREREG_SWING.sha256 (il documento e' congelato)."""
    actual = sha256_text(PREREG_PATH)  # N10: righe normalizzate (LF)
    try:
        frozen = PREREG_SHA_PATH.read_text(encoding="utf-8-sig").split()[0].lower()
    except (OSError, IndexError) as exc:
        raise HoldoutLocked(f"impossibile leggere {PREREG_SHA_PATH.name}: {exc}") from exc
    if actual != frozen:
        raise HoldoutLocked("PREREG_SWING.md non coincide con PREREG_SWING.sha256: documento modificato")
    return actual


def _ticker_fingerprints(data: Mapping[str, pd.DataFrame]) -> dict[str, str]:
    return {tk: data_fingerprint({tk: df}, FINGERPRINT_START, str(SELECTION_END.date()))
            for tk, df in sorted(data.items())}


def _check_finalist_entries(entries: Any) -> None:
    if not isinstance(entries, list) or not 1 <= len(entries) <= 2:
        raise HoldoutLocked("finaliste.json: servono 1 o 2 finaliste (5.3 punto 4)")
    families = set()
    for e in entries:
        m = _CONFIG_RE.match(str(e.get("config_id", ""))) if isinstance(e, dict) else None
        if m is None or e.get("family") != f"F{m.group(1)}" or not isinstance(e.get("params"), dict):
            raise HoldoutLocked(f"finaliste.json: voce non valida {e!r}")
        families.add(e["family"])
    if len(families) != len(entries):
        raise HoldoutLocked("finaliste.json: al piu' una finalista per famiglia")


def freeze_finalists(
    finalists: Sequence[Mapping[str, Any]], data: Mapping[str, pd.DataFrame],
    path: Path | str | None = None, *, extra: Mapping[str, Any] | None = None,
) -> Path:
    """Scrive ``finaliste.json`` (5.3 punto 4) con ``freeze_selection`` (modalita' "x").

    ``finalists``: al piu' 2 voci ``{"config_id", "family", "params"}``, al piu' una per famiglia.
    Il file contiene i parametri, l'impronta ``data_fingerprint`` di ``data`` dal 2005-01-03 al
    2019-12-31 (``data`` = tutto lo snapshot caricato con holdout chiuso), le impronte per strumento
    e lo sha256 di PREREG_SWING.md. Non sovrascrive mai.

    ``extra`` (N3, N4): altri campi da congelare nello stesso file, per esempio ``manifest_sha256``,
    ``code_sha256`` e le impostazioni del giro; non possono sostituire i campi del motore.
    """
    own = {"prereg_sha256": _prereg_sha256(), "ticker_fingerprints": _ticker_fingerprints(data)}
    clash = sorted(set(extra or {}) & set(own))
    if clash:
        raise ValueError(f"extra non puo' sostituire i campi del motore: {clash}")
    entries = [{"config_id": str(f["config_id"]), "family": str(f["family"]),
                "params": _norm_params(f["params"])} for f in finalists]
    _check_finalist_entries(entries)
    return freeze_selection(
        FINALISTS_PATH if path is None else path,
        {"finalists": entries},
        data_fingerprint(data, FINGERPRINT_START, str(SELECTION_END.date())),
        extra={**dict(extra or {}), **own},
    )


def load_finalists() -> dict[str, Any]:
    """Legge e VALIDA ``FINALISTS_PATH`` (percorso fisso, non un parametro). Solleva HoldoutLocked.

    Controlla: file presente e leggibile; 1-2 finaliste con ID e famiglia coerenti; ``fingerprint`` e
    impronte per strumento esadecimali; sha256 del prereg uguale a quello di PREREG_SWING.sha256 (e
    al documento su disco).
    """
    path = Path(FINALISTS_PATH)
    if not path.is_file():
        raise HoldoutLocked("manca finaliste.json: l'holdout resta chiuso (5.3)")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        params, extra, fp = payload["params"], payload["extra"], payload["fingerprint"]
        entries = params["finalists"]
        per_ticker = extra["ticker_fingerprints"]
        frozen_prereg = extra["prereg_sha256"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HoldoutLocked(f"finaliste.json non valido: {exc!r}") from exc
    _check_finalist_entries(entries)
    if not isinstance(fp, str) or not _HEX64.match(fp):
        raise HoldoutLocked("finaliste.json: impronta dei dati non valida")
    if (not isinstance(per_ticker, dict) or not per_ticker
            or not all(isinstance(v, str) and _HEX64.match(v) for v in per_ticker.values())):
        raise HoldoutLocked("finaliste.json: impronte per strumento non valide")
    if frozen_prereg != _prereg_sha256():
        raise HoldoutLocked("finaliste.json: sha256 del prereg diverso da quello congelato")
    for key in ("manifest_sha256", "code_sha256", "selezione_sha256"):  # N3, N4: se ci sono, esadecimali
        if key in extra and not (isinstance(extra[key], str) and _HEX64.match(extra[key])):
            raise HoldoutLocked(f"finaliste.json: {key} non valido")
    return {"payload": payload, "finalists": {e["config_id"]: e for e in entries}, "extra": extra,
            "fingerprint": fp, "ticker_fingerprints": per_ticker, "sha256": sha256_file(path)}


def _check_data_matches_freeze(
    data: Mapping[str, pd.DataFrame], info: Mapping[str, Any], *, whole: bool
) -> None:
    """Le barre <= 2019-12-31 di ``data`` sono quelle congelate (impronte per strumento; se ``whole``
    anche l'impronta globale, quindi tutto lo snapshot e nient'altro)."""
    frozen = info["ticker_fingerprints"]
    for tk, fp in _ticker_fingerprints(data).items():
        if frozen.get(tk) != fp:
            raise HoldoutLocked(f"{tk}: i dati non coincidono con l'impronta di finaliste.json")
    if whole and data_fingerprint(
            data, FINGERPRINT_START, str(SELECTION_END.date())) != info["fingerprint"]:
        raise HoldoutLocked("l'impronta dei dati non coincide con quella di finaliste.json")


def check_holdout_access(end: Any, holdout_unlocked: bool) -> None:
    """Audit 11, 5.3 punto 5: le date >= 2020-01-02 servono sia il flag sia un finaliste.json VALIDO."""
    if pd.Timestamp(end) < HOLDOUT_START:
        return
    if not holdout_unlocked:
        raise HoldoutLocked(f"data {pd.Timestamp(end).date()} >= 2020-01-02: manca --apri-holdout")
    load_finalists()


def _read_opened() -> dict[str, Any] | None:
    path = Path(HOLDOUT_OPENED_PATH)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HoldoutLocked(f"holdout_aperto.json illeggibile: {exc!r}") from exc


def open_holdout(data: Mapping[str, pd.DataFrame], *, now: datetime | None = None) -> Path:
    """L'UNICA apertura: scrive ``holdout_aperto.json`` (modalita' "x"). Una seconda apertura fallisce.

    ``data``: lo snapshot completo come l'ha congelato ``freeze_finalists``. La chiama
    ``load_snapshot`` quando deve restituire barre >= 2020-01-02.
    """
    info = load_finalists()
    if Path(HOLDOUT_OPENED_PATH).exists():
        raise HoldoutAlreadyOpened("holdout_aperto.json esiste: l'holdout e' gia' stato aperto (5.3)")
    _check_data_matches_freeze(data, info, whole=True)
    record = {
        "opened": (now or datetime.now()).isoformat(timespec="seconds"),
        "finalists_sha256": info["sha256"], "prereg_sha256": _prereg_sha256(),
        "fingerprint": info["fingerprint"], "config_ids": sorted(info["finalists"]),
    }
    path = Path(HOLDOUT_OPENED_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as fh:
            json.dump(record, fh, indent=2, ensure_ascii=False)
    except FileExistsError as exc:
        raise HoldoutAlreadyOpened("holdout_aperto.json esiste: l'holdout e' gia' stato aperto") from exc
    return path


def require_holdout_open(rule: Any | None, data: Mapping[str, pd.DataFrame]) -> None:
    """Cancello comune a ``simulate_swing``, ``snapshot_signals``, C1 e C2 per le date >= 2020-01-02.

    Servono: finaliste.json valido; holdout gia' aperto con ``load_snapshot`` (holdout_aperto.json,
    scritto da ``open_holdout`` e legato allo stesso finaliste.json); se ``rule`` e' data, deve
    essere una delle finaliste con gli stessi parametri congelati; i dati ricevuti devono avere le
    impronte congelate. Non apre nulla e non scrive nulla.
    """
    info = load_finalists()
    opened = _read_opened()
    if opened is None:
        raise HoldoutLocked("l'holdout non e' stato aperto (manca holdout_aperto.json): "
                            "si apre solo con load_snapshot (5.3 punto 5)")
    if opened.get("finalists_sha256") != info["sha256"]:
        raise HoldoutLocked("holdout_aperto.json non si riferisce a questo finaliste.json")
    if rule is not None:
        frozen = info["finalists"].get(str(rule.config_id))
        if frozen is None:
            raise HoldoutLocked(f"{rule.config_id} non e' una finalista congelata: nessun accesso all'holdout")
        if _norm_params(rule.params) != frozen["params"]:
            raise HoldoutLocked(f"{rule.config_id}: parametri diversi da quelli congelati")
    _check_data_matches_freeze(data, info, whole=False)


@dataclass
class Snapshot:
    data: dict[str, pd.DataFrame]
    aux: dict[str, pd.Series]
    groups: dict[str, str]
    cut: pd.Timestamp
    g4_last_common: pd.Timestamp | None = None


def default_universe() -> dict[str, str]:
    return {tk: g for g, tks in GROUP_TICKERS.items() for tk in tks}


def load_snapshot(
    root: Path | str = SNAPSHOT_DIR,
    end: Any = None,
    *,
    tickers: Mapping[str, str] | None = None,
    aux_files: Mapping[str, str] | None = None,
    holdout_unlocked: bool = False,
    verify: bool = True,
) -> Snapshot:
    """Carica lo snapshot. Le barre >= 2020-01-02 escono solo da QUI e una volta sola (5.3 punto 5).

    ``end=None`` vuol dire "il massimo consentito": 2019-12-31 con ``holdout_unlocked=False``,
    altrimenti 2026-11-25. Per avere barre >= 2020-01-02 servono il flag e un ``finaliste.json``
    valido in ``FINALISTS_PATH`` (percorso fisso: ID, parametri, sha256 del prereg, impronta dei
    dati ricalcolata sullo snapshot caricato); la lettura scrive ``holdout_aperto.json`` (modalita'
    "x") e una seconda apertura solleva ``HoldoutAlreadyOpened``. Le barre oltre il taglio non
    escono mai dal caricatore (audit 13). Per G4 il taglio e' l'ultima barra comune a tutti gli
    UCITS caricati (1.3), ma solo oltre il 2019-12-31 (N1): ``g4_last_common`` la riporta sempre.
    Se ``finaliste.json`` congela lo sha256 di ``manifest.json`` (N3), l'apertura lo verifica.
    """
    root = Path(root)
    if end is None:
        cut = LAST_BAR if holdout_unlocked else SELECTION_END
    else:
        cut = min(pd.Timestamp(end), LAST_BAR)
    opens_holdout = cut >= HOLDOUT_START
    if opens_holdout:
        if not holdout_unlocked:
            raise HoldoutLocked(f"data {cut.date()} >= 2020-01-02: manca --apri-holdout")
        info = load_finalists()
        if Path(HOLDOUT_OPENED_PATH).exists():
            raise HoldoutAlreadyOpened("holdout_aperto.json esiste: l'holdout e' gia' stato aperto (5.3)")
        frozen_manifest = info["extra"].get("manifest_sha256")  # N3: lo snapshot e' quello congelato
        if frozen_manifest is not None:
            if not verify:
                raise HoldoutLocked("finaliste.json congela il manifest: serve verify=True per aprire")
            if manifest_sha256(root) != frozen_manifest:
                raise HoldoutLocked("manifest.json diverso da quello congelato in finaliste.json")
    universe = dict(tickers) if tickers is not None else default_universe()
    aux_spec = {"VIX": "_VIX.csv"} if aux_files is None else dict(aux_files)

    manifest = None
    if verify:
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))["ticker"]

    def _read(rel: str, key: str) -> pd.DataFrame:
        path = root / rel
        if manifest is not None:
            expected = manifest.get(key, {}).get("sha256")
            if expected is None or sha256_file(path) != expected:
                raise ValueError(f"{rel}: sha256 diverso dal manifest")
        return read_csv_strict(path)

    data: dict[str, pd.DataFrame] = {}
    for tk, g in sorted(universe.items()):
        rel = f"ucits/{tk}.csv" if g == "G4" else f"{tk}.csv"
        df = _read(rel, tk)
        data[tk] = df.loc[df.index <= cut]
    g4 = [tk for tk, g in universe.items() if g == "G4"]
    g4_common = None
    if g4:
        g4_common = min(data[tk].index[-1] for tk in g4)
        # N1: il taglio comune non tocca mai le barre <= 2019-12-31. Con l'holdout chiuso Xetra non ha
        # la barra del 31/12 e Londra si': tagliare al 30/12 renderebbe l'impronta di ogni UCITS
        # diversa da quella calcolata all'apertura (taglio nel 2026) e l'holdout non si aprirebbe mai.
        g4_cut = max(g4_common, SELECTION_END)
        for tk in g4:
            data[tk] = data[tk].loc[data[tk].index <= g4_cut]

    aux: dict[str, pd.Series] = {}
    for name, rel in aux_spec.items():
        df = _read(rel, Path(rel).stem)
        s = df.loc[df.index <= cut, "Close"]
        aux[name] = s[s > 0].dropna()
    for name in ("SPY", "CSPX.L"):
        if name in data:
            s = data[name]["Close"]
            aux[name] = s[s > 0].dropna()
    if opens_holdout:
        open_holdout(data)  # scrive holdout_aperto.json solo dopo il controllo delle impronte
    return Snapshot(data=data, aux=aux, groups=universe, cut=cut, g4_last_common=g4_common)


# --------------------------------------------------------------------------------------
# Interfaccia delle regole (10.2)
# --------------------------------------------------------------------------------------


class SwingRule(Protocol):
    """Contratto per le famiglie F1-F5 (scritte altrove).

    ``mode`` e' opzionale: "signal" (F1-F3, ``entries`` + ``exit_flag``) o "rebalance" (F4-F5,
    ``target_set`` con passo ``params["H"]``). Se manca, F4 e F5 sono "rebalance", il resto "signal".
    """

    family: str
    config_id: str
    params: Mapping[str, float | str]

    def prepare(self, ohlcv: pd.DataFrame, aux: Mapping[str, pd.Series]) -> pd.DataFrame:
        """Aggiunge solo colonne causali (il valore in t dipende da righe <= t).

        Riceve le sole barre VALIDE dello strumento (Open..Volume corretti) e deve restituire lo
        stesso indice. Il nome ``eligible`` e' riservato al motore.
        """
        ...

    def entries(
        self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp
    ) -> list[tuple[str, float, float | None]]:
        """(ticker, priorita' crescente = prima, sl_pct o None). F2 passa il valore con segno cambiato.

        ``frames`` contiene solo gli strumenti ammissibili, con barra valida in ``date``, senza
        posizione e senza ordine in attesa, con le righe <= date.
        """
        ...

    def exit_flag(self, row: pd.Series, bars_held: int) -> str | None:  # "tempo" | "sma5"
        ...

    def target_set(self, frames: Mapping[str, pd.DataFrame], date: pd.Timestamp) -> list[str]:
        """Insieme obiettivo, dal migliore. ``frames`` include anche gli strumenti gia' in posizione."""
        ...


def _mode(rule: Any) -> str:
    m = getattr(rule, "mode", None)
    if m is None:
        m = "rebalance" if str(rule.family).upper() in ("F4", "F5") else "signal"
    if m not in ("signal", "rebalance"):
        raise ValueError(f"mode sconosciuto: {m!r}")
    return m


# --------------------------------------------------------------------------------------
# Mercato allineato al calendario del blocco
# --------------------------------------------------------------------------------------


@dataclass
class _Inst:
    ticker: str
    group: str
    frame: pd.DataFrame  # prepared, solo barre valide, con la colonna ``eligible``
    cal_pos: np.ndarray  # riga di ``frame`` per ogni seduta del calendario (-1 = nessuna barra valida)
    upto: np.ndarray  # numero di barre valide con data <= seduta
    O: np.ndarray  # noqa: E741
    H: np.ndarray
    L: np.ndarray
    C: np.ndarray
    elig: np.ndarray  # barra valida in t e ammissibile in t
    spread: float
    slip: float
    fee_pct: float
    fixed_eur: float

    @property
    def has(self) -> np.ndarray:
        return self.cal_pos >= 0


def _align(frame: pd.DataFrame, calendar: pd.DatetimeIndex) -> tuple[np.ndarray, np.ndarray]:
    cal_pos = frame.index.get_indexer(calendar)
    upto = frame.index.searchsorted(calendar, side="right")
    return cal_pos, upto


def _on_calendar(frame: pd.DataFrame, col: str, cal_pos: np.ndarray) -> np.ndarray:
    arr = frame[col].to_numpy(dtype=float)
    out = np.full(len(cal_pos), np.nan)
    ok = cal_pos >= 0
    out[ok] = arr[cal_pos[ok]]
    return out


def _calendar(
    data: Mapping[str, pd.DataFrame], aux: Mapping[str, pd.Series], key: str, start: Any, end: Any
) -> pd.DatetimeIndex:
    if key in data:
        idx = pd.DatetimeIndex(data[key].index)
    elif key in aux:
        idx = pd.DatetimeIndex(aux[key].index)
    else:
        raise KeyError(f"il calendario {key!r} non e' tra i dati")
    return idx[(idx >= pd.Timestamp(start)) & (idx <= pd.Timestamp(end))]


def _clean_all(
    data: Mapping[str, pd.DataFrame], groups: Mapping[str, str], end: Any
) -> dict[str, pd.DataFrame]:
    """Taglia a ``end`` PRIMA di tutto il resto (3.5) e applica 1.5."""
    t1 = pd.Timestamp(end)
    out = {}
    for tk, df in data.items():
        if tk not in groups:
            raise KeyError(f"{tk}: manca il gruppo")
        out[tk] = clean_frame(df.loc[df.index <= t1], groups[tk])
    return out


def _build_market(
    cleaned: Mapping[str, pd.DataFrame],
    aux: Mapping[str, pd.Series],
    groups: Mapping[str, str],
    rule: SwingRule,
    costs: SwingCosts,
    calendar: pd.DatetimeIndex,
    skip: Collection[str] = (),
) -> dict[str, _Inst]:
    market: dict[str, _Inst] = {}
    for tk in sorted(cleaned):
        if tk in skip:
            continue
        valid = cleaned[tk].loc[cleaned[tk]["valid"], OHLCV]
        if valid.empty:
            continue
        prepared = rule.prepare(valid.copy(), aux)
        if "eligible" in prepared.columns:
            raise ValueError("'eligible' e' un nome riservato al motore")
        if not prepared.index.equals(valid.index):
            raise ValueError(f"{tk}: prepare() ha cambiato l'indice")
        missing = [c for c in OHLC if c not in prepared.columns]
        if missing:
            raise ValueError(f"{tk}: prepare() ha perso le colonne {missing}")
        elig = eligibility(valid, groups[tk])
        prepared = prepared.assign(eligible=elig.to_numpy())
        cal_pos, upto = _align(prepared, calendar)
        el = np.zeros(len(calendar), dtype=bool)
        ok = cal_pos >= 0
        el[ok] = elig.to_numpy()[cal_pos[ok]]
        s, q, f, fx = costs.side(groups[tk], tk)
        market[tk] = _Inst(
            tk, groups[tk], prepared, cal_pos, upto,
            _on_calendar(prepared, "Open", cal_pos), _on_calendar(prepared, "High", cal_pos),
            _on_calendar(prepared, "Low", cal_pos), _on_calendar(prepared, "Close", cal_pos),
            el, s, q, f, fx,
        )
    return market


def aligned_bars(
    data: Mapping[str, pd.DataFrame], groups: Mapping[str, str], calendar: pd.DatetimeIndex
) -> dict[str, dict[str, np.ndarray]]:
    """Open/Close/validita' di ogni strumento sul calendario (serve al test C1).

    Accetta sia i CSV grezzi sia i frame di ``clean_frame``.
    """
    out = {}
    for tk, df in data.items():
        cl = df if "valid" in df.columns else clean_frame(df, groups[tk])
        v = cl.loc[cl["valid"], OHLCV]
        cal_pos = v.index.get_indexer(calendar)
        out[tk] = {
            "open": _on_calendar(v, "Open", cal_pos), "close": _on_calendar(v, "Close", cal_pos),
            "has": cal_pos >= 0,
        }
    return out


def snapshot_signals(
    data: Mapping[str, pd.DataFrame],
    aux: Mapping[str, pd.Series],
    groups: Mapping[str, str],
    rule: SwingRule,
    date: Any,
    *,
    calendar_key: str = "SPY",
    costs: SwingCosts | None = None,
    holdout_unlocked: bool = False,
) -> dict[str, Any]:
    """Segnali e priorita' alla chiusura ``date`` con i dati ricevuti, senza posizioni (audit 1).

    Se ``date`` o una barra di ``data`` e' >= 2020-01-02 vale lo stesso cancello di
    ``simulate_swing`` (flag + ``require_holdout_open``): nessun accesso senza finaliste.json.

    Percorso identico a quello del simulatore (stessa pulizia, stessa ammissibilita', stesse
    finestre ``righe <= date``). Il test di troncamento lo chiama con i dati completi e con i
    dati tagliati a ``date``: devono dare lo stesso risultato.
    """
    date = pd.Timestamp(date)
    last_bar = max((df.index[-1] for df in data.values() if len(df)), default=date)
    if max(date, last_bar) >= HOLDOUT_START:
        if not holdout_unlocked:
            raise HoldoutLocked("snapshot_signals: dati o data >= 2020-01-02 senza holdout_unlocked")
        require_holdout_open(rule, data)
    costs = costs or make_costs("base")
    cleaned = _clean_all(data, groups, pd.Timestamp.max)
    calendar = _calendar(data, aux, calendar_key, "1900-01-01", pd.Timestamp.max)
    market = _build_market(cleaned, aux, groups, rule, _free_costs(costs, groups), calendar)
    i = calendar.get_indexer([date])[0]
    if i < 0:
        raise KeyError(f"{date.date()} non e' nel calendario")
    frames = {tk: m.frame.iloc[: m.upto[i]] for tk, m in market.items() if m.elig[i]}
    if _mode(rule) == "rebalance":
        return {"entries": [], "target": list(rule.target_set(frames, date)) if frames else []}
    ent = rule.entries(frames, date) if frames else []
    return {"entries": sorted(ent, key=lambda e: (e[1], e[0])), "target": []}


def _free_costs(costs: SwingCosts, groups: Mapping[str, str]) -> SwingCosts:
    """Per ``snapshot_signals`` i costi non contano: si completano gli spread G4 mancanti."""
    missing = {tk: 0.0 for tk, g in groups.items() if g == "G4" and tk not in costs.by_ticker_spread}
    if not missing:
        return costs
    return SwingCosts(costs.by_group, {**costs.by_ticker_spread, **missing}, costs.usd_per_eur,
                      costs.scenario)


# --------------------------------------------------------------------------------------
# Simulazione (sezione 3)
# --------------------------------------------------------------------------------------


@dataclass
class SwingResult:
    trades: pd.DataFrame
    daily: pd.DataFrame
    rejected: pd.DataFrame
    excluded: dict[str, str] = field(default_factory=dict)
    quality: dict[str, dict[str, Any]] = field(default_factory=dict)
    calendar: pd.DatetimeIndex = field(default_factory=lambda: pd.DatetimeIndex([]))
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class _Order:
    ticker: str
    signal_idx: int
    signal_close: float
    exec_idx: int
    sl_pct: float | None
    priority: float


@dataclass
class _Pos:
    ticker: str
    signal_idx: int
    entry_idx: int
    size: float
    ref_entry: float
    fill_entry: float
    units: float
    sl_pct: float | None
    stop: float | None
    priority: float
    entry_cost: float
    bars_held: int = 0
    pending_exit: str | None = None
    last_close: float = 0.0
    last_idx: int = 0


def _num(x: Any, what: str) -> float:
    v = float(x)
    if not math.isfinite(v):
        raise ValueError(f"{what}: valore non finito")
    return v


def simulate_swing(
    data: Mapping[str, pd.DataFrame],
    aux: Mapping[str, pd.Series],
    groups: Mapping[str, str],
    rule: SwingRule,
    costs: SwingCosts,
    *,
    start: str,
    end: str,
    size_eur: float = 200.0,
    max_positions: int = 5,
    capital_eur: float = 1000.0,
    rebalance_offset: int = 0,
    entry_delay: int = 1,
    holdout_unlocked: bool = False,
    block: str = "",
    calendar_key: str = "SPY",
) -> SwingResult:
    """Un giro continuo da ``start`` a ``end`` (3.1-3.7). Ordine degli eventi della seduta t:

    1. apertura: vendite segnate, poi acquisti decisi alla chiusura t-1 (nell'ordine di priorita');
    2. durante t: stop (apertura se in salto, altrimenti prezzo di stop);
    3. chiusura: +1 chiusura in posizione, valutazione, uscite di regola, nuovi segnali, ordini.

    ``calendar_key`` e' il calendario del blocco (le date dell'SPY di default; per la prova
    su G4 si passa "CSPX.L"). ``block`` e' solo un'etichetta del registro.
    """
    t0, t1 = pd.Timestamp(start), pd.Timestamp(end)
    if t1 < t0:
        raise ValueError("end precede start")
    if t1 >= HOLDOUT_START:
        if not holdout_unlocked:
            raise HoldoutLocked("simulate_swing: end >= 2020-01-02 senza holdout_unlocked")
        require_holdout_open(rule, data)  # finaliste.json valido, holdout aperto, regola congelata
    if entry_delay < 1 or int(entry_delay) != entry_delay:
        raise ValueError("entry_delay deve essere un intero >= 1")
    mode = _mode(rule)
    H_reb = int(rule.params["H"]) if mode == "rebalance" else 0
    if mode == "rebalance" and H_reb < 1:
        raise ValueError("H deve essere >= 1")

    cleaned = _clean_all(data, groups, t1)
    calendar = _calendar(cleaned, aux, calendar_key, t0, t1)
    quality = block_quality(cleaned, groups, t0, t1)
    excluded = {tk: q["why"] for tk, q in quality.items() if q["excluded"]}
    market = _build_market(cleaned, aux, groups, rule, costs, calendar, skip=excluded)
    T = len(calendar)
    K, P = int(max_positions), float(size_eur)

    # Deriva media giornaliera dello strumento nel blocco (solo per ``excess_ret``, non decide nulla).
    drift = {}
    for tk, m in market.items():
        r = m.frame["Close"].pct_change()
        r = r[(r.index >= t0) & (r.index <= t1)].dropna()
        drift[tk] = float(r.mean()) if len(r) else 0.0

    cash = float(capital_eur)
    open_pos: dict[str, _Pos] = {}
    pending: list[_Order] = []
    trades: list[dict[str, Any]] = []
    rejected: list[tuple[Any, str, str]] = []
    daily: list[dict[str, Any]] = []
    prev_equity = float(capital_eur)
    day_costs = 0.0

    def reject(i: int, tk: str, why: str) -> None:
        rejected.append((calendar[i], tk, why))

    def sell(pos: _Pos, ref: float, i: int, exit_type: str, reason: str, open_end: bool = False):
        nonlocal cash, day_costs
        m = market[pos.ticker]
        ec = trade_economics(pos.size, pos.ref_entry, ref, m.spread, m.slip, m.fee_pct, m.fixed_eur)
        cash += ec["proceeds"] - ec["fee_pct_out"] - m.fixed_eur
        day_costs += ec["cost_total"] - pos.entry_cost
        days = i - pos.entry_idx + (1 if exit_type == "fine_blocco" else 0)
        ret_net = ec["pnl"] / pos.size
        trades.append({
            "config_id": rule.config_id, "family": rule.family, "block": block,
            "scenario": costs.scenario, "size_eur": P, "offset": rebalance_offset,
            "ticker": pos.ticker, "group": m.group, "signal_date": calendar[pos.signal_idx],
            "entry_date": calendar[pos.entry_idx], "exit_date": calendar[i],
            "entry_idx": pos.entry_idx, "exit_idx": i, "exit_type": exit_type, "reason": reason,
            "priority": pos.priority, "ref_entry": pos.ref_entry, "fill_entry": pos.fill_entry,
            "ref_exit": ref, "fill_exit": ec["fill_exit"], "units": pos.units,
            "notional_eur": pos.size, "gross_pnl_eur": ec["gross"],
            "spread_eur": ec["spread_eur"], "slippage_eur": ec["slippage_eur"],
            "fee_pct_eur": ec["fee_pct"], "fee_fixed_eur": ec["fee_fixed"],
            "cost_total_eur": ec["cost_total"], "pnl_eur": ec["pnl"],
            "ret_gross": ec["gross"] / pos.size, "ret_net": ret_net,
            "excess_ret": ret_net - drift[pos.ticker] * days, "bars_held": pos.bars_held,
            "sl_pct": math.nan if pos.sl_pct is None else pos.sl_pct, "open_at_end": open_end,
        })
        del open_pos[pos.ticker]

    def fill(o: _Order, i: int) -> None:
        nonlocal cash, day_costs
        m = market[o.ticker]
        if not m.has[i]:
            return reject(i, o.ticker, "barra mancante")  # 3.4: l'ordine si annulla
        ref = float(m.O[i])
        if o.sl_pct is not None and ref <= o.signal_close * (1.0 - o.sl_pct):
            return reject(i, o.ticker, "salto in apertura")  # 3.3, solo con stop
        if o.ticker in open_pos:
            return reject(i, o.ticker, "duplicato")
        if len(open_pos) >= K:
            return reject(i, o.ticker, "posti")
        size = min(P, (cash - m.fixed_eur) / (1.0 + m.fee_pct))  # 3.2
        if not size >= MIN_SIZE_FRACTION * P:
            return reject(i, o.ticker, "liquidità")
        ec = trade_economics(size, ref, ref, m.spread, m.slip, m.fee_pct, m.fixed_eur)
        cash -= size + ec["fee_pct_in"] + m.fixed_eur
        day_costs += ec["entry_cost"]
        stop = None if o.sl_pct is None else ec["fill_entry"] * (1.0 - o.sl_pct)
        open_pos[o.ticker] = _Pos(
            o.ticker, o.signal_idx, i, size, ref, ec["fill_entry"], ec["units"], o.sl_pct, stop,
            o.priority, ec["entry_cost"], 0, None, ec["fill_entry"], i,
        )

    for i in range(T):
        date = calendar[i]
        day_costs = 0.0
        # 1. apertura: prima le vendite, poi gli acquisti (i posti liberati sono subito riutilizzabili)
        for tk in sorted(open_pos):
            pos, m = open_pos[tk], market[tk]
            if pos.pending_exit is not None and m.has[i]:
                sell(pos, float(m.O[i]), i, "apertura", pos.pending_exit)
        due = [o for o in pending if o.exec_idx == i]
        pending = [o for o in pending if o.exec_idx > i]
        for o in due:
            fill(o, i)
        # 2. durante la seduta: stop, solo con barra valida
        for tk in sorted(open_pos):
            pos, m = open_pos[tk], market[tk]
            if pos.stop is None or not m.has[i]:
                continue
            fresh = pos.entry_idx == i
            if not fresh and m.O[i] <= pos.stop:
                sell(pos, float(m.O[i]), i, "intraday", "stop")  # salto oltre lo stop pagato per intero
            elif m.L[i] <= pos.stop:
                sell(pos, float(pos.stop), i, "intraday", "stop")
        # 3. chiusura
        for tk in sorted(open_pos):
            pos, m = open_pos[tk], market[tk]
            if m.has[i]:
                pos.bars_held += 1
                pos.last_close, pos.last_idx = float(m.C[i]), i
        last_day = i == T - 1
        n_pos_close = len(open_pos)
        exposure = float(sum(p.units * p.last_close for p in open_pos.values()))
        if last_day:
            for tk in sorted(open_pos):
                pos = open_pos[tk]
                sell(pos, pos.last_close, pos.last_idx, "fine_blocco", "fine periodo", True)
        else:
            _decide(i, date, market, open_pos, rule, mode, H_reb, rebalance_offset, K)
            _make_orders(i, date, market, open_pos, pending, rule, mode, H_reb, rebalance_offset, K,
                         entry_delay)
        equity = cash + float(sum(p.units * p.last_close for p in open_pos.values()))
        daily.append({
            "date": date, "equity_eur": equity, "cash_eur": cash, "exposure_eur": exposure,
            "n_positions": n_pos_close, "pnl_eur_day": equity - prev_equity,
            "costs_eur_day": day_costs, "r_t": (equity - prev_equity) / capital_eur,
        })
        prev_equity = equity

    tdf = pd.DataFrame(trades, columns=TRADE_COLUMNS)
    if len(tdf):
        tdf = tdf.sort_values(["entry_idx", "ticker", "exit_idx"], kind="stable")
    tdf = tdf.reset_index(drop=True)
    for col in ("signal_date", "entry_date", "exit_date"):
        tdf[col] = pd.to_datetime(tdf[col])
    tdf["open_at_end"] = tdf["open_at_end"].astype(bool)
    rdf = pd.DataFrame(rejected, columns=REJECT_COLUMNS)
    meta = {
        "config_id": rule.config_id, "family": rule.family, "params": dict(rule.params),
        "block": block, "scenario": costs.scenario, "size_eur": P, "max_positions": K,
        "capital_eur": float(capital_eur), "offset": rebalance_offset, "entry_delay": entry_delay,
        "start": str(t0.date()), "end": str(t1.date()), "mode": mode, "calendar_key": calendar_key,
        "n_sessions": T,
    }
    return SwingResult(
        trades=tdf, daily=pd.DataFrame(daily, columns=DAILY_COLUMNS), rejected=rdf,
        excluded=excluded, quality=quality, calendar=calendar, meta=meta,
    )


def _decide(i, date, market, open_pos, rule, mode, H_reb, offset, K):
    """Uscite di regola alla chiusura i (3.1 punto 3.3). Modifica ``pending_exit`` in loco."""
    if mode == "signal":
        for tk in sorted(open_pos):
            pos, m = open_pos[tk], market[tk]
            if pos.pending_exit is not None or not m.has[i]:
                continue
            if pos.bars_held < MIN_HOLD_FOR_RULE_EXIT:
                continue
            row = m.frame.iloc[m.cal_pos[i]]
            flag = rule.exit_flag(row, pos.bars_held)
            if flag is not None:
                pos.pending_exit = str(flag)
        return
    if (i - offset) % H_reb != 0:
        return
    target = _target(i, date, market, rule, K)
    for tk in sorted(open_pos):
        pos = open_pos[tk]
        if tk not in target and pos.pending_exit is None and pos.bars_held >= MIN_HOLD_FOR_RULE_EXIT:
            pos.pending_exit = "ribilanciamento"


def _target(i, date, market, rule, K) -> list[str]:
    frames = {tk: m.frame.iloc[: m.upto[i]] for tk, m in market.items() if m.elig[i]}
    if not frames:
        return []
    raw = list(dict.fromkeys(rule.target_set(frames, date)))
    bad = [tk for tk in raw if tk not in frames]
    if bad:
        raise ValueError(f"target_set ha restituito strumenti non ammissibili: {bad}")
    return raw[:K]  # F4/F5 con k > K: si comprano solo i primi K


def _make_orders(i, date, market, open_pos, pending, rule, mode, H_reb, offset, K, delay):
    """Nuovi segnali alla chiusura i e creazione degli ordini fino ai posti liberi (3.1 punti 4-5)."""
    flagged = sum(1 for p in open_pos.values() if p.pending_exit is not None)
    free = K - (len(open_pos) - flagged) - len(pending)
    if free <= 0:
        return
    queued = {o.ticker for o in pending}
    exec_idx = i + delay
    if mode == "signal":
        frames = {
            tk: m.frame.iloc[: m.upto[i]] for tk, m in market.items()
            if m.elig[i] and tk not in open_pos and tk not in queued
        }
        if not frames:
            return
        raw = rule.entries(frames, date)
        seen: set[str] = set()
        cands = []
        for tk, pr, sl in raw:
            if tk not in frames:
                raise ValueError(f"entries() ha restituito {tk}, non ammissibile o gia' in posizione")
            if tk in seen:
                continue
            seen.add(tk)
            pr = _num(pr, "priorita'")
            if sl is not None:
                sl = _num(sl, "sl_pct")
                if sl <= 0:
                    raise ValueError("sl_pct deve essere > 0")
            cands.append((pr, tk, sl))
        cands.sort(key=lambda c: (c[0], c[1]))  # a parita' l'ordine alfabetico
    else:
        if (i - offset) % H_reb != 0:
            return
        target = _target(i, date, market, rule, K)
        cands = [(float(r), tk, None) for r, tk in enumerate(target) if tk not in open_pos
                 and tk not in queued]
    for pr, tk, sl in cands[:free]:
        pending.append(_Order(tk, i, float(market[tk].C[i]), exec_idx, sl, pr))


# --------------------------------------------------------------------------------------
# Metriche (sezione 7) e benchmark (2.7)
# --------------------------------------------------------------------------------------


def sharpe(r: Sequence[float] | np.ndarray | pd.Series) -> float:
    """sqrt(252) x media / dev. standard (ddof=1), liquidita' a 0."""
    a = np.asarray(r, dtype=float)
    if len(a) < 2:
        return math.nan
    sd = a.std(ddof=1)
    return math.sqrt(252.0) * a.mean() / sd if sd > 0 else math.nan


def max_drawdown(equity: Sequence[float] | np.ndarray | pd.Series) -> float:
    """max (picco - Equity_t) / picco, frazione positiva."""
    e = np.asarray(equity, dtype=float)
    if len(e) == 0:
        return math.nan
    peak = np.maximum.accumulate(e)
    return float(np.max((peak - e) / peak))


def underwater(equity: pd.Series) -> dict[str, Any]:
    """Mesi sott'acqua: la durata piu' lunga tra un picco e il primo ritorno al picco (giorni/30,44),
    piu' il totale; ``unrecovered`` se il blocco finisce prima del recupero."""
    dates, vals = equity.index, equity.to_numpy(dtype=float)
    peak, peak_date = -math.inf, dates[0] if len(dates) else None
    longest = total = 0.0
    open_since = None
    for d, v in zip(dates, vals, strict=True):
        if v >= peak:
            if open_since is not None:
                days = (d - open_since).days
                longest, total, open_since = max(longest, days), total + days, None
            peak, peak_date = v, d
        elif open_since is None:
            open_since = peak_date
    unrecovered = open_since is not None
    if unrecovered:
        days = (dates[-1] - open_since).days
        longest, total = max(longest, days), total + days
    return {"longest_months": longest / 30.44, "total_months": total / 30.44,
            "unrecovered": unrecovered}


def worst_month(equity: pd.Series, capital: float) -> float:
    """min sui mesi di calendario di (Equity a fine mese - Equity a fine mese precedente) / capitale.

    AMBIGUITA 7: per il primo mese il "mese precedente" e' il capitale iniziale.
    """
    if equity.empty:
        return math.nan
    ends = equity.groupby([equity.index.year, equity.index.month]).last().to_numpy()
    prev = np.concatenate([[capital], ends[:-1]])
    return float(np.min((ends - prev) / capital))


def trade_metrics(t: pd.DataFrame) -> dict[str, Any]:
    n = len(t)
    if n == 0:
        return {"n_trades": 0}
    pnl = t["pnl_eur"]
    wins, losses = pnl[pnl > 0].sum(), -pnl[pnl < 0].sum()
    return {
        "n_trades": n,
        "ret_net_mean": float(t["ret_net"].mean()), "ret_net_median": float(t["ret_net"].median()),
        "excess_ret_mean": float(t["excess_ret"].mean()),
        "ret_gross_mean": float(t["ret_gross"].mean()),
        "profit_factor": float(wins / losses) if losses > 0 else (math.inf if wins > 0 else math.nan),
        "hit_rate": float((pnl > 0).mean()), "pnl_eur": float(pnl.sum()),
        "hold_median": float(t["bars_held"].median()),
        "hold_p90": float(np.percentile(t["bars_held"], 90)),
    }


def compute_metrics(result: SwingResult, bench: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Tutte le metriche della sezione 7 per un giro. ``bench`` e' l'uscita di ``benchmarks``."""
    t, d = result.trades, result.daily
    cap = float(result.meta.get("capital_eur", 1000.0))
    r = d["r_t"].to_numpy(dtype=float)
    eq = pd.Series(d["equity_eur"].to_numpy(dtype=float), index=pd.DatetimeIndex(d["date"]))
    years = max((eq.index[-1] - eq.index[0]).days / 365.25, 1e-9) if len(eq) > 1 else math.nan
    out: dict[str, Any] = dict(trade_metrics(t))
    out["return_annual"] = float(252.0 * r.mean()) if len(r) else math.nan
    out["cagr"] = float((eq.iloc[-1] / cap) ** (1.0 / years) - 1.0) if len(eq) > 1 and eq.iloc[-1] > 0 else math.nan
    out["sharpe"] = sharpe(r)
    out["max_drawdown"] = max_drawdown(np.concatenate([[cap], eq.to_numpy()])) if len(eq) else math.nan
    out["underwater"] = underwater(eq) if len(eq) else {}
    out["worst_month"] = worst_month(eq, cap) if len(eq) else math.nan
    out["time_in_market"] = float((d["n_positions"] > 0).mean()) if len(d) else math.nan
    out["exposure_mean"] = float((d["exposure_eur"] / cap).mean()) if len(d) else math.nan
    if len(t):
        weeks = t["entry_date"].dt.isocalendar()
        out["distinct_entry_weeks"] = int(len(set(zip(weeks["year"], weeks["week"], strict=True))))
        out["trades_per_year"] = float(len(t) / years)
        gross, cost = float(t["gross_pnl_eur"].sum()), float(t["cost_total_eur"].sum())
        out["cost_total_eur"] = cost
        out["cost_pct_of_gross"] = cost / gross if gross > 0 else None
        out["cost_note"] = "" if gross > 0 else "lordo ≤ 0: i costi aggravano una perdita"
        out["cost_pct_capital_per_year"] = cost / cap / years
        total = float(t["pnl_eur"].sum())
        top5 = max(1, math.ceil(0.05 * len(t)))
        srt = t["pnl_eur"].sort_values(ascending=False)
        by_year = t.groupby(t["exit_date"].dt.year)["pnl_eur"].sum()
        by_tk = t.groupby("ticker")["pnl_eur"].sum()
        div = total if total > 0 else math.nan
        out["concentration"] = {
            "best_trade": float(srt.iloc[0] / div), "best_5pct": float(srt.iloc[:top5].sum() / div),
            "best_ticker": float(by_tk.max() / div), "best_year": float(by_year.max() / div),
        }
        out["by_group"] = {g: trade_metrics(x) for g, x in t.groupby("group")}
        out["exit_reasons"] = {str(k): int(v) for k, v in t["reason"].value_counts().items()}
    else:
        out["distinct_entry_weeks"] = 0
        out["cost_total_eur"] = 0.0
    out["rejected"] = (
        {str(k): int(v) for k, v in result.rejected["reason"].value_counts().items()}
        if len(result.rejected) else {}
    )
    out["excluded"] = dict(result.excluded)
    if bench is not None:
        out["benchmarks"] = {k: v for k, v in bench.items() if not isinstance(v, pd.Series)}
    return out


def size_thresholds(trades: pd.DataFrame, costs: SwingCosts) -> dict[str, Any]:
    """4.5: P*_0 e P*_exc con F = $1 e F = $2.

    g = ret_gross medio; x = ret_gross medio oltre la deriva = media(excess_ret + costo/P);
    c_p = media su trade di (s + q + f). Se il denominatore e' <= 0: "nessuna dimensione conviene".
    """
    if trades.empty:
        return {}
    g = float(trades["ret_gross"].mean())
    x = float((trades["excess_ret"] + trades["cost_total_eur"] / trades["notional_eur"]).mean())
    cp = float(np.mean([sum(costs.side(gr, tk)[:3]) for gr, tk in
                        zip(trades["group"], trades["ticker"], strict=True)]))
    out: dict[str, Any] = {"g": g, "x": x, "c_p": cp}
    for usd in (1.0, 2.0):
        f_eur = usd / costs.usd_per_eur
        for name, val in (("P0", g), ("Pexc", x)):
            den = val - 2.0 * cp
            out[f"{name}_{int(usd)}usd"] = 2.0 * f_eur / den if den > 0 else None
    return out


def excess_series(r: pd.Series, spy_ret: pd.Series) -> tuple[pd.Series, float]:
    """6.1: d_t = r_t - w x r_SPY,t con w = sd(r) / sd(r_SPY) sul blocco."""
    spy = spy_ret.reindex(r.index).fillna(0.0)
    w = float(r.std(ddof=1) / spy.std(ddof=1)) if spy.std(ddof=1) > 0 else math.nan
    return r - w * spy, w


def family_universe_name(family: str, params: Mapping[str, Any] | None = None) -> str:
    """Nome dell'universo di una famiglia (2.1-2.6): F1 lo legge da ``params["universe"]``."""
    fam = str(family).upper()
    if fam == "F1":
        name = (params or {}).get("universe")
        if name not in ("U_S", "U_E"):
            raise ValueError(f"F1 senza universo valido in params: {name!r}")
        return str(name)
    if fam not in FAMILY_UNIVERSE:
        raise ValueError(f"famiglia sconosciuta: {family!r}")
    return FAMILY_UNIVERSE[fam]


def check_c2_universe(universe: Collection[str] | None, universe_name: str | None) -> list[str]:
    """A1: il C2 si calcola solo sull'universo della famiglia (U_S, U_E, U_A o G4, 1.1 e 2.7).

    Rifiuta (ValueError) un universo mancante o vuoto, un nome sconosciuto e ogni strumento che
    non appartiene all'universo ``universe_name``. Restituisce i ticker ordinati.
    """
    if universe is None or isinstance(universe, str):
        raise ValueError("C2: serve un universo esplicito (elenco di ticker), mai 'tutti i dati'")
    if universe_name is None:
        raise ValueError(f"C2: serve il nome dell'universo della famiglia, uno di {sorted(UNIVERSES)}")
    if universe_name not in UNIVERSES:
        raise ValueError(f"C2: universo {universe_name!r} sconosciuto, ammessi {sorted(UNIVERSES)}")
    tks = sorted(set(universe))
    if not tks:
        raise ValueError("C2: universo vuoto")
    outside = [tk for tk in tks if tk not in UNIVERSES[universe_name]]
    if outside:
        raise ValueError(f"C2: strumenti fuori dall'universo {universe_name}: {outside}")
    return tks


def c2_equal_weight_returns(
    data: Mapping[str, pd.DataFrame],
    groups: Mapping[str, str],
    calendar: pd.DatetimeIndex,
    universe: Collection[str] | None,
    universe_name: str | None = None,
) -> pd.Series:
    """C2 (2.7): pesi uguali sugli ammissibili a fine mese, ribilanciati all'ultima seduta del mese.

    A1: ``universe`` (ticker) e ``universe_name`` ("U_S", "U_E", "U_A" o "G4") sono OBBLIGATORI e
    nessuna scorciatoia "tutti i ticker di data": se mancano o se un ticker non e' nell'universo
    dichiarato si solleva ValueError (``check_c2_universe``). Per le date >= 2020-01-02 vale il
    cancello dell'holdout. Senza costi. Uno strumento entra al primo fine mese dopo essere diventato
    ammissibile. I pesi derivano tra un ribilanciamento e l'altro. Rendimento 0 per le barre mancanti.
    """
    tks = check_c2_universe(universe, universe_name)
    absent = [tk for tk in tks if tk not in data or tk not in groups]
    if absent:
        raise KeyError(f"C2: strumenti dell'universo senza dati o senza gruppo: {absent}")
    if len(calendar) and pd.Timestamp(calendar[-1]) >= HOLDOUT_START:
        require_holdout_open(None, {tk: data[tk] for tk in tks})
    closes, elig = {}, {}
    for tk in tks:
        cl = data[tk] if "valid" in data[tk].columns else clean_frame(data[tk], groups[tk])
        v = cl.loc[cl["valid"], OHLCV]
        if v.empty:
            continue
        closes[tk] = v["Close"].reindex(calendar, method="ffill")
        elig[tk] = eligibility(v, groups[tk]).astype(float).reindex(calendar, method="ffill")
    if not closes:
        return pd.Series(0.0, index=calendar, name="c2")
    px = pd.DataFrame(closes)
    el = pd.DataFrame(elig).fillna(0.0).astype(bool) & px.notna()
    ret = px.pct_change().fillna(0.0).to_numpy()
    el_a = el.to_numpy()
    month_end = np.zeros(len(calendar), dtype=bool)
    ym = calendar.year * 100 + calendar.month
    month_end[:-1] = ym[:-1] != ym[1:]
    month_end[-1] = True
    w = np.zeros(px.shape[1])
    out = np.zeros(len(calendar))
    for j in range(len(calendar)):
        rj = float(w @ ret[j])
        out[j] = rj
        if w.sum() > 0:
            w = w * (1.0 + ret[j]) / (1.0 + rj)
        if month_end[j]:
            n = el_a[j].sum()
            w = el_a[j] / n if n else np.zeros_like(w)
    return pd.Series(out, index=calendar, name="c2")


def c2_for_rule(
    data: Mapping[str, pd.DataFrame],
    groups: Mapping[str, str],
    calendar: pd.DatetimeIndex,
    rule: Any,
) -> pd.Series:
    """C2 dell'universo della configurazione ``rule`` (U_S, U_E, U_A da famiglia e params).

    Prende dai dati solo gli strumenti dell'universo; se nessuno e' presente solleva ValueError.
    """
    name = family_universe_name(rule.family, rule.params)
    uni = [tk for tk in sorted(UNIVERSES[name]) if tk in data]
    if not uni:
        raise ValueError(f"C2: nessuno strumento di {name} nei dati ricevuti")
    return c2_equal_weight_returns(data, groups, calendar, uni, name)


def benchmarks(
    daily: pd.DataFrame,
    spy_close: pd.Series,
    c2_ret: pd.Series | None = None,
    capital_eur: float = 1000.0,
) -> dict[str, Any]:
    """SPY (o CSPX.L) e C2 a pari volatilita' e a pari esposizione, con la serie d di 6.1.

    Sono senza costi e senza finanziamento, liquidita' a 0 (favoriscono il benchmark).
    I rendimenti SPY si calcolano sull'intera serie di chiusure, cosi' la prima seduta del
    blocco usa la chiusura precedente.
    """
    cal = pd.DatetimeIndex(daily["date"])
    r = pd.Series(daily["r_t"].to_numpy(dtype=float), index=cal)
    spy_ret = spy_close.dropna().pct_change().reindex(cal).fillna(0.0)
    d, w = excess_series(r, spy_ret)
    spy_scaled = spy_ret * w
    ebar = float((daily["exposure_eur"] / capital_eur).mean())
    out: dict[str, Any] = {
        "w_spy": w, "d": d, "exposure_mean": ebar,
        "spy_sharpe": sharpe(spy_ret), "spy_ret_annual_equal_vol": float(252 * spy_scaled.mean()),
        "spy_max_drawdown_equal_vol": max_drawdown(
            capital_eur + capital_eur * spy_scaled.cumsum().to_numpy()),
        "strategy_sharpe": sharpe(r), "sharpe_minus_spy": sharpe(r) - sharpe(spy_ret),
    }
    if c2_ret is not None:
        c2 = c2_ret.reindex(cal).fillna(0.0)
        sd = c2.std(ddof=1)
        k_vol = float(r.std(ddof=1) / sd) if sd > 0 else math.nan
        out.update({
            "c2_sharpe": sharpe(c2), "c2_ret_annual_equal_exposure": float(252 * ebar * c2.mean()),
            "c2_ret_annual_equal_vol": float(252 * k_vol * c2.mean()), "k_c2_vol": k_vol,
            "best_benchmark_sharpe": max(sharpe(spy_ret), sharpe(c2)),
            "sharpe_minus_best": sharpe(r) - max(sharpe(spy_ret), sharpe(c2)),
        })
    return out


def window_sums(r: pd.Series, windows: Mapping[str, tuple[str, str]]) -> dict[str, float]:
    """Σ r_t nelle finestre W1-W7 (8.1).

    AMBIGUITA 8.1: il testo dice "Σ r_t / 1000" ma r_t e' gia' ΔEquity/1000; si usa Σ r_t.
    Le soglie guardano solo il segno, quindi la scelta non cambia gli esiti.
    """
    return {
        k: float(r[(r.index >= pd.Timestamp(a)) & (r.index <= pd.Timestamp(b))].sum())
        for k, (a, b) in windows.items()
    }


# --------------------------------------------------------------------------------------
# Seme e uscita su disco (10.4, 10.6)
# --------------------------------------------------------------------------------------


def make_rng(seed_key: Sequence[int]) -> np.random.Generator:
    """``seed_key`` = (scopo, famiglia, configurazione, blocco); il prefisso 20261127 e' del motore."""
    key = [int(k) for k in seed_key]
    if len(key) != 4:
        raise ValueError("seed_key = (scopo, famiglia, configurazione, blocco)")
    return np.random.default_rng(np.random.SeedSequence([SEED_BASE, *key]))


def new_run_dir(root: Path | str = RUNS_DIR, now: datetime | None = None) -> Path:
    """``<root>/<AAAAMMGG-hhmmss>/`` (10.4). Non si riusa una cartella esistente."""
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    path = Path(root) / stamp
    path.mkdir(parents=True, exist_ok=False)
    return path


def _label(meta: Mapping[str, Any]) -> str:
    size = f"{meta['size_eur']:g}"
    block = (meta.get("block") or "blocco").replace("+", "_")
    return f"{meta['config_id']}_{block}_{meta['scenario']}_P{size}_o{meta['offset']}"


def write_run(
    result: SwingResult,
    run_dir: Path | str,
    metrics: Mapping[str, Any] | None = None,
    *,
    ledger_path: Path | str | None = LEDGER_PATH,
    now: datetime | None = None,
) -> dict[str, Path]:
    """Scrive trades_*.csv, daily_*.csv, metriche.json e registro_giri.jsonl (10.4).

    Aggiunge una riga a ``registro_giri.jsonl`` della cartella e, se ``ledger_path`` non e' None,
    anche al registro globale (audit 15: il conto delle prove).
    AMBIGUITA 10.4 / audit 15: il file e' nominato in due posti; si scrivono entrambi.
    """
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    label = _label(result.meta)
    paths = {
        "trades": run_dir / f"trades_{label}.csv", "daily": run_dir / f"daily_{label}.csv",
        "metrics": run_dir / "metriche.json", "ledger": run_dir / "registro_giri.jsonl",
    }
    result.trades.to_csv(paths["trades"], index=False, lineterminator="\n")
    result.daily.to_csv(paths["daily"], index=False, lineterminator="\n")
    m_all = {}
    if paths["metrics"].exists():
        m_all = json.loads(paths["metrics"].read_text(encoding="utf-8"))
    m_all[label] = _jsonable(metrics if metrics is not None else compute_metrics(result))
    paths["metrics"].write_text(json.dumps(m_all, indent=2, ensure_ascii=False), encoding="utf-8")
    entry = {
        "config_id": result.meta["config_id"], "block": result.meta["block"],
        "scenario": result.meta["scenario"], "size_eur": result.meta["size_eur"],
        "offset": result.meta["offset"], "start": result.meta["start"], "end": result.meta["end"],
        "datetime": (now or datetime.now()).isoformat(timespec="seconds"),
    }
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    for p in (paths["ledger"], Path(ledger_path) if ledger_path else None):
        if p is not None:
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8") as fh:
                fh.write(line)
    return paths


def _jsonable(o: Any) -> Any:
    if isinstance(o, Mapping):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, (np.floating, float)):
        v = float(o)
        return v if math.isfinite(v) else None
    if isinstance(o, (np.integer, np.bool_)):
        return o.item()
    if isinstance(o, (pd.Series, pd.DataFrame, np.ndarray)):
        return None
    return o


def __getattr__(name: str) -> Any:  # riesportazione pigra di 10.2 (evita l'import circolare)
    if name in ("c1_shift_test", "stationary_bootstrap_indices", "deflated_sharpe", "reality_check"):
        from research import swing_stats

        return getattr(swing_stats, name)
    raise AttributeError(name)
