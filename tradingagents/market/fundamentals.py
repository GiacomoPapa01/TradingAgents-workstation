"""Yahoo statements turned into tidy tables with canonical line items.

Yahoo labels the same line item differently from one company to another and
reports some cash outflows as negative numbers. This module maps the raw rows
onto a fixed set of canonical keys (``LINE_ITEMS``), stores outflows marked
``absolute`` as positive magnitudes, derives the few items Yahoo sometimes
omits, and builds trailing-twelve-month values, ratios, growth and per-share
tables on top. Nothing here downloads on its own: :func:`load` reads through
the :class:`~tradingagents.market.store.MarketStore`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from tradingagents.market.store import DataNotCached, Statements
from tradingagents.quant.util import to_jsonable

if TYPE_CHECKING:
    from tradingagents.market.store import MarketStore

__all__ = [
    "LineItem",
    "LINE_ITEMS",
    "RATIO_LABELS",
    "Fundamentals",
    "build",
    "load",
    "ratios",
    "growth",
    "per_share",
    "dividend_history",
    "dividend_streak",
]


@dataclass(frozen=True)
class LineItem:
    """One canonical line item and the Yahoo rows it is read from."""

    key: str
    label: str
    statement: str
    aliases: tuple[str, ...]
    kind: str
    absolute: bool = False


def _items(*items: LineItem) -> dict[str, LineItem]:
    return {item.key: item for item in items}


LINE_ITEMS: dict[str, LineItem] = _items(
    # income statement
    LineItem("revenue", "Ricavi", "income", ("Total Revenue", "Operating Revenue"), "flow"),
    LineItem("cost_of_revenue", "Costo del venduto", "income",
             ("Cost Of Revenue", "Reconciled Cost Of Revenue"), "flow"),
    LineItem("gross_profit", "Utile lordo", "income", ("Gross Profit",), "flow"),
    LineItem("operating_income", "Risultato operativo", "income",
             ("Operating Income", "Total Operating Income As Reported"), "flow"),
    LineItem("ebit", "EBIT (utile prima di interessi e imposte)", "income", ("EBIT",), "flow"),
    LineItem("ebitda", "EBITDA (margine operativo lordo)", "income", ("EBITDA",), "flow"),
    LineItem("pretax_income", "Utile prima delle imposte", "income", ("Pretax Income",), "flow"),
    LineItem("tax_provision", "Imposte sul reddito", "income", ("Tax Provision",), "flow"),
    LineItem("net_income", "Utile netto", "income",
             ("Net Income", "Net Income Common Stockholders",
              "Net Income From Continuing Operation Net Minority Interest",
              "Net Income Including Noncontrolling Interests"), "flow"),
    # What is left for ordinary shareholders after preference and hybrid-capital coupons:
    # the numerator of earnings per share.
    LineItem("net_income_common", "Utile netto per gli azionisti ordinari", "income",
             ("Net Income Common Stockholders", "Diluted NI Availto Com Stockholders"), "flow"),
    LineItem("interest_expense", "Interessi passivi", "income",
             ("Interest Expense", "Interest Expense Non Operating"), "flow", absolute=True),
    LineItem("interest_income", "Interessi attivi", "income",
             ("Interest Income", "Interest Income Non Operating"), "flow"),
    LineItem("rd_expense", "Ricerca e sviluppo", "income", ("Research And Development",), "flow"),
    LineItem("sga", "Spese generali, amministrative e commerciali", "income",
             ("Selling General And Administration", "General And Administrative Expense"), "flow"),
    LineItem("depreciation", "Ammortamenti", "income",
             ("Reconciled Depreciation", "Depreciation And Amortization In Income Statement",
              "Depreciation Amortization Depletion Income Statement",
              "Depreciation Income Statement"), "flow"),
    LineItem("eps_diluted", "Utile per azione diluito", "income", ("Diluted EPS", "Basic EPS"),
             "per_share"),
    LineItem("shares_diluted", "Numero medio di azioni (diluito)", "income",
             ("Diluted Average Shares", "Basic Average Shares"), "count"),
    # balance sheet
    LineItem("total_assets", "Totale attivo", "balance", ("Total Assets",), "stock"),
    LineItem("current_assets", "Attività correnti", "balance", ("Current Assets",), "stock"),
    LineItem("cash", "Cassa e disponibilità liquide", "balance",
             ("Cash And Cash Equivalents", "Cash Cash Equivalents And Federal Funds Sold",
              "Cash Financial"), "stock"),
    LineItem("cash_and_investments", "Cassa e investimenti a breve", "balance",
             ("Cash Cash Equivalents And Short Term Investments",), "stock"),
    LineItem("receivables", "Crediti commerciali", "balance",
             ("Receivables", "Accounts Receivable"), "stock"),
    LineItem("inventory", "Magazzino", "balance", ("Inventory",), "stock"),
    LineItem("net_ppe", "Immobilizzazioni materiali nette", "balance", ("Net PPE",), "stock"),
    LineItem("goodwill_intangibles", "Avviamento e attività immateriali", "balance",
             ("Goodwill And Other Intangible Assets", "Goodwill"), "stock"),
    LineItem("total_liabilities", "Totale passività", "balance",
             ("Total Liabilities Net Minority Interest",), "stock"),
    LineItem("current_liabilities", "Passività correnti", "balance", ("Current Liabilities",),
             "stock"),
    LineItem("total_debt", "Debito finanziario totale", "balance", ("Total Debt",), "stock"),
    LineItem("long_term_debt", "Debito a lungo termine", "balance",
             ("Long Term Debt And Capital Lease Obligation", "Long Term Debt"), "stock"),
    LineItem("current_debt", "Debito a breve termine", "balance",
             ("Current Debt And Capital Lease Obligation", "Current Debt"), "stock"),
    LineItem("equity", "Patrimonio netto", "balance",
             ("Stockholders Equity", "Common Stock Equity",
              "Total Equity Gross Minority Interest"), "stock"),
    LineItem("retained_earnings", "Utili non distribuiti", "balance", ("Retained Earnings",),
             "stock"),
    LineItem("working_capital", "Capitale circolante netto", "balance", ("Working Capital",),
             "stock"),
    LineItem("shares_outstanding", "Azioni in circolazione", "balance",
             ("Ordinary Shares Number", "Share Issued"), "count"),
    LineItem("minority_interest", "Patrimonio di terzi", "balance", ("Minority Interest",),
             "stock"),
    LineItem("net_debt", "Debito netto", "balance", ("Net Debt",), "stock"),
    # cash-flow statement
    LineItem("operating_cash_flow", "Flusso di cassa operativo", "cashflow",
             ("Operating Cash Flow", "Cash Flow From Continuing Operating Activities"), "flow"),
    LineItem("capex", "Investimenti in impianti e macchinari", "cashflow",
             ("Capital Expenditure", "Purchase Of PPE", "Capital Expenditure Reported"), "flow",
             absolute=True),
    LineItem("free_cash_flow", "Flusso di cassa libero", "cashflow", ("Free Cash Flow",), "flow"),
    LineItem("dividends_paid", "Dividendi pagati", "cashflow",
             ("Cash Dividends Paid", "Common Stock Dividend Paid"), "flow", absolute=True),
    LineItem("buybacks", "Riacquisto di azioni proprie", "cashflow",
             ("Repurchase Of Capital Stock", "Common Stock Payments"), "flow", absolute=True),
    LineItem("share_issuance", "Emissione di nuove azioni", "cashflow",
             ("Issuance Of Capital Stock", "Common Stock Issuance"), "flow"),
    LineItem("debt_issuance", "Nuovo debito emesso", "cashflow",
             ("Issuance Of Debt", "Long Term Debt Issuance"), "flow"),
    LineItem("debt_repayment", "Debito rimborsato", "cashflow",
             ("Repayment Of Debt", "Long Term Debt Payments"), "flow", absolute=True),
    LineItem("stock_comp", "Compensi pagati in azioni", "cashflow",
             ("Stock Based Compensation",), "flow"),
    LineItem("change_working_capital", "Variazione del capitale circolante", "cashflow",
             ("Change In Working Capital",), "flow"),
)

RATIO_LABELS: dict[str, str] = {
    "gross_margin": "Margine lordo",
    "operating_margin": "Margine operativo",
    "net_margin": "Margine netto",
    "fcf_margin": "Margine di cassa libera",
    "roe": "Rendimento del patrimonio (ROE)",
    "roa": "Rendimento dell'attivo (ROA)",
    "roic": "Rendimento del capitale investito (ROIC)",
    "asset_turnover": "Rotazione dell'attivo",
    "current_ratio": "Indice di liquidità corrente",
    "quick_ratio": "Indice di liquidità immediata",
    "cash_ratio": "Indice di cassa",
    "debt_to_equity": "Debito su patrimonio",
    "net_debt_to_ebitda": "Debito netto su EBITDA",
    "interest_coverage": "Copertura degli interessi",
    "fcf_conversion": "Conversione dell'utile in cassa",
    "capex_to_revenue": "Investimenti su ricavi",
    "payout_ratio": "Quota dell'utile pagata in dividendi",
    "fcf_payout": "Quota della cassa libera pagata in dividendi",
    "share_change": "Variazione del numero di azioni",
    "revenue_growth": "Crescita dei ricavi",
    "net_income_growth": "Crescita dell'utile netto",
    "eps_growth": "Crescita dell'utile per azione",
    "fcf_growth": "Crescita della cassa libera",
    "accruals_ratio": "Utili non incassati su attivo (accruals)",
    "effective_tax_rate": "Aliquota fiscale effettiva",
    "sbc_to_revenue": "Compensi in azioni su ricavi",
}

RATIO_COLUMNS: tuple[str, ...] = tuple(RATIO_LABELS)

_STATEMENT_FRAMES = {
    "annual": {"income": "income_annual", "balance": "balance_annual",
               "cashflow": "cashflow_annual"},
    "quarterly": {"income": "income_quarterly", "balance": "balance_quarterly",
                  "cashflow": "cashflow_quarterly"},
}

# A later alias fills the gaps of the winning one only when the two rows match (within
# 2%) on at least three quarters of the periods they share, and share at least two.
_ALIAS_TOLERANCE = 0.02
_ALIAS_MIN_AGREEMENT = 0.75
_ALIAS_MIN_OVERLAP = 2
# Four consecutive quarter ends span about 273 days; anything wider has a hole.
_TTM_MAX_SPAN_DAYS = 300
# A trailing value older than this (against the newest statement) is stale, not "latest".
_TTM_MAX_STALE_DAYS = 400
# The trailing window is the newest four quarters in which all of these (those reported by
# quarter at all) are present.
_TTM_ANCHORS = ("revenue", "net_income", "operating_cash_flow")
# Flows paired with the anchors in the main ratios: when one of a group is reported by quarter
# but no member covers the whole window, the window is abandoned for the fiscal year.
_TTM_CORE_GROUPS = (("operating_income", "ebit"), ("ebitda",), ("free_cash_flow",))
# Financing flows paid a few times a year: a quarter Yahoo leaves empty usually had none, so
# when the window has a gap the fiscal year is used instead of nan.
_TTM_LUMPY = ("dividends_paid", "buybacks", "share_issuance", "debt_issuance", "debt_repayment")
# A quarter end this close to the fiscal year end closes the same period.
_SAME_PERIOD_DAYS = 7
# A dividend year counts as complete when prices reach this day of December.
_YEAR_COMPLETE_DAY = 24
# A fall in the yearly dividend smaller than this is noise (timing, rounding), not a cut.
DIVIDEND_CUT_TOLERANCE = 0.01

_FINANCIAL_INDUSTRY_WORDS = ("bank", "insurance", "capital markets", "asset management",
                             "credit services", "financial conglomerate", "mortgage finance")
_MINOR_CURRENCIES = {"GBp": "GBP", "GBX": "GBP", "GBx": "GBP", "ZAc": "ZAR", "ZAC": "ZAR",
                     "ILA": "ILS", "ILa": "ILS"}


# --------------------------------------------------------------------------- Fundamentals


@dataclass
class Fundamentals:
    """The statements of one company on canonical line items."""

    ticker: str
    name: str
    currency: str
    price_currency: str
    sector: str
    industry: str
    is_financial: bool
    is_reit: bool
    annual: pd.DataFrame
    quarterly: pd.DataFrame
    ttm: pd.Series

    def latest(self, key: str) -> float:
        """The trailing-twelve-month (flows) or latest (balances) value, nan when absent."""
        value = self.ttm.get(key, float("nan"))
        try:
            value = float(value)
        except (TypeError, ValueError):
            return float("nan")
        return value if math.isfinite(value) else float("nan")

    def has(self, *keys: str) -> bool:
        """True when every key has a finite trailing value."""
        return all(math.isfinite(self.latest(k)) for k in keys)

    def is_empty(self) -> bool:
        """True when there are no statements at all (ETF, crypto, index)."""
        return self.annual.empty and self.quarterly.empty

    def as_of(self) -> str | None:
        """Date of the most recent period in the statements (ISO), None when empty."""
        dates = [d for d in (self.annual.index.max() if len(self.annual) else None,
                             self.quarterly.index.max() if len(self.quarterly) else None)
                 if d is not None and not pd.isna(d)]
        return max(dates).date().isoformat() if dates else None

    def to_dict(self) -> dict:
        """JSON-safe view: identity, the annual and quarterly tables, TTM values and labels."""
        return to_jsonable({
            "ticker": self.ticker,
            "name": self.name,
            "currency": self.currency,
            "price_currency": self.price_currency,
            "sector": self.sector,
            "industry": self.industry,
            "is_financial": self.is_financial,
            "is_reit": self.is_reit,
            "as_of": self.as_of(),
            "empty": self.is_empty(),
            "annual": self.annual,
            "quarterly": self.quarterly,
            "ttm": {k: self.latest(k) for k in self.ttm.index},
            "labels": {k: item.label for k, item in LINE_ITEMS.items()},
        })


# --------------------------------------------------------------------------- building


def _empty_table() -> pd.DataFrame:
    index = pd.DatetimeIndex([], name="period").as_unit("ns")
    return pd.DataFrame(index=index, columns=list(LINE_ITEMS), dtype=float)


def _same_measure(a: pd.Series, b: pd.Series) -> bool:
    """True when two Yahoo rows report the same figure wherever both have one."""
    both = a.notna() & b.notna()
    if int(both.sum()) < _ALIAS_MIN_OVERLAP:
        return False
    x, y = a[both].to_numpy(dtype=float), b[both].to_numpy(dtype=float)
    close = np.abs(x - y) <= _ALIAS_TOLERANCE * np.maximum(np.abs(x), np.abs(y))
    return float(np.mean(close)) >= _ALIAS_MIN_AGREEMENT


def _row(frame: pd.DataFrame, aliases: tuple[str, ...]) -> pd.Series | None:
    """One line item from ``frame``: the first alias with any value wins.

    Yahoo often leaves the newest columns of its main row empty while a
    sibling row holds the same figure (for example "Net Income Common
    Stockholders"). A period missing under the winning alias is taken from a
    later alias only when the two rows agree on the periods they share, so
    rows that measure something different (with or without leases, goodwill
    alone or with intangibles) are never mixed.
    """
    if frame is None or frame.empty:
        return None
    out: pd.Series | None = None
    for alias in aliases:
        if alias not in frame.index:
            continue
        row = frame.loc[alias]
        if isinstance(row, pd.DataFrame):  # duplicated label: keep the first
            row = row.iloc[0]
        row = pd.to_numeric(row, errors="coerce").astype(float)
        row = row.where(np.isfinite(row.to_numpy()))
        if not row.notna().any():
            continue
        if out is None:
            out = row
        elif _same_measure(out, row):
            out = out.fillna(row)
        if not out.isna().any():
            break
    return out


def _magnitude(row: pd.Series) -> pd.Series:
    """An outflow row turned positive as a whole.

    The sign is flipped for the row, not cell by cell: a quarter that Yahoo
    derived by difference can carry the opposite sign, and it must still
    offset the others when quarters are summed.
    """
    return -row if float(row.sum(skipna=True)) < 0 else row


def _canonical(statements: Statements, period: str) -> pd.DataFrame:
    frames = {name: statements.get(key) for name, key in _STATEMENT_FRAMES[period].items()}
    columns: dict[str, pd.Series] = {}
    for key, item in LINE_ITEMS.items():
        row = _row(frames.get(item.statement), item.aliases)
        if row is None:
            continue
        row.index = pd.DatetimeIndex(pd.to_datetime(row.index))
        row = row[~row.index.isna()]
        row = row.replace([np.inf, -np.inf], np.nan)
        columns[key] = _magnitude(row) if item.absolute else row
    if not columns:
        return _empty_table()
    table = pd.DataFrame(columns)
    table = table.reindex(columns=list(LINE_ITEMS)).astype(float)
    table.index = pd.DatetimeIndex(table.index).as_unit("ns")
    table.index.name = "period"
    table = table.sort_index()
    table = table.loc[~table.index.duplicated(keep="first")]
    table = _derive(table)
    return table.dropna(how="all")


def _fill(table: pd.DataFrame, key: str, values: pd.Series) -> None:
    table[key] = table[key].fillna(values)


def _derive(table: pd.DataFrame) -> pd.DataFrame:
    """Fill items Yahoo omitted from the ones it reports, cell by cell."""
    t = table.copy()
    _fill(t, "gross_profit", t["revenue"] - t["cost_of_revenue"])
    _fill(t, "total_debt", t["current_debt"] + t["long_term_debt"])
    _fill(t, "cash_and_investments", t["cash"])
    _fill(t, "free_cash_flow", t["operating_cash_flow"] - t["capex"])
    _fill(t, "working_capital", t["current_assets"] - t["current_liabilities"])
    _fill(t, "ebitda", t["ebit"] + t["depreciation"])
    # Net debt is always total debt minus cash and short-term investments when both are
    # known, so that it means the same thing for every company (Yahoo's own row only
    # subtracts cash); Yahoo's row is used only when the parts are missing.
    derived = t["total_debt"] - t["cash_and_investments"]
    t["net_debt"] = derived.fillna(t["net_debt"])
    return t


def _is_balance_value(item: LineItem) -> bool:
    return item.kind == "stock" or (item.kind == "count" and item.statement == "balance")


def _ttm_window(annual: pd.DataFrame, quarterly: pd.DataFrame,
                oldest_allowed: pd.Timestamp) -> pd.DatetimeIndex | None:
    """The newest four consecutive quarters in which the anchor flows are all reported.

    None when no such window is at least as recent as the last fiscal year.
    """
    if quarterly.empty:
        return None
    anchors = [k for k in _TTM_ANCHORS if quarterly[k].notna().any()]
    if not anchors:
        return None
    dates = quarterly.index[quarterly[anchors].notna().all(axis=1)]
    last_fy = annual.index.max() if len(annual) else None
    for end in range(len(dates) - 1, 2, -1):
        window = dates[end - 3:end + 1]
        if window[-1] < oldest_allowed or (last_fy is not None and window[-1] < last_fy):
            return None
        if (window[-1] - window[0]).days <= _TTM_MAX_SPAN_DAYS:
            return window
    return None


def _window_flows(quarterly: pd.DataFrame, window: pd.DatetimeIndex) -> dict[str, float]:
    """Flow items summed (counts averaged) over the window; nan when a quarter is missing."""
    out: dict[str, float] = {}
    for key, item in LINE_ITEMS.items():
        if _is_balance_value(item) or not quarterly[key].notna().any():
            continue
        values = quarterly[key].reindex(window)
        if item.kind == "count":
            finite = values.dropna()
            out[key] = float(finite.mean()) if len(finite) else float("nan")
        else:
            out[key] = float(values.sum()) if values.notna().all() else float("nan")
    return out


def _window_is_consistent(flows: dict[str, float], fiscal: dict[str, float]) -> bool:
    """False when a core flow is reported by quarter but not for the whole window."""
    for group in _TTM_CORE_GROUPS:
        reported = [k for k in group if k in flows]
        if not reported or not any(math.isfinite(fiscal.get(k, math.nan)) for k in group):
            continue
        if not any(math.isfinite(flows[k]) for k in reported):
            return False
    return True


def _ttm(annual: pd.DataFrame, quarterly: pd.DataFrame) -> pd.Series:
    """Trailing values: latest balances, and flows over one common twelve-month window.

    The window is the newest four quarters where revenue, net income and operating cash
    flow are all reported; it is abandoned for the last fiscal year when operating profit,
    EBITDA or free cash flow are reported by quarter but not for the whole window, so that
    the main ratios never divide figures of two different periods. Another flow missing in
    one quarter of the window is nan (unless the window is the fiscal year itself), except
    share counts and lumpy financing flows, which take the fiscal year; a flow Yahoo never
    reports by quarter comes from the last fiscal year. Without Yahoo's EPS for the window,
    EPS is the ordinary shareholders' earnings over the average diluted shares.
    """
    out: dict[str, float] = {}
    dates = [t.index.max() for t in (annual, quarterly) if len(t)]
    oldest_allowed = max(dates) - pd.Timedelta(days=_TTM_MAX_STALE_DAYS)
    fiscal: dict[str, float] = {}
    for key, item in LINE_ITEMS.items():
        a = annual[key].dropna() if key in annual else pd.Series(dtype=float)
        a = a[a.index >= oldest_allowed]
        if _is_balance_value(item):
            q = quarterly[key].dropna() if key in quarterly else pd.Series(dtype=float)
            both = pd.concat([a, q[q.index >= oldest_allowed]]).sort_index(kind="stable")
            out[key] = float(both.iloc[-1]) if len(both) else float("nan")
        else:
            fiscal[key] = float(a.iloc[-1]) if len(a) else float("nan")

    window = _ttm_window(annual, quarterly, oldest_allowed)
    flows = _window_flows(quarterly, window) if window is not None else {}
    if window is not None and not _window_is_consistent(flows, fiscal):
        window, flows = None, {}
    same_as_fiscal = bool(window is not None and len(annual) and abs(
        (window[-1] - annual.index.max()).days) <= _SAME_PERIOD_DAYS)
    for key, value in fiscal.items():
        # A share count is a level, not a flow: any recent one will do. Financing flows are
        # lumpy and Yahoo leaves quarters without a payment empty: the year is the best guess.
        lenient = LINE_ITEMS[key].kind == "count" or key in _TTM_LUMPY
        if key not in flows or (not math.isfinite(flows[key]) and (same_as_fiscal or lenient)):
            out[key] = value
        else:
            out[key] = flows[key]
    shares = out["shares_diluted"]
    earnings = out["net_income_common"] if math.isfinite(out["net_income_common"]) \
        else out["net_income"]
    if window is not None and not math.isfinite(out["eps_diluted"]) and \
            math.isfinite(earnings) and math.isfinite(shares) and shares > 0:
        out["eps_diluted"] = earnings / shares
    ttm = pd.Series(out, dtype=float).reindex(list(LINE_ITEMS))
    frame = _derive(ttm.to_frame().T)
    return frame.iloc[0].astype(float)


def _currency_code(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    return _MINOR_CURRENCIES.get(text, text.upper())


def _is_financial(sector: str, industry: str) -> bool:
    if sector.strip().lower() != "financial services":
        return False
    lower = industry.lower()
    return any(word in lower for word in _FINANCIAL_INDUSTRY_WORDS)


def build(statements: Statements, info: Mapping, *, ticker: str = "") -> Fundamentals:
    """Canonical annual, quarterly and TTM tables from Yahoo statements and info."""
    info = info if isinstance(info, Mapping) else {}
    annual = _canonical(statements, "annual")
    quarterly = _canonical(statements, "quarterly")
    ttm = _ttm(annual, quarterly) if not (annual.empty and quarterly.empty) else \
        pd.Series(np.nan, index=list(LINE_ITEMS), dtype=float)
    sector = str(info.get("sector") or "")
    industry = str(info.get("industry") or "")
    price_currency = _currency_code(info.get("currency")) or "USD"
    currency = _currency_code(info.get("financialCurrency")) or price_currency
    name = str(info.get("longName") or info.get("shortName") or ticker)
    return Fundamentals(
        ticker=ticker, name=name, currency=currency, price_currency=price_currency,
        sector=sector, industry=industry,
        is_financial=_is_financial(sector, industry),
        is_reit=sector.strip().lower() == "real estate" and industry.strip().startswith("REIT"),
        annual=annual, quarterly=quarterly, ttm=ttm,
    )


def _empty_statements() -> Statements:
    empty = pd.DataFrame(index=pd.Index([], name="item", dtype=str),
                         columns=pd.DatetimeIndex([]).as_unit("ns"), dtype=float)
    return Statements(*(empty.copy() for _ in range(6)))


def load(store: MarketStore, ticker: str, *, offline: bool = False) -> Fundamentals:
    """Fundamentals of one ticker read through the store.

    Instruments that are not companies (ETFs, crypto, indices, currencies)
    come back empty instead of raising when their statements were never
    downloaded.
    """
    info = store.info(ticker, offline=offline)
    kind = store.kind(ticker, offline=offline)
    try:
        statements = store.statements(ticker, offline=offline)
    except DataNotCached:
        if kind == "stock":
            raise
        statements = _empty_statements()
    f = build(statements, info, ticker=str(ticker).strip().upper())
    if not info.get("currency"):
        f.price_currency = store.currency(ticker, offline=offline)
        if not info.get("financialCurrency"):
            f.currency = f.price_currency
    if not (info.get("longName") or info.get("shortName")):
        f.name = store.name(ticker, offline=offline)
    return f


# --------------------------------------------------------------------------- ratios


def _div(num: pd.Series, den: pd.Series, *, positive: bool = True) -> pd.Series:
    """num / den, NaN where the denominator is missing, zero or (when ``positive``) negative."""
    den = den.astype(float)
    bad = den.isna() | (den == 0)
    if positive:
        bad = bad | (den < 0)
    out = num.astype(float) / den.where(~bad)
    return out.replace([np.inf, -np.inf], np.nan)


def _average(s: pd.Series) -> pd.Series:
    """Average of opening and closing balance; closing alone when there is no opening."""
    prev = s.shift(1)
    return ((s + prev) / 2).where(prev.notna(), s)


def _growth_series(s: pd.Series, lag: int) -> pd.Series:
    prev = s.shift(lag)
    return _div(s - prev, prev)


_GROWTH_RATIOS = ("share_change", "revenue_growth", "net_income_growth", "eps_growth",
                  "fcf_growth")
_BALANCE_KEYS = tuple(k for k, item in LINE_ITEMS.items() if item.statement == "balance")
# The opening balance of a TTM ratio is the one closest to a year before the latest.
_OPENING_MIN_DAYS = 300
_OPENING_MAX_DAYS = 430


def _ttm_table(f: Fundamentals) -> pd.DataFrame:
    """Two rows: the balance sheet about one year earlier, then the TTM values."""
    as_of = f.as_of()
    if as_of is None:
        return _empty_table()
    end = pd.Timestamp(as_of)
    opening = pd.Series(np.nan, index=list(LINE_ITEMS), dtype=float)
    opening_date = end - pd.Timedelta(days=365)
    for table in (f.quarterly, f.annual):
        if table.empty:
            continue
        age = (end - table.index).days
        candidates = table.loc[(age >= _OPENING_MIN_DAYS) & (age <= _OPENING_MAX_DAYS),
                               list(_BALANCE_KEYS)].dropna(how="all")
        if len(candidates):
            row = candidates.iloc[-1]
            opening.loc[list(_BALANCE_KEYS)] = row.to_numpy(dtype=float)
            opening_date = candidates.index[-1]
            break
    frame = pd.DataFrame([opening, f.ttm.reindex(list(LINE_ITEMS))],
                         index=pd.DatetimeIndex([opening_date, end], name="period").as_unit("ns"))
    return frame.astype(float)


def ratios(f: Fundamentals, period: str = "annual") -> pd.DataFrame:
    """Margins, returns, liquidity, leverage, cash quality and growth per period.

    ``period="quarterly"`` uses each quarter on its own; return ratios and
    leverage on EBITDA are annualised (flows times four) and growth compares a
    quarter with the same quarter one year earlier. ``period="ttm"`` gives one
    row dated at the latest statement: trailing-twelve-month flows against the
    latest balance sheet (returns on the average of it and the balance sheet
    about a year earlier); its growth columns are NaN.
    """
    if period not in ("annual", "quarterly", "ttm"):
        raise ValueError("Periodo non valido: usa 'annual' (annuale), 'quarterly' (trimestrale) "
                         "o 'ttm' (ultimi dodici mesi).")
    if period == "ttm":
        table = _ratio_table(_ttm_table(f), scale=1.0, lag=1)
        table.loc[:, list(_GROWTH_RATIOS)] = np.nan
        return table.iloc[-1:]
    t = f.annual if period == "annual" else f.quarterly
    return _ratio_table(t, scale=1.0 if period == "annual" else 4.0,
                        lag=1 if period == "annual" else 4)


def _ratio_table(t: pd.DataFrame, *, scale: float, lag: int) -> pd.DataFrame:
    out = pd.DataFrame(index=t.index.copy(), columns=list(RATIO_COLUMNS), dtype=float)
    if t.empty:
        return out
    c = t.__getitem__

    revenue = c("revenue")
    operating = c("operating_income").fillna(c("ebit"))
    ebit = c("ebit").fillna(c("operating_income"))
    net = c("net_income")
    fcf = c("free_cash_flow")
    assets_avg = _average(c("total_assets"))
    equity_avg = _average(c("equity"))

    out["gross_margin"] = _div(c("gross_profit"), revenue)
    out["operating_margin"] = _div(operating, revenue)
    out["net_margin"] = _div(net, revenue)
    out["fcf_margin"] = _div(fcf, revenue)
    out["roe"] = _div(net * scale, equity_avg)
    out["roa"] = _div(net * scale, assets_avg)

    tax_rate = _div(c("tax_provision"), c("pretax_income")).clip(lower=0.0, upper=0.5)
    nopat = ebit * (1 - tax_rate.fillna(0.25))
    invested = c("equity") + c("total_debt").fillna(0.0) - c("cash").fillna(0.0)
    out["roic"] = _div(nopat * scale, _average(invested))
    out["asset_turnover"] = _div(revenue * scale, assets_avg)

    cl = c("current_liabilities")
    out["current_ratio"] = _div(c("current_assets"), cl)
    quick_assets = (c("cash_and_investments") + c("receivables")).fillna(
        c("current_assets") - c("inventory").fillna(0.0))
    out["quick_ratio"] = _div(quick_assets, cl)
    out["cash_ratio"] = _div(c("cash_and_investments"), cl)
    # Consolidated debt includes the subsidiaries', so it is set against the whole equity,
    # minority holders included (the same convention as Yahoo's own figure).
    out["debt_to_equity"] = _div(c("total_debt"), c("equity") + c("minority_interest").fillna(0.0))
    out["net_debt_to_ebitda"] = _div(c("net_debt"), c("ebitda") * scale)
    out["interest_coverage"] = _div(ebit, c("interest_expense"))
    out["fcf_conversion"] = _div(fcf, net)
    out["capex_to_revenue"] = _div(c("capex"), revenue)
    out["payout_ratio"] = _div(c("dividends_paid"), net)
    out["fcf_payout"] = _div(c("dividends_paid"), fcf)
    shares = c("shares_diluted").fillna(c("shares_outstanding"))
    out["share_change"] = _growth_series(shares, lag)
    out["revenue_growth"] = _growth_series(revenue, lag)
    out["net_income_growth"] = _growth_series(net, lag)
    out["eps_growth"] = _growth_series(c("eps_diluted"), lag)
    out["fcf_growth"] = _growth_series(fcf, lag)
    out["accruals_ratio"] = _div((net - c("operating_cash_flow")) * scale, assets_avg)
    out["effective_tax_rate"] = _div(c("tax_provision"), c("pretax_income"))
    out["sbc_to_revenue"] = _div(c("stock_comp"), revenue)
    return out.astype(float)


# --------------------------------------------------------------------------- growth and per share


def _years_between(a: pd.Timestamp, b: pd.Timestamp) -> float:
    return (b - a).days / 365.25


def growth(f: Fundamentals) -> dict:
    """Multi-year growth of revenue, net income, diluted EPS and free cash flow.

    Per item: ``cagr`` (compound yearly growth from the first to the last
    fiscal year, nan when either end is not positive), ``years`` (time
    between them), ``positive_years`` (years that grew on the year before),
    ``observations`` (fiscal years available) and ``last_yoy`` (latest year on
    the previous one).
    """
    out: dict[str, dict] = {}
    for key in ("revenue", "net_income", "eps_diluted", "free_cash_flow"):
        s = f.annual[key].dropna() if key in f.annual else pd.Series(dtype=float)
        entry = {"cagr": float("nan"), "years": float("nan"), "positive_years": 0,
                 "observations": len(s), "last_yoy": float("nan")}
        if len(s) >= 2:
            years = _years_between(s.index[0], s.index[-1])
            first, last = float(s.iloc[0]), float(s.iloc[-1])
            entry["years"] = round(years, 2)
            if first > 0 and last > 0 and years > 0:
                entry["cagr"] = (last / first) ** (1.0 / years) - 1.0
            values = s.to_numpy(dtype=float)
            entry["positive_years"] = int(np.sum(values[1:] > values[:-1]))
            prev = float(s.iloc[-2])
            if prev > 0:
                entry["last_yoy"] = last / prev - 1.0
        out[key] = entry
    return out


def per_share(f: Fundamentals) -> pd.DataFrame:
    """Per-share figures per fiscal year, in the statement currency."""
    t = f.annual
    columns = ["eps", "fcf_per_share", "book_per_share", "revenue_per_share",
               "dividends_per_share"]
    if t.empty:
        return pd.DataFrame(index=t.index.copy(), columns=columns, dtype=float)
    avg_shares = t["shares_diluted"].fillna(t["shares_outstanding"])
    end_shares = t["shares_outstanding"].fillna(t["shares_diluted"])
    out = pd.DataFrame(index=t.index.copy())
    earnings = t["net_income_common"].fillna(t["net_income"])
    out["eps"] = t["eps_diluted"].fillna(_div(earnings, avg_shares))
    out["fcf_per_share"] = _div(t["free_cash_flow"], avg_shares)
    out["book_per_share"] = _div(t["equity"], end_shares)
    out["revenue_per_share"] = _div(t["revenue"], avg_shares)
    out["dividends_per_share"] = _div(t["dividends_paid"], avg_shares)
    return out.astype(float)


# --------------------------------------------------------------------------- dividends


def dividend_history(prices: pd.DataFrame) -> pd.DataFrame:
    """Dividends per calendar year from the store's ``dividend`` column.

    Index = year (int) from the first year with a payment to the last year of
    prices; columns ``dps`` (cash per share, in the trading currency as the
    store serves it), ``payments`` (number of ex-dates), ``growth`` (on the
    year before) and ``complete`` (False for a year the prices do not cover
    to the end).
    """
    columns = ["dps", "payments", "growth", "complete"]
    empty = pd.DataFrame({"dps": pd.Series(dtype=float), "payments": pd.Series(dtype=int),
                          "growth": pd.Series(dtype=float), "complete": pd.Series(dtype=bool)},
                         index=pd.Index([], name="year", dtype=int))
    if prices is None or prices.empty or "dividend" not in prices:
        return empty
    div = pd.to_numeric(prices["dividend"], errors="coerce").fillna(0.0)
    div.index = pd.DatetimeIndex(prices.index)
    paid = div[div > 0]
    if paid.empty:
        return empty
    first_year = int(paid.index.year.min())
    last_date = div.index.max()
    last_year = int(last_date.year)
    years = pd.Index(range(first_year, last_year + 1), name="year", dtype=int)
    dps = paid.groupby(paid.index.year).sum().reindex(years, fill_value=0.0).astype(float)
    payments = paid.groupby(paid.index.year).size().reindex(years, fill_value=0).astype(int)
    prev = dps.shift(1)
    growth_ = (dps / prev.where(prev > 0) - 1.0).astype(float)
    complete = pd.Series(True, index=years, dtype=bool)
    if last_date.date() < date(last_year, 12, _YEAR_COMPLETE_DAY):
        complete.loc[last_year] = False
    out = pd.DataFrame({"dps": dps, "payments": payments, "growth": growth_,
                        "complete": complete}, index=years)
    return out[columns]


def dividend_streak(history: pd.DataFrame) -> dict:
    """Consecutive paying years, years since the last cut, 5-year growth and last dividend.

    Only complete calendar years count. A fall of less than
    ``DIVIDEND_CUT_TOLERANCE`` is not treated as a cut.
    """
    out = {"years_paid": 0, "years_without_cut": 0, "cagr_5y": float("nan"),
           "last_dps": float("nan"), "last_year": None}
    if history is None or history.empty:
        return out
    full = history[history["complete"]] if "complete" in history else history
    if full.empty:
        return out
    dps = full["dps"].astype(float)
    years = [int(y) for y in dps.index]
    values = dps.to_numpy(dtype=float)
    out["last_dps"] = float(values[-1])
    out["last_year"] = years[-1]
    paid = 0
    for i in range(len(values) - 1, -1, -1):
        if values[i] <= 0 or (i < len(values) - 1 and years[i] != years[i + 1] - 1):
            break
        paid += 1
    out["years_paid"] = paid
    kept = 0
    for i in range(len(values) - 1, -1, -1):
        if values[i] <= 0:
            break
        if i == 0 or years[i - 1] != years[i] - 1:
            kept += 1
            break
        if values[i] < values[i - 1] * (1.0 - DIVIDEND_CUT_TOLERANCE):
            break
        kept += 1
    out["years_without_cut"] = kept
    if len(values) >= 6 and years[-6] == years[-1] - 5 and values[-6] > 0 and values[-1] > 0:
        out["cagr_5y"] = (values[-1] / values[-6]) ** (1.0 / 5.0) - 1.0
    return out
