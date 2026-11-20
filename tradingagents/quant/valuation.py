"""Valuation of a company: multiples, their own history, a simplified DCF and rules of thumb.

Everything here is an estimate built on explicit assumptions, never a forecast.
Per-share values are computed in the currency of the financial statements and
converted to the trading currency only to be compared with the price
(``fx_to_statement`` is the number of statement-currency units per one unit of
the price currency). Banks and insurers get no discounted-cash-flow model: free
cash flow is not meaningful for them, so they are read through multiples, their
own history and the justified price-to-book ratio.
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from tradingagents.dataflows.errors import NoMarketDataError
from tradingagents.market import fundamentals as fund
from tradingagents.market.fundamentals import Fundamentals
from tradingagents.market.store import DataNotCached
from tradingagents.quant.util import to_jsonable

if TYPE_CHECKING:
    from tradingagents.market.store import MarketStore

__all__ = [
    "ESTIMATE_LABEL",
    "MULTIPLE_KEYS",
    "MULTIPLE_LABELS",
    "DcfInputs",
    "multiples",
    "historical_multiples",
    "default_inputs",
    "dcf",
    "dcf_sensitivity",
    "reverse_dcf",
    "graham_number",
    "justified_pb",
    "scenarios",
    "analyse",
]

NAN = float("nan")
ESTIMATE_LABEL = "stima, non previsione"

# Defaults of the two-stage model. Growth comes from the company's own revenue history
# but never above 15% a year: faster growth does not last ten years.
_GROWTH_CAP = 0.15
_FALLBACK_GROWTH = 0.02
_TERMINAL_GROWTH = 0.02
_DISCOUNT_BOUNDS = (0.06, 0.12)
_DEFAULT_BETA = 1.0
# Scenario rules: growth moves by a third, the discount rate by one point.
_SCENARIO_GROWTH_SHIFT = 1.0 / 3.0
# With little or no base growth a third of it is nothing: move by at least one point.
_SCENARIO_MIN_GROWTH_SHIFT = 0.01
_SCENARIO_DISCOUNT_SHIFT = 0.01
_OPTIMISTIC_GROWTH_CAP = 0.20
_OPTIMISTIC_DISCOUNT_FLOOR = 0.06
# reverse_dcf looks for the growth between these bounds only.
_REVERSE_BOUNDS = (-0.5, 1.0)
# Grid of the sensitivity table, as offsets from the base growth and discount rate.
_GROWTH_OFFSETS = (-0.04, -0.02, 0.0, 0.02, 0.04)
_DISCOUNT_OFFSETS = (-0.02, -0.01, 0.0, 0.01, 0.02)
# Graham's rule of thumb: a fair price is sqrt(22.5 * EPS * book value per share), where
# 22.5 = 15 (maximum P/E) x 1.5 (maximum P/B).
_GRAHAM_MULTIPLIER = 22.5
# A percentile needs a history worth the name.
_MIN_HISTORY_YEARS = 3
# Above this share of the value in the terminal value the estimate is mostly an assumption.
_HIGH_TERMINAL_SHARE = 0.65
_NO_DCF_KINDS = {"etf": "un ETF", "fund": "un fondo", "crypto": "una criptovaluta",
                 "index": "un indice", "fx": "una valuta", "future": "un future"}

MULTIPLE_KEYS: tuple[str, ...] = ("pe_ttm", "pe_forward", "ev_ebitda", "ev_sales", "p_sales",
                                  "p_book", "p_fcf", "fcf_yield", "earnings_yield",
                                  "dividend_yield", "peg")

MULTIPLE_LABELS: dict[str, dict[str, str]] = {
    "pe_ttm": {"label": "P/E (prezzo su utili)",
               "text": "Quanti euro (o dollari) paghi per ogni euro di utile degli ultimi 12 mesi."},
    "pe_forward": {"label": "P/E atteso",
                   "text": "Come il P/E, ma sugli utili che gli analisti si aspettano per il "
                           "prossimo anno (dato di Yahoo, è un'opinione)."},
    "ev_ebitda": {"label": "EV/EBITDA",
                  "text": "Valore dell'intera azienda (azioni più debito netto) diviso il margine "
                          "operativo lordo. Tiene conto del debito."},
    "ev_sales": {"label": "EV/ricavi",
                 "text": "Valore dell'intera azienda diviso i ricavi annui."},
    "p_sales": {"label": "Prezzo/ricavi",
                "text": "Capitalizzazione di borsa divisa per i ricavi annui."},
    "p_book": {"label": "Prezzo/patrimonio (P/B)",
               "text": "Capitalizzazione di borsa divisa per il patrimonio netto contabile."},
    "p_fcf": {"label": "Prezzo/cassa libera",
              "text": "Capitalizzazione di borsa divisa per la cassa libera annua, cioè i soldi che "
                      "restano dopo gli investimenti."},
    "fcf_yield": {"label": "Rendimento della cassa libera",
                  "text": "Cassa libera annua divisa per la capitalizzazione: il rovescio del "
                          "prezzo/cassa libera."},
    "earnings_yield": {"label": "Rendimento degli utili",
                       "text": "Utile per azione diviso il prezzo: il rovescio del P/E."},
    "dividend_yield": {"label": "Rendimento da dividendo",
                       "text": "Dividendo annuo per azione diviso il prezzo."},
    "peg": {"label": "PEG",
            "text": "P/E diviso la crescita passata degli utili (in punti percentuali). Sotto 1 "
                    "si dice che la crescita costi poco, ma guarda al passato."},
}

_HISTORY_COLUMNS = ("pe", "ps", "pb", "p_fcf")
_HISTORY_LABELS = {"pe": "P/E", "ps": "prezzo/ricavi", "pb": "prezzo/patrimonio",
                   "p_fcf": "prezzo/cassa libera"}


# --------------------------------------------------------------------------- small helpers


def _f(x: Any) -> float:
    """A float, nan when the value is missing or not numeric."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return NAN
    return v if math.isfinite(v) else NAN


def _finite(x: Any) -> bool:
    return math.isfinite(_f(x))


def _pos(x: Any) -> bool:
    v = _f(x)
    return math.isfinite(v) and v > 0


def _first_pos(*values: Any) -> float:
    for v in values:
        if _pos(v):
            return float(v)
    return NAN


def _num(x: float, digits: int = 2) -> str:
    text = f"{x:,.{digits}f}"
    return text.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def _pct(x: float, digits: int = 1) -> str:
    return f"{_num(x * 100.0, digits)}%"


def _div(a: float, b: float) -> float:
    return a / b if math.isfinite(a) and math.isfinite(b) and b != 0 else NAN


_ELIDED = {"il": "l'", "Il": "L'", "del": "dell'", "al": "all'", "nel": "nell'"}


def _art(prep: str, text: str) -> str:
    """Italian article or preposition before a number: "il 65%" but "l'87%", "nell'80%"."""
    integer = text.lstrip("+").split(",")[0].replace(".", "")
    vowel = integer in ("1", "11") or integer.startswith("8")
    return f"{_ELIDED[prep]}{text}" if vowel else f"{prep} {text}"


# --------------------------------------------------------------------------- multiples


def _ttm_per_share(f: Fundamentals) -> dict[str, float]:
    """Trailing per-share figures with the same rules as ``fundamentals.per_share``."""
    avg = _first_pos(f.latest("shares_diluted"), f.latest("shares_outstanding"))
    end = _first_pos(f.latest("shares_outstanding"), f.latest("shares_diluted"))
    eps = f.latest("eps_diluted")
    if not math.isfinite(eps):
        common = f.latest("net_income_common")
        eps = _div(common if math.isfinite(common) else f.latest("net_income"), avg)
    equity = f.latest("equity")
    return {
        "eps": eps,
        "fcf_per_share": _div(f.latest("free_cash_flow"), avg),
        "book_per_share": _div(equity, end) if math.isfinite(equity) and equity > 0 else NAN,
        "revenue_per_share": _div(f.latest("revenue"), avg),
        "shares": end,
    }


def multiples(f: Fundamentals, *, price: float, market_cap: float | None = None,
              info: Mapping | None = None, fx_to_statement: float = 1.0) -> dict:
    """Price multiples and yields of one company.

    ``price`` and ``market_cap`` are in the trading currency;
    ``fx_to_statement`` converts them into the statement currency. A multiple
    that cannot be measured (negative earnings, missing data) is ``nan``.
    Besides the multiples the dictionary holds ``market_cap`` and
    ``enterprise_value`` in the statement currency.
    """
    info = info if isinstance(info, Mapping) else {}
    out: dict[str, float] = dict.fromkeys(MULTIPLE_KEYS, NAN)
    out["market_cap"] = NAN
    out["enterprise_value"] = NAN
    fx = float(fx_to_statement) if _pos(fx_to_statement) else NAN
    price_s = float(price) * fx if _pos(price) and math.isfinite(fx) else NAN

    shares = _first_pos(f.latest("shares_outstanding"), f.latest("shares_diluted"),
                        info.get("sharesOutstanding"))
    if _pos(market_cap) and math.isfinite(fx):
        mcap = float(market_cap) * fx
    elif math.isfinite(price_s) and math.isfinite(shares):
        mcap = price_s * shares
    else:
        mcap = NAN
    out["market_cap"] = mcap

    per_share = _ttm_per_share(f)
    eps = per_share["eps"]
    if math.isfinite(price_s) and math.isfinite(eps):
        out["earnings_yield"] = eps / price_s
        if eps > 0:
            out["pe_ttm"] = price_s / eps

    forward_pe = _f(info.get("forwardPE"))
    forward_eps = _f(info.get("forwardEps"))
    if math.isfinite(forward_pe) and forward_pe > 0:
        out["pe_forward"] = forward_pe
    elif _pos(forward_eps) and _pos(price):
        out["pe_forward"] = float(price) / forward_eps

    revenue, equity = f.latest("revenue"), f.latest("equity")
    fcf, ebitda = f.latest("free_cash_flow"), f.latest("ebitda")
    if math.isfinite(mcap):
        if revenue > 0:
            out["p_sales"] = mcap / revenue
        if equity > 0:
            out["p_book"] = mcap / equity
        # A bank's cash flow moves with deposits and loans: no free-cash multiples for it.
        if fcf > 0 and not f.is_financial:
            out["p_fcf"] = mcap / fcf
        if math.isfinite(fcf) and not f.is_financial:
            out["fcf_yield"] = fcf / mcap
        net_debt = f.latest("net_debt")
        if not f.is_financial and math.isfinite(net_debt):
            minority = f.latest("minority_interest")
            ev = mcap + net_debt + (minority if math.isfinite(minority) else 0.0)
            out["enterprise_value"] = ev
            if ebitda > 0:
                out["ev_ebitda"] = ev / ebitda
            if revenue > 0:
                out["ev_sales"] = ev / revenue

    rate = _f(info.get("dividendRate"))
    paid = f.latest("dividends_paid")
    if _pos(rate) and _pos(price):
        out["dividend_yield"] = rate / float(price)
    elif rate == 0:
        out["dividend_yield"] = 0.0
    elif math.isfinite(paid) and math.isfinite(mcap) and mcap > 0:
        out["dividend_yield"] = paid / mcap

    eps_growth = fund.growth(f)["eps_diluted"]["cagr"]
    if math.isfinite(out["pe_ttm"]) and math.isfinite(eps_growth) and eps_growth > 0:
        out["peg"] = out["pe_ttm"] / (eps_growth * 100.0)
    return out


def _close_on_or_before(close: pd.Series, when: pd.Timestamp) -> float:
    past = close.loc[:when]
    return float(past.iloc[-1]) if len(past) else NAN


def _ratio_or_nan(price: float, per_share_value: float) -> float:
    return price / per_share_value if math.isfinite(price) and per_share_value > 0 else NAN


def _percentile(history: np.ndarray, current: float) -> float:
    """Share (0 to 100) of the yearly values that are at or below the current one."""
    values = history[np.isfinite(history)]
    if len(values) < _MIN_HISTORY_YEARS or not math.isfinite(current):
        return NAN
    return float(np.mean(values <= current) * 100.0)


def historical_multiples(f: Fundamentals, prices: pd.DataFrame, *,
                         fx_to_statement: float = 1.0) -> dict:
    """Each multiple at the end of every fiscal year, against today's value.

    ``prices`` needs a ``close`` column in the trading currency. The yearly
    multiple divides the last close on or before the period end by that
    year's per-share figure; ``current`` uses the latest close with the
    trailing-twelve-month figures. ``percentile`` (0 to 100) is the share of
    the yearly values at or below the current one, ``nan`` with fewer than
    three years.
    """
    fx = float(fx_to_statement) if _pos(fx_to_statement) else NAN
    columns = ["price", *_HISTORY_COLUMNS]
    empty_stats = dict.fromkeys(_HISTORY_COLUMNS, NAN)
    close = pd.Series(dtype=float)
    if prices is not None and len(prices) and "close" in prices:
        close = pd.to_numeric(prices["close"], errors="coerce").dropna().sort_index()
        close = close[close > 0]
    rows: dict[pd.Timestamp, dict[str, float]] = {}
    if len(close) and not f.annual.empty:
        ps = fund.per_share(f)
        for period, figures in ps.iterrows():
            px = _close_on_or_before(close, pd.Timestamp(period))
            px_s = px * fx
            rows[pd.Timestamp(period)] = {
                "price": px,
                "pe": _ratio_or_nan(px_s, float(figures["eps"])),
                "ps": _ratio_or_nan(px_s, float(figures["revenue_per_share"])),
                "pb": _ratio_or_nan(px_s, float(figures["book_per_share"])),
                "p_fcf": NAN if f.is_financial else _ratio_or_nan(
                    px_s, float(figures["fcf_per_share"])),
            }
    table = pd.DataFrame.from_dict(rows, orient="index", columns=columns).astype(float)
    table.index = pd.DatetimeIndex(table.index, name="period")

    current = dict(empty_stats)
    price_date = None
    if len(close):
        last = float(close.iloc[-1])
        price_date = close.index[-1]
        now = _ttm_per_share(f)
        px_s = last * fx
        current = {"pe": _ratio_or_nan(px_s, now["eps"]),
                   "ps": _ratio_or_nan(px_s, now["revenue_per_share"]),
                   "pb": _ratio_or_nan(px_s, now["book_per_share"]),
                   "p_fcf": NAN if f.is_financial else _ratio_or_nan(
                       px_s, now["fcf_per_share"])}

    median, low, high, percentile = (dict(empty_stats) for _ in range(4))
    count = dict.fromkeys(_HISTORY_COLUMNS, 0)
    for col in _HISTORY_COLUMNS:
        values = table[col].to_numpy(dtype=float) if len(table) else np.array([])
        finite = values[np.isfinite(values)]
        count[col] = int(len(finite))
        if len(finite):
            median[col], low[col], high[col] = (float(np.median(finite)), float(finite.min()),
                                                float(finite.max()))
        percentile[col] = _percentile(values, current[col])
    return {"table": table, "current": current, "median": median, "low": low, "high": high,
            "percentile": percentile, "count": count, "price_date": price_date}


# --------------------------------------------------------------------------- DCF


@dataclass
class DcfInputs:
    """Assumptions of the two-stage model (all money in the statement currency)."""

    base_fcf: float
    growth_1: float
    growth_2: float
    terminal_growth: float
    discount_rate: float
    net_debt: float
    shares: float
    years_1: int = 5
    years_2: int = 5

    def to_dict(self) -> dict:
        return to_jsonable(dataclasses.asdict(self))


def default_inputs(f: Fundamentals, info: Mapping | None = None, *, risk_free: float = 0.03,
                   equity_premium: float = 0.05) -> DcfInputs:
    """Neutral assumptions read from the company's own history.

    Base cash flow is the mean of the last three fiscal years (the trailing
    year when fewer exist); growth is the historical revenue growth limited to
    0-15% a year, halved for the second stage; the terminal growth is 2%; the
    discount rate is ``risk_free + beta * equity_premium`` kept between 6% and
    12%. ``net_debt`` is net financial debt plus minority interests.
    """
    info = info if isinstance(info, Mapping) else {}
    fcf_years = f.annual["free_cash_flow"].dropna() if "free_cash_flow" in f.annual else \
        pd.Series(dtype=float)
    if len(fcf_years) >= 3:
        base_fcf = float(fcf_years.iloc[-3:].mean())
    else:
        base_fcf = f.latest("free_cash_flow")
        if not math.isfinite(base_fcf) and len(fcf_years):
            base_fcf = float(fcf_years.mean())

    cagr = fund.growth(f)["revenue"]["cagr"]
    growth_1 = min(max(cagr, 0.0), _GROWTH_CAP) if math.isfinite(cagr) else _FALLBACK_GROWTH

    beta = _f(info.get("beta"))
    beta = beta if math.isfinite(beta) else _DEFAULT_BETA
    low, high = _DISCOUNT_BOUNDS
    discount = min(max(risk_free + beta * equity_premium, low), high)

    net_debt = f.latest("net_debt")
    net_debt = net_debt if math.isfinite(net_debt) else 0.0
    # Consolidated cash flow includes the part owned by minority holders of subsidiaries:
    # their equity is a claim ahead of the ordinary shareholders, like debt.
    minority = f.latest("minority_interest")
    if math.isfinite(minority) and minority > 0:
        net_debt += minority
    shares = _first_pos(f.latest("shares_outstanding"), f.latest("shares_diluted"),
                        info.get("sharesOutstanding"))
    return DcfInputs(base_fcf=base_fcf, growth_1=growth_1, growth_2=growth_1 / 2.0,
                     terminal_growth=_TERMINAL_GROWTH, discount_rate=discount,
                     net_debt=net_debt, shares=shares)


def _validate(inputs: DcfInputs) -> None:
    for name in ("growth_1", "growth_2", "terminal_growth", "discount_rate", "net_debt"):
        if not _finite(getattr(inputs, name)):
            raise ValueError(f"Il dato '{name}' del modello DCF non è un numero valido.")
    if not _pos(inputs.shares):
        raise ValueError("Il numero di azioni deve essere positivo.")
    if inputs.discount_rate <= inputs.terminal_growth:
        raise ValueError("Il tasso di sconto deve essere maggiore della crescita finale: "
                         "altrimenti il valore finale non ha senso (diventerebbe infinito).")
    if int(inputs.years_1) < 1 or int(inputs.years_2) < 0:
        raise ValueError("Gli anni della prima fase devono essere almeno 1 e quelli della "
                         "seconda non possono essere negativi.")


def _cash_flows(inputs: DcfInputs) -> np.ndarray:
    n1, n2 = int(inputs.years_1), int(inputs.years_2)
    rates = np.concatenate([np.full(n1, inputs.growth_1), np.full(n2, inputs.growth_2)])
    return inputs.base_fcf * np.cumprod(1.0 + rates)


def _value_per_share(inputs: DcfInputs) -> float:
    fcf = _cash_flows(inputs)
    years = np.arange(1, len(fcf) + 1)
    factors = (1.0 + inputs.discount_rate) ** -years
    terminal = fcf[-1] * (1.0 + inputs.terminal_growth) / (inputs.discount_rate
                                                           - inputs.terminal_growth)
    enterprise = float(np.sum(fcf * factors) + terminal * factors[-1])
    return (enterprise - inputs.net_debt) / inputs.shares


def _dcf_applicable(inputs: DcfInputs) -> bool:
    return _pos(inputs.base_fcf)


def dcf(inputs: DcfInputs) -> dict:
    """Two-stage discounted cash flow of the firm, per share.

    Years ``1..years_1`` grow at ``growth_1``, the next ``years_2`` at
    ``growth_2``, then a Gordon terminal value grows at ``terminal_growth``.
    Equity value is enterprise value minus net debt. A base cash flow that is
    not positive gives a result flagged ``applicable: False`` with every
    number ``nan`` (a DCF on negative cash flow is meaningless); invalid
    assumptions raise ``ValueError``.
    """
    _validate(inputs)
    empty_table = pd.DataFrame({"year": pd.Series(dtype=int), "fcf": pd.Series(dtype=float),
                                "discount_factor": pd.Series(dtype=float),
                                "pv": pd.Series(dtype=float)})
    if not _dcf_applicable(inputs):
        return {"applicable": False, "disclaimer": ESTIMATE_LABEL,
                "note": "Non applicabile: il flusso di cassa libero di partenza non è positivo, "
                        "quindi scontare i flussi futuri non avrebbe senso.",
                "value_per_share": NAN, "equity_value": NAN, "enterprise_value": NAN,
                "pv_explicit": NAN, "pv_terminal": NAN, "terminal_value": NAN,
                "terminal_share": NAN, "table": empty_table}
    fcf = _cash_flows(inputs)
    years = np.arange(1, len(fcf) + 1)
    factors = (1.0 + inputs.discount_rate) ** -years
    pv = fcf * factors
    terminal = float(fcf[-1] * (1.0 + inputs.terminal_growth)
                     / (inputs.discount_rate - inputs.terminal_growth))
    pv_terminal = terminal * float(factors[-1])
    pv_explicit = float(pv.sum())
    enterprise = pv_explicit + pv_terminal
    equity = enterprise - inputs.net_debt
    table = pd.DataFrame({"year": years, "fcf": fcf, "discount_factor": factors, "pv": pv})
    return {"applicable": True, "disclaimer": ESTIMATE_LABEL, "note": "",
            "value_per_share": equity / inputs.shares, "equity_value": equity,
            "enterprise_value": enterprise, "pv_explicit": pv_explicit,
            "pv_terminal": pv_terminal, "terminal_value": terminal,
            "terminal_share": pv_terminal / enterprise if enterprise > 0 else NAN,
            "table": table}


def _second_stage_ratio(inputs: DcfInputs) -> float:
    return inputs.growth_2 / inputs.growth_1 if abs(inputs.growth_1) > 1e-12 else 0.5


def dcf_sensitivity(inputs: DcfInputs, *, growths: Sequence[float] | None = None,
                    discounts: Sequence[float] | None = None) -> pd.DataFrame:
    """Value per share for a grid of first-stage growth (rows) and discount rate (columns).

    The second-stage growth keeps its ratio to the first (one half by
    default). Cells where the discount rate does not exceed the terminal
    growth are ``nan``.
    """
    _validate(inputs)
    g_list = [round(inputs.growth_1 + d, 6) for d in _GROWTH_OFFSETS] if growths is None \
        else [float(g) for g in growths]
    r_list = [round(inputs.discount_rate + d, 6) for d in _DISCOUNT_OFFSETS] \
        if discounts is None else [float(r) for r in discounts]
    ratio = _second_stage_ratio(inputs)
    grid = np.full((len(g_list), len(r_list)), np.nan)
    if _dcf_applicable(inputs):
        for i, g in enumerate(g_list):
            for j, r in enumerate(r_list):
                if r > inputs.terminal_growth:
                    grid[i, j] = _value_per_share(
                        dataclasses.replace(inputs, growth_1=g, growth_2=g * ratio,
                                            discount_rate=r))
    return pd.DataFrame(grid, index=pd.Index(g_list, name="growth_1"),
                        columns=pd.Index(r_list, name="discount_rate"))


def reverse_dcf(price: float, inputs: DcfInputs) -> float:
    """First-stage growth that makes the DCF value per share equal ``price``.

    ``price`` is per share in the currency of ``inputs``. The second stage is
    fixed at half the first. ``nan`` when no growth between -50% and +100%
    reproduces the price, or when the base cash flow is not positive.
    """
    _validate(inputs)
    if not _pos(price) or not _dcf_applicable(inputs):
        return NAN

    def gap(g: float) -> float:
        return _value_per_share(dataclasses.replace(inputs, growth_1=g, growth_2=g / 2.0)) \
            - float(price)

    lo, hi = _REVERSE_BOUNDS
    f_lo, f_hi = gap(lo), gap(hi)
    if f_lo > 0 or f_hi < 0:
        return NAN
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if gap(mid) < 0:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-10:
            break
    return (lo + hi) / 2.0


def graham_number(eps: float, book_per_share: float) -> float:
    """Graham's fair price ``sqrt(22.5 * EPS * book value per share)``, nan if either is not positive."""
    if not _pos(eps) or not _pos(book_per_share):
        return NAN
    return math.sqrt(_GRAHAM_MULTIPLIER * float(eps) * float(book_per_share))


def justified_pb(roe: float, growth: float, discount: float) -> float:
    """Price-to-book that a company earning ``roe`` and growing at ``growth`` deserves.

    ``(roe - growth) / (discount - growth)``; nan when the discount rate does
    not exceed the growth or the result would be negative.
    """
    if not (_finite(roe) and _finite(growth) and _finite(discount)) or discount <= growth:
        return NAN
    value = (roe - growth) / (discount - growth)
    return value if value > 0 else NAN


# --------------------------------------------------------------------------- scenarios


def _to_price_currency(value_statement: float, fx: float) -> float:
    return value_statement / fx if _pos(fx) and math.isfinite(value_statement) else NAN


def _scenario_inputs(base: DcfInputs) -> dict[str, DcfInputs]:
    g, r = base.growth_1, base.discount_rate
    shift = max(abs(g) * _SCENARIO_GROWTH_SHIFT, _SCENARIO_MIN_GROWTH_SHIFT)
    cautious_g = g - shift
    bright_g = max(g, min(g + shift, _OPTIMISTIC_GROWTH_CAP))
    bright_r = min(r, max(r - _SCENARIO_DISCOUNT_SHIFT, _OPTIMISTIC_DISCOUNT_FLOOR))
    return {
        "prudente": dataclasses.replace(base, growth_1=cautious_g, growth_2=cautious_g / 2.0,
                                        discount_rate=r + _SCENARIO_DISCOUNT_SHIFT),
        "base": base,
        "ottimista": dataclasses.replace(base, growth_1=bright_g, growth_2=bright_g / 2.0,
                                         discount_rate=bright_r),
    }


_SCENARIO_LABELS = {
    "prudente": "Prudente: crescita ridotta di un terzo (di almeno un punto) e tasso di sconto "
                "più alto di un punto.",
    "base": "Base: ipotesi neutre ricavate dalla storia dell'azienda.",
    "ottimista": "Ottimista: crescita maggiore di un terzo (di almeno un punto, al massimo "
                 "20%) e tasso di sconto più basso di un punto (non sotto il 6%).",
}


def scenarios(f: Fundamentals, info: Mapping | None, price: float, *,
              fx_to_statement: float = 1.0, base: DcfInputs | None = None) -> dict:
    """Three DCF valuations: ``prudente``, ``base`` and ``ottimista``.

    Each entry holds ``inputs``, ``value_per_share`` (in the trading
    currency), ``value_per_share_statement`` (statement currency) and
    ``margin_of_safety`` = value / price - 1 (positive when the price is below
    the estimate). ``base`` replaces the default assumptions.
    """
    base = base if base is not None else default_inputs(f, info)
    out: dict[str, dict] = {}
    for name, inputs in _scenario_inputs(base).items():
        result = dcf(inputs)
        value_statement = result["value_per_share"]
        value = _to_price_currency(value_statement, fx_to_statement)
        out[name] = {
            "label": _SCENARIO_LABELS[name], "applicable": result["applicable"],
            "inputs": inputs.to_dict(), "value_per_share": value,
            "value_per_share_statement": value_statement,
            "margin_of_safety": value / float(price) - 1.0 if _pos(price) and
            math.isfinite(value) else NAN,
            "terminal_share": result["terminal_share"], "disclaimer": ESTIMATE_LABEL,
        }
    return out


# --------------------------------------------------------------------------- analyse


def _apply_overrides(inputs: DcfInputs, overrides: Mapping | None) -> DcfInputs:
    if not overrides:
        return inputs
    valid = {fld.name for fld in dataclasses.fields(DcfInputs)}
    unknown = sorted(set(overrides) - valid)
    if unknown:
        raise ValueError("Ipotesi sconosciute: " + ", ".join(unknown) + ". Quelle ammesse sono: "
                         + ", ".join(sorted(valid)) + ".")
    values = dict(overrides)
    for key in ("years_1", "years_2"):
        if key in values:
            values[key] = int(values[key])
    return dataclasses.replace(inputs, **values)


def _statement_fx(store: MarketStore, f: Fundamentals, offline: bool) -> tuple[float, str]:
    """Statement-currency units per one unit of the price currency, with a note on failure."""
    if not f.currency or not f.price_currency or f.currency == f.price_currency:
        return 1.0, ""
    try:
        rate = store.fx(f.price_currency, f.currency, offline=offline).dropna()
        value = float(rate.iloc[-1])
        if not _pos(value):
            raise ValueError("cambio non valido")
        return value, (f"I bilanci sono in {f.currency} e il prezzo in {f.price_currency}: i "
                       f"valori per azione sono convertiti al cambio più recente "
                       f"({_num(value, 4)} {f.currency} per 1 {f.price_currency}).")
    except (DataNotCached, NoMarketDataError, ValueError, IndexError, KeyError):
        return NAN, (f"I bilanci sono in {f.currency} e il prezzo in {f.price_currency}, ma il "
                     "cambio non è disponibile: i confronti con il prezzo (multipli, margine di "
                     "sicurezza, crescita implicita) sono saltati.")


def _not_applicable(ticker: str, f: Fundamentals | None, kind: str, notes: list[str],
                    price: float, currency: str) -> dict:
    out = {
        "applicable": False, "ticker": ticker, "name": f.name if f else ticker, "kind": kind,
        "as_of": f.as_of() if f else None, "price": price, "currency": currency,
        "statement_currency": f.currency if f else currency, "notes": notes,
        "multiples": {}, "history": None, "dcf": {"applicable": False, "note": notes[0]},
        "implied_growth": {"applicable": False, "growth_1": NAN, "text": notes[0]},
        "scenarios": {}, "graham": {"applicable": False, "note": notes[0]},
        "disclaimer": ESTIMATE_LABEL,
    }
    return to_jsonable(out)


def _mean_roe(f: Fundamentals) -> float:
    annual = fund.ratios(f, "annual")["roe"].dropna()
    if len(annual):
        return float(annual.iloc[-3:].mean())
    ttm = fund.ratios(f, "ttm")["roe"].dropna()
    return float(ttm.iloc[-1]) if len(ttm) else NAN


def _history_readings(history: dict) -> dict[str, str]:
    readings: dict[str, str] = {}
    for col in _HISTORY_COLUMNS:
        cur, med = history["current"][col], history["median"][col]
        pct = history["percentile"][col]
        if not math.isfinite(cur):
            continue
        name = _HISTORY_LABELS[col]
        if math.isfinite(pct) and math.isfinite(med):
            where = ("più alto della" if cur > med else "più basso della" if cur < med
                     else "uguale alla")
            readings[col] = (f"Il {name} di oggi ({_num(cur, 1)}) è {where} mediana degli "
                             f"ultimi anni ({_num(med, 1)}); è stato pari o inferiore "
                             f"{_art('nel', _num(pct, 0) + '%')} degli anni passati.")
        else:
            readings[col] = (f"Il {name} di oggi è {_num(cur, 1)}; gli anni di storia sono "
                             "troppo pochi per un confronto affidabile.")
    return readings


def _dcf_notes(result: dict, implied: float, base: DcfInputs) -> list[str]:
    notes = [
        "DCF (flussi di cassa scontati): somma i flussi di cassa liberi che l'azienda potrebbe "
        "produrre, riportati a oggi con un tasso di sconto. È molto sensibile alle ipotesi: "
        "bastano pochi punti di crescita o di tasso in più o in meno per cambiare molto il "
        "risultato. La tabella di sensibilità mostra proprio questo.",
    ]
    share = result["terminal_share"]
    if math.isfinite(share) and share >= _HIGH_TERMINAL_SHARE:
        notes.append(f"{_art('Il', _pct(share, 0))} del valore stimato sta nel valore finale "
                     "(dopo gli anni previsti): vuol dire che la stima dipende soprattutto da "
                     "come si ipotizza il futuro lontano, non dai conti di oggi.")
    elif math.isfinite(share):
        notes.append(f"{_art('Il', _pct(share, 0))} del valore stimato sta nel valore finale "
                     "(dopo gli anni previsti): il resto viene dai flussi dei primi anni.")
    if math.isfinite(implied):
        notes.append(f"Crescita implicita: per giustificare il prezzo di oggi la cassa libera "
                     f"dovrebbe crescere di circa {_art('il', _pct(implied))} l'anno per "
                     f"{base.years_1} anni (e della metà nei {base.years_2} successivi). "
                     f"Confrontala con la crescita usata nel caso base "
                     f"({_pct(base.growth_1)}): più è alta la richiesta, più il prezzo "
                     "scommette su un futuro brillante.")
    else:
        notes.append("Crescita implicita: nessuna crescita tra -50% e +100% annuo riproduce il "
                     "prezzo attuale con queste ipotesi, quindi il prezzo è lontano da ciò "
                     "che i conti giustificano.")
    notes.append("Scenari: prudente, base e ottimista cambiano crescita e tasso di sconto. Il "
                 "margine di sicurezza è lo scarto tra il valore stimato e il prezzo: se è "
                 "positivo il prezzo è sotto la stima, se è negativo è sopra.")
    return notes


def analyse(store: MarketStore, ticker: str, *, overrides: Mapping | None = None,
            offline: bool = False) -> dict:
    """Complete valuation of one ticker as a JSON-safe dictionary.

    Keys: ``applicable`` (a value per share could be estimated), ``notes``
    (how to read each block, in Italian), ``price``, ``currency``,
    ``multiples``, ``history``, ``dcf`` (``inputs``, ``result``,
    ``sensitivity``), ``implied_growth``, ``scenarios``, ``graham`` and, for
    banks and insurers, ``justified_pb`` instead of the DCF. ``overrides``
    replaces fields of the default :class:`DcfInputs`. Every value per share is
    an estimate, not a forecast.
    """
    f = fund.load(store, ticker, offline=offline)
    info = store.info(ticker, offline=offline)
    kind = store.kind(ticker, offline=offline)
    symbol = f.ticker or str(ticker).strip().upper()

    if f.is_empty():
        what = _NO_DCF_KINDS.get(kind, "questo strumento")
        note = (f"Valutazione non applicabile: {symbol} è {what} e non ha bilanci "
                "(utili, cassa, patrimonio) su cui basare multipli o uno sconto dei flussi. "
                "Per questi strumenti contano costi, composizione, rischio e andamento.")
        try:
            last = float(store.prices(ticker, offline=offline)["close"].iloc[-1])
            last *= store.price_scale(ticker, offline=offline)
        except (DataNotCached, NoMarketDataError, KeyError, IndexError):
            last = NAN
        return _not_applicable(symbol, f, kind, [note], last, f.price_currency)

    prices = store.prices(ticker, offline=offline).copy()
    scale = store.price_scale(ticker, offline=offline)
    prices["close"] = prices["close"] * scale
    price = float(prices["close"].iloc[-1])
    price_date = prices.index[-1]
    fx, fx_note = _statement_fx(store, f, offline)

    notes: list[str] = [
        f"Ogni valore per azione di questa analisi è una {ESTIMATE_LABEL}: dipende da ipotesi "
        "che il mercato può smentire. Serve a capire cosa si sta comprando, non a predire il "
        "prezzo."]
    if fx_note:
        notes.append(fx_note)
    if f.as_of() and (price_date - pd.Timestamp(f.as_of())).days > 548:
        notes.append(f"Gli ultimi bilanci disponibili sono del {f.as_of()}: i conti potrebbero "
                     "essere superati.")

    mult = multiples(f, price=price, info=info, fx_to_statement=fx,
                     market_cap=_f(info.get("marketCap")) if _pos(info.get("marketCap"))
                     else None)
    history = historical_multiples(f, prices, fx_to_statement=fx)
    readings = _history_readings(history)
    notes.append("Multipli: mettono il prezzo in rapporto a utili, ricavi, patrimonio e cassa "
                 "dell'azienda. Un multiplo basso non significa «a buon mercato» da solo: va "
                 "confrontato con la storia della stessa azienda e con aziende simili. Il "
                 "P/E atteso e il rendimento da dividendo arrivano da Yahoo.")
    notes.append("Storia dei multipli: confronta il multiplo di oggi con quelli calcolati a fine "
                 "di ogni anno fiscale passato. La posizione (percentile) dice in quanti anni "
                 "il multiplo è stato pari o inferiore a quello attuale; servono almeno tre "
                 "anni di storia. Un'azienda può essere stata sempre cara o sempre economica.")

    eps_now = _ttm_per_share(f)
    graham_stmt = graham_number(eps_now["eps"], eps_now["book_per_share"])
    graham_value = _to_price_currency(graham_stmt, fx)
    graham = {
        "applicable": math.isfinite(graham_stmt), "eps": eps_now["eps"],
        "book_per_share": eps_now["book_per_share"], "statement_currency": f.currency,
        "value_per_share": graham_value, "value_per_share_statement": graham_stmt,
        "margin_of_safety": graham_value / price - 1.0 if math.isfinite(graham_value) else NAN,
        "disclaimer": ESTIMATE_LABEL,
        "note": ("Numero di Graham: regola pratica per aziende stabili e con patrimonio "
                 "reale, vale come stima grossolana del prezzo massimo ragionevole. Funziona "
                 "male per aziende leggere di patrimonio (software, marchi) e non è "
                 "applicabile con utili o patrimonio negativi."),
    }
    notes.append(graham["note"])

    out: dict[str, Any] = {
        "ticker": symbol, "name": f.name, "kind": kind, "sector": f.sector,
        "industry": f.industry, "is_financial": f.is_financial, "as_of": f.as_of(),
        "price": price, "price_date": price_date, "currency": f.price_currency,
        "statement_currency": f.currency, "fx_to_statement": fx,
        "multiples": mult, "multiple_labels": MULTIPLE_LABELS,
        "history": {**history, "readings": readings}, "graham": graham,
        "disclaimer": ESTIMATE_LABEL,
    }

    base = _apply_overrides(default_inputs(f, info), overrides)
    if f.is_financial:
        out.update(_financial_block(f, price, fx, base, notes))
    else:
        out.update(_industrial_block(f, price, fx, base, notes))
    out["notes"] = notes
    return to_jsonable(out)


def _industrial_block(f: Fundamentals, price: float, fx: float, base: DcfInputs,
                      notes: list[str]) -> dict:
    cagr = fund.growth(f)["revenue"]["cagr"]
    reason = ""
    if not _pos(base.shares):
        reason = "il numero di azioni non è disponibile"
    elif not _pos(base.base_fcf):
        reason = "il flusso di cassa libero di partenza non è positivo"
    if reason:
        message = (f"DCF non applicabile: {reason}, quindi scontare i flussi futuri non "
                   "avrebbe senso. Restano utili i multipli e la loro storia.")
        notes.append(message)
        return {"applicable": False,
                "dcf": {"applicable": False, "note": message, "inputs": base.to_dict(),
                        "result": None, "sensitivity": None, "disclaimer": ESTIMATE_LABEL},
                "implied_growth": {"applicable": False, "growth_1": NAN, "text": message},
                "scenarios": {}}
    if not math.isfinite(cagr):
        notes.append("La storia dei ricavi è troppo corta: la crescita del caso base è "
                     f"un valore prudente fisso ({_pct(_FALLBACK_GROWTH)}).")
    if f.is_reit:
        notes.append("Per le società immobiliari quotate (REIT) il flusso di cassa libero "
                     "sottostima la cassa che possono distribuire, perché conta come "
                     "investimento anche l'acquisto di nuovi immobili: il DCF va preso con "
                     "molta cautela.")
    minority = f.latest("minority_interest")
    if math.isfinite(minority) and minority > 0:
        notes.append("Il debito netto del DCF comprende anche il patrimonio delle quote di "
                     f"terzi ({_num(minority / 1e6, 0)} milioni di {f.currency}): i flussi di "
                     "cassa sono quelli del gruppo intero, ma una parte delle controllate "
                     "appartiene ad altri soci e non spetta agli azionisti di questa società.")
    result = dcf(base)
    value = _to_price_currency(result["value_per_share"], fx)
    result["value_per_share_price_currency"] = value
    if result["value_per_share"] <= 0:
        notes.append("Con queste ipotesi il valore stimato per azione è negativo: la cassa "
                     "libera degli ultimi anni, anche fatta crescere, vale meno del debito netto. "
                     "Non vuol dire che l'azione valga zero, ma che il DCF sulla cassa libera "
                     "storica non descrive questa azienda (capita a chi investe molto, come "
                     "utility e infrastrutture): conviene guardare multipli e salute dei conti.")
    sens = dcf_sensitivity(base)
    if _pos(fx):
        sens = sens / fx
    implied = reverse_dcf(price * fx, base) if _pos(fx) else NAN
    notes.extend(_dcf_notes(result, implied, base))
    if not _pos(fx):
        implied_text = "Non calcolabile: manca il cambio tra la valuta del prezzo e quella dei bilanci."
    elif math.isfinite(implied):
        implied_text = (f"Il prezzo di oggi equivale a una crescita della cassa libera di circa "
                        f"{_art('il', _pct(implied))} l'anno per {base.years_1} anni, poi la "
                        f"metà per {base.years_2} anni (crescita usata nel caso base: "
                        f"{_pct(base.growth_1)}).")
    else:
        implied_text = ("Nessuna crescita tra -50% e +100% annuo riproduce il prezzo con le "
                        "ipotesi di sconto e di crescita finale usate.")
    return {
        "applicable": True,
        "dcf": {"applicable": True, "note": "", "inputs": base.to_dict(), "result": result,
                "sensitivity": sens, "price_currency": f.price_currency,
                "statement_currency": f.currency, "disclaimer": ESTIMATE_LABEL,
                "sensitivity_note": "Valore per azione nella valuta del prezzo (stima, non "
                                    "previsione): le righe variano la crescita, le colonne il "
                                    "tasso di sconto."},
        "implied_growth": {"applicable": True, "growth_1": implied,
                           "growth_2": implied / 2.0 if math.isfinite(implied) else NAN,
                           "historical_growth_1": base.growth_1, "text": implied_text,
                           "disclaimer": ESTIMATE_LABEL},
        "scenarios": scenarios(f, None, price, fx_to_statement=fx, base=base),
    }


def _financial_block(f: Fundamentals, price: float, fx: float, base: DcfInputs,
                     notes: list[str]) -> dict:
    message = ("DCF non applicabile: per banche e assicurazioni il flusso di cassa libero non "
               "ha un significato chiaro (i soldi dei clienti sono il loro «materiale»). Si "
               "guardano multipli, storia dei multipli e prezzo/patrimonio giustificato.")
    notes.append(message)
    roe = _mean_roe(f)
    growth = base.terminal_growth
    discount = base.discount_rate
    jpb = justified_pb(roe, growth, discount)
    book = _ttm_per_share(f)["book_per_share"]
    current_pb = _div(price * fx, book)
    value_stmt = jpb * book if math.isfinite(jpb) and math.isfinite(book) else NAN
    value = _to_price_currency(value_stmt, fx)
    notes.append("Prezzo/patrimonio giustificato: un'azienda che rende il ROE sul patrimonio, e "
                 "cresce piano, «merita» un prezzo pari al patrimonio per (ROE - crescita) / "
                 "(tasso di sconto - crescita). Il ROE è la media degli ultimi tre esercizi. È "
                 "una stima, non una previsione: cambia molto con il ROE ipotizzato.")
    block = {
        "applicable": math.isfinite(jpb), "roe": roe, "growth": growth,
        "discount_rate": discount, "justified_pb": jpb, "current_pb": current_pb,
        "book_per_share": book, "statement_currency": f.currency,
        "value_per_share": value, "value_per_share_statement": value_stmt,
        "margin_of_safety": value / price - 1.0 if math.isfinite(value) and price > 0 else NAN,
        "disclaimer": ESTIMATE_LABEL,
    }
    return {
        "applicable": block["applicable"],
        "dcf": {"applicable": False, "note": message, "inputs": None, "result": None,
                "sensitivity": None, "disclaimer": ESTIMATE_LABEL},
        "implied_growth": {"applicable": False, "growth_1": NAN, "text": message},
        "scenarios": {}, "justified_pb": block,
    }
