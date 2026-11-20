"""The advisor: measures, compares, explains and sizes. It never predicts a price.

Every function here builds its answer from the lower layers block by block.
A block that cannot be computed (data not on disk, a history too short, an
exchange rate missing) is listed under ``unavailable`` with the reason and the
rest of the answer still comes back. Every number is a reading of the past or
an estimate labelled as such, and the plain alternative, holding a broad index
fund, is always on the table.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from tradingagents.advisor.holdings import (
    DATA_ERRORS,
    Holdings,
    fx_rate,
    latest_price,
    value_holdings,
)
from tradingagents.advisor.journal import store_today
from tradingagents.advisor.profile import InvestorProfile
from tradingagents.dataflows.errors import NoMarketDataError
from tradingagents.market import fundamentals as fundamentals_mod
from tradingagents.market.store import DataNotCached
from tradingagents.market.symbols import normalise_ticker
from tradingagents.quant import (
    health as health_mod,
    indicators,
    metrics,
    models,
    optimize,
    portfolio,
    valuation as valuation_mod,
)
from tradingagents.quant.health import Check
from tradingagents.quant.util import periods_per_year, to_jsonable

if TYPE_CHECKING:
    from tradingagents.market.store import MarketStore

__all__ = [
    "VERDICT_RULES",
    "PRETRADE_VERDICTS",
    "dossier",
    "pretrade",
    "review",
    "rebalance_plan",
    "contribution_plan",
]

NAN = float("nan")

# --------------------------------------------------------------------------- rules

# Dossier verdict for a company: quality is the health score, risk the risk pillar (higher
# means calmer). The thresholds mirror the health grades: B starts at 65, D below 35-40.
SOLID_MIN_QUALITY = 65.0
SOLID_MIN_RISK = 40.0
FRAGILE_MAX_QUALITY = 40.0
# Dossier verdict for a fund: the fund pillar (costs and diversification) and its risk.
FUND_SOLID_MIN = 60.0
FUND_SOLID_MIN_RISK = 30.0
FUND_FRAGILE_MAX = 35.0

VERDICT_RULES: dict[str, str] = {
    "solido": (f"Azienda: salute dei conti almeno {SOLID_MIN_QUALITY:.0f}/100, nessun segnale "
               f"grave (Altman in zona di pericolo, Beneish sopra soglia, Piotroski basso) e "
               f"rischio almeno {SOLID_MIN_RISK:.0f}/100. Fondo: costi e diversificazione almeno "
               f"{FUND_SOLID_MIN:.0f}/100 e rischio almeno {FUND_SOLID_MIN_RISK:.0f}/100."),
    "fragile": (f"Azienda: salute dei conti sotto {FRAGILE_MAX_QUALITY:.0f}/100, oppure Altman in "
                f"zona di pericolo, oppure Beneish sopra soglia. Fondo: costi e diversificazione "
                f"sotto {FUND_FRAGILE_MAX:.0f}/100."),
    "da approfondire": "Tutti i casi intermedi: alcuni numeri sono buoni, altri no.",
    "non valutabile": ("Strumenti senza bilanci (criptovalute, valute, indici) o con bilanci non "
                       "disponibili: mancano i numeri su cui basare un giudizio di solidità."),
}

PRETRADE_VERDICTS: dict[str, str] = {
    "evita": "Un controllo grave è fallito: segnali gravi nei bilanci, concentrazione molto oltre "
             "i tuoi limiti o costi oltre il 3% dell'ordine.",
    "aspetta": "Conti trimestrali entro 14 giorni, dati troppo incompleti o liquidità mancante.",
    "riduci": "L'importo richiesto supera quello suggerito dai tuoi limiti.",
    "procedi": "Nessun controllo impedisce l'operazione all'importo richiesto.",
}

FEE_WARN = 0.01             # fees above 1% of the order
FEE_BAD = 0.03              # fees above 3% of the order
EARNINGS_DAYS = 14          # quarterly results this close make the price jumpy
LIQUIDITY_SHARE = 0.01      # an order above 1% of the average daily value traded moves the price
MIN_HORIZON_YEARS = 5       # a single share or an equity fund needs years to recover from a fall
SECTOR_LIMIT = 0.40         # one sector above 40% of the portfolio
SECTOR_BAD = 0.60
CURRENCY_LIMIT_PRUDENT = 0.80   # one foreign currency above 80% for a prudent investor
FAR_ABOVE_CAP = 2.0         # a position more than twice its cap
RISK_BUDGET = 0.01          # a two-ATR fall may cost at most 1% of the portfolio
ATR_MULTIPLE = 2.0
ATR_DAYS = 14
CORRELATION_HIGH = 0.70     # the candidate adds little diversification above this
CASH_HIGH = 0.30
CLUSTER_THRESHOLD = 0.80
CLUSTER_SHARE = 0.50
CORRELATION_ROWS = 756      # about three years of daily returns
NO_TRADE_MIN = 20.0         # trades below 20 in the base currency are not worth it
NO_TRADE_FEE = 0.005        # nor trades whose fee exceeds 0.5% of their amount
MIN_COMMON_ROWS = 60
MIX_REBALANCE_ROWS = 21

_SEVERITY = {1: "alta", 2: "media", 3: "bassa"}

_BLOCK_LABELS = {
    "prezzi": "Prezzi", "info": "Dati anagrafici", "salute": "Salute dei conti",
    "valutazione": "Valutazione", "crescita": "Crescita", "tendenza": "Tendenza",
    "rischio": "Rischio", "fondo": "Dati del fondo", "eventi": "Calendario",
    "benchmark": "Benchmark", "portafoglio": "Portafoglio", "esposizioni": "Esposizioni",
    "correlazione": "Correlazione", "rischio_portafoglio": "Rischio del portafoglio",
    "stress": "Crisi passate", "costi": "Costi annui", "ottimizzazione": "Ottimizzazione",
    "liquidita_mercato": "Scambi giornalieri", "dossier": "Scheda del titolo",
}


# --------------------------------------------------------------------------- formatting


def _f(x: Any) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return NAN
    return v if math.isfinite(v) else NAN


def _ok(x: Any) -> bool:
    return math.isfinite(_f(x))


def _num(x: float, digits: int = 2) -> str:
    text = f"{float(x):,.{digits}f}"
    return text.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def _pct(x: float, digits: int = 1) -> str:
    return f"{_num(float(x) * 100.0, digits)}%"


def _spct(x: float, digits: int = 1) -> str:
    return ("+" if float(x) > 0 else "") + _pct(x, digits)


def _money(x: float, currency: str) -> str:
    x = float(x)
    whole = abs(x) >= 100 or abs(x - round(x)) < 0.005
    return f"{_num(x, 0 if whole else 2)} {currency}"


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


_ELIDED = {"il": "l'", "Il": "L'", "del": "dell'", "al": "all'", "dal": "dall'", "nel": "nell'",
           "sul": "sull'"}


def _art(prep: str, text: str) -> str:
    """Italian article before a number: "il 5%" but "l'8%", "dell'11%"."""
    integer = text.lstrip("+-").split(",")[0].replace(".", "")
    vowel = integer in ("1", "11") or integer.startswith("8")
    return f"{_ELIDED[prep]}{text}" if vowel else f"{prep} {text}"


def _clip(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return float(min(max(x, lo), hi))


def _interp(x: float, xs: list[float], ys: list[float]) -> float:
    return float(np.interp(x, xs, ys))


def _weighted(parts: list[tuple[float, float]]) -> float | None:
    """Weighted mean of the finite scores; ``None`` when none is finite."""
    good = [(s, w) for s, w in parts if _ok(s)]
    if not good:
        return None
    return float(sum(s * w for s, w in good) / sum(w for _, w in good))


def _reason(exc: BaseException) -> str:
    """A short Italian sentence for a failure."""
    if isinstance(exc, NoMarketDataError):
        return exc.detail or f"Nessun dato di mercato per {exc.symbol}."
    if isinstance(exc, (DataNotCached, ValueError, LookupError)):
        text = str(exc).strip().strip("'\"")
        return text or "dati mancanti"
    return f"errore imprevisto ({type(exc).__name__}): {exc}"


class _Gaps:
    """Collects the blocks that could not be computed, with the reason."""

    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, block: str, reason: str) -> None:
        if not any(i["block"] == block and i["reason"] == reason for i in self.items):
            self.items.append({"block": block, "label": _BLOCK_LABELS.get(block, block),
                               "reason": reason})

    def run(self, block: str, fn: Callable[[], Any], default: Any = None) -> Any:
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - one missing block must not break the answer
            self.add(block, _reason(exc))
            return default

    def has(self, block: str) -> bool:
        return any(i["block"] == block for i in self.items)


def _check(key: str, label: str, value: float | None, display: str, status: str,
           text: str) -> dict:
    v = float(value) if _ok(value) else None
    return Check(key=key, label=label, value=v, display=display, status=status,
                 text=text).to_dict()


def _round_down(x: float) -> float:
    """``x`` rounded down to a step a person would type (5, 10, 50 or 100)."""
    if not _ok(x) or x <= 0:
        return 0.0
    step = 5.0 if x < 100 else 10.0 if x < 1000 else 50.0 if x < 10_000 else 100.0
    return float(math.floor(x / step + 1e-9) * step)


def _fee(costs, kind: str, amount: float) -> float:
    if amount <= 0:
        return 0.0
    fixed, pct = costs.per_side(kind)
    return float(fixed + pct * amount)


# --------------------------------------------------------------------------- data helpers


def _cost_kind(kind: str | None) -> str:
    return "etf" if kind in ("etf", "fund") else "crypto" if kind == "crypto" else "stock"


def _category(kind: str | None) -> str:
    if kind == "stock":
        return "company"
    if kind in ("etf", "fund"):
        return "fund"
    return "other"


def _base_series(store: MarketStore, ticker: str, base: str, offline: bool) -> pd.Series:
    """Total-return closes of ``ticker`` converted into ``base``."""
    m = store.matrix([ticker], field="adj_close", currency=base, dropna="none", offline=offline)
    s = m[ticker].dropna()
    s = s[s > 0]
    if len(s) < 3:
        raise LookupError(f"{ticker}: storia dei prezzi troppo corta.")
    return s.astype(float)


def _series_set(store: MarketStore, tickers: list[str], base: str, offline: bool,
                gaps: _Gaps | None = None) -> dict[str, pd.Series]:
    out: dict[str, pd.Series] = {}
    for t in dict.fromkeys(tickers):
        try:
            out[t] = _base_series(store, t, base, offline)
        except Exception as exc:  # noqa: BLE001
            if gaps is not None:
                gaps.add("prezzi", f"{t}: {_reason(exc)}")
    return out


def _common_frame(series: Mapping[str, pd.Series], crypto: set[str] | None = None
                  ) -> pd.DataFrame | None:
    """Prices on the longest window every series covers; business days unless all are crypto."""
    if not series:
        return None
    px = pd.concat(dict(series), axis=1).sort_index()
    start = max(s.index[0] for s in series.values())
    end = min(s.index[-1] for s in series.values())
    if end <= start:
        return None
    px = px.loc[start:end]
    if not crypto or not set(series) <= crypto:
        px = px[px.index.dayofweek < 5]
    px = px.ffill().dropna(how="any")
    return px if len(px) >= MIN_COMMON_ROWS else None


def _mix_stats(px: pd.DataFrame, weights: Mapping[str, float]) -> dict:
    """Volatility, maximum drawdown and growth of a fixed mix rebalanced monthly (cash = rest)."""
    rets = px.pct_change(fill_method=None).iloc[1:]
    w = np.array([float(weights.get(c, 0.0)) for c in px.columns], dtype=float)
    eq = optimize.fast_mix_equity(rets, w, rebalance_every=MIX_REBALANCE_ROWS)
    eq = pd.concat([pd.Series([1.0], index=px.index[:1]), eq])
    r = metrics.simple_returns(eq)
    return {"volatility": metrics.ann_volatility(r), "max_drawdown": metrics.max_drawdown(eq),
            "cagr": metrics.cagr(eq), "equity": eq}


def _window(px: pd.DataFrame) -> dict:
    return {"start": px.index[0].date().isoformat(), "end": px.index[-1].date().isoformat(),
            "years": (px.index[-1] - px.index[0]).days / 365.25, "rows": int(len(px))}


def _info(store: MarketStore, t: str, offline: bool) -> dict:
    try:
        info = store.info(t, offline=offline)
    except Exception:  # noqa: BLE001
        return {}
    return info if isinstance(info, dict) else {}


def _kind(store: MarketStore, t: str, offline: bool) -> str:
    try:
        return store.kind(t, offline=offline)
    except Exception:  # noqa: BLE001
        return "stock"


# --------------------------------------------------------------------------- pillars


def _pillar(label: str, score: float | None, summary: str, points: list[str]) -> dict:
    return {"label": label, "score": None if score is None else round(float(score), 1),
            "summary": summary, "points": [p for p in points if p][:6]}


def _empty_pillar(label: str, summary: str) -> dict:
    return {"label": label, "score": None, "summary": summary, "points": []}


def _severe_flags(rep: health_mod.HealthReport) -> list[str]:
    """Red flags of the severe kind: Altman distress, Beneish flag, a weak Piotroski score."""
    out: list[str] = []
    alt, ben, pio = rep.altman or {}, rep.beneish or {}, rep.piotroski or {}
    if alt.get("zone") == "distress":
        out.append(f"Z di Altman in zona di pericolo ({_num(alt.get('z'))}).")
    if ben.get("flag"):
        out.append(f"M di Beneish sopra la soglia ({_num(ben.get('m'))}): conti da verificare.")
    score, available = pio.get("score"), int(pio.get("available") or 0)
    if score is not None and available >= health_mod.PIOTROSKI_MIN_AVAILABLE and \
            score * health_mod.PIOTROSKI_SIGNALS <= health_mod.PIOTROSKI_WEAK * available:
        out.append(f"Punteggio di Piotroski basso ({score} su {available}).")
    return out


_ZONES = {"safe": "zona sicura", "grey": "zona grigia", "distress": "zona di pericolo"}


def _quality_pillar(rep: health_mod.HealthReport) -> dict:
    label = "Qualità dei conti"
    if not rep.applicable or rep.score is None:
        return _empty_pillar(label, "Salute dei conti non misurabile: " + (
            rep.note or "mancano i bilanci."))
    score = float(rep.score)
    grade = f", voto {rep.grade}" if rep.grade else ""
    points = [f"Punteggio complessivo di salute {_num(score, 0)}/100{grade}, calcolato "
              f"{_art('sul', _pct(rep.coverage, 0))} dei controlli possibili."]
    pio = rep.piotroski or {}
    if pio.get("score") is not None:
        points.append(f"Piotroski {pio['score']} su {pio['available']} segnali valutati (7 o più "
                      "su 9 è forte, 3 o meno è debole).")
    alt = rep.altman or {}
    if alt.get("z") is not None:
        points.append(f"Z di Altman {_num(alt['z'])}: {_ZONES.get(alt.get('zone'), 'n/d')}.")
    ben = rep.beneish or {}
    if ben.get("m") is not None:
        points.append(f"M di Beneish {_num(ben['m'])}: " + (
            "sopra la soglia, i conti meritano un controllo." if ben.get("flag")
            else "nessun segnale statistico di utili gonfiati."))
    for flag in (rep.red_flags or [])[:2]:
        points.append(f"Segnale d'allarme: {flag}")
    for good in (rep.strengths or [])[:1]:
        points.append(f"Punto di forza: {good}")
    word = "solidi" if score >= SOLID_MIN_QUALITY else "deboli" if score < FRAGILE_MAX_QUALITY \
        else "nella media"
    summary = (f"Conti {word}: {_num(score, 0)}/100 su liquidità, debito, redditività, qualità "
               "della cassa, stabilità e trattamento degli azionisti (bilanci passati, non "
               "previsioni).")
    return _pillar(label, score, summary, points)


def _valuation_pillar(val: dict) -> dict:
    label = "Valutazione"
    if not val:
        return _empty_pillar(label, "Valutazione non disponibile.")
    hist = val.get("history") or {}
    pct = {k: v for k, v in (hist.get("percentile") or {}).items() if _ok(v)}
    readings = hist.get("readings") or {}
    comp_hist = 100.0 - float(np.mean(list(pct.values()))) if pct else NAN
    ig = val.get("implied_growth") or {}
    implied, historical = _f(ig.get("growth_1")), _f(ig.get("historical_growth_1"))
    comp_ig = _clip(50.0 - 500.0 * (implied - historical)) if _ok(implied) and _ok(historical) \
        else NAN
    scen = val.get("scenarios") or {}
    mos_base = _f((scen.get("base") or {}).get("margin_of_safety"))
    mos_prud = _f((scen.get("prudente") or {}).get("margin_of_safety"))
    jpb = val.get("justified_pb") or {}
    if not _ok(mos_base) and _ok(jpb.get("margin_of_safety")):
        mos_base = _f(jpb.get("margin_of_safety"))
    mos_parts = [(_clip(50.0 + 100.0 * mos_base), 0.6)] if _ok(mos_base) else []
    if _ok(mos_prud):
        mos_parts.append((_clip(50.0 + 100.0 * mos_prud), 0.4))
    comp_mos = _weighted(mos_parts)
    score = _weighted([(comp_hist, 0.4), (comp_ig, 0.3),
                       (comp_mos if comp_mos is not None else NAN, 0.3)])
    points: list[str] = []
    for key in ("pe", "pb", "p_fcf", "ps"):
        if key in readings and len(points) < 2:
            points.append(readings[key])
    if pct:
        points.append(f"In media i multipli di oggi sono stati pari o inferiori a quelli "
                      f"passati {_art('nel', _pct(np.mean(list(pct.values())) / 100.0, 0))} "
                      "degli anni: più è alta la quota, più il prezzo è caro rispetto alla "
                      "storia dell'azienda.")
    if _ok(implied) and _ok(historical):
        points.append(f"Il prezzo di oggi equivale a una crescita della cassa libera di circa "
                      f"{_pct(implied)} l'anno, contro {_pct(historical)} usato come crescita "
                      "storica: " + ("il mercato chiede più di quanto l'azienda ha fatto finora."
                                     if implied > historical else
                                     "il mercato chiede meno di quanto l'azienda ha fatto finora."))
    if _ok(mos_base):
        text = f"Margine di sicurezza nel caso base {_spct(mos_base, 0)}"
        if _ok(mos_prud):
            text += f", nel caso prudente {_spct(mos_prud, 0)}"
        points.append(text + " (stima con flussi di cassa scontati: positivo vuol dire prezzo "
                      "sotto la stima, negativo sopra).")
    if score is None:
        return _pillar(label, None, "Valutazione non misurabile: mancano storia dei multipli e "
                       "stime del valore.", points)
    word = "a sconto" if score >= 60 else "caro" if score <= 40 else "in linea"
    tail = {"a sconto": "un prezzo basso può avere buone ragioni (attese di calo degli utili)",
            "caro": "un prezzo alto sconta già molta crescita futura",
            "in linea": "il prezzo non si discosta molto dalle abitudini passate"}[word]
    summary = (f"Prezzo {word} rispetto alla propria storia ({_num(score, 0)}/100, dove un "
               f"punteggio alto vuol dire più economico): {tail}. Sono stime, non previsioni.")
    pillar = _pillar(label, score, summary, points)
    pillar["reading"] = word
    return pillar


def _growth_pillar(g: dict) -> dict:
    label = "Crescita"
    rev = g.get("revenue") or {}
    earn = g.get("eps_diluted") or {}
    earn_label = "Utile per azione"
    if not _ok(earn.get("cagr")):
        earn, earn_label = g.get("net_income") or {}, "Utile netto"
    fcf = g.get("free_cash_flow") or {}
    rev_cagr, earn_cagr = _f(rev.get("cagr")), _f(earn.get("cagr"))
    consist = []
    for item in (rev, earn):
        n = int(item.get("observations") or 0)
        if n >= 2:
            consist.append(int(item.get("positive_years") or 0) / (n - 1))
    comp_rev = _clip(50.0 + 400.0 * rev_cagr) if _ok(rev_cagr) else NAN
    comp_earn = _clip(50.0 + 250.0 * earn_cagr) if _ok(earn_cagr) else NAN
    comp_cons = 100.0 * float(np.mean(consist)) if consist else NAN
    score = _weighted([(comp_rev, 0.4), (comp_earn, 0.3), (comp_cons, 0.3)])
    points: list[str] = []

    def describe(name: str, item: dict) -> str | None:
        n = int(item.get("observations") or 0)
        if n < 2:
            return None
        text = f"{name}: "
        if _ok(item.get("cagr")):
            text += (f"crescita media {_spct(item['cagr'])} l'anno in "
                     f"{_num(_f(item.get('years')), 0)} anni")
        else:
            text += "crescita media non misurabile (valore negativo a un estremo)"
        if _ok(item.get("last_yoy")):
            text += f", ultimo anno {_spct(item['last_yoy'])}"
        grew = int(item.get("positive_years") or 0)
        return text + f"; in crescita in {grew} {'anno' if grew == 1 else 'anni'} su {n - 1}."

    for name, item in (("Ricavi", rev), (earn_label, earn), ("Cassa libera", fcf)):
        line = describe(name, item)
        if line:
            points.append(line)
    if points:
        points.append("Yahoo fornisce solo gli ultimi quattro o cinque bilanci annuali: è una "
                      "finestra breve per giudicare la crescita.")
    if score is None:
        return _pillar(label, None, "Crescita non misurabile: servono almeno due bilanci "
                       "annuali.", points)
    word = "robusta" if score >= 65 else "debole o in calo" if score < 40 else "moderata"
    summary = (f"Crescita {word} ({_num(score, 0)}/100) di ricavi e utili negli ultimi anni, "
               "con la sua regolarità; il passato non garantisce la crescita futura.")
    return _pillar(label, score, summary, points)


def _trend_pillar(prices: pd.DataFrame) -> tuple[dict, dict]:
    label = "Tendenza"
    close = prices["close"].dropna()
    close = close[close > 0]
    ts = models.trend_state(close)
    ppy = periods_per_year(close.index)
    lookback = int(round(ppy)) if _ok(ppy) else 252
    skip = max(int(round(lookback / 12)), 1)
    mom = _f(indicators.momentum(close, lookback, skip).iloc[-1]) if len(close) > lookback else NAN
    window = close.iloc[-lookback:]
    from_high = float(close.iloc[-1] / window.max() - 1.0) if len(window) else NAN
    data = {"above_sma200": ts.get("above_sma200"), "sma50_above_sma200":
            ts.get("sma50_above_sma200"), "sma200": ts.get("sma200"), "last_close":
            ts.get("last_close"), "momentum_12_1": mom, "from_high_1y": from_high,
            "share_of_time_in_uptrend": ts.get("share_of_time_in_uptrend"),
            "streak_days": ts.get("current_streak_days")}
    if ts.get("above_sma200") is None:
        return _empty_pillar(label, "Storia troppo corta per descrivere la tendenza (servono "
                             "almeno 200 giorni)."), data
    score = 50.0
    score += 20.0 if ts["above_sma200"] else -20.0
    score += 10.0 if ts["sma50_above_sma200"] else -10.0
    if _ok(mom):
        score += 15.0 if mom > 0.10 else 5.0 if mom > 0 else -15.0 if mom < -0.10 else -5.0
    if _ok(from_high):
        score += 5.0 if from_high > -0.05 else -15.0 if from_high < -0.35 else \
            -10.0 if from_high < -0.20 else 0.0
    score = _clip(score)
    side = "sopra" if ts["above_sma200"] else "sotto"
    streak = int(ts["current_streak_days"])
    points = [f"Il prezzo è {side} la media degli ultimi 200 giorni da "
              f"{_plural(streak, 'giorno', 'giorni')} di contrattazione"
              f"{'' if streak == 1 else ' consecutivi'}.",
              "La media a 50 giorni è " + ("sopra" if ts["sma50_above_sma200"] else "sotto") +
              " quella a 200."]
    if _ok(mom):
        points.append(f"Rendimento da 12 mesi fa a un mese fa (momento): {_spct(mom)}.")
    if _ok(from_high):
        points.append(f"Distanza dal massimo dell'ultimo anno: {_spct(from_high)}.")
    if _ok(ts.get("share_of_time_in_uptrend")):
        points.append(f"Nella storia disponibile il prezzo è stato sopra la media a 200 giorni "
                      f"{_art('il', _pct(ts['share_of_time_in_uptrend'], 0))} del tempo.")
    word = "positiva" if score >= 65 else "negativa" if score <= 35 else "incerta"
    summary = (f"Tendenza {word} ({_num(score, 0)}/100): il prezzo è {side} la media a 200 "
               "giorni. Descrive il passato recente, non dice cosa succederà.")
    return _pillar(label, score, summary, points), data


def _holding_share(table: Any, years: int = 5) -> tuple[float, int]:
    """Share of positive ``years``-year windows from a ``table_json`` payload."""
    if not isinstance(table, dict):
        return NAN, 0
    index, columns, rows = table.get("index") or [], table.get("columns") or [], \
        table.get("rows") or []
    if "share_positive" not in columns:
        return NAN, 0
    for label, row in zip(index, rows, strict=False):
        if str(label) == str(years):
            share = _f(row[columns.index("share_positive")])
            n = row[columns.index("n_windows")] if "n_windows" in columns else 0
            return share, int(n or 0)
    return NAN, 0


def _risk_pillar(series: pd.Series, bench: pd.Series | None, bench_name: str, rf: float,
                 base: str) -> tuple[dict, dict]:
    label = "Rischio"
    prof = models.profile(pd.DataFrame({"adj_close": series, "close": series}),
                          benchmark=bench, rf=rf, max_points=50)
    summ = prof.get("summary") or {}
    vol, dd, beta = _f(summ.get("volatility")), _f(summ.get("max_drawdown")), _f(summ.get("beta"))
    bench_vol = NAN
    vol_common = vol
    if bench is not None:
        common = series.index.intersection(bench.index)
        if len(common) > 20:
            vol_common = metrics.ann_volatility(metrics.simple_returns(series.loc[common]))
            bench_vol = metrics.ann_volatility(metrics.simple_returns(bench.loc[common]))
    ratio = vol_common / bench_vol if _ok(vol_common) and _ok(bench_vol) and bench_vol > 0 \
        else NAN
    if bench is not None:
        # Weekly returns: exchanges in different time zones close hours apart, and daily
        # returns would understate how much the two move together.
        weekly = pd.concat([series.rename("s"), bench.rename("b")], axis=1).sort_index()
        weekly = weekly.ffill(limit=5).resample("W-FRI").last().dropna()
        if len(weekly) >= 52:
            wr = weekly.pct_change(fill_method=None).dropna()
            beta = _f(metrics.beta_alpha(wr["s"], wr["b"], ppy=52.0)["beta"])
    share5, n5 = _holding_share((prof.get("holding_periods") or {}).get("table"))
    current = _f(((prof.get("drawdowns") or {}).get("current") or {}).get("depth"))
    comp_vol = _clip(100.0 - 50.0 * (ratio - 0.5)) if _ok(ratio) else (
        _interp(vol, [0.05, 0.15, 0.25, 0.40, 0.80], [100, 75, 50, 25, 0]) if _ok(vol) else NAN)
    comp_dd = _interp(abs(dd), [0.0, 0.10, 0.20, 0.35, 0.50, 0.80], [100, 90, 75, 50, 30, 0]) \
        if _ok(dd) else NAN
    comp_hp = 100.0 * share5 if _ok(share5) else NAN
    score = _weighted([(comp_vol, 0.4), (comp_dd, 0.4), (comp_hp, 0.2)])
    data = {"volatility": vol, "volatility_common": vol_common, "benchmark": bench_name,
            "benchmark_volatility": bench_vol, "volatility_ratio": ratio, "max_drawdown": dd,
            "max_drawdown_peak": summ.get("max_drawdown_peak"),
            "max_drawdown_trough": summ.get("max_drawdown_trough"), "beta": beta,
            "cagr": _f(summ.get("cagr")), "years": _f(prof.get("years")),
            "share_positive_5y": share5, "windows_5y": n5, "current_drawdown": current,
            "start": prof.get("start"), "end": prof.get("end"), "currency": base}
    points: list[str] = []
    if _ok(vol_common) and _ok(bench_vol):
        points.append(f"Oscillazione annua (volatilità, in {base}) {_pct(vol_common)} contro "
                      f"{_pct(bench_vol)} del benchmark {bench_name}: {_num(ratio, 1)} volte.")
    elif _ok(vol):
        points.append(f"Oscillazione annua (volatilità, in {base}) {_pct(vol)}.")
    if _ok(dd):
        when = ""
        if summ.get("max_drawdown_peak") and summ.get("max_drawdown_trough"):
            when = f" (dal {summ['max_drawdown_peak']} al {summ['max_drawdown_trough']})"
        points.append(f"Il calo peggiore da un massimo è stato {_pct(dd)}{when}: chi aveva "
                      f"1.000 {base} si è trovato con {_num(1000 * (1 + dd), 0)} {base}.")
    if _ok(beta):
        points.append(f"Beta {_num(beta)} (su rendimenti settimanali): quando il benchmark si è "
                      f"mosso dell'1% lo strumento si è mosso in media di circa "
                      f"{_num(abs(beta))}%.")
    if _ok(share5):
        points.append(f"Tenendolo 5 anni, partendo da qualunque mese, il risultato è stato "
                      f"positivo {_art('nel', _pct(share5, 0))} dei casi ({n5} finestre, in "
                      "parte sovrapposte).")
    if _ok(current) and current < -0.01:
        points.append(f"Oggi è {_pct(abs(current))} sotto il suo massimo storico.")
    if score is None:
        return _empty_pillar(label, "Rischio non misurabile: storia dei prezzi troppo corta."), \
            data
    word = "contenuto" if score >= 65 else "alto" if score < 40 else "medio"
    summary = (f"Rischio {word} ({_num(score, 0)}/100, dove un punteggio alto vuol dire rischio "
               "più basso): misura oscillazioni e cadute passate, non quelle future.")
    return _pillar(label, score, summary, points), data


def _fund_pillar(fund: dict, info: dict, base: str) -> tuple[dict, dict]:
    label = "Costi e diversificazione del fondo"
    er = _f(fund.get("expense_ratio"))
    if not _ok(er) and _ok(info.get("netExpenseRatio")):
        er = _f(info.get("netExpenseRatio")) / 100.0
    holdings = [h for h in (fund.get("top_holdings") or []) if _ok(h.get("weight"))]
    top_weight = float(sum(_f(h["weight"]) for h in holdings)) if holdings else NAN
    sectors = {k: _f(v) for k, v in (fund.get("sector_weightings") or {}).items() if _ok(v)}
    sectors = {k: v for k, v in sectors.items() if v > 0}
    max_sector_key = max(sectors, key=lambda k: sectors[k]) if sectors else None
    max_sector = sectors[max_sector_key] if max_sector_key else NAN
    classes = {k: _f(v) for k, v in (fund.get("asset_classes") or {}).items() if _ok(v)}
    data = {"expense_ratio": er, "top_holdings": holdings[:10], "top_holdings_count":
            len(holdings), "top_holdings_weight": top_weight, "sector_weights": sectors,
            "largest_sector": max_sector_key, "largest_sector_weight": max_sector,
            "sector_count": len([v for v in sectors.values() if v >= 0.01]),
            "asset_classes": classes, "total_assets": _f(info.get("totalAssets")),
            "category": info.get("category") or ""}
    comp_er = _interp(er, [0.0, 0.002, 0.005, 0.01, 0.02], [100, 90, 65, 35, 10]) if _ok(er) \
        else NAN
    comp_top = _interp(top_weight, [0.10, 0.25, 0.40, 0.60, 1.0], [100, 85, 60, 30, 0]) \
        if _ok(top_weight) else NAN
    comp_sec = _interp(max_sector, [0.20, 0.30, 0.45, 0.70, 1.0], [100, 85, 60, 30, 0]) \
        if _ok(max_sector) else NAN
    score = _weighted([(comp_er, 0.5), (comp_top, 0.25), (comp_sec, 0.25)])
    sector_label = portfolio._SECTOR_LABELS.get(max_sector_key or "", max_sector_key or "")
    points: list[str] = []
    if _ok(er):
        points.append(f"Costo annuo (TER) {_pct(er, 2)}: su 1.000 {base} sono circa "
                      f"{_num(1000 * er, 2)} {base} l'anno, tolti in silenzio dal valore del "
                      "fondo.")
    if _ok(top_weight):
        points.append(f"Le prime {len(holdings)} partecipazioni pesano {_pct(top_weight)} del "
                      "fondo.")
    if _ok(max_sector):
        points.append(f"Settore più pesante: {sector_label} con {_pct(max_sector)}, su "
                      f"{data['sector_count']} settori presenti.")
    stock = classes.get("stockPosition")
    bond = classes.get("bondPosition")
    if _ok(stock) or _ok(bond):
        points.append(f"Composizione: azioni {_pct(_f(stock) if _ok(stock) else 0.0, 0)}, "
                      f"obbligazioni {_pct(_f(bond) if _ok(bond) else 0.0, 0)}.")
    if _ok(data["total_assets"]):
        points.append(f"Patrimonio del fondo circa {_num(data['total_assets'] / 1e9, 1)} "
                      "miliardi: un fondo grande è difficile che chiuda.")
    if score is None:
        return _empty_pillar(label, "Dati del fondo non disponibili (costi e composizione)."), \
            data
    word = "economico e ben diversificato" if score >= FUND_SOLID_MIN else \
        "costoso o concentrato" if score < FUND_FRAGILE_MAX else "nella media"
    summary = (f"Fondo {word} ({_num(score, 0)}/100) per costi annui e distribuzione su "
               "molte aziende e settori.")
    return _pillar(label, score, summary, points), data


# --------------------------------------------------------------------------- events


def _events(store: MarketStore, t: str, kind: str, today: pd.Timestamp, offline: bool,
            gaps: _Gaps) -> dict:
    out: dict[str, Any] = {"next_earnings": None, "days_to_earnings": None,
                           "earnings_within_14_days": False, "ex_dividend_date": None,
                           "dividend_date": None, "text": ""}
    if kind not in ("stock", "etf", "fund"):
        out["text"] = "Nessun calendario di risultati per questo strumento."
        return out
    cal = gaps.run("eventi", lambda: store.calendar(t, offline=offline), default={}) or {}
    dates = [pd.Timestamp(d) for d in cal.get("earnings_dates") or [] if d]
    if kind == "stock":
        earn = None
        try:
            earn = store.earnings(t, offline=offline)
        except Exception:  # noqa: BLE001 - the calendar is enough
            earn = None
        if earn is not None and len(earn):
            future = earn.index[earn.index >= today]
            dates.extend(pd.Timestamp(d) for d in future)
    future = sorted({d.normalize() for d in dates if d.normalize() >= today})
    if future:
        nxt = future[0]
        days = int((nxt - today).days)
        out.update(next_earnings=nxt.date().isoformat(), days_to_earnings=days,
                   earnings_within_14_days=days <= EARNINGS_DAYS)
    out["ex_dividend_date"] = cal.get("ex_dividend_date")
    out["dividend_date"] = cal.get("dividend_date")
    parts = []
    if out["next_earnings"]:
        parts.append(f"Prossimi conti trimestrali il {out['next_earnings']} (tra "
                     f"{out['days_to_earnings']} giorni)" +
                     (": nei giorni dei conti il prezzo può muoversi molto." if
                      out["earnings_within_14_days"] else "."))
    if out["ex_dividend_date"]:
        parts.append(f"Data di stacco del dividendo: {out['ex_dividend_date']}.")
    out["text"] = " ".join(parts) or "Nessuna data in calendario."
    return out


# --------------------------------------------------------------------------- dossier


def _verdict(category: str, pillars: dict, severe: list[str], altman_zone: str | None,
             beneish_flag: bool, kind: str, name: str, bench: str, valuation_word: str | None,
             trend_word: str | None) -> dict:
    risk = (pillars.get("rischio") or {}).get("score")
    alternative = (f"L'alternativa semplice resta un fondo indice ampio come {bench}: costa poco "
                   "e non richiede di scegliere le aziende giuste.")
    not_forecast = ("Non è una previsione del prezzo né un invito a comprare: descrive i numeri "
                    "di oggi, che possono cambiare.")
    if category == "other":
        what = {"crypto": "una criptovaluta", "fx": "una valuta", "index": "un indice",
                "future": "un future"}.get(kind, "uno strumento senza bilanci")
        text = (f"Classe: non valutabile. {name} è {what}: non produce utili, dividendi o flussi "
                "di cassa da analizzare, quindi non esiste un valore «giusto» da confrontare con "
                "il prezzo, che dipende solo da quanto altri saranno disposti a pagare. Restano "
                "tendenza e rischio, che descrivono il passato. " + not_forecast + " " +
                alternative)
        return {"class": "non valutabile", "text": text, "based_on": [], "rules": VERDICT_RULES}
    if category == "fund":
        fund_score = (pillars.get("fondo") or {}).get("score")
        if fund_score is None:
            cls = "non valutabile"
            basis = "mancano i dati su costi e composizione del fondo"
        elif fund_score < FUND_FRAGILE_MAX:
            cls = "fragile"
            basis = (f"costi e diversificazione {_num(fund_score, 0)}/100, sotto "
                     f"{FUND_FRAGILE_MAX:.0f}")
        elif fund_score >= FUND_SOLID_MIN and risk is not None and risk >= FUND_SOLID_MIN_RISK:
            cls = "solido"
            basis = (f"costi e diversificazione {_num(fund_score, 0)}/100 (almeno "
                     f"{FUND_SOLID_MIN:.0f}) e rischio {_num(risk, 0)}/100 (almeno "
                     f"{FUND_SOLID_MIN_RISK:.0f})")
        else:
            cls = "da approfondire"
            risk_text = "n/d" if risk is None else f"{_num(risk, 0)}/100"
            basis = (f"costi e diversificazione {_num(fund_score, 0)}/100, rischio {risk_text}: "
                     "non tutte le soglie del fondo solido sono superate")
        text = (f"Classe: {cls}. Si basa su regole fisse sui fondi: {basis}. Dice se il fondo è "
                "un contenitore economico e diversificato, non se salirà. " + not_forecast)
        return {"class": cls, "text": text, "based_on": [basis], "rules": VERDICT_RULES}
    quality = (pillars.get("qualita") or {}).get("score")
    if quality is None:
        text = ("Classe: non valutabile. I bilanci di questa azienda non sono disponibili, "
                "quindi manca la base per un giudizio di solidità. Restano tendenza e rischio. "
                + not_forecast + " " + alternative)
        return {"class": "non valutabile", "text": text, "based_on": [], "rules": VERDICT_RULES}
    risk_text = "n/d" if risk is None else f"{_num(risk, 0)}/100"
    reasons: list[str] = []
    if quality < FRAGILE_MAX_QUALITY:
        reasons.append(f"salute dei conti {_num(quality, 0)}/100, sotto {FRAGILE_MAX_QUALITY:.0f}")
    if altman_zone == "distress":
        reasons.append("Z di Altman in zona di pericolo")
    if beneish_flag:
        reasons.append("M di Beneish sopra la soglia")
    if reasons:
        cls = "fragile"
    elif quality >= SOLID_MIN_QUALITY and not severe and risk is not None and \
            risk >= SOLID_MIN_RISK:
        cls = "solido"
        reasons = [f"salute dei conti {_num(quality, 0)}/100 (almeno {SOLID_MIN_QUALITY:.0f})",
                   "nessun segnale grave nei bilanci",
                   f"rischio {risk_text} (almeno {SOLID_MIN_RISK:.0f})"]
    else:
        cls = "da approfondire"
        reasons = [f"salute dei conti {_num(quality, 0)}/100"]
        if severe:
            reasons.append("segnali da verificare: " + " ".join(severe).rstrip("."))
        reasons.append(f"rischio {risk_text}")
        reasons.append(f"servono salute almeno {SOLID_MIN_QUALITY:.0f}, nessun segnale grave e "
                       f"rischio almeno {SOLID_MIN_RISK:.0f} per la classe «solido»")
    extra = []
    if valuation_word:
        extra.append(f"Il prezzo è {valuation_word} rispetto alla propria storia")
    if trend_word:
        extra.append(f"la tendenza è {trend_word}")
    extra_text = (", ".join(extra) + ": sono informazioni in più, la classe non ne tiene "
                  "conto. ") if extra else ""
    text = (f"Classe: {cls}. Si basa su regole fisse sui bilanci e sul rischio passato: "
            + "; ".join(reasons) + ". " + extra_text +
            "La classe dice quanto sono robusti i conti, non quanto renderà l'azione. "
            + not_forecast + " " + alternative)
    return {"class": cls, "text": text, "based_on": reasons, "rules": VERDICT_RULES}


def _caveats(category: str, years: float, bench: str) -> list[str]:
    out = ["Tutti i numeri descrivono il passato o sono stime: nessuno prevede il prezzo di "
           "domani.",
           "I dati vengono da Yahoo Finance e possono contenere errori o essere in ritardo.",
           f"Nei test di questo progetto (2026) le decisioni attive non hanno battuto il "
           f"semplice acquisto e mantenimento: confronta sempre con un fondo indice come {bench}."]
    if _ok(years) and years < 5:
        out.append(f"La storia dei prezzi copre solo {_num(years, 1)} anni: le misure di rischio "
                   "sono poco affidabili.")
    if category == "company":
        out.append("Un'azienda singola può perdere gran parte del suo valore anche con buoni "
                   "conti passati: il peso nel portafoglio conta più della scelta.")
    return out


def dossier(store: MarketStore, ticker: str, *, profile: InvestorProfile | None = None,
            offline: bool = False) -> dict:
    """Everything the advisor knows about one instrument, in five pillars and a verdict class.

    Companies get quality, valuation, growth, trend and risk; funds a cost
    and diversification block plus trend and risk; crypto and other
    instruments without accounts trend and risk only and the class
    "non valutabile". JSON-safe.
    """
    profile = profile or InvestorProfile()
    t = normalise_ticker(ticker)
    base = profile.base_currency.strip().upper()
    bench_name = normalise_ticker(profile.benchmark)
    gaps = _Gaps()
    today = store_today(store)
    info = _info(store, t, offline)
    kind = _kind(store, t, offline)
    category = _category(kind)
    name = gaps.run("info", lambda: store.name(t, offline=offline), default=t) or t

    prices = gaps.run("prezzi", lambda: store.prices(t, offline=offline))
    header: dict[str, Any] = {
        "ticker": t, "name": name, "kind": kind, "category": category,
        "sector": info.get("sector") or "", "industry": info.get("industry") or "",
        "country": info.get("country") or "", "price": None,
        "currency": gaps.run("info", lambda: store.currency(t, offline=offline)),
        "market_cap": _f(info.get("marketCap")), "as_of": None,
    }
    if prices is not None and len(prices):
        got = gaps.run("prezzi", lambda: latest_price(store, t, offline=offline))
        if got:
            header["price"], header["as_of"] = got[0], got[1].date().isoformat()

    pillars: dict[str, dict] = {}
    health_out: dict | None = None
    valuation_out: dict | None = None
    growth_out: dict | None = None
    fund_out: dict | None = None
    severe: list[str] = []
    altman_zone, beneish_flag = None, False

    if category == "company":
        rep = gaps.run("salute", lambda: health_mod.analyse(store, t, offline=offline))
        if rep is not None:
            pillars["qualita"] = _quality_pillar(rep)
            severe = _severe_flags(rep) if rep.applicable else []
            altman_zone = (rep.altman or {}).get("zone")
            beneish_flag = bool((rep.beneish or {}).get("flag"))
            health_out = {"applicable": rep.applicable, "score": rep.score, "grade": rep.grade,
                          "coverage": rep.coverage,
                          "piotroski": (rep.piotroski or {}).get("score"),
                          "piotroski_available": (rep.piotroski or {}).get("available"),
                          "altman_z": (rep.altman or {}).get("z"), "altman_zone": altman_zone,
                          "beneish_m": (rep.beneish or {}).get("m"),
                          "beneish_flag": beneish_flag, "red_flags": rep.red_flags,
                          "severe_flags": severe, "strengths": rep.strengths, "note": rep.note}
        else:
            pillars["qualita"] = _empty_pillar("Qualità dei conti",
                                               "Salute dei conti non disponibile.")
        val = gaps.run("valutazione", lambda: valuation_mod.analyse(store, t, offline=offline))
        pillars["valutazione"] = _valuation_pillar(val or {})
        if val:
            hist = val.get("history") or {}
            ig = val.get("implied_growth") or {}
            scen = val.get("scenarios") or {}
            valuation_out = {
                "applicable": val.get("applicable"), "multiples": val.get("multiples"),
                "current": hist.get("current"), "median": hist.get("median"),
                "percentile": hist.get("percentile"), "implied_growth": ig.get("growth_1"),
                "historical_growth": ig.get("historical_growth_1"),
                "margin_of_safety_base": (scen.get("base") or {}).get("margin_of_safety"),
                "margin_of_safety_prudent": (scen.get("prudente") or {}).get("margin_of_safety"),
                "reading": pillars["valutazione"].get("reading"),
                "score": pillars["valutazione"]["score"],
                "disclaimer": "stima, non previsione",
            }
        f = gaps.run("crescita", lambda: fundamentals_mod.load(store, t, offline=offline))
        if f is not None and not f.is_empty():
            growth_out = fundamentals_mod.growth(f)
            pillars["crescita"] = _growth_pillar(growth_out)
        else:
            if f is not None:
                gaps.add("crescita", "Bilanci assenti per questo titolo.")
            pillars["crescita"] = _empty_pillar("Crescita", "Crescita non disponibile.")
    elif category == "fund":
        fund = gaps.run("fondo", lambda: store.fund(t, offline=offline), default={}) or {}
        pillar, fund_out = _fund_pillar(fund, info, base)
        pillars["fondo"] = pillar
        if pillar["score"] is None and not gaps.has("fondo"):
            gaps.add("fondo", "Yahoo non ha pubblicato costi e composizione di questo fondo.")

    trend_data: dict = {}
    if prices is not None and len(prices):
        got = gaps.run("tendenza", lambda: _trend_pillar(prices))
        if got:
            pillars["tendenza"], trend_data = got
    pillars.setdefault("tendenza", _empty_pillar("Tendenza", "Tendenza non disponibile."))

    model_out: dict = {}
    series = gaps.run("rischio", lambda: _base_series(store, t, base, offline))
    if series is None and prices is not None and len(prices):
        series = prices["adj_close"].dropna()
        series = series[series > 0]
        gaps.add("rischio", f"Prezzi non convertibili in {base}: rischio misurato nella valuta "
                 "dello strumento.")
    bench = None if t == bench_name else gaps.run(
        "benchmark", lambda: _base_series(store, bench_name, base, offline))
    if t == bench_name and series is not None:
        bench = series
    if series is not None and len(series) > 2:
        got = gaps.run("rischio", lambda: _risk_pillar(series, bench, bench_name,
                                                       profile.risk_free, base))
        if got:
            pillars["rischio"], model_out = got
    pillars.setdefault("rischio", _empty_pillar("Rischio", "Rischio non disponibile."))
    model_out["trend"] = trend_data

    order = {"company": ["qualita", "valutazione", "crescita", "tendenza", "rischio"],
             "fund": ["fondo", "tendenza", "rischio"],
             "other": ["tendenza", "rischio"]}[category]
    pillars = {k: pillars[k] for k in order if k in pillars}
    events = _events(store, t, kind, today, offline, gaps)
    trend_score = pillars["tendenza"]["score"]
    trend_word = None if trend_score is None else (
        "positiva" if trend_score >= 65 else "negativa" if trend_score <= 35 else "incerta")
    verdict = _verdict(category, pillars, severe, altman_zone, beneish_flag, kind, name,
                       bench_name, (pillars.get("valutazione") or {}).get("reading"), trend_word)
    return to_jsonable({
        "ticker": t, "header": header, "kind": kind, "category": category,
        "pillars": pillars, "pillar_order": order, "health": health_out,
        "valuation": valuation_out, "growth": growth_out, "model": model_out, "fund": fund_out,
        "events": events, "verdict": verdict,
        "alternative": {"benchmark": bench_name,
                        "text": f"Confronta sempre con il semplice possesso di {bench_name}, un "
                                "fondo indice ampio."},
        "caveats": _caveats(category, _f(model_out.get("years")), bench_name),
        "unavailable": gaps.items,
    })


# --------------------------------------------------------------------------- portfolio views


def _portfolio_value(store: MarketStore, profile: InvestorProfile, holdings: Holdings,
                     offline: bool) -> tuple[dict, list[str]]:
    """``value_holdings`` in the base currency; an empty book uses the profile capital as cash."""
    notes: list[str] = []
    if not holdings.positions and float(holdings.cash or 0.0) <= 0 and profile.capital > 0:
        holdings = Holdings(positions=[], cash=float(profile.capital))
        notes.append(f"Nessuna posizione registrata: il capitale del profilo "
                     f"({_money(profile.capital, profile.base_currency)}) è considerato "
                     "liquidità disponibile.")
    value = value_holdings(store, holdings, currency=profile.base_currency.strip().upper(),
                           offline=offline)
    return value, notes


def _cap_for(kind: str | None, profile: InvestorProfile) -> float:
    return float(profile.max_fund_weight if _cost_kind(kind) == "etf"
                 else profile.max_position_weight)


def _exposure_rows(exp: dict | None, key: str) -> list[dict]:
    return list((exp or {}).get(key) or [])


def _currencies(exp: dict | None, cash_weight: float, base: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for row in _exposure_rows(exp, "by_currency"):
        if row.get("key") != "unknown":
            out[row["key"]] = out.get(row["key"], 0.0) + float(row["weight"])
    if cash_weight > 0:
        out[base] = out.get(base, 0.0) + cash_weight
    return out


def _sectors(exp: dict | None) -> list[dict]:
    return [r for r in _exposure_rows(exp, "by_sector")
            if r.get("key") not in ("unknown", "non_equity")]


def _snapshot(weights: Mapping[str, float], exp: dict | None, cash_weight: float, base: str,
              stats: dict | None, total: float) -> dict:
    top = sorted(weights.items(), key=lambda kv: -kv[1])[:8]
    return {"total": total, "cash_weight": cash_weight,
            "top_positions": [{"ticker": k, "weight": v} for k, v in top],
            "sectors": _sectors(exp)[:6],
            "currencies": [{"currency": k, "weight": v} for k, v in
                           sorted(_currencies(exp, cash_weight, base).items(),
                                  key=lambda kv: -kv[1])],
            "volatility": (stats or {}).get("volatility"),
            "max_drawdown": (stats or {}).get("max_drawdown")}


def _avg_correlation(px: pd.DataFrame, candidate: str, weights: Mapping[str, float]
                     ) -> tuple[float, dict[str, float]]:
    rets = px.pct_change(fill_method=None).iloc[1:].iloc[-CORRELATION_ROWS:]
    corr = rets.corr()
    pairs = {t: _f(corr.loc[candidate, t]) for t in px.columns if t != candidate}
    pairs = {t: v for t, v in pairs.items() if _ok(v)}
    w = {t: float(weights.get(t, 0.0)) for t in pairs if weights.get(t, 0.0) > 0}
    if not w:
        return NAN, pairs
    total = sum(w.values())
    return float(sum(pairs[t] * w[t] for t in w) / total), pairs


# --------------------------------------------------------------------------- pretrade


def _questions(d: dict, name: str, bench: str, amount: float, base: str, flags: dict,
               weight_after: float, sector_label: str | None, horizon: int) -> list[str]:
    category = d.get("category")
    dd = _f((d.get("model") or {}).get("max_drawdown"))
    loss = amount * 0.30
    q: list[str] = []
    if category == "fund":
        q.append(f"Perché proprio {name} e non {bench}? Sai che cosa contiene, quanto costa ogni "
                 "anno e in che cosa è diverso dal fondo indice che hai come riferimento?")
    elif category == "company":
        q.append(f"Perché proprio {name}? Sai spiegare in due frasi come guadagna e perché "
                 f"dovrebbe fare meglio di un fondo indice come {bench}, che le contiene già "
                 "quasi tutte?")
    else:
        q.append(f"Perché {name}? Da dove verrebbe il guadagno, visto che non produce utili né "
                 "dividendi? E perché non un fondo indice come " + bench + "?")
    q.append("Che cosa, concretamente, ti farebbe vendere? Scrivilo adesso (per esempio un "
             "peggioramento dei conti o il venir meno del motivo per cui compri), non un semplice "
             "calo del prezzo.")
    fall = f"Se domani scendesse del 30% perderesti circa {_money(loss, base)}: che cosa faresti?"
    if _ok(dd):
        fall += f" In passato il suo calo peggiore è stato {_pct(dd, 0)}."
    q.append(fall)
    fit = f"Come si inserisce nel resto del portafoglio? Dopo l'acquisto peserebbe {_pct(weight_after)}"
    fit += f" e il settore {sector_label} sarebbe il più pesante." if sector_label else "."
    q.append(fit)
    if flags.get("earnings"):
        q.append(f"I conti trimestrali arrivano il {flags['earnings']}: hai una ragione per "
                 "comprare prima invece che dopo, quando l'incertezza sarà minore?")
    if flags.get("red_flags"):
        q.append("I bilanci mostrano segnali d'allarme (" + flags["red_flags"] + "): che cosa ti "
                 "fa pensare che siano superabili?")
    if flags.get("expensive"):
        q.append("Il prezzo è alto rispetto alla storia dell'azienda: quale crescita futura stai "
                 "dando per scontata, e cosa succede se non arriva?")
    if horizon < MIN_HORIZON_YEARS:
        q.append(f"Il tuo orizzonte è di {horizon} anni: se ti servissero i soldi durante un "
                 "calo, saresti disposto a vendere in perdita?")
    if flags.get("trend_down"):
        q.append("Il prezzo è in tendenza negativa: stai comprando perché «è sceso», o perché "
                 "hai una ragione che non dipende dal prezzo?")
    return q[:7]


def _risk_reason(t: str, atr_frac: float, by_risk: float | None, held: float, total: float,
                 base: str) -> str:
    if by_risk is None or not _ok(atr_frac):
        return ""
    budget = _money(RISK_BUDGET * total, base)
    text = (f"Vincola il limite di rischio: {t} si muove in media del {_pct(atr_frac, 1)} al "
            f"giorno (ATR a 14 giorni). ")
    if by_risk <= 0:
        return text + (f"La posizione che hai già ({_money(held, base)}) basta da sola: una "
                       f"discesa di due volte questa misura costerebbe circa l'1% del "
                       f"portafoglio ({budget}).")
    already = f", oltre ai {_money(held, base)} che hai già," if held > 0 else ""
    return text + (f"Con {_money(by_risk, base)}{already} una discesa di due volte questa misura "
                   f"costerebbe circa l'1% del portafoglio ({budget}).")


def pretrade(store: MarketStore, ticker: str, amount: float, *, profile: InvestorProfile,
             holdings: Holdings, offline: bool = False) -> dict:
    """Checks, sizing and a verdict for buying ``amount`` (base currency) of ``ticker``.

    ``checks`` are ``health.Check`` dictionaries; ``sizing`` gives the
    suggested amount and the limits behind it; ``effect`` compares the
    portfolio before and after; ``verdict`` is procedi, riduci, aspetta or
    evita with the reasons in order of weight; ``questions`` are what the
    investor should be able to answer before buying. JSON-safe.
    """
    if not _ok(amount) or float(amount) <= 0:
        raise ValueError("L'importo da investire deve essere un numero maggiore di zero.")
    amount = float(amount)
    t = normalise_ticker(ticker)
    base = profile.base_currency.strip().upper()
    bench = normalise_ticker(profile.benchmark)
    costs = profile.trading_costs()
    gaps = _Gaps()
    value, value_notes = _portfolio_value(store, profile, holdings, offline)
    total, cash = float(value["total"]), float(value["cash"])
    d = dossier(store, t, profile=profile, offline=offline)
    for item in d.get("unavailable") or []:
        gaps.add(item["block"], item["reason"])
    kind = d.get("kind")
    ckind = _cost_kind(kind)
    name = (d.get("header") or {}).get("name") or t
    cap = _cap_for(kind, profile)
    rows = {r["ticker"]: r for r in value["positions"]}
    held = float((rows.get(t) or {}).get("value") or 0.0)
    fee = _fee(costs, ckind, amount)
    checks: list[dict] = []

    # Price in the base currency, for units and the risk sizing.
    price_base = NAN
    header = d.get("header") or {}
    if _ok(header.get("price")):
        rate = gaps.run("prezzi", lambda: fx_rate(store, header.get("currency") or base, base,
                                                  offline=offline))
        if rate is not None:
            price_base = float(header["price"]) * rate

    # After the trade: the cash pays the order and its fee; any shortfall is new money.
    new_money = max(amount + fee - cash, 0.0)
    cash_after = max(cash - amount - fee, 0.0)
    invested_before = float(value["invested"])
    total_after = invested_before + amount + cash_after
    w_before = dict(value["weights"])
    w_after = {k: float(rows[k]["value"]) / total_after for k in w_before}
    w_after[t] = (held + amount) / total_after
    weight_after = w_after[t]

    # 1. Position size against the cap.
    status = "ok" if weight_after <= cap + 1e-9 else "bad" if weight_after > FAR_ABOVE_CAP * cap \
        else "warn"
    what = "un fondo" if ckind == "etf" else "una singola posizione"
    checks.append(_check(
        "position_cap", "Peso della posizione", weight_after, _pct(weight_after), status,
        f"Dopo l'acquisto {t} peserebbe {_pct(weight_after)} del portafoglio; il tuo limite per "
        f"{what} è {_pct(cap, 0)}." + ("" if status == "ok" else
                                       " È oltre il limite che hai scelto.")))

    # 2. Fees against the order.
    fee_share = fee / amount
    round_trip = 2 * fee / amount
    status = "bad" if fee_share > FEE_BAD else "warn" if fee_share > FEE_WARN else "ok"
    text = (f"Commissioni stimate {_money(fee, base)} per comprare, {_pct(fee_share, 2)} "
            f"dell'ordine; contando anche la vendita futura il costo sale a {_pct(round_trip, 2)}.")
    if status != "ok":
        text += " Su un ordine così piccolo i costi pesano: meglio un importo maggiore o un fondo."
    if (header.get("currency") or base) != base:
        text += (f" Lo strumento è in {header.get('currency')}: la conversione da {base} può "
                 f"costare circa {_pct(costs.fx_fee_pct, 2)} in più.")
    checks.append(_check("fees", "Costi dell'ordine", fee_share, _pct(fee_share, 2), status, text))

    # 3. Cash.
    if amount + fee <= cash + 1e-9:
        checks.append(_check("cash", "Liquidità", cash, _money(cash, base), "ok",
                             f"La liquidità disponibile ({_money(cash, base)}) copre l'ordine "
                             f"e le commissioni; dopo resterebbero {_money(cash_after, base)}."))
    else:
        checks.append(_check("cash", "Liquidità", cash, _money(cash, base), "warn",
                             f"La liquidità disponibile ({_money(cash, base)}) non basta: "
                             f"servirebbe un nuovo versamento di circa {_money(new_money, base)}."))

    # 4-5. Concentration by sector and by currency (exposures look through funds).
    exp_before = gaps.run("esposizioni", lambda: portfolio.exposures(
        store, w_before, offline=offline)) if w_before else None
    exp_after = gaps.run("esposizioni", lambda: portfolio.exposures(store, w_after,
                                                                    offline=offline))
    cash_w_before = cash / total if total > 0 else 0.0
    cash_w_after = cash_after / total_after if total_after > 0 else 0.0
    sector_label = None
    if exp_after is not None:
        sec_after = _sectors(exp_after)
        sec_before = {r["key"]: float(r["weight"]) for r in _sectors(exp_before)}
        top = sec_after[0] if sec_after else None
        if top:
            sector_label = top["label"]
            grew = float(top["weight"]) > sec_before.get(top["key"], 0.0) + 1e-9
            sw = float(top["weight"])
            status = "ok" if sw <= SECTOR_LIMIT or not grew else \
                "bad" if sw > SECTOR_BAD else "warn"
            text = (f"Dopo l'acquisto il settore più pesante sarebbe {top['label']} con "
                    f"{_pct(sw)} (prima {_pct(sec_before.get(top['key'], 0.0))}); la soglia di "
                    f"attenzione è {_pct(SECTOR_LIMIT, 0)}.")
            if sw > SECTOR_LIMIT and not grew:
                text += " L'acquisto non aumenta questa concentrazione."
            checks.append(_check("concentration_sector", "Concentrazione per settore", sw,
                                 _pct(sw), status, text))
        cur_after = _currencies(exp_after, cash_w_after, base)
        cur_before = _currencies(exp_before, cash_w_before, base)
        foreign = {k: v for k, v in cur_after.items() if k != base}
        limit = CURRENCY_LIMIT_PRUDENT if profile.risk_level == "prudente" else 0.90
        if foreign:
            k = max(foreign, key=lambda c: foreign[c])
            v = foreign[k]
            grew = v > cur_before.get(k, 0.0) + 1e-9
            status = "warn" if v > limit and grew else "ok"
            checks.append(_check(
                "concentration_currency", "Esposizione valutaria", v, _pct(v), status,
                f"Dopo l'acquisto {_pct(v)} del portafoglio sarebbe in {k}, una valuta diversa "
                f"dall'{base}: il cambio aggiunge oscillazioni. Soglia di attenzione per il tuo "
                f"profilo: {_pct(limit, 0)}."))
        else:
            checks.append(_check("concentration_currency", "Esposizione valutaria", 0.0, "0%",
                                 "ok", f"Dopo l'acquisto tutto il portafoglio resterebbe in "
                                       f"{base}: nessun rischio di cambio."))
    else:
        checks.append(_check("concentration_sector", "Concentrazione per settore", None, "n/d",
                             "na", "Non calcolabile: esposizioni per settore non disponibili."))

    # 6-8. Correlation, volatility and drawdown of the mix before and after (same window).
    universe = [k for k in w_after if k in w_before or k == t]
    series = _series_set(store, universe, base, offline, gaps)
    crypto = {k for k in series if _cost_kind((rows.get(k) or {}).get("kind")) == "crypto"}
    if ckind == "crypto":
        crypto.add(t)
    px = _common_frame(series, crypto) if t in series else None
    stats_before = stats_after = None
    window = None
    avg_corr, corr_pairs = NAN, {}
    if px is not None:
        dropped = [k for k in universe if k not in px.columns]
        window = _window(px)
        wb = {k: v for k, v in w_before.items() if k in px.columns}
        wa = {k: v for k, v in w_after.items() if k in px.columns}
        stats_before = gaps.run("rischio_portafoglio", lambda: _mix_stats(px, wb))
        stats_after = gaps.run("rischio_portafoglio", lambda: _mix_stats(px, wa))
        avg_corr, corr_pairs = _avg_correlation(px, t, wb)
        if dropped:
            gaps.add("rischio_portafoglio", "Senza storia dei prezzi, contate come liquidità: "
                     + ", ".join(dropped) + ".")
    else:
        gaps.add("rischio_portafoglio", "Storia comune dei prezzi troppo corta o mancante per "
                 "confrontare il portafoglio prima e dopo.")
    if _ok(avg_corr):
        status = "warn" if avg_corr >= CORRELATION_HIGH else "ok"
        checks.append(_check(
            "correlation", "Correlazione con il portafoglio", avg_corr, _num(avg_corr),
            status, f"Correlazione media di {t} con le posizioni attuali {_num(avg_corr)} "
                    "(1 = si muovono insieme, 0 = indipendenti): " +
                    ("aggiunge poca diversificazione." if status == "warn"
                     else "aggiunge diversificazione.")))
    else:
        checks.append(_check("correlation", "Correlazione con il portafoglio", None, "n/d", "na",
                             "Non calcolabile: nessuna posizione con prezzi in comune."))
    if stats_before and stats_after and window:
        vb, va = _f(stats_before["volatility"]), _f(stats_after["volatility"])
        db, da = _f(stats_before["max_drawdown"]), _f(stats_after["max_drawdown"])
        tol = float(profile.max_drawdown_tolerance)
        status = "warn" if _ok(vb) and _ok(va) and va > vb * 1.10 + 0.005 else "ok"
        checks.append(_check(
            "volatility_change", "Oscillazione del portafoglio", va, _pct(va), status,
            f"Volatilità annua del portafoglio da {_pct(vb)} a {_pct(va)}, misurata dal "
            f"{window['start']} al {window['end']} con i pesi di oggi (liquidità compresa)."))
        status = "warn" if _ok(da) and abs(da) > tol and da < db - 1e-9 else "ok"
        checks.append(_check(
            "drawdown_change", "Calo massimo storico del portafoglio", da, _pct(da), status,
            f"Con i pesi di oggi il calo peggiore nel periodo sarebbe stato {_pct(db)} senza "
            f"l'acquisto e {_pct(da)} con l'acquisto; tu hai detto di sopportare fino a "
            f"{_pct(-tol, 0)}."))
    else:
        checks.append(_check("drawdown_change", "Calo massimo storico del portafoglio", None,
                             "n/d", "na", "Non calcolabile: storia dei prezzi insufficiente."))

    # 9. Red flags from the health report.
    health = d.get("health") or {}
    severe = list(health.get("severe_flags") or [])
    others = [f for f in (health.get("red_flags") or []) if f not in severe]
    if d.get("category") != "company" or not health.get("applicable"):
        checks.append(_check("red_flags", "Segnali d'allarme nei bilanci", None, "n/d", "na",
                             "Non applicabile: lo strumento non ha bilanci aziendali analizzati."))
    elif severe:
        checks.append(_check("red_flags", "Segnali d'allarme nei bilanci", float(len(severe)),
                             str(len(severe)), "bad", "Segnali gravi: " + " ".join(severe)))
    elif others:
        checks.append(_check("red_flags", "Segnali d'allarme nei bilanci", float(len(others)),
                             str(len(others)), "warn",
                             "Segnali da capire, non gravi: " + " ".join(others[:3])))
    else:
        checks.append(_check("red_flags", "Segnali d'allarme nei bilanci", 0.0, "0", "ok",
                             "Nessun segnale d'allarme nei bilanci analizzati."))

    # 10. Valuation against the company's own history.
    val_pillar = (d.get("pillars") or {}).get("valutazione") or {}
    vscore = val_pillar.get("score")
    if vscore is None:
        checks.append(_check("valuation", "Prezzo rispetto alla storia", None, "n/d", "na",
                             "Non applicabile o non calcolabile per questo strumento."))
    else:
        status = "warn" if vscore <= 25 else "ok"
        text = val_pillar.get("summary", "")
        if vscore >= 75:
            text += " Un prezzo molto basso rispetto alla storia a volte segnala problemi veri."
        checks.append(_check("valuation", "Prezzo rispetto alla storia", vscore,
                             f"{_num(vscore, 0)}/100", status, text))

    # 11. Trend state.
    trend = (d.get("model") or {}).get("trend") or {}
    tscore = ((d.get("pillars") or {}).get("tendenza") or {}).get("score")
    trend_down = trend.get("above_sma200") is False and _f(trend.get("momentum_12_1")) < 0
    if tscore is None:
        checks.append(_check("trend", "Tendenza del prezzo", None, "n/d", "na",
                             "Non calcolabile: storia dei prezzi troppo corta."))
    else:
        checks.append(_check(
            "trend", "Tendenza del prezzo", tscore, f"{_num(tscore, 0)}/100",
            "warn" if trend_down else "ok",
            ((d.get("pillars") or {}).get("tendenza") or {}).get("summary", "") +
            (" Comprare durante una discesa richiede una ragione che non dipenda dal prezzo."
             if trend_down else "")))

    # 12. Earnings within 14 days.
    events = d.get("events") or {}
    if events.get("earnings_within_14_days"):
        checks.append(_check(
            "earnings", "Conti in arrivo", float(events.get("days_to_earnings") or 0),
            f"{events.get('days_to_earnings')} giorni", "warn",
            f"I conti trimestrali sono attesi il {events.get('next_earnings')}, tra "
            f"{events.get('days_to_earnings')} giorni: in quei giorni il prezzo può saltare del "
            "5-10% in un senso o nell'altro. Aspettare costa poco."))
    else:
        nxt = events.get("next_earnings")
        checks.append(_check("earnings", "Conti in arrivo", None, "nessuno", "ok",
                             f"Nessun annuncio dei conti nei prossimi {EARNINGS_DAYS} giorni" +
                             (f" (il prossimo è il {nxt})." if nxt else ".")))

    # 13. Liquidity of the market.
    def traded_value() -> float:
        p = store.prices(t, offline=offline).tail(60)
        scale = float(store.price_scale(t, offline=offline))
        daily = (p["close"] * scale * p["volume"]).replace([np.inf, -np.inf], np.nan).dropna()
        daily = daily[daily > 0]
        if daily.empty:
            raise LookupError("volumi di scambio non disponibili")
        rate = fx_rate(store, header.get("currency") or base, base, offline=offline)
        return float(daily.mean()) * rate

    adv = gaps.run("liquidita_mercato", traded_value)
    if adv is not None and adv > 0:
        share = amount / adv
        checks.append(_check(
            "liquidity", "Scambi sul mercato", share, _pct(share, 4),
            "ok" if share < LIQUIDITY_SHARE else "warn",
            f"In media ogni giorno si scambiano circa {_money(adv, base)} di {t}: il tuo ordine "
            f"è {_pct(share, 4)} di questa cifra, " +
            ("troppo poco per muovere il prezzo." if share < LIQUIDITY_SHARE
             else "abbastanza da muovere il prezzo: usa un ordine con prezzo limite.")))
    else:
        checks.append(_check("liquidity", "Scambi sul mercato", None, "n/d", "na",
                             "Non calcolabile: volumi di scambio non disponibili."))

    # 14. Horizon.
    horizon = int(profile.horizon_years)
    needs = MIN_HORIZON_YEARS
    status = "ok" if horizon >= needs else "warn"
    noun = {"company": "Un'azione singola", "fund": "Un fondo azionario"}.get(
        d.get("category"), "Uno strumento così volatile")
    checks.append(_check(
        "horizon", "Orizzonte", float(horizon), f"{horizon} anni", status,
        f"{noun} richiede in genere almeno {needs} anni per recuperare un calo; il tuo "
        f"orizzonte è di {horizon} anni." + ("" if status == "ok" else
                                             " È troppo breve: il rischio di dover vendere in "
                                             "perdita è alto.")))

    # 15. The fund alternative.
    def alternative() -> dict:
        s_c = _base_series(store, t, base, offline)
        s_b = _base_series(store, bench, base, offline)
        frame = _common_frame({t: s_c, bench: s_b}, {t} if ckind == "crypto" else set())
        if frame is None:
            raise LookupError("storia comune troppo corta")
        out = {"window": _window(frame)}
        for k in (t, bench):
            e = frame[k] / frame[k].iloc[0]
            out[k] = {"volatility": metrics.ann_volatility(metrics.simple_returns(e)),
                      "max_drawdown": metrics.max_drawdown(e), "cagr": metrics.cagr(e)}
        return out

    alt = None if t == bench else gaps.run("benchmark", alternative)
    fund_share = sum(float(r["weight"]) for r in _exposure_rows(exp_after, "by_kind")
                     if r.get("key") in ("etf", "fund"))
    if t == bench:
        checks.append(_check("fund_alternative", "Alternativa: fondo indice", None, "-", "ok",
                             f"{t} è proprio il fondo indice di riferimento del tuo profilo."))
    else:
        status = "ok" if ckind == "etf" or fund_share >= 0.5 else "warn"
        text = (f"L'alternativa più semplice è {bench}, un fondo indice ampio. ")
        if alt:
            a, b = alt[t], alt[bench]
            text += (f"Dal {alt['window']['start']} al {alt['window']['end']}, in {base}: {t} "
                     f"ha oscillato del {_pct(a['volatility'], 0)} l'anno con un calo peggiore "
                     f"di {_pct(a['max_drawdown'], 0)}; {bench} del {_pct(b['volatility'], 0)} "
                     f"con un calo peggiore di {_pct(b['max_drawdown'], 0)}. Rendimento annuo "
                     f"passato {_pct(a['cagr'])} contro {_pct(b['cagr'])}: il passato non si "
                     "ripete per forza. ")
            if ckind != "etf" and a["cagr"] > b["cagr"]:
                text += ("Scegliere oggi un titolo che è andato bene è facile con il senno di "
                         "poi; il fondo contiene anche i vincitori di domani. ")
        if status == "warn":
            text += (f"Nel tuo portafoglio i fondi peserebbero {_pct(fund_share, 0)}: un nucleo "
                     "in un fondo ampio riduce il peso di ogni scelta singola.")
        checks.append(_check("fund_alternative", "Alternativa: fondo indice",
                             alt[t]["volatility"] if alt else None,
                             _pct(alt[t]["volatility"]) if alt else "n/d", status, text.strip()))

    # Sizing.
    by_cap = max(cap * total - held, 0.0)
    by_risk = None
    atr_frac = NAN

    def atr_fraction() -> float:
        p = store.prices(t, offline=offline)
        a = indicators.atr(p["high"], p["low"], p["close"], ATR_DAYS).dropna()
        if a.empty:
            raise LookupError("storia troppo corta per l'ATR")
        return float(a.iloc[-1] / p["close"].iloc[-1])

    got = gaps.run("prezzi", atr_fraction)
    if got is not None and got > 0:
        atr_frac = got
        by_risk = max(RISK_BUDGET * total / (ATR_MULTIPLE * atr_frac) - held, 0.0)
    fixed, pct_fee = costs.per_side(ckind)
    available = max((cash - fixed) / (1.0 + pct_fee), 0.0)
    limits = {"richiesta": amount, "limite di peso": by_cap, "liquidità": available}
    if by_risk is not None:
        limits["limite di rischio"] = by_risk
    binding = min(limits, key=lambda k: (limits[k], k != "richiesta"))
    raw = limits[binding]
    suggested = amount if binding == "richiesta" else _round_down(raw)
    suggested = max(min(suggested, amount), 0.0)
    reason_text = {
        "richiesta": "L'importo richiesto rientra in tutti i limiti.",
        "limite di peso": (f"Vincola il limite di peso: {_pct(cap, 0)} di "
                           f"{_money(total, base)} è {_money(cap * total, base)}"
                           + (f", meno i {_money(held, base)} che hai già" if held > 0 else "")
                           + "."),
        "limite di rischio": _risk_reason(t, atr_frac, by_risk, held, total, base),
        "liquidità": (f"Vincola la liquidità: hai {_money(cash, base)} disponibili, commissioni "
                      "comprese."),
    }[binding]
    sizing = {"requested": amount, "suggested_amount": suggested, "by_cap": by_cap,
              "by_risk": by_risk, "by_cash": available, "binding": binding,
              "atr_fraction": atr_frac, "units": suggested / price_base if _ok(price_base)
              and price_base > 0 else None, "price_base": price_base,
              "fee_on_suggested": _fee(costs, ckind, suggested), "reason": reason_text}

    # Verdict: the strictest rule wins; reasons listed by weight.
    by_key = {c["key"]: c for c in checks}
    evita = [by_key[k]["text"] for k in ("red_flags", "position_cap", "concentration_sector",
                                         "fees") if by_key.get(k, {}).get("status") == "bad"]
    missing_weight = sum(float(rows[m]["weight"] or 0.0) for m in value["missing"]
                         if m in rows and rows[m]["weight"] is not None)
    incomplete = []
    if not _ok(price_base):
        incomplete.append(f"Manca il prezzo di {t} in {base}.")
    if d.get("category") == "company" and \
            ((d.get("pillars") or {}).get("qualita") or {}).get("score") is None and \
            vscore is None:
        incomplete.append("Mancano sia la salute dei conti sia la valutazione.")
    if missing_weight > 0.25:
        incomplete.append(f"{_pct(missing_weight, 0)} del portafoglio non ha prezzi aggiornati.")
    aspetta = []
    if by_key.get("earnings", {}).get("status") == "warn":
        aspetta.append(by_key["earnings"]["text"])
    if incomplete:
        aspetta.append("Dati troppo incompleti per giudicare: " + " ".join(incomplete))
    if suggested <= 0 and binding == "liquidità":
        aspetta.append("Non c'è liquidità disponibile: prima serve un versamento.")
    if evita:
        cls, lead = "evita", evita
    elif suggested <= 0 and binding in ("limite di peso", "limite di rischio"):
        cls, lead = "evita", [f"Hai già raggiunto il tuo limite per {t}: " + reason_text]
    elif aspetta:
        cls, lead = "aspetta", aspetta
    elif amount > suggested + 1e-9:
        cls, lead = "riduci", [f"Importo suggerito {_money(suggested, base)} invece di "
                               f"{_money(amount, base)}. " + reason_text]
    else:
        cls, lead = "procedi", ["Nessun controllo impedisce l'operazione all'importo richiesto."]
    secondary = [c["text"] for c in checks if c["status"] == "warn" and c["text"] not in lead]
    if cls in ("aspetta", "evita") and amount > suggested + 1e-9 and suggested > 0:
        secondary.insert(0, f"Anche in seguito, l'importo suggerito sarebbe "
                            f"{_money(suggested, base)}. " + reason_text)
    reasons = lead + secondary
    numbered = " ".join(f"{i}) {r}" for i, r in enumerate(reasons[:5], 1))
    if len(reasons) > 5:
        numbered += f" (altri {len(reasons) - 5} punti nei controlli.)"
    verdict_text = (f"Verdetto: {cls}. Motivi, dal più importante: {numbered} Questo esame "
                    "applica regole fisse ai tuoi limiti e ai dati passati: non prevede il "
                    f"prezzo. L'alternativa semplice resta {bench}.")
    flags = {"earnings": events.get("next_earnings") if events.get("earnings_within_14_days")
             else None,
             "red_flags": " ".join(severe or others[:2]) if (severe or others) else "",
             "expensive": vscore is not None and vscore <= 40, "trend_down": trend_down}
    questions = _questions(d, name, bench, suggested or amount, base, flags, weight_after,
                           sector_label, horizon)
    effect = {
        "window": window,
        "before": _snapshot(w_before, exp_before, cash_w_before, base, stats_before, total),
        "after": _snapshot(w_after, exp_after, cash_w_after, base, stats_after, total_after),
        "candidate_correlation": avg_corr, "correlations": corr_pairs,
        "new_money": new_money, "fee": fee,
    }
    pillars = d.get("pillars") or {}
    return to_jsonable({
        "ticker": t, "name": name, "kind": kind, "amount": amount, "currency": base,
        "checks": checks, "sizing": sizing, "effect": effect,
        "verdict": {"class": cls, "reasons": reasons, "text": verdict_text,
                    "rules": PRETRADE_VERDICTS},
        "questions": questions,
        "dossier": {"class": (d.get("verdict") or {}).get("class"),
                    "text": (d.get("verdict") or {}).get("text"),
                    "scores": {k: v.get("score") for k, v in pillars.items()}},
        "notes": value_notes + ["Le commissioni fisse del broker sono in dollari; qui sono "
                                f"trattate come {base}, una semplificazione di pochi centesimi."],
        "unavailable": gaps.items,
    })


# --------------------------------------------------------------------------- review


def _action(priority: int, key: str, title: str, reason: str, tickers: list[str],
            size: float = 0.0) -> dict:
    return {"priority": priority, "severity": _SEVERITY[priority], "key": key, "title": title,
            "reason": reason, "tickers": tickers, "_size": size}


def review(store: MarketStore, *, profile: InvestorProfile, holdings: Holdings,
           offline: bool = False) -> dict:
    """A check-up of the whole portfolio against the profile, with actions ordered by severity."""
    base = profile.base_currency.strip().upper()
    bench = normalise_ticker(profile.benchmark)
    gaps = _Gaps()
    value, value_notes = _portfolio_value(store, profile, holdings, offline)
    total, cash = float(value["total"]), float(value["cash"])
    rows = {r["ticker"]: r for r in value["positions"]}
    weights = dict(value["weights"])
    cash_w = cash / total if total > 0 else 0.0
    actions: list[dict] = []
    fine: list[str] = []
    diagnosis: dict[str, Any] = {}

    # Positions: weight against the cap and the dossier of each holding.
    positions: list[dict] = []
    fragile: dict[str, list[str]] = {}
    for t, r in rows.items():
        cap = _cap_for(r.get("kind"), profile)
        w = _f(r.get("weight"))
        d = gaps.run("dossier", lambda t=t: dossier(store, t, profile=profile, offline=offline))
        pillars = (d or {}).get("pillars") or {}
        trend = pillars.get("tendenza") or {}
        cls = ((d or {}).get("verdict") or {}).get("class")
        if cls == "fragile":
            fragile[t] = list(((d or {}).get("verdict") or {}).get("based_on") or [])
        positions.append({
            "ticker": t, "name": r.get("name"), "kind": r.get("kind"), "value": r.get("value"),
            "weight": w, "cap": cap, "over_cap": _ok(w) and w > cap + 1e-9,
            "health_grade": ((d or {}).get("health") or {}).get("grade"),
            "health_score": ((d or {}).get("health") or {}).get("score"),
            "valuation": (pillars.get("valutazione") or {}).get("reading"),
            "trend": trend.get("score"), "trend_summary": trend.get("summary"),
            "verdict": cls, "profit_pct": r.get("profit_pct"), "note": r.get("note") or "",
        })

    over = [p for p in positions if p["over_cap"]]
    for p in sorted(over, key=lambda p: -(p["weight"] / p["cap"])):
        far = p["weight"] > FAR_ABOVE_CAP * p["cap"]
        excess = (p["weight"] - p["cap"]) * total
        actions.append(_action(
            1 if far else 2, "position_cap", f"Riportare {p['ticker']} entro il tuo limite",
            f"{p['ticker']} pesa {_pct(p['weight'])} del portafoglio, oltre il limite di "
            f"{_pct(p['cap'], 0)} che hai scelto (circa {_money(excess, base)} in più). Puoi "
            "ridurla o, senza vendere, indirizzare i prossimi versamenti altrove.",
            [p["ticker"]], p["weight"] / p["cap"]))
    if not over and positions:
        fine.append("Nessuna posizione supera il limite di peso che hai scelto.")

    # Exposures.
    exp = gaps.run("esposizioni", lambda: portfolio.exposures(store, weights,
                                                              offline=offline)) \
        if weights else None
    diagnosis["exposures"] = exp
    sectors = _sectors(exp)
    if sectors and float(sectors[0]["weight"]) > SECTOR_LIMIT:
        s = sectors[0]
        actions.append(_action(
            2, "sector", f"Troppo peso nel settore {s['label']}",
            f"Il settore {s['label']} vale {_pct(s['weight'])} del portafoglio (fondi compresi, "
            f"guardando dentro), sopra la soglia di attenzione del {_pct(SECTOR_LIMIT, 0)}: un "
            "problema di quel settore colpirebbe gran parte dei tuoi soldi.",
            [p["ticker"] for p in positions if p["kind"] == "stock"], float(s["weight"])))
    elif sectors:
        fine.append(f"Nessun settore oltre il {_pct(SECTOR_LIMIT, 0)} (il più pesante è "
                    f"{sectors[0]['label']} con {_pct(sectors[0]['weight'])}).")
    currencies = _currencies(exp, cash_w, base)
    diagnosis["currencies"] = currencies
    foreign = {k: v for k, v in currencies.items() if k != base}
    if foreign:
        k = max(foreign, key=lambda c: foreign[c])
        if profile.risk_level == "prudente" and foreign[k] > CURRENCY_LIMIT_PRUDENT:
            actions.append(_action(
                2, "currency", f"Quasi tutto in {k}",
                f"{_pct(foreign[k])} del portafoglio è in {k}: per un profilo prudente che "
                f"spende in {base} il cambio aggiunge oscillazioni (la soglia è "
                f"{_pct(CURRENCY_LIMIT_PRUDENT, 0)}).",
                [t for t, r in rows.items() if r.get("price_currency") == k], foreign[k]))
        else:
            fine.append(f"Esposizione valutaria: la valuta estera più presente è {k} con "
                        f"{_pct(foreign[k])}.")

    # Number of positions and single stocks.
    by_kind = {r["key"]: float(r["weight"]) for r in _exposure_rows(exp, "by_kind")}
    stock_w = by_kind.get("stock", 0.0) + by_kind.get("crypto", 0.0)
    fund_w = by_kind.get("etf", 0.0) + by_kind.get("fund", 0.0)
    n_pos = len(positions)
    invested_w = sum(w for w in weights.values() if _ok(w))
    diagnosis["concentration"] = {
        "positions": n_pos, "largest": max(weights.values()) if weights else None,
        "effective_positions": (invested_w ** 2 / sum(w * w for w in weights.values()))
        if weights and sum(w * w for w in weights.values()) > 0 else None,
        "single_stocks_weight": stock_w, "funds_weight": fund_w}
    if n_pos < profile.min_positions and stock_w > fund_w and stock_w > 0:
        actions.append(_action(
            2, "few_positions", "Pochi titoli singoli reggono il portafoglio",
            f"Hai {n_pos} posizioni (il tuo minimo è {profile.min_positions}) e i titoli singoli "
            f"pesano {_pct(stock_w)} contro {_pct(fund_w)} dei fondi: il risultato dipende da "
            f"pochi nomi. Un fondo indice ampio come {bench} dà subito centinaia di aziende.",
            [p["ticker"] for p in positions if p["kind"] in ("stock", "crypto")], stock_w))
    elif n_pos:
        fine.append(f"Diversificazione: {n_pos} posizioni, fondi al {_pct(fund_w, 0)}.")

    # Equity share against the profile range.
    equity = sum(float(r["weight"]) for r in _exposure_rows(exp, "by_asset_class")
                 if r.get("key") in ("equity", "crypto"))
    lo, hi = profile.risk["equity_share"]
    diagnosis["equity_share"] = {"value": equity, "range": [lo, hi]}
    if exp is not None and equity > hi + 0.10:
        actions.append(_action(
            2, "equity_share", "Più azioni di quante ne preveda il tuo profilo",
            f"Azioni e cripto valgono {_pct(equity, 0)} del portafoglio; per un profilo "
            f"{profile.risk['label'].lower()} l'intervallo indicativo è {_pct(lo, 0)}-"
            f"{_pct(hi, 0)}. Il resto di solito sta in obbligazioni di qualità o liquidità.",
            [p["ticker"] for p in positions], equity))

    # Prices: volatility, drawdown, stress, clusters, comparison with the benchmark.
    series = _series_set(store, list(weights), base, offline, gaps)
    crypto = {k for k in series if _cost_kind((rows.get(k) or {}).get("kind")) == "crypto"}
    px = _common_frame(series, crypto)
    if px is not None:
        w_px = {k: v for k, v in weights.items() if k in px.columns}
        window = _window(px)
        stats = gaps.run("rischio_portafoglio", lambda: _mix_stats(px, w_px))
        if stats:
            dd, vol = _f(stats["max_drawdown"]), _f(stats["volatility"])
            tol = float(profile.max_drawdown_tolerance)
            diagnosis["risk"] = {"volatility": vol, "max_drawdown": dd, "tolerance": tol,
                                 "window": window}
            if _ok(dd) and abs(dd) > tol:
                actions.append(_action(
                    1, "drawdown", "Il portafoglio può cadere più di quanto sopporti",
                    f"Con i pesi di oggi, dal {window['start']} al {window['end']}, il calo "
                    f"peggiore sarebbe stato {_pct(dd)}: su {_money(total, base)} vuol dire "
                    f"circa {_money(abs(dd) * total, base)} in meno. Hai detto di sopportare "
                    f"fino a {_pct(-tol, 0)}. Più liquidità o obbligazioni riducono il calo.",
                    list(w_px), abs(dd) / tol))
            elif _ok(dd):
                fine.append(f"Calo massimo storico del portafoglio {_pct(dd)}, entro la tua "
                            f"tolleranza di {_pct(-tol, 0)}.")
        st = gaps.run("stress", lambda: portfolio.stress(px, w_px)) if w_px else None
        if st is not None and len(st):
            diagnosis["stress"] = [{"key": k, **row} for k, row in
                                   st.to_dict(orient="index").items()]
        rets = px.pct_change(fill_method=None).iloc[1:].iloc[-CORRELATION_ROWS:]
        if px.shape[1] >= 2:
            corr = rets.corr()
            clusters = portfolio.correlation_clusters(corr, CLUSTER_THRESHOLD)
            diagnosis["clusters"] = [{"tickers": c, "weight": sum(weights.get(x, 0.0)
                                                                   for x in c)}
                                     for c in clusters]
            diagnosis["correlation"] = {"assets": list(corr.columns),
                                        "matrix": corr.to_numpy().tolist()}
            for c in diagnosis["clusters"]:
                if c["weight"] > CLUSTER_SHARE:
                    actions.append(_action(
                        2, "cluster", "Posizioni che si muovono insieme",
                        f"{', '.join(c['tickers'])} hanno una correlazione di almeno "
                        f"{_num(CLUSTER_THRESHOLD, 1)} tra loro e insieme pesano "
                        f"{_pct(c['weight'])}: in pratica sono una scommessa sola.",
                        c["tickers"], c["weight"]))
        bench_s = gaps.run("benchmark", lambda: _base_series(store, bench, base, offline))
        if bench_s is not None and stats:
            eq = stats["equity"]
            b = bench_s.reindex(eq.index).ffill().dropna()
            if len(b) > MIN_COMMON_ROWS:
                e2 = eq.loc[b.index] / eq.loc[b.index[0]]
                b2 = b / b.iloc[0]
                comp = {"window": {"start": b.index[0].date().isoformat(),
                                   "end": b.index[-1].date().isoformat()},
                        "portfolio": {"cagr": metrics.cagr(e2),
                                      "volatility": metrics.ann_volatility(
                                          metrics.simple_returns(e2)),
                                      "max_drawdown": metrics.max_drawdown(e2)},
                        "benchmark": {"cagr": metrics.cagr(b2),
                                      "volatility": metrics.ann_volatility(
                                          metrics.simple_returns(b2)),
                                      "max_drawdown": metrics.max_drawdown(b2)}}
                p, q = comp["portfolio"], comp["benchmark"]
                comp["text"] = (
                    f"Dal {comp['window']['start']} al {comp['window']['end']}, in {base}, il mix "
                    f"di oggi avrebbe reso {_pct(p['cagr'])} l'anno con un calo peggiore di "
                    f"{_pct(p['max_drawdown'])}; {bench} {_pct(q['cagr'])} l'anno con un calo "
                    f"peggiore di {_pct(q['max_drawdown'])}. È il passato con i pesi di oggi, "
                    "scelti sapendo come è andata: non dice quale farà meglio.")
                diagnosis["benchmark_comparison"] = comp
    elif weights:
        gaps.add("rischio_portafoglio", "Storia comune dei prezzi troppo corta per misurare il "
                 "portafoglio.")

    # Yearly cost of the funds held.
    drag = 0.0
    for t, r in rows.items():
        if _cost_kind(r.get("kind")) == "etf" and _ok(r.get("weight")):
            fund = gaps.run("costi", lambda t=t: store.fund(t, offline=offline), default={}) or {}
            er = _f(fund.get("expense_ratio"))
            if _ok(er):
                drag += er * float(r["weight"])
    diagnosis["cost_drag"] = {"yearly": drag, "amount": drag * total,
                              "text": f"I fondi che possiedi costano in tutto circa "
                                      f"{_pct(drag, 2)} del portafoglio l'anno "
                                      f"({_money(drag * total, base)})."}

    # Fragile holdings, cash.
    for t, why in fragile.items():
        because = "; ".join(why) if why else "salute bassa o segnali gravi"
        actions.append(_action(
            1, "fragile", f"{t}: conti fragili",
            f"La scheda di {t} lo classifica «fragile» per regole fisse sui bilanci ({because}). "
            "Non dice che il prezzo scenderà: rileggi perché lo possiedi e se il suo peso è "
            "adatto a un rischio così.", [t], 1.0))
    if positions and not fragile:
        fine.append("Nessuna posizione ha conti classificati «fragili».")
    if cash_w > CASH_HIGH:
        actions.append(_action(
            3, "cash", "Molta liquidità ferma",
            f"La liquidità è {_pct(cash_w, 0)} del portafoglio ({_money(cash, base)}). Se è una "
            "scelta di prudenza va bene; altrimenti un piano di ingresso graduale in un fondo "
            "ampio, a rate mensili, evita di dover indovinare il momento.", [], cash_w))
    else:
        fine.append(f"Liquidità al {_pct(cash_w, 0)}: nella norma.")

    actions.sort(key=lambda a: (a["priority"], -a["_size"]))
    for a in actions:
        a.pop("_size", None)
    if actions:
        summary = (f"{len(actions)} punti da considerare, dal più importante. Sono regole fisse "
                   "applicate ai tuoi limiti e ai dati passati, non previsioni.")
    else:
        summary = ("Nessuna azione necessaria: il portafoglio rispetta i limiti del tuo profilo. "
                   "Continua con i versamenti programmati e ricontrolla tra qualche mese.")
    return to_jsonable({
        "currency": base, "value": value, "diagnosis": diagnosis, "positions": positions,
        "actions": actions, "fine": fine, "summary": summary,
        "notes": value_notes, "unavailable": gaps.items,
    })


# --------------------------------------------------------------------------- rebalancing


def _targets(store: MarketStore, profile: InvestorProfile, value: dict,
             targets: Mapping[str, float] | str, offline: bool, gaps: _Gaps
             ) -> tuple[dict[str, float], float, str, list[str]]:
    """Target weights (fractions of the total), the target cash, a label and notes."""
    total, cash = float(value["total"]), float(value["cash"])
    priced = [r["ticker"] for r in value["positions"] if r["priced"]]
    notes: list[str] = []
    if isinstance(targets, str):
        method = targets
        if method not in optimize.METHODS:
            raise ValueError(f"Metodo sconosciuto: {method!r} (ammessi: "
                             f"{', '.join(optimize.METHODS)}).")
        if not priced:
            raise ValueError("Nessuna posizione con prezzi: impossibile calcolare i pesi.")
        invest_share = 1.0 - cash / total if total > 0 else 0.0
        if method == "equal_weight":
            raw = {t: 1.0 / len(priced) for t in priced}
        else:
            series = _series_set(store, priced, profile.base_currency.strip().upper(), offline,
                                 gaps)
            frame = pd.concat(series, axis=1).dropna(how="any") if series else None
            if frame is None or frame.shape[1] != len(priced) or len(frame) < 30:
                raise ValueError("Storia comune dei prezzi insufficiente per l'ottimizzazione.")
            opt = optimize.optimise(frame, method, rf=profile.risk_free)
            raw = {k: float(v) for k, v in opt["weights"].items()}
            notes.extend(opt.get("notes") or [])
        label = optimize.METHODS[method]["label"]
        notes.append(f"Pesi «{label}» calcolati sulle posizioni con prezzo; la liquidità resta "
                     f"al livello di oggi ({_money(cash, value['currency'])}).")
        return {t: w * invest_share for t, w in raw.items()}, cash, label, notes
    clean: dict[str, float] = {}
    for k, v in dict(targets).items():
        w = _f(v)
        if not _ok(w) or w < 0:
            raise ValueError(f"Peso non valido per {k}: deve essere un numero zero o positivo.")
        t = normalise_ticker(str(k))
        clean[t] = clean.get(t, 0.0) + w
    if not clean:
        raise ValueError("Indica almeno un peso obiettivo.")
    s = sum(clean.values())
    if s <= 0:
        notes.append("Tutti i pesi obiettivo sono zero: il piano vende tutto e porta il "
                     "portafoglio in liquidità.")
    if s > 1.0 + 1e-9:
        clean = {k: v / s for k, v in clean.items()}
        notes.append("I pesi indicati superavano il 100%: sono stati riscalati.")
    for t in priced:
        if t not in clean:
            clean[t] = 0.0
            notes.append(f"{t} non è tra i pesi obiettivo: il piano lo porta a zero.")
    cash_target = max(1.0 - sum(clean.values()), 0.0) * total
    notes.append("I pesi obiettivo sono quote del totale (liquidità compresa); quello che "
                 "manca al 100% resta liquidità.")
    return clean, cash_target, "Pesi indicati", notes


def _price_base(store: MarketStore, t: str, base: str, rows: dict, offline: bool) -> float:
    r = rows.get(t)
    if r and r.get("priced") and _ok(r.get("price")) and _ok(r.get("fx_rate")):
        return float(r["price"]) * float(r["fx_rate"])
    price, when = latest_price(store, t, offline=offline)
    currency = store.currency(t, offline=offline)
    return price * fx_rate(store, currency, base, on=when, offline=offline)


def _skip_reason(amount: float, fee: float, base: str) -> str | None:
    if amount < NO_TRADE_MIN:
        return f"Importo sotto la soglia minima di {_money(NO_TRADE_MIN, base)}."
    if fee > NO_TRADE_FEE * amount:
        return (f"Commissione {_money(fee, base)}, cioè {_pct(fee / amount, 2)} dell'importo: "
                f"sopra lo {_pct(NO_TRADE_FEE, 1)} non conviene.")
    return None


def _months_to_close(value: dict, target_w: Mapping[str, float], cash_target: float,
                     monthly: float, base: str) -> dict:
    """How much new money (and how many monthly contributions) closes the gap without selling."""
    vals = {r["ticker"]: float(r["value"]) for r in value["positions"] if r["priced"]}
    tw = {k: v for k, v in target_w.items() if v > 0}
    zero = [k for k, v in target_w.items() if v <= 0 and vals.get(k, 0.0) > 0]
    s = sum(tw.values())
    if not tw or s <= 0:
        return {"possible": False, "months": None, "amount": None,
                "text": "Nessun peso obiettivo positivo: i versamenti non bastano."}
    q = {k: v / s for k, v in tw.items()}
    invested = sum(vals.values())
    needed_invested = max([vals.get(k, 0.0) / q[k] for k in q] + [invested])
    usable_cash = max(float(value["cash"]) - cash_target, 0.0)
    money = max(needed_invested - invested - usable_cash, 0.0)
    months = math.ceil(money / monthly) if monthly > 0 and money > 0 else (0 if money <= 0
                                                                           else None)
    text = (f"Senza vendere nulla (e senza tasse) servirebbero circa {_money(money, base)} di "
            "nuovi versamenti, tutti destinati alle posizioni sottopeso")
    if months is None:
        text += ": imposta un versamento mensile nel profilo per stimare i mesi."
    elif months == 0:
        text = "Bastano la liquidità attuale e i prossimi acquisti per avvicinarsi ai pesi " \
               "obiettivo, senza vendere."
    else:
        text += f": con {_money(monthly, base)} al mese circa {months} mesi."
    if zero:
        text += (" Le posizioni con peso obiettivo zero (" + ", ".join(zero) + ") scendono di "
                 "peso ma non si azzerano senza vendere.")
    return {"possible": True, "amount": money, "months": months, "zero_targets": zero,
            "text": text}


def rebalance_plan(store: MarketStore, *, profile: InvestorProfile, holdings: Holdings,
                   targets: Mapping[str, float] | str = "equal_weight",
                   offline: bool = False) -> dict:
    """The trades that bring the portfolio to ``targets``, with fees, estimated taxes and skips."""
    base = profile.base_currency.strip().upper()
    costs = profile.trading_costs()
    gaps = _Gaps()
    value, value_notes = _portfolio_value(store, profile, holdings, offline)
    total, cash = float(value["total"]), float(value["cash"])
    rows = {r["ticker"]: r for r in value["positions"]}
    avg = {p.ticker: p.avg_price for p in holdings.positions}
    target_w, cash_target, label, notes = _targets(store, profile, value, targets, offline, gaps)
    kinds = portfolio.cost_kinds(store, list(dict.fromkeys([*rows, *target_w])), offline=offline)
    current_w = {t: float(r["weight"] or 0.0) for t, r in rows.items() if r["priced"]}
    sells: list[dict] = []
    buys: list[dict] = []
    skipped: list[dict] = []
    for t in dict.fromkeys([*current_w, *target_w]):
        cur_val = float((rows.get(t) or {}).get("value") or 0.0) if t in current_w else 0.0
        diff = float(target_w.get(t, 0.0)) * total - cur_val
        if abs(diff) < 1e-9:
            continue
        try:
            price = _price_base(store, t, base, rows, offline)
        except DATA_ERRORS as exc:
            skipped.append({"ticker": t, "side": "buy" if diff > 0 else "sell",
                            "amount": abs(diff), "reason": f"Prezzo non disponibile: "
                                                          f"{_reason(exc)}"})
            continue
        side = "buy" if diff > 0 else "sell"
        amount = abs(diff)
        if side == "sell":
            units_held = float((rows.get(t) or {}).get("units") or 0.0)
            amount = min(amount, units_held * price)
        trade = {"ticker": t, "side": side, "amount": amount, "units": amount / price,
                 "price": price, "kind": kinds.get(t, "stock"),
                 "fee": _fee(costs, kinds.get(t, "stock"), amount), "tax": 0.0, "gain": 0.0}
        reason = _skip_reason(amount, trade["fee"], base)
        if reason:
            skipped.append({"ticker": t, "side": side, "amount": amount, "reason": reason})
            continue
        if side == "sell":
            rate = float((rows.get(t) or {}).get("fx_rate") or 1.0)
            gain = trade["units"] * (price - float(avg.get(t, 0.0)) * rate)
            trade["gain"] = gain
            trade["tax"] = max(gain, 0.0) * float(profile.tax_rate)
            sells.append(trade)
        else:
            buys.append(trade)

    # Buys are paid by the sales (net of fees and taxes) and by cash above the target cash.
    budget = cash - cash_target + sum(s["amount"] - s["fee"] - s["tax"] for s in sells)
    for _ in range(5):
        need = sum(b["amount"] + b["fee"] for b in buys)
        if need <= budget + 1e-9 or not buys:
            break
        fixed = sum(costs.per_side(b["kind"])[0] for b in buys)
        variable = sum(b["amount"] * (1.0 + costs.per_side(b["kind"])[1]) for b in buys)
        factor = max((budget - fixed) / variable, 0.0) if variable > 0 else 0.0
        kept = []
        for b in buys:
            amount = b["amount"] * factor
            fee = _fee(costs, b["kind"], amount)
            reason = _skip_reason(amount, fee, base)
            if reason:
                skipped.append({"ticker": b["ticker"], "side": "buy", "amount": amount,
                                "reason": reason + " (ridotto per restare nella liquidità)"})
                continue
            kept.append({**b, "amount": amount, "units": amount / b["price"], "fee": fee})
        buys = kept
    trades = sells + buys
    fees = sum(x["fee"] for x in trades)
    taxes = sum(x["tax"] for x in sells)
    sold = sum(x["amount"] for x in sells)
    bought = sum(x["amount"] for x in buys)
    cash_after = cash + sold - bought - fees - taxes
    after_vals = {t: float(r["value"]) for t, r in rows.items() if r["priced"]}
    for x in trades:
        sign = 1.0 if x["side"] == "buy" else -1.0
        after_vals[x["ticker"]] = after_vals.get(x["ticker"], 0.0) + sign * x["amount"]
    total_after = sum(after_vals.values()) + cash_after
    weights_after = {t: v / total_after for t, v in after_vals.items()} if total_after > 0 else {}
    with_contrib = _months_to_close(value, target_w, cash_target,
                                    float(profile.monthly_contribution), base)
    tax_note = (f"Tasse stimate al {_pct(profile.tax_rate, 0)} sulla plusvalenza della parte "
                "venduta, calcolata dal prezzo medio di carico convertito al cambio di oggi. È "
                "una stima: ignora l'effetto del cambio sulla plusvalenza e le minusvalenze "
                "passate che si possono compensare. Non è una consulenza fiscale.")
    text = (f"Piano verso «{label}»: {len(sells)} vendite per {_money(sold, base)} e "
            f"{len(buys)} acquisti per {_money(bought, base)}, commissioni "
            f"{_money(fees, base)}, tasse stimate {_money(taxes, base)}.")
    if skipped:
        text += (f" {len(skipped)} operazioni saltate perché troppo piccole o troppo care "
                 "rispetto alle commissioni.")
    if not trades:
        text = ("Nessuna operazione conviene ora: le differenze dai pesi obiettivo sono troppo "
                "piccole rispetto alle commissioni. " + with_contrib["text"])
    return to_jsonable({
        "currency": base, "method": label, "total": total,
        "current": current_w, "targets": target_w, "cash_target": cash_target,
        "trades": [{k: v for k, v in x.items() if k != "kind"} for x in trades],
        "skipped": skipped,
        "totals": {"sold": sold, "bought": bought, "fees": fees, "taxes": taxes,
                   "net": bought - sold, "cash_change": cash_after - cash},
        "cash_before": cash, "cash_after": cash_after, "weights_after": weights_after,
        "with_contributions": with_contrib, "text": text,
        "notes": value_notes + notes + [tax_note,
                                        f"Soglie per non operare: meno di "
                                        f"{_money(NO_TRADE_MIN, base)} o commissione oltre lo "
                                        f"{_pct(NO_TRADE_FEE, 1)} dell'importo."],
        "unavailable": gaps.items,
    })


def contribution_plan(store: MarketStore, *, profile: InvestorProfile, holdings: Holdings,
                      amount: float, targets: Mapping[str, float] | str = "equal_weight",
                      offline: bool = False) -> dict:
    """How to invest a new contribution of ``amount`` towards ``targets`` without selling."""
    if not _ok(amount) or float(amount) <= 0:
        raise ValueError("Il versamento deve essere un numero maggiore di zero.")
    amount = float(amount)
    base = profile.base_currency.strip().upper()
    costs = profile.trading_costs()
    gaps = _Gaps()
    value, value_notes = _portfolio_value(store, profile, holdings, offline)
    rows = {r["ticker"]: r for r in value["positions"]}
    target_w, cash_target, label, notes = _targets(store, profile, value, targets, offline, gaps)
    kinds = portfolio.cost_kinds(store, list(dict.fromkeys([*rows, *target_w])), offline=offline)
    vals = {t: float(r["value"]) for t, r in rows.items() if r["priced"]}
    tw = {k: v for k, v in target_w.items() if v > 0}
    s = sum(tw.values())
    q = {k: v / s for k, v in tw.items()} if s > 0 else {}
    invested_new = sum(vals.values()) + amount
    gaps_val = {k: max(q[k] * invested_new - vals.get(k, 0.0), 0.0) for k in q}
    candidates = {k: g for k, g in gaps_val.items() if g > 0}
    skipped: list[dict] = []
    buys: list[dict] = []
    prices: dict[str, float] = {}
    for k in list(candidates):
        try:
            prices[k] = _price_base(store, k, base, rows, offline)
        except DATA_ERRORS as exc:
            skipped.append({"ticker": k, "side": "buy", "amount": candidates.pop(k),
                            "reason": f"Prezzo non disponibile: {_reason(exc)}"})
    # Spread the money over the gaps; drop buys too small for their fee and spread again.
    while candidates:
        g = sum(candidates.values())
        alloc = {k: amount * v / g for k, v in candidates.items()} if g > amount else \
            dict(candidates)
        if g < amount:
            spare = amount - g
            for k in alloc:
                alloc[k] += spare * q[k] / sum(q[x] for x in alloc)
        # The fee comes out of each slice so that the whole contribution covers it.
        plan = []
        for k, a in alloc.items():
            fixed, pct = costs.per_side(kinds.get(k, "stock"))
            net = max((a - fixed) / (1.0 + pct), 0.0)
            plan.append((k, net, _fee(costs, kinds.get(k, "stock"), net)))
        bad = [(k, net, fee) for k, net, fee in plan if _skip_reason(net, fee, base)]
        if not bad:
            buys = [{"ticker": k, "side": "buy", "amount": net, "units": net / prices[k],
                     "price": prices[k], "fee": fee} for k, net, fee in plan if net > 0]
            break
        smallest = min(bad, key=lambda x: x[1])
        skipped.append({"ticker": smallest[0], "side": "buy", "amount": smallest[1],
                        "reason": _skip_reason(smallest[1], smallest[2], base)})
        candidates.pop(smallest[0])
    spent = sum(b["amount"] + b["fee"] for b in buys)
    left = amount - spent
    after = dict(vals)
    for b in buys:
        after[b["ticker"]] = after.get(b["ticker"], 0.0) + b["amount"]
    cash_after = float(value["cash"]) + left
    total_after = sum(after.values()) + cash_after

    def distance(v: Mapping[str, float], tot: float) -> float:
        if tot <= 0:
            return NAN
        keys = set(v) | set(target_w)
        return 0.5 * sum(abs(v.get(k, 0.0) / tot - target_w.get(k, 0.0)) for k in keys)

    before_d = distance(vals, float(value["total"]))
    after_d = distance(after, total_after)
    with_contrib = _months_to_close(value, target_w, cash_target,
                                    float(profile.monthly_contribution), base)
    if buys:
        text = (f"Versamento di {_money(amount, base)} verso «{label}»: " + "; ".join(
            f"{b['ticker']} {_money(b['amount'], base)}" for b in buys) +
            f". Commissioni {_money(sum(b['fee'] for b in buys), base)}. Distanza dai pesi "
            f"obiettivo da {_pct(before_d)} a {_pct(after_d)}, senza vendere e senza tasse.")
    else:
        fixed, pct = costs.per_side("stock")
        min_order = fixed / (NO_TRADE_FEE - pct) if pct < NO_TRADE_FEE else NAN
        text = (f"Con {_money(amount, base)} nessun acquisto supera le soglie minime" +
                (f": con la commissione fissa di {_money(fixed, base)} un ordine su un titolo "
                 f"singolo conviene da circa {_money(min_order, base)} in su"
                 if _ok(min_order) and fixed > 0 else "") +
                ". Conviene lasciare il versamento in liquidità e investire quando la somma "
                "accumulata basta, oppure usare un ETF, che non paga commissione fissa.")
    if left > 0.01 and buys:
        text += f" Restano in liquidità {_money(left, base)}."
    return to_jsonable({
        "currency": base, "method": label, "amount": amount, "targets": target_w,
        "trades": buys, "skipped": skipped, "left_in_cash": left, "cash_after": cash_after,
        "weights_after": {t: v / total_after for t, v in after.items()} if total_after > 0
        else {},
        "distance_before": before_d, "distance_after": after_d,
        "with_contributions": with_contrib, "text": text,
        "notes": value_notes + notes,
        "unavailable": gaps.items,
    })
