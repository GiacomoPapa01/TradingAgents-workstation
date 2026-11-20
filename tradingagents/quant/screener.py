"""Factor screener: measure many instruments on the same yardsticks and rank them.

``factor_table`` reads what is already on disk (it never downloads) and gives
one row per instrument with price, value, quality, growth, momentum, risk and
dividend factors. ``rank`` turns a table into percentiles, group scores and a
composite score; ``screen`` does both for a preset and returns JSON-safe data.

A ranking describes the past and the present. It does not forecast prices, and
it is meant to be read next to the plain alternative of a broad index fund.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from tradingagents.market import fundamentals as fund
from tradingagents.market.store import DataNotCached, MarketStore
from tradingagents.market.symbols import normalise_ticker
from tradingagents.quant import health, indicators, metrics, valuation
from tradingagents.quant.util import to_jsonable

NAN = float("nan")

MOMENTUM_LOOKBACK = 252
MOMENTUM_SKIP = 21
SIX_MONTHS = 126
THREE_MONTHS = 63
SMA_LENGTH = 200
YEAR_WINDOW = 252
DRAWDOWN_WINDOW = 756
# Shortest samples that still give a meaningful risk figure.
MIN_VOLATILITY_RETURNS = 120
MIN_DRAWDOWN_PRICES = 250
MIN_BETA_RETURNS = 40
BETA_STEP = 5
# A row whose factors cover less than this share of the weights is flagged.
LOW_COVERAGE = 0.3
# Prices older than this many days behind the newest one are reported as stale.
STALE_DAYS = 10

GROUPS = ("valore", "qualita", "crescita", "momentum", "rischio", "dividendi")
GROUP_LABELS = {
    "valore": "Valore", "qualita": "Qualità", "crescita": "Crescita", "momentum": "Momentum",
    "rischio": "Rischio", "dividendi": "Dividendi",
}
IDENTITY_COLUMNS = ("name", "kind", "sector", "country", "currency", "price", "price_date",
                    "market_cap")
KIND_LABELS = {"stock": "azioni", "etf": "ETF", "fund": "fondi", "crypto": "criptovalute",
               "index": "indici", "fx": "cambi", "future": "future"}
FILTER_KEYS = ("kinds", "sectors", "min", "max")


# --------------------------------------------------------------------------- factors


@dataclass(frozen=True)
class Factor:
    """One yardstick: what it is called, which group it belongs to and which way is better."""

    key: str
    label: str
    description: str
    group: str
    higher_is_better: bool
    fmt: str


def _factors(*items: Factor) -> dict[str, Factor]:
    return {f.key: f for f in items}


FACTORS: dict[str, Factor] = _factors(
    Factor("earnings_yield", "Rendimento degli utili",
           "Utile per azione diviso il prezzo (il rovescio del P/E): più è alto, meno si paga "
           "ogni euro di utile.", "valore", True, "pct"),
    Factor("fcf_yield", "Rendimento della cassa libera",
           "Cassa libera annua (quella che resta dopo gli investimenti) divisa per il valore di "
           "borsa dell'azienda.", "valore", True, "pct"),
    Factor("book_to_price", "Patrimonio / prezzo",
           "Patrimonio netto diviso il valore di borsa (il rovescio del prezzo/patrimonio): più "
           "è alto, più il prezzo è vicino al patrimonio contabile.", "valore", True, "ratio"),
    Factor("ev_ebitda", "EV/EBITDA",
           "Valore dell'azienda (borsa più debito netto) diviso il margine operativo lordo: più è "
           "basso, meno si paga per i suoi guadagni operativi.", "valore", False, "ratio"),
    Factor("roe", "Rendimento del patrimonio (ROE)",
           "Utile degli ultimi dodici mesi diviso il patrimonio netto medio.",
           "qualita", True, "pct"),
    Factor("roic", "Rendimento del capitale investito (ROIC)",
           "Utile operativo dopo le tasse diviso il capitale investito (patrimonio più debito "
           "meno cassa).", "qualita", True, "pct"),
    Factor("net_margin", "Margine netto",
           "Quanta parte dei ricavi resta come utile.", "qualita", True, "pct"),
    Factor("health_score", "Punteggio di salute",
           "Voto da 0 a 100 sui bilanci: liquidità, debito, redditività, qualità della cassa, "
           "stabilità e azionisti.", "qualita", True, "score"),
    Factor("piotroski", "Punteggio di Piotroski",
           "Da 0 a 9: quanti segnali di miglioramento dei conti sono presenti (riportato su 9 "
           "se qualche segnale non è calcolabile).", "qualita", True, "score"),
    Factor("debt_to_equity", "Debito / patrimonio",
           "Debito totale diviso il patrimonio netto: più è basso, meno l'azienda dipende dai "
           "prestiti.", "qualita", False, "ratio"),
    Factor("interest_coverage", "Copertura degli interessi",
           "Quante volte l'utile operativo copre gli interessi sul debito.",
           "qualita", True, "ratio"),
    Factor("fcf_conversion", "Cassa libera / utile",
           "Quanta cassa libera produce ogni euro di utile: sopra 1 gli utili sono ben "
           "sostenuti dalla cassa.", "qualita", True, "ratio"),
    Factor("revenue_cagr", "Crescita dei ricavi (annua)",
           "Crescita annua composta dei ricavi sugli esercizi disponibili.",
           "crescita", True, "pct"),
    Factor("eps_cagr", "Crescita dell'utile per azione (annua)",
           "Crescita annua composta dell'utile per azione sugli esercizi disponibili.",
           "crescita", True, "pct"),
    Factor("revenue_growth", "Crescita dei ricavi (ultimo anno)",
           "Variazione dei ricavi dell'ultimo esercizio rispetto al precedente.",
           "crescita", True, "pct"),
    Factor("mom_12_1", "Rendimento 12 mesi meno l'ultimo",
           "Variazione del prezzo da 252 a 21 giorni di borsa fa (l'ultimo mese è escluso perché "
           "tende a invertirsi).", "momentum", True, "pct"),
    Factor("mom_6m", "Rendimento a 6 mesi",
           "Variazione del prezzo negli ultimi 126 giorni di borsa.", "momentum", True, "pct"),
    Factor("mom_3m", "Rendimento a 3 mesi",
           "Variazione del prezzo negli ultimi 63 giorni di borsa.", "momentum", True, "pct"),
    Factor("above_sma200", "Sopra la media a 200 giorni",
           "Sì (1) se l'ultimo prezzo sta sopra la media degli ultimi 200 giorni, no (0) "
           "altrimenti.", "momentum", True, "flag"),
    Factor("from_high_52w", "Distanza dal massimo a 52 settimane",
           "Di quanto l'ultimo prezzo sta sotto il massimo degli ultimi 252 giorni (0 = sul "
           "massimo).", "momentum", True, "pct"),
    Factor("volatility", "Volatilità annua",
           "Ampiezza tipica delle oscillazioni giornaliere, riportata su un anno.",
           "rischio", False, "pct"),
    Factor("max_drawdown_3y", "Perdita massima a 3 anni",
           "Il calo peggiore dal massimo al minimo negli ultimi tre anni (meno profondo è "
           "meglio).", "rischio", True, "pct"),
    Factor("beta", "Beta",
           "Quanto si muove rispetto al mercato di riferimento: sotto 1 oscilla meno, sopra 1 "
           "oscilla di più.", "rischio", False, "ratio"),
    Factor("dividend_yield", "Rendimento da dividendo",
           "Dividendi annui divisi il prezzo.", "dividendi", True, "pct"),
    Factor("payout_ratio", "Quota di utile distribuita",
           "Quanta parte dell'utile va in dividendi: più è bassa, più il dividendo è "
           "sostenibile (solo per chi paga dividendi).", "dividendi", False, "pct"),
    Factor("dividend_years", "Anni di dividendo senza tagli",
           "Anni consecutivi, fino all'ultimo anno completo, in cui il dividendo non è stato "
           "ridotto in modo significativo.", "dividendi", True, "score"),
)
FACTOR_KEYS = tuple(FACTORS)
PRICE_FACTORS = ("mom_12_1", "mom_6m", "mom_3m", "above_sma200", "from_high_52w", "volatility",
                 "max_drawdown_3y", "beta")


def _preset(label: str, description: str, weights: dict[str, float],
            filters: dict | None = None) -> dict:
    return {"label": label, "description": description, "weights": weights,
            "filters": filters or {}}


PRESETS: dict[str, dict] = {
    "qualita_prezzo": _preset(
        "Qualità a un prezzo ragionevole",
        "Aziende solide e redditizie che non costano troppo, con un po' di peso al trend "
        "recente (qualità 50%, valore 30%, momentum 20%).",
        {"roic": 0.10, "roe": 0.06, "net_margin": 0.06, "health_score": 0.12, "piotroski": 0.08,
         "fcf_conversion": 0.04, "debt_to_equity": 0.02, "interest_coverage": 0.02,
         "earnings_yield": 0.10, "fcf_yield": 0.10, "book_to_price": 0.04, "ev_ebitda": 0.06,
         "mom_12_1": 0.10, "mom_6m": 0.04, "above_sma200": 0.06}),
    "dividendi": _preset(
        "Dividendi sostenibili",
        "Chi paga un buon dividendo, lo paga da anni senza tagliarlo, ne distribuisce una "
        "parte prudente degli utili e ha bilanci in salute.",
        {"dividend_yield": 0.35, "payout_ratio": 0.20, "dividend_years": 0.25,
         "health_score": 0.20}),
    "momentum": _preset(
        "Tendenza forte",
        "Strumenti il cui prezzo è salito di più negli ultimi mesi e sta sopra la media a 200 "
        "giorni. Una tendenza passata non garantisce che continui.",
        {"mom_12_1": 0.35, "mom_6m": 0.25, "mom_3m": 0.15, "above_sma200": 0.15,
         "from_high_52w": 0.10}),
    "difensivo": _preset(
        "Difensivo (oscillazioni contenute)",
        "Strumenti che oscillano poco, hanno subito cali meno profondi e si muovono meno del "
        "mercato, con bilanci in salute.",
        {"volatility": 0.35, "max_drawdown_3y": 0.25, "beta": 0.20, "health_score": 0.20}),
    "valore": _preset(
        "Valore (titoli che costano poco)",
        "Aziende che costano poco rispetto a utili, cassa e patrimonio, escludendo quelle con "
        "un punteggio di salute sotto 50 (spesso sono economiche per un buon motivo).",
        {"earnings_yield": 0.30, "fcf_yield": 0.30, "book_to_price": 0.20, "ev_ebitda": 0.20},
        {"min": {"health_score": 50}}),
}
DEFAULT_PRESET = "qualita_prezzo"


# --------------------------------------------------------------------------- small helpers


def _finite(x: Any) -> float:
    """``x`` as a float, nan when missing, not numeric or infinite."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return NAN
    return v if math.isfinite(v) else NAN


def _it(x: float, digits: int = 1) -> str:
    """A number the Italian way: dot for thousands, comma for decimals."""
    text = f"{x:,.{digits}f}"
    return text.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def _pct_text(x: float, digits: int = 0) -> str:
    return f"{_it(x * 100.0, digits)}%"


def _empty_table() -> pd.DataFrame:
    columns = [*IDENTITY_COLUMNS, *FACTOR_KEYS, "note"]
    return pd.DataFrame(columns=columns, index=pd.Index([], name="ticker", dtype=str))


# --------------------------------------------------------------------------- price factors


def _price_factors(adj: pd.Series, bench: pd.Series | None) -> dict[str, float]:
    """Momentum and risk factors from adjusted closes (dividends reinvested)."""
    out = dict.fromkeys(PRICE_FACTORS, NAN)
    adj = adj[adj > 0]
    if len(adj) < 2:
        return out
    recent = adj.tail(MOMENTUM_LOOKBACK + 8)
    out["mom_12_1"] = _finite(indicators.momentum(recent, MOMENTUM_LOOKBACK,
                                                  MOMENTUM_SKIP).iloc[-1])
    out["mom_6m"] = _finite(indicators.roc(recent, SIX_MONTHS).iloc[-1])
    out["mom_3m"] = _finite(indicators.roc(recent, THREE_MONTHS).iloc[-1])
    average = _finite(indicators.sma(recent, SMA_LENGTH).iloc[-1])
    if math.isfinite(average):
        out["above_sma200"] = 1.0 if float(recent.iloc[-1]) > average else 0.0
    high = _finite(indicators.rolling_high(recent, YEAR_WINDOW).iloc[-1])
    if math.isfinite(high) and high > 0:
        out["from_high_52w"] = float(recent.iloc[-1]) / high - 1.0

    year = metrics.simple_returns(adj.tail(YEAR_WINDOW + 1))
    if len(year) >= MIN_VOLATILITY_RETURNS:
        out["volatility"] = _finite(metrics.ann_volatility(year))
    window = adj.tail(DRAWDOWN_WINDOW)
    if len(window) >= MIN_DRAWDOWN_PRICES:
        out["max_drawdown_3y"] = _finite(metrics.max_drawdown(window))

    if bench is not None:
        # Returns are measured between dates both series trade, every fifth one: markets that
        # close at different hours (Milan, Frankfurt, New York) would otherwise look
        # unrelated day by day and show a beta that is too low.
        joined = pd.concat([adj.rename("asset"), bench.rename("bench")], axis=1,
                           join="inner").dropna().tail(DRAWDOWN_WINDOW + 1)
        weekly = joined.iloc[::-1].iloc[::BETA_STEP].iloc[::-1]
        returns = metrics.simple_returns(weekly)
        if len(returns) >= MIN_BETA_RETURNS:
            out["beta"] = _finite(metrics.beta_alpha(returns["asset"], returns["bench"])["beta"])
    return out


# --------------------------------------------------------------------------- dividend factors


def _trailing_dividend_yield(prices: pd.DataFrame) -> float:
    """Dividends of the last 365 days over the last close (both as the store serves them)."""
    if "dividend" not in prices or len(prices) < 200:
        return NAN
    div = pd.to_numeric(prices["dividend"], errors="coerce").fillna(0.0)
    last = prices.index[-1]
    paid = float(div[div.index > last - pd.Timedelta(days=365)].sum())
    close = float(prices["close"].iloc[-1])
    return paid / close if close > 0 else NAN


def _dividend_factors(prices: pd.DataFrame, kind: str, listed_yield: float) -> dict[str, float]:
    out = {"dividend_yield": NAN, "dividend_years": NAN}
    if kind not in ("stock", "etf", "fund"):
        return out
    out["dividend_yield"] = listed_yield if math.isfinite(listed_yield) else \
        _trailing_dividend_yield(prices)
    out["dividend_years"] = float(
        fund.dividend_streak(fund.dividend_history(prices))["years_without_cut"])
    return out


# --------------------------------------------------------------------------- fundamental factors


def _statement_fx(store: MarketStore, f: fund.Fundamentals, offline: bool,
                  notes: list[str]) -> float:
    """Statement-currency units per one unit of the price currency (nan when unknown)."""
    if not f.currency or not f.price_currency or f.currency == f.price_currency:
        return 1.0
    try:
        rate = float(store.fx(f.price_currency, f.currency, offline=offline).dropna().iloc[-1])
        if math.isfinite(rate) and rate > 0:
            return rate
    except Exception:  # noqa: BLE001 - any missing rate only disables the price comparisons
        pass
    notes.append(f"Cambio {f.price_currency}/{f.currency} non disponibile: multipli e rendimenti "
                 "di bilancio non calcolati.")
    return NAN


def _fundamental_factors(store: MarketStore, f: fund.Fundamentals, info: Mapping,
                         prices: pd.DataFrame, price: float, offline: bool,
                         notes: list[str]) -> dict[str, float]:
    """Value, quality, growth and company-level dividend factors of one company."""
    out = dict.fromkeys(("earnings_yield", "fcf_yield", "book_to_price", "ev_ebitda", "roe",
                         "roic", "net_margin", "health_score", "piotroski", "debt_to_equity",
                         "interest_coverage", "fcf_conversion", "revenue_cagr", "eps_cagr",
                         "revenue_growth", "payout_ratio", "dividend_yield"), NAN)
    fx = _statement_fx(store, f, offline, notes)
    cap = _finite(info.get("marketCap"))
    mult = valuation.multiples(f, price=price, market_cap=cap if cap > 0 else None, info=info,
                               fx_to_statement=fx)
    out["earnings_yield"] = _finite(mult.get("earnings_yield"))
    out["fcf_yield"] = _finite(mult.get("fcf_yield"))
    out["ev_ebitda"] = _finite(mult.get("ev_ebitda"))
    p_book = _finite(mult.get("p_book"))
    if p_book > 0:
        out["book_to_price"] = 1.0 / p_book
    out["dividend_yield"] = _finite(mult.get("dividend_yield"))

    ttm = fund.ratios(f, "ttm")
    r = ttm.iloc[-1] if len(ttm) else pd.Series(dtype=float)
    for key in ("roe", "roic", "net_margin"):
        out[key] = _finite(r.get(key, NAN))
    payout = _finite(r.get("payout_ratio", NAN))
    out["payout_ratio"] = payout if payout > 0 else NAN
    if not f.is_financial:
        # A bank's debt, interest and cash flow are its business, not a sign of strain.
        for key in ("debt_to_equity", "interest_coverage", "fcf_conversion"):
            out[key] = _finite(r.get(key, NAN))

    market_cap = _finite(mult.get("market_cap"))
    dividends = fund.dividend_history(prices)
    report = health.report(f, market_cap=market_cap if market_cap > 0 else None,
                           dividends=dividends)
    if report.score is not None:
        out["health_score"] = _finite(report.score)
    available = report.piotroski.get("available") or 0
    score = report.piotroski.get("score")
    if score is not None and available >= 5:
        out["piotroski"] = float(score) * 9.0 / float(available)

    g = fund.growth(f)
    out["revenue_cagr"] = _finite(g["revenue"]["cagr"])
    out["eps_cagr"] = _finite(g["eps_diluted"]["cagr"])
    out["revenue_growth"] = _finite(g["revenue"]["last_yoy"])
    return out


# --------------------------------------------------------------------------- the table


def _load_benchmark(store: MarketStore, benchmark: str | None, offline: bool) -> pd.Series | None:
    if not benchmark:
        return None
    try:
        prices = store.prices(normalise_ticker(benchmark), offline=offline)
        series = prices["adj_close"].where(prices["adj_close"] > 0).dropna()
        return series if len(series) else None
    except Exception:  # noqa: BLE001 - a benchmark that is not on disk only disables beta
        return None


def _row_for(store: MarketStore, ticker: str, prices: pd.DataFrame, bench: pd.Series | None,
             offline: bool) -> dict[str, Any]:
    notes: list[str] = []
    row: dict[str, Any] = {"ticker": ticker, "name": ticker, "kind": "", "sector": "",
                           "country": "", "currency": "", "price": NAN, "price_date": "",
                           "market_cap": NAN}
    row.update(dict.fromkeys(FACTOR_KEYS, NAN))
    info: dict = {}
    kind = ""
    try:
        try:
            raw_info = store.info(ticker, offline=offline)
            info = raw_info if isinstance(raw_info, dict) else {}
        except Exception:  # noqa: BLE001 - descriptive data only
            info = {}
        kind = store.kind(ticker, offline=offline)
        scale = store.price_scale(ticker, offline=offline)
        row.update(
            name=store.name(ticker, offline=offline), kind=kind,
            sector=str(info.get("sector") or ""), country=str(info.get("country") or ""),
            currency=store.currency(ticker, offline=offline),
            price=float(prices["close"].iloc[-1]) * scale,
            price_date=prices.index[-1].date().isoformat())
        cap = _finite(info.get("marketCap"))
        shares = _finite(info.get("sharesOutstanding"))
        row["market_cap"] = cap if cap > 0 else (
            row["price"] * shares if shares > 0 else NAN)
    except Exception as exc:  # noqa: BLE001 - recorded in the note, the table goes on
        notes.append(f"Dati anagrafici incompleti ({exc}).")

    adj = prices["adj_close"] if "adj_close" in prices else prices["close"]
    try:
        row.update(_price_factors(adj.dropna(), bench))
    except Exception as exc:  # noqa: BLE001
        notes.append(f"Fattori di prezzo non calcolati ({exc}).")

    listed_yield = NAN
    try:
        if kind == "stock":
            try:
                f = fund.load(store, ticker, offline=offline)
            except DataNotCached:
                f = None
                notes.append("Bilanci non presenti in archivio: fattori di bilancio non "
                             "calcolati.")
            if f is not None and not f.is_empty():
                values = _fundamental_factors(store, f, info, prices, float(row["price"]),
                                              offline, notes)
                listed_yield = values.pop("dividend_yield")
                row.update(values)
            elif f is not None:
                notes.append("Nessun bilancio disponibile: fattori di bilancio non calcolati.")
    except Exception as exc:  # noqa: BLE001
        notes.append(f"Fattori di bilancio non calcolati ({exc}).")
    try:
        row.update(_dividend_factors(prices, kind, listed_yield))
    except Exception as exc:  # noqa: BLE001
        notes.append(f"Fattori sui dividendi non calcolati ({exc}).")
    row["note"] = " ".join(notes)
    return row


def factor_table(store: MarketStore, tickers: Sequence[str], *, offline: bool = True,
                 progress: Callable[[int, int], None] | None = None,
                 benchmark: str | None = "SPY") -> tuple[pd.DataFrame, list[str]]:
    """One row per ticker that has prices on disk, and the tickers that have nothing.

    Columns: name, kind, sector, country, currency, price (in the major currency unit),
    price_date, market_cap, every factor of ``FACTORS`` and a ``note`` that explains what could
    not be computed. A ticker with prices but no statements (an ETF, a crypto) keeps its price
    and dividend factors and gets NaN for the rest. Nothing is downloaded when ``offline`` is
    true. ``benchmark`` is the ticker beta is measured against (skipped when not on disk).
    """
    if isinstance(tickers, str):
        tickers = [tickers]
    wanted: list[str] = []
    missing: list[str] = []
    for raw in tickers:
        try:
            ticker = normalise_ticker(raw)
        except ValueError:
            text = str(raw).strip()
            if text and text not in missing:
                missing.append(text)
            continue
        if ticker not in wanted:
            wanted.append(ticker)
    total = len(wanted) + len(missing)
    done = len(missing)
    bench = _load_benchmark(store, benchmark, offline)
    rows: list[dict[str, Any]] = []
    if progress is not None and done:
        progress(done, total)
    for ticker in wanted:
        try:
            prices = store.prices(ticker, offline=offline)
        except Exception:  # noqa: BLE001 - nothing cached, unknown symbol or unreadable file
            prices = None
        if prices is None or prices.empty:
            missing.append(ticker)
        else:
            rows.append(_row_for(store, ticker, prices, bench, offline))
        done += 1
        if progress is not None:
            progress(done, total)
    if not rows:
        table = _empty_table()
    else:
        table = pd.DataFrame(rows).set_index("ticker")
        table = table[[*IDENTITY_COLUMNS, *FACTOR_KEYS, "note"]]
        table = table.astype(dict.fromkeys((*FACTOR_KEYS, "price", "market_cap"), float))
    table.attrs["benchmark"] = benchmark if bench is not None else None
    return table, missing


# --------------------------------------------------------------------------- ranking


def _clean_weights(weights: Mapping[str, float] | None) -> dict[str, float]:
    """Validated factor weights (zero weights dropped); the default preset's when none given."""
    if weights is None:
        return dict(PRESETS[DEFAULT_PRESET]["weights"])
    clean: dict[str, float] = {}
    for key, value in weights.items():
        if key not in FACTORS:
            raise ValueError(f"Fattore sconosciuto: {key!r}. Fattori disponibili: "
                             f"{', '.join(FACTOR_KEYS)}.")
        weight = _finite(value)
        if not math.isfinite(weight) or weight < 0:
            raise ValueError(f"Il peso di {key!r} deve essere un numero maggiore o uguale a zero.")
        if weight > 0:
            clean[key] = weight
    if not clean:
        raise ValueError("Serve almeno un fattore con peso maggiore di zero.")
    return clean


def _text_set(values: Any) -> set[str]:
    if isinstance(values, str):
        values = [values]
    return {str(v).strip().lower() for v in values or [] if str(v).strip()}


def _apply_filters(table: pd.DataFrame, filters: Mapping | None) -> pd.DataFrame:
    if not filters:
        return table
    unknown = set(filters) - set(FILTER_KEYS)
    if unknown:
        raise ValueError(f"Filtro sconosciuto: {', '.join(sorted(map(str, unknown)))}. "
                         f"Filtri disponibili: {', '.join(FILTER_KEYS)}.")
    mask = pd.Series(True, index=table.index)
    kinds = _text_set(filters.get("kinds"))
    if kinds:
        mask &= table["kind"].astype(str).str.lower().isin(kinds)
    sectors = _text_set(filters.get("sectors"))
    if sectors:
        mask &= table["sector"].astype(str).str.lower().isin(sectors)
    for name, op in (("min", np.greater_equal), ("max", np.less_equal)):
        for column, limit in (filters.get(name) or {}).items():
            if column not in table.columns:
                raise ValueError(f"Filtro su una colonna che non esiste: {column!r}.")
            bound = _finite(limit)
            if not math.isfinite(bound):
                raise ValueError(f"Il limite del filtro su {column!r} deve essere un numero.")
            values = pd.to_numeric(table[column], errors="coerce")
            # A missing value cannot be shown to satisfy a limit, so the row is left out.
            mask &= pd.Series(op(values.to_numpy(dtype=float), bound), index=table.index)
    return table.loc[mask]


def rank(table: pd.DataFrame, *, weights: Mapping[str, float] | None = None,
         filters: Mapping | None = None) -> pd.DataFrame:
    """Percentiles, group scores and a composite score, best first.

    Filters are applied before ranking, so percentiles compare only the instruments that
    pass. ``<factor>_pct`` runs from 0 to 100 in the direction that is good (a low volatility
    scores high). ``score_<group>`` is the mean of the group's available percentiles; ``score``
    is the weighted mean of the available weighted factors and ``coverage`` the share of the
    weight that was available. Rows covering less than 30% are kept, flagged in ``note`` and
    listed after the others. Rows are sorted by ``score``, best first. Without ``weights`` the preset ``qualita_prezzo`` is used.
    """
    weight_map = _clean_weights(weights)
    df = _apply_filters(table, filters).copy()
    if "note" not in df:
        df["note"] = ""
    for key, factor in FACTORS.items():
        values = (pd.to_numeric(df[key], errors="coerce") if key in df
                  else pd.Series(NAN, index=df.index, dtype=float))
        values = values.where(np.isfinite(values))
        df[key] = values
        signed = values if factor.higher_is_better else -values
        df[f"{key}_pct"] = signed.rank(pct=True) * 100.0
    for group in GROUPS:
        columns = [f"{k}_pct" for k, f in FACTORS.items() if f.group == group]
        df[f"score_{group}"] = df[columns].mean(axis=1)

    keys = list(weight_map)
    w = np.array([weight_map[k] for k in keys], dtype=float)
    pct = df[[f"{k}_pct" for k in keys]].to_numpy(dtype=float) if keys else np.empty((len(df), 0))
    present = ~np.isnan(pct)
    available = (present * w).sum(axis=1)
    weighted = (np.nan_to_num(pct) * w).sum(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        score = np.where(available > 0, weighted / available, np.nan)
    df["score"] = score
    df["coverage"] = available / w.sum()

    notes = []
    for existing, coverage in zip(df["note"].tolist(), df["coverage"].tolist(), strict=True):
        text = str(existing or "")
        if coverage < LOW_COVERAGE:
            flag = (f"Dati insufficienti per questo criterio: il punteggio si basa solo sul "
                    f"{_pct_text(coverage)} dei pesi.")
            text = f"{text} {flag}".strip()
        notes.append(text)
    df["note"] = notes
    # Rows with too little data are kept but go after the others: a high score built on a
    # couple of factors must not look like the best choice.
    df = df.sort_values("score", ascending=False, na_position="last", kind="stable")
    return df.sort_values("coverage", key=lambda c: c < LOW_COVERAGE, kind="stable")


# --------------------------------------------------------------------------- screen


def _merge_filters(base: Mapping | None, extra: Mapping | None) -> dict:
    """``extra`` over ``base``: lists replace, the min/max limits merge column by column."""
    merged: dict = {k: (dict(v) if isinstance(v, Mapping) else v) for k, v in (base or {}).items()}
    for key, value in (extra or {}).items():
        if key in ("min", "max"):
            merged[key] = {**merged.get(key, {}), **dict(value or {})}
        else:
            merged[key] = value
    return merged


def _describe_filters(filters: Mapping) -> str:
    parts = []
    kinds = sorted(_text_set(filters.get("kinds")))
    if kinds:
        parts.append("solo " + ", ".join(KIND_LABELS.get(k, k) for k in kinds))
    sectors = sorted(_text_set(filters.get("sectors")))
    if sectors:
        parts.append("settori: " + ", ".join(sectors))
    for name, phrase in (("min", "almeno"), ("max", "al massimo")):
        for column, limit in (filters.get(name) or {}).items():
            factor = FACTORS.get(column)
            label = factor.label.lower() if factor else str(column)
            value = _finite(limit)
            text = _pct_text(value, 1) if factor and factor.fmt == "pct" else _it(value, 1)
            parts.append(f"{label} {phrase} {text}")
    return "; ".join(parts)


def _columns(weights: Mapping[str, float]) -> list[dict]:
    cols: list[dict] = [
        {"key": "score", "label": "Punteggio", "group": "punteggio", "fmt": "score",
         "higher_is_better": True},
        {"key": "coverage", "label": "Copertura dei dati", "group": "punteggio", "fmt": "pct",
         "higher_is_better": True},
    ]
    cols += [{"key": f"score_{g}", "label": f"Punteggio {GROUP_LABELS[g].lower()}",
              "group": "punteggio", "fmt": "score", "higher_is_better": True} for g in GROUPS]
    ordered = sorted(FACTOR_KEYS, key=lambda k: (k not in weights, -weights.get(k, 0.0)))
    cols += [{"key": k, "label": FACTORS[k].label, "group": FACTORS[k].group,
              "fmt": FACTORS[k].fmt, "higher_is_better": FACTORS[k].higher_is_better}
             for k in ordered]
    return cols


def _stale_note(table: pd.DataFrame) -> str | None:
    if table.empty or "price_date" not in table:
        return None
    dates = pd.to_datetime(table["price_date"], errors="coerce")
    if dates.isna().all():
        return None
    newest = dates.max()
    old = [t for t, d in dates.items() if pd.notna(d) and (newest - d).days > STALE_DAYS]
    if not old:
        return None
    return ("Prezzi non aggiornati rispetto agli altri (oltre dieci giorni di ritardo): "
            f"{', '.join(old)}. Aggiorna i dati prima di confrontarli.")


def screen(store: MarketStore, tickers: Sequence[str], *, preset: str | None = None,
           weights: Mapping[str, float] | None = None, filters: Mapping | None = None,
           top: int = 50, offline: bool = True) -> dict:
    """Rank the tickers on a preset (or on custom weights) and explain the result.

    Returns a JSON-safe dictionary: ``rows`` (best first, ticker first in each row), ``columns``
    (key, label, group, fmt, higher_is_better), ``missing`` (no data on disk), ``preset``,
    ``weights`` (the weights used, normalised), ``total`` (rows that passed the filters) and
    ``notes`` in Italian. Explicit ``weights`` replace the preset's; ``filters`` are added to
    the preset's.
    """
    config = None
    if preset is not None:
        config = PRESETS.get(preset)
        if config is None:
            raise ValueError(f"Preset sconosciuto: {preset!r}. Preset disponibili: "
                             f"{', '.join(PRESETS)}.")
    chosen = dict(weights) if weights else (config["weights"] if config else None)
    used = _clean_weights(chosen)
    total_weight = sum(used.values())
    used = {k: v / total_weight for k, v in used.items()}
    all_filters = _merge_filters(config["filters"] if config else None, filters)
    top = max(1, int(top))

    table, missing = factor_table(store, tickers, offline=offline)
    ranked = rank(table, weights=used, filters=all_filters)
    shown = ranked.head(top)

    notes = [
        "Una classifica descrive il passato e il presente di ogni strumento, non i rendimenti "
        "futuri: stare in cima non è una promessa di guadagno.",
    ]
    if config:
        notes.append(f"Criterio «{config['label']}»: {config['description']}")
    elif weights:
        notes.append("Criterio personalizzato: i pesi sono quelli scelti da te.")
    else:
        notes.append(f"Nessun criterio scelto: uso «{PRESETS[DEFAULT_PRESET]['label']}».")
    description = _describe_filters(all_filters)
    if description:
        notes.append(f"Filtri applicati: {description}.")
    notes.append("Le posizioni sono percentili dentro l'elenco che hai scelto (100 = il migliore, "
                 "0 = il peggiore): cambiando i titoli cambia anche la classifica.")
    if len(table) and len(ranked) < len(table):
        notes.append(f"Dopo i filtri restano {len(ranked)} strumenti su {len(table)} con dati.")
    if not len(table):
        notes.append("Nessuno strumento ha dati in archivio: scarica prima i prezzi.")
    elif not len(ranked):
        notes.append("Nessuno strumento supera i filtri: prova ad allargarli.")
    if len(ranked) > len(shown):
        notes.append(f"Sono mostrati i primi {len(shown)} su {len(ranked)}.")
    low = int((ranked["coverage"] < LOW_COVERAGE).sum()) if len(ranked) else 0
    if low:
        notes.append(f"{low} strumenti hanno meno del {_pct_text(LOW_COVERAGE)} dei dati richiesti "
                     "dal criterio (la copertura è la quota dei pesi calcolabile): il loro "
                     "punteggio è poco affidabile.")
    if len(ranked) and ranked["kind"].astype(str).isin(["etf", "fund", "crypto"]).any():
        notes.append("ETF e criptovalute non hanno bilanci: il loro punteggio usa solo i fattori "
                     "di prezzo e di dividendo, quindi non è confrontabile alla pari con quello "
                     "delle azioni.")
    if len(ranked) and ranked["beta"].isna().all() and "beta" in used:
        notes.append("Il beta non è stato calcolato (manca il mercato di riferimento in "
                     "archivio).")
    stale = _stale_note(table)
    if stale:
        notes.append(stale)
    if missing:
        notes.append(f"Senza dati in archivio (non scaricati): {', '.join(missing)}.")
    notes.append("Prima di scegliere confronta sempre con l'alternativa semplice: un fondo "
                 "indicizzato mondiale a basso costo. Nei test di questo progetto le scelte "
                 "attive non hanno battuto il semplice acquisto e mantenimento.")

    rows = shown.reset_index().to_dict("records")
    return to_jsonable({
        "preset": preset, "preset_label": config["label"] if config else None,
        "rows": rows, "columns": _columns(used), "missing": missing, "weights": used,
        "filters": all_filters, "total": len(ranked), "notes": notes,
    })
