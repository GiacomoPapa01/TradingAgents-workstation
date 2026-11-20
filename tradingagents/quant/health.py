"""Company health scorecard built from the statements.

Every number here is a reading of past accounts, not a forecast. The
scorecard groups simple checks into six pillars (liquidity, leverage,
profitability, cash quality, stability, shareholders), adds three classic
statistical scores (Piotroski F, Altman Z, Beneish M) and turns everything
into plain Italian sentences for a careful beginner. Banks and insurers are
scored on fewer pillars because industrial balance-sheet ratios do not
describe them.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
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
    "Check",
    "HealthReport",
    "PILLARS",
    "PILLAR_WEIGHTS",
    "piotroski",
    "altman",
    "beneish",
    "report",
    "analyse",
]

# --------------------------------------------------------------------------- scoring constants

STATUS_POINTS = {"ok": 100.0, "warn": 50.0, "bad": 0.0}
PILLARS: dict[str, str] = {
    "liquidity": "Liquidità",
    "leverage": "Debito",
    "profitability": "Redditività",
    "cash_quality": "Qualità della cassa",
    "stability": "Stabilità",
    "shareholders": "Trattamento degli azionisti",
}
# Debt and cash quality decide whether a company survives a bad year, so they weigh most.
PILLAR_WEIGHTS: dict[str, float] = {
    "liquidity": 0.10, "leverage": 0.25, "profitability": 0.20,
    "cash_quality": 0.25, "stability": 0.10, "shareholders": 0.10,
}
GRADE_BANDS: tuple[tuple[str, float], ...] = (("A", 80.0), ("B", 65.0), ("C", 50.0), ("D", 35.0))
# Below this share of computable checks a single grade would say more than the data does.
MIN_COVERAGE_FOR_GRADE = 0.5
# Pillars that describe industrial companies and are skipped for banks and insurers.
FINANCIAL_SKIPPED_PILLARS = ("liquidity", "leverage", "cash_quality")

# --------------------------------------------------------------------------- check thresholds
# Each pair is (ok, warn): a value on the good side of "ok" is ok, between the two is warn,
# beyond "warn" is bad.

# Current assets / current liabilities: 1.5 pays the year's bills with room to spare;
# below 1.0 the short-term debts exceed what turns into cash within the year.
CURRENT_RATIO = (1.5, 1.0)
# (Cash + short-term investments + receivables) / current liabilities: 1.0 covers every
# short-term debt without selling inventory.
QUICK_RATIO = (1.0, 0.7)
# Cash and short-term investments / current liabilities: half the short-term debts in cash
# is a strong cushion, under a fifth leaves the company dependent on daily collections.
CASH_RATIO = (0.5, 0.2)
# Total financial debt / equity: up to 1 the owners fund more than the lenders; above 2 a
# fall in profits quickly strains the accounts.
DEBT_TO_EQUITY = (1.0, 2.0)
# Net debt / EBITDA: years of operating cash needed to repay the debt; banks commonly treat
# above 3-3.5 as heavy.
NET_DEBT_TO_EBITDA = (2.0, 3.5)
# EBIT / interest expense: 8 times leaves a wide margin, under 3 interest eats the profit.
INTEREST_COVERAGE = (8.0, 3.0)
# When interest income is at least this share of interest expense the two lines are read
# as gross finance figures and coverage uses the net cost: (pretax + net) / net.
GROSS_FINANCE_INCOME_SHARE = 0.5
# Debt / equity below this means interest is irrelevant when Yahoo reports none.
NEGLIGIBLE_DEBT_TO_EQUITY = 0.05
# Net income / average equity: 15% is a high return for owners, under 8% is below the
# long-run return of the stock market.
ROE = (0.15, 0.08)
# Banks and insurers earn thinner returns on far larger balance sheets.
FINANCIAL_ROE = (0.12, 0.08)
FINANCIAL_ROA = (0.010, 0.005)
# After-tax operating profit / invested capital: 12% clearly beats the usual 7-9% cost of
# capital, under 6% it does not cover it.
ROIC = (0.12, 0.06)
# Operating income / revenue.
OPERATING_MARGIN = (0.15, 0.05)
# Net income / revenue.
NET_MARGIN = (0.10, 0.03)
# Share of the available years with positive free cash flow.
FCF_POSITIVE_SHARE = (1.0, 0.5)
# Free cash flow / net income summed over the available years: 80% means earnings become cash.
FCF_CONVERSION = (0.8, 0.5)
# (Net income - operating cash flow) / average assets (Sloan): high accruals mean profits
# that have not been collected in cash.
ACCRUALS = (0.05, 0.10)
# Share of the available years with a positive net income.
PROFIT_YEARS_SHARE = (1.0, 0.75)
# Yearly compound revenue growth over the available years: above 3% is growth, under -2%
# a shrinking business.
REVENUE_TREND = (0.03, -0.02)
# Standard deviation of the yearly operating margin: 3 points is steady, over 7 points volatile.
MARGIN_STD = (0.03, 0.07)
# Dividends / net income: up to 60% leaves room for a bad year, above 90% little or none.
PAYOUT = (0.60, 0.90)
# Dividends / free cash flow: above 100% the dividend is paid with debt or reserves.
FCF_PAYOUT = (0.70, 1.00)
# Yearly change in the share count: up to +0.5% is noise from employee plans, above +2%
# a real dilution of the owners.
SHARE_CHANGE = (0.005, 0.02)
# Consecutive paying years without a cut needed for an "ok" dividend record.
DIVIDEND_YEARS_OK = 5
# Fewest fiscal years needed to judge stability, cash conversion and dilution.
MIN_YEARS = 3

# Piotroski: an increase in the share count below this is treated as no new shares
# (employee stock plans), not as an equity raise.
PIOTROSKI_SHARE_TOLERANCE = 0.005
# Piotroski flag and strength need enough evaluated signals to mean something. The usual
# cut-offs (3 or less weak, 7 or more strong, out of 9) are applied as shares of the
# signals that could be evaluated, so that a bank with five signals is read on the same scale.
PIOTROSKI_MIN_AVAILABLE = 5
PIOTROSKI_WEAK = 3
PIOTROSKI_STRONG = 7
PIOTROSKI_SIGNALS = 9

ALTMAN_Z_ZONES = (2.99, 1.81)     # safe above, distress below (original Z, manufacturers)
ALTMAN_Z2_ZONES = (2.6, 1.1)      # safe above, distress below (Z'', everyone else)
ALTMAN_MANUFACTURING_SECTORS = frozenset({
    "Industrials", "Basic Materials", "Consumer Cyclical", "Consumer Defensive", "Energy",
})
ALTMAN_HARDWARE_INDUSTRIES = frozenset({
    "Semiconductors", "Semiconductor Equipment & Materials", "Consumer Electronics",
    "Computer Hardware", "Electronic Components", "Communication Equipment",
    "Scientific & Technical Instruments", "Electronics & Computer Distribution", "Solar",
})

BENEISH_THRESHOLD = -1.78
# Index variables that cannot be measured are set to 1 (no change); with more than this
# many missing the score is not computed.
BENEISH_MAX_NEUTRAL = 3
BENEISH_COEFFICIENTS: dict[str, float] = {
    "dsri": 0.920, "gmi": 0.528, "aqi": 0.404, "sgi": 0.892, "depi": 0.115,
    "sgai": -0.172, "tata": 4.679, "lvgi": -0.327,
}
BENEISH_INTERCEPT = -4.84

# Trend: latest fiscal year against the average of the previous ones.
TREND_ABS_CHANGE = 0.02     # for margins and returns (2 percentage points)
TREND_REL_CHANGE = 0.15     # for multiples such as debt to equity (15%)
MAX_STRENGTHS = 5


# --------------------------------------------------------------------------- dataclasses


@dataclass
class Check:
    """One measured item with its verdict and a plain explanation."""

    key: str
    label: str
    value: float | None
    display: str
    status: str
    text: str

    def to_dict(self) -> dict:
        """JSON-safe dictionary."""
        return to_jsonable(asdict(self))


@dataclass
class HealthReport:
    """The health scorecard of one company."""

    ticker: str
    name: str
    as_of: str | None
    currency: str
    applicable: bool
    note: str
    piotroski: dict
    altman: dict
    beneish: dict
    pillars: dict
    score: float | None
    grade: str | None
    coverage: float
    strengths: list[str] = field(default_factory=list)
    red_flags: list[str] = field(default_factory=list)
    trend: dict = field(default_factory=lambda: {"improving": [], "deteriorating": []})

    def to_dict(self) -> dict:
        """JSON-safe dictionary."""
        return to_jsonable(asdict(self))


# --------------------------------------------------------------------------- Italian formatting


def _finite(x: Any) -> bool:
    try:
        return x is not None and math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def _num(x: float, digits: int = 2) -> str:
    text = f"{x:,.{digits}f}"
    return text.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def _pct(x: float, digits: int = 1) -> str:
    return f"{_num(x * 100.0, digits)}%"


def _times(x: float, digits: int = 1) -> str:
    return f"{_num(x, digits)} volte"


_ELIDED = {"il": "l'", "del": "dell'", "al": "all'", "dal": "dall'"}


def _art(prep: str, text: str) -> str:
    """Italian article or preposition before a number: "il 5%" but "l'8%", "dell'11%"."""
    integer = text.lstrip("+").split(",")[0].replace(".", "")
    vowel = integer in ("1", "11") or integer.startswith("8")
    return f"{_ELIDED[prep]}{text}" if vowel else f"{prep} {text}"


def _years_text(n: int) -> str:
    return "1 anno" if n == 1 else f"{n} anni"


def _status(value: float, bounds: tuple[float, float], *, higher_is_better: bool) -> str:
    ok, warn = bounds
    if higher_is_better:
        return "ok" if value >= ok else "warn" if value >= warn else "bad"
    return "ok" if value <= ok else "warn" if value <= warn else "bad"


def _check(key: str, label: str, value: float | None, display: str, status: str,
           text: str) -> Check:
    v = float(value) if _finite(value) else None
    return Check(key=key, label=label, value=v, display=display, status=status, text=text)


def _na(key: str, label: str, text: str) -> Check:
    return Check(key=key, label=label, value=None, display="n/d", status="na", text=text)


def _graded(key: str, label: str, value: float, bounds: tuple[float, float], *,
            higher_is_better: bool, display: str, measure: str,
            meanings: dict[str, str]) -> Check:
    status = _status(value, bounds, higher_is_better=higher_is_better)
    return _check(key, label, value, display, status, f"{measure}: {meanings[status]}.")


# --------------------------------------------------------------------------- data helpers


def _series(f: Fundamentals, key: str) -> pd.Series:
    return f.annual[key].dropna() if key in f.annual else pd.Series(dtype=float)


def _ttm_ratios(f: Fundamentals) -> pd.Series:
    table = fund.ratios(f, "ttm")
    if table.empty:
        return pd.Series(np.nan, index=list(fund.RATIO_COLUMNS), dtype=float)
    return table.iloc[-1]


def _cagr(s: pd.Series) -> float:
    s = s.dropna()
    if len(s) < 2:
        return float("nan")
    first, last = float(s.iloc[0]), float(s.iloc[-1])
    years = (s.index[-1] - s.index[0]).days / 365.25
    if first <= 0 or last <= 0 or years <= 0:
        return float("nan")
    return (last / first) ** (1.0 / years) - 1.0


# --------------------------------------------------------------------------- pillar checks


def _liquidity_checks(f: Fundamentals, r: pd.Series) -> list[Check]:
    checks = []
    cr = r.get("current_ratio")
    if _finite(cr):
        checks.append(_graded(
            "current_ratio", "Liquidità corrente", cr, CURRENT_RATIO, higher_is_better=True,
            display=_num(cr),
            measure=(f"Le attività che diventano cassa entro un anno valgono {_times(cr, 2)} "
                     "i debiti che scadono nello stesso periodo"),
            meanings={
                "ok": "c'è un margine ampio per pagare fornitori e scadenze senza affanni",
                "warn": "la copertura c'è ma con poco margine, un anno difficile potrebbe "
                        "richiedere nuovi prestiti",
                "bad": "i debiti a breve superano le risorse a breve, l'azienda dipende dal "
                       "rinnovo dei finanziamenti o dalla cassa che produrrà",
            }))
    else:
        checks.append(_na("current_ratio", "Liquidità corrente",
                          "Non calcolabile: mancano le attività o le passività correnti nei "
                          "bilanci scaricati."))
    qr = r.get("quick_ratio")
    if _finite(qr):
        checks.append(_graded(
            "quick_ratio", "Liquidità immediata", qr, QUICK_RATIO, higher_is_better=True,
            display=_num(qr),
            measure=(f"Senza contare il magazzino, cassa e crediti valgono {_times(qr, 2)} "
                     "i debiti a breve"),
            meanings={
                "ok": "le scadenze dell'anno sono coperte anche senza vendere le scorte",
                "warn": "per pagare tutte le scadenze servirebbe vendere parte delle scorte, "
                        "situazione comune ma da tenere d'occhio",
                "bad": "senza vendere le scorte o ottenere nuovo credito le scadenze dell'anno "
                       "non sarebbero coperte",
            }))
    else:
        checks.append(_na("quick_ratio", "Liquidità immediata",
                          "Non calcolabile: mancano cassa, crediti o passività correnti."))
    cash = r.get("cash_ratio")
    if _finite(cash):
        checks.append(_graded(
            "cash_ratio", "Cassa sui debiti a breve", cash, CASH_RATIO, higher_is_better=True,
            display=_pct(cash, 0),
            measure=(f"Cassa e investimenti a breve coprono {_art('il', _pct(cash, 0))} dei debiti "
                     "in scadenza entro un anno"),
            meanings={
                "ok": "una riserva liquida robusta per affrontare imprevisti",
                "warn": "una riserva normale per un'azienda che incassa con regolarità",
                "bad": "c'è poca cassa rispetto alle scadenze, l'azienda dipende dagli incassi "
                       "di ogni giorno",
            }))
    else:
        checks.append(_na("cash_ratio", "Cassa sui debiti a breve",
                          "Non calcolabile: mancano la cassa o le passività correnti."))
    return checks


def _gross_finance_figures(f: Fundamentals) -> bool:
    """True when Yahoo reports gross finance costs and income (common under IFRS).

    Some reporters book currency and derivative results inside "interest", so
    both lines are large and only their difference is the real cost of debt.
    """
    interest = f.latest("interest_expense")
    income = f.latest("interest_income")
    return (_finite(interest) and interest > 0 and _finite(income) and _finite(
        f.latest("pretax_income")) and income >= GROSS_FINANCE_INCOME_SHARE * interest)


def _leverage_checks(f: Fundamentals, r: pd.Series) -> list[Check]:
    checks = []
    debt = f.latest("total_debt")
    equity = f.latest("equity")
    de = r.get("debt_to_equity")
    if _finite(de):
        checks.append(_graded(
            "debt_to_equity", "Debito su patrimonio", de, DEBT_TO_EQUITY,
            higher_is_better=False, display=_num(de),
            measure=f"Il debito finanziario vale {_times(de, 2)} il patrimonio netto",
            meanings={
                "ok": "l'indebitamento è contenuto, i soci finanziano l'azienda più di banche "
                      "e obbligazionisti",
                "warn": "l'indebitamento è sostenuto, accettabile solo se gli utili sono stabili",
                "bad": "l'indebitamento è elevato, un calo degli utili potrebbe mettere sotto "
                       "pressione i conti",
            }))
    elif _finite(equity) and equity <= 0 and _finite(debt) and debt > 0:
        checks.append(_check(
            "debt_to_equity", "Debito su patrimonio", None, "patrimonio negativo", "bad",
            "Il patrimonio netto è nullo o negativo mentre il debito finanziario c'è: i debiti "
            "superano il valore contabile dell'azienda, situazione da capire (a volte nasce da "
            "grandi riacquisti di azioni, a volte da perdite accumulate)."))
    else:
        checks.append(_na("debt_to_equity", "Debito su patrimonio",
                          "Non calcolabile: manca il debito finanziario o il patrimonio netto."))

    net_debt = f.latest("net_debt")
    ebitda = f.latest("ebitda")
    nd = r.get("net_debt_to_ebitda")
    label = "Debito netto su EBITDA"
    if _finite(net_debt) and net_debt <= 0:
        checks.append(_check(
            "net_debt_to_ebitda", label, nd if _finite(nd) else 0.0, "cassa netta", "ok",
            "La cassa e gli investimenti a breve superano il debito finanziario: l'azienda ha "
            "una posizione di cassa netta e non dipende dai creditori."))
    elif _finite(nd):
        checks.append(_graded(
            "net_debt_to_ebitda", label, nd, NET_DEBT_TO_EBITDA, higher_is_better=False,
            display=_times(nd),
            measure=(f"Il debito netto vale {_times(nd)} il margine operativo lordo (EBITDA) "
                     "di un anno"),
            meanings={
                "ok": "in teoria bastano meno di due anni di margine operativo per ripagarlo, "
                      "livello tranquillo",
                "warn": "servirebbero due o tre anni abbondanti di margine operativo per "
                        "ripagarlo, livello da seguire",
                "bad": "servirebbero molti anni di margine operativo per ripagarlo, un debito "
                       "pesante",
            }))
    elif _finite(net_debt) and net_debt > 0 and _finite(ebitda) and ebitda <= 0:
        checks.append(_check(
            "net_debt_to_ebitda", label, None, "EBITDA negativo", "bad",
            "C'è debito netto ma il margine operativo lordo è nullo o negativo: oggi l'attività "
            "non genera risorse per ripagarlo."))
    else:
        checks.append(_na("net_debt_to_ebitda", label,
                          "Non calcolabile: manca il debito netto o il margine operativo lordo."))

    ebit = f.latest("ebit")
    if not _finite(ebit):
        ebit = f.latest("operating_income")
    interest = f.latest("interest_expense")
    cov = r.get("interest_coverage")
    label = "Copertura degli interessi"
    negligible = (_finite(de) and de < NEGLIGIBLE_DEBT_TO_EQUITY) or (_finite(debt) and debt == 0)
    if (not _finite(interest) or interest == 0) and negligible:
        checks.append(_check(
            "interest_coverage", label, None, "debito trascurabile", "ok",
            "Il debito è trascurabile: gli interessi non pesano sui conti."))
    elif _finite(ebit) and ebit <= 0 and _finite(interest) and interest > 0:
        checks.append(_check(
            "interest_coverage", label, cov, "risultato negativo", "bad",
            "Il risultato operativo è nullo o negativo: gli interessi sul debito vanno pagati "
            "con altre risorse, segnale di difficoltà."))
    elif _gross_finance_figures(f):
        net = interest - f.latest("interest_income")
        if net <= 0:
            checks.append(_check(
                "interest_coverage", label, None, "interessi netti attivi", "ok",
                "Gli interessi incassati superano quelli pagati: il debito non pesa sul conto "
                "economico."))
        else:
            net_cov = (f.latest("pretax_income") + net) / net
            checks.append(_graded(
                "interest_coverage", label, net_cov, INTEREST_COVERAGE, higher_is_better=True,
                display=_times(net_cov),
                measure=(f"Al netto degli interessi incassati, l'utile prima di interessi e "
                         f"imposte vale {_times(net_cov)} gli interessi pagati sul debito"),
                meanings={
                    "ok": "gli interessi pesano poco e anche un forte calo degli utili non "
                          "metterebbe a rischio i pagamenti",
                    "warn": "il margine è accettabile, ma un calo marcato degli utili renderebbe "
                            "gli interessi un peso",
                    "bad": "gli interessi assorbono gran parte del risultato, rischio concreto in "
                           "caso di difficoltà",
                }))
    elif _finite(cov):
        checks.append(_graded(
            "interest_coverage", label, cov, INTEREST_COVERAGE, higher_is_better=True,
            display=_times(cov),
            measure=f"Il risultato operativo vale {_times(cov)} gli interessi pagati sul debito",
            meanings={
                "ok": "gli interessi pesano poco e anche un forte calo degli utili non "
                      "metterebbe a rischio i pagamenti",
                "warn": "il margine è accettabile, ma un calo marcato degli utili renderebbe "
                        "gli interessi un peso",
                "bad": "gli interessi assorbono gran parte del risultato operativo, rischio "
                       "concreto in caso di difficoltà",
            }))
    else:
        checks.append(_na("interest_coverage", label,
                          "Non calcolabile: mancano il risultato operativo o gli interessi "
                          "passivi."))
    return checks


def _profitability_checks(f: Fundamentals, r: pd.Series) -> list[Check]:
    checks = []
    roe_bounds = FINANCIAL_ROE if f.is_financial else ROE
    roe = r.get("roe")
    equity = f.latest("equity")
    if _finite(roe):
        checks.append(_graded(
            "roe", "Rendimento del patrimonio (ROE)", roe, roe_bounds, higher_is_better=True,
            display=_pct(roe),
            measure=(f"L'utile degli ultimi dodici mesi vale {_art('il', _pct(roe))} del patrimonio "
                     "netto dei soci"),
            meanings={
                "ok": "un rendimento alto, l'azienda fa fruttare bene il capitale",
                "warn": "un rendimento discreto, nella media",
                "bad": "un rendimento basso (o una perdita), il capitale dei soci frutta poco",
            }))
    elif _finite(equity) and equity <= 0:
        checks.append(_na("roe", "Rendimento del patrimonio (ROE)",
                          "Non significativo: con il patrimonio netto negativo il ROE non si "
                          "può leggere."))
    else:
        checks.append(_na("roe", "Rendimento del patrimonio (ROE)",
                          "Non calcolabile: manca l'utile netto o il patrimonio netto."))

    if f.is_financial:
        roa = r.get("roa")
        if _finite(roa):
            checks.append(_graded(
                "roa", "Rendimento dell'attivo (ROA)", roa, FINANCIAL_ROA,
                higher_is_better=True, display=_pct(roa, 2),
                measure=f"L'utile vale {_art('il', _pct(roa, 2))} dell'attivo totale",
                meanings={
                    "ok": "per una banca o un'assicurazione è un rendimento buono",
                    "warn": "un rendimento nella media del settore finanziario",
                    "bad": "un rendimento basso per il settore finanziario",
                }))
        else:
            checks.append(_na("roa", "Rendimento dell'attivo (ROA)",
                              "Non calcolabile: manca l'utile netto o il totale attivo."))
        return checks

    roic = r.get("roic")
    if _finite(roic):
        checks.append(_graded(
            "roic", "Rendimento del capitale investito (ROIC)", roic, ROIC,
            higher_is_better=True, display=_pct(roic),
            measure=(f"Il capitale investito nell'attività (patrimonio più debito meno cassa) "
                     f"rende {_art('il', _pct(roic))} dopo le imposte"),
            meanings={
                "ok": "l'azienda crea valore, rende ben più di quanto costa finanziarla",
                "warn": "il rendimento è vicino al costo del capitale, crea poco valore",
                "bad": "rende meno di quanto costa finanziarla, a lungo andare distrugge valore",
            }))
    else:
        checks.append(_na("roic", "Rendimento del capitale investito (ROIC)",
                          "Non calcolabile: manca il risultato operativo o il capitale "
                          "investito è nullo o negativo."))
    om = r.get("operating_margin")
    if _finite(om):
        checks.append(_graded(
            "operating_margin", "Margine operativo", om, OPERATING_MARGIN,
            higher_is_better=True, display=_pct(om),
            measure=f"Su 100 di ricavi restano {_num(om * 100, 1)} di risultato operativo",
            meanings={
                "ok": "un margine ampio, segno di potere sui prezzi o di costi ben controllati",
                "warn": "un margine nella media, concorrenza o costi limitano i guadagni",
                "bad": "un margine sottile, basta poco per andare in perdita",
            }))
    else:
        checks.append(_na("operating_margin", "Margine operativo",
                          "Non calcolabile: mancano il risultato operativo o i ricavi."))
    nm = r.get("net_margin")
    if _finite(nm):
        checks.append(_graded(
            "net_margin", "Margine netto", nm, NET_MARGIN, higher_is_better=True,
            display=_pct(nm),
            measure=f"L'utile netto è {_art('il', _pct(nm))} dei ricavi",
            meanings={
                "ok": "dopo tutti i costi, gli interessi e le imposte resta una quota alta",
                "warn": "dopo tutti i costi resta una quota modesta",
                "bad": "dopo tutti i costi resta pochissimo o si è in perdita",
            }))
    else:
        checks.append(_na("net_margin", "Margine netto",
                          "Non calcolabile: mancano l'utile netto o i ricavi."))
    return checks


def _cash_quality_checks(f: Fundamentals, r: pd.Series) -> list[Check]:
    checks = []
    fcf = _series(f, "free_cash_flow")
    label = "Anni con cassa libera positiva"
    if len(fcf) >= MIN_YEARS:
        positive = int((fcf > 0).sum())
        share = positive / len(fcf)
        checks.append(_graded(
            "fcf_positive_years", label, share, FCF_POSITIVE_SHARE, higher_is_better=True,
            display=f"{positive} su {len(fcf)}",
            measure=(f"La cassa libera (cassa operativa meno investimenti) è stata positiva in "
                     f"{positive} dei {len(fcf)} anni disponibili"),
            meanings={
                "ok": "l'azienda si autofinanzia con regolarità",
                "warn": "in alcuni anni ha consumato cassa, va capito se per investimenti o per "
                        "difficoltà",
                "bad": "ha consumato cassa nella maggior parte degli anni e dipende da debito o "
                       "nuovi capitali",
            }))
    else:
        checks.append(_na("fcf_positive_years", label,
                          f"Non calcolabile: servono almeno {MIN_YEARS} anni di flussi di cassa."))

    both = f.annual[["free_cash_flow", "net_income"]].dropna() if not f.annual.empty \
        else pd.DataFrame()
    label = "Conversione dell'utile in cassa"
    if len(both) >= MIN_YEARS and both["net_income"].sum() > 0:
        conv = float(both["free_cash_flow"].sum() / both["net_income"].sum())
        checks.append(_graded(
            "fcf_conversion", label, conv, FCF_CONVERSION, higher_is_better=True,
            display=_pct(conv, 0),
            measure=(f"Negli ultimi {len(both)} anni la cassa libera è stata pari "
                     f"{_art('al', _pct(conv, 0))} dell'utile netto"),
            meanings={
                "ok": "gli utili si trasformano davvero in cassa",
                "warn": "una parte degli utili non diventa cassa (investimenti alti o crediti "
                        "in crescita)",
                "bad": "gli utili contabili diventano poca cassa e vanno letti con prudenza",
            }))
    elif len(both) >= MIN_YEARS:
        checks.append(_na("fcf_conversion", label,
                          "Non significativo: la somma degli utili degli ultimi anni non è "
                          "positiva."))
    else:
        checks.append(_na("fcf_conversion", label,
                          f"Non calcolabile: servono almeno {MIN_YEARS} anni con utile e cassa "
                          "libera."))

    acc = r.get("accruals_ratio")
    label = "Utili non incassati (accruals)"
    if _finite(acc):
        if acc <= 0:
            measure = (f"La cassa operativa supera l'utile contabile di una somma pari "
                       f"{_art('al', _pct(-acc))} dell'attivo")
        else:
            measure = (f"L'utile contabile supera la cassa operativa di una somma pari "
                       f"{_art('al', _pct(acc))} dell'attivo")
        checks.append(_graded(
            "accruals_ratio", label, acc, ACCRUALS, higher_is_better=False, display=_pct(acc),
            measure=measure,
            meanings={
                "ok": "utile e cassa vanno di pari passo, segno di conti prudenti",
                "warn": "una parte dell'utile non è ancora stata incassata, da seguire",
                "bad": "gran parte dell'utile non è cassa, possibile segnale di conti aggressivi",
            }))
    else:
        checks.append(_na("accruals_ratio", label,
                          "Non calcolabile: mancano l'utile, la cassa operativa o l'attivo."))
    return checks


def _stability_checks(f: Fundamentals, ratios_annual: pd.DataFrame) -> list[Check]:
    checks = []
    ni = _series(f, "net_income")
    label = "Anni in utile"
    if len(ni) >= MIN_YEARS:
        positive = int((ni > 0).sum())
        share = positive / len(ni)
        checks.append(_graded(
            "profit_years", label, share, PROFIT_YEARS_SHARE, higher_is_better=True,
            display=f"{positive} su {len(ni)}",
            measure=(f"L'utile netto è stato positivo in {positive} dei {len(ni)} anni "
                     "disponibili"),
            meanings={
                "ok": "utili costanti, segno di un'attività solida",
                "warn": "c'è stato almeno un anno in perdita",
                "bad": "le perdite sono frequenti e i risultati poco affidabili",
            }))
    else:
        checks.append(_na("profit_years", label,
                          f"Non calcolabile: servono almeno {MIN_YEARS} anni di bilancio."))

    rev = _series(f, "revenue")
    label = "Andamento dei ricavi"
    trend = _cagr(rev) if len(rev) >= MIN_YEARS else float("nan")
    if _finite(trend):
        years = round((rev.index[-1] - rev.index[0]).days / 365.25)
        verb = "cresciuti" if trend >= 0 else "calati"
        checks.append(_graded(
            "revenue_trend", label, trend, REVENUE_TREND, higher_is_better=True,
            display=f"{_pct(trend)} l'anno",
            measure=(f"Negli ultimi {_years_text(years)} i ricavi sono {verb} in media "
                     f"{_art('del', _pct(abs(trend)))} l'anno"),
            meanings={
                "ok": "una crescita solida",
                "warn": "ricavi sostanzialmente fermi",
                "bad": "ricavi in calo, il giro d'affari si sta restringendo",
            }))
    else:
        checks.append(_na("revenue_trend", label,
                          f"Non calcolabile: servono almeno {MIN_YEARS} anni di ricavi positivi."))

    om = ratios_annual["operating_margin"].dropna() if not ratios_annual.empty \
        else pd.Series(dtype=float)
    which = "operativo"
    if len(om) < MIN_YEARS and not ratios_annual.empty:
        om = ratios_annual["net_margin"].dropna()
        which = "netto"
    label = "Stabilità dei margini"
    if len(om) >= MIN_YEARS:
        std = float(om.std(ddof=1))
        checks.append(_graded(
            "margin_stability", label, std, MARGIN_STD, higher_is_better=False,
            display=f"±{_num(std * 100, 1)} punti",
            measure=(f"Il margine {which} oscilla di circa {_num(std * 100, 1)} punti "
                     f"percentuali da un anno all'altro (deviazione standard su {len(om)} anni)"),
            meanings={
                "ok": "margini stabili e prevedibili",
                "warn": "margini abbastanza variabili",
                "bad": "margini molto instabili, utili difficili da prevedere",
            }))
    else:
        checks.append(_na("margin_stability", label,
                          f"Non calcolabile: servono almeno {MIN_YEARS} anni di margini."))
    return checks


def _dividend_check(f: Fundamentals, dividends: pd.DataFrame | None) -> Check:
    label = "Continuità del dividendo"
    source = "lo storico dei prezzi"
    history = dividends
    if history is None or history.empty:
        dps = fund.per_share(f)["dividends_per_share"].dropna() if not f.annual.empty \
            else pd.Series(dtype=float)
        if len(dps) >= MIN_YEARS and (dps > 0).any():
            history = pd.DataFrame({"dps": dps.to_numpy(dtype=float), "complete": True},
                                   index=pd.Index(dps.index.year, name="year"))
            source = "i bilanci"
        elif len(dps) >= MIN_YEARS:
            return _na("dividend_continuity", label,
                       "L'azienda non paga dividendi: il controllo non si applica.")
        else:
            return _na("dividend_continuity", label,
                       "Non calcolabile: mancano lo storico dei dividendi e i bilanci.")
    streak = fund.dividend_streak(history)
    paid, kept = int(streak["years_paid"]), int(streak["years_without_cut"])
    if streak["last_year"] is None:
        return _na("dividend_continuity", label,
                   "Non calcolabile: lo storico dei dividendi non copre ancora un anno intero.")
    if paid == 0:
        return _check("dividend_continuity", label, 0.0, "sospeso", "bad",
                      "Nell'ultimo anno completo il dividendo non è stato pagato pur essendo "
                      "stato pagato in passato: segnale di difficoltà o di cambio di politica.")
    if kept == 0:
        return _check("dividend_continuity", label, 0.0, "tagliato", "bad",
                      "Il dividendo dell'ultimo anno completo è più basso di quello dell'anno "
                      "prima: un taglio, segnale di difficoltà o di cambio di politica.")
    need = DIVIDEND_YEARS_OK if source == "lo storico dei prezzi" else min(
        DIVIDEND_YEARS_OK, len(history))
    status = "ok" if paid >= need and kept >= need else "warn"
    meaning = ("una politica dei dividendi affidabile" if status == "ok"
               else "una storia ancora breve o con tagli non lontani")
    return _check("dividend_continuity", label, float(kept),
                  f"{_years_text(kept)} senza tagli", status,
                  f"Secondo {source} il dividendo è pagato da {_years_text(paid)} di fila e "
                  f"non viene ridotto da {_years_text(kept)}: {meaning}.")


def _shareholder_checks(f: Fundamentals, r: pd.Series,
                        dividends: pd.DataFrame | None) -> list[Check]:
    checks = []
    div = f.latest("dividends_paid")
    ni = f.latest("net_income")
    fcf = f.latest("free_cash_flow")
    label = "Dividendi sull'utile"
    if _finite(div) and div == 0:
        checks.append(_na("payout_ratio", label,
                          "L'azienda non ha pagato dividendi negli ultimi dodici mesi: il "
                          "controllo non si applica."))
    elif _finite(div) and _finite(ni) and ni <= 0:
        checks.append(_check(
            "payout_ratio", label, None, "utile negativo", "bad",
            "L'azienda paga dividendi pur essendo in perdita: li finanzia con riserve o debito, "
            "difficilmente sostenibile."))
    elif _finite(r.get("payout_ratio")):
        p = float(r["payout_ratio"])
        checks.append(_graded(
            "payout_ratio", label, p, PAYOUT, higher_is_better=False, display=_pct(p, 0),
            measure=f"I dividendi assorbono {_art('il', _pct(p, 0))} dell'utile netto",
            meanings={
                "ok": "resta spazio per investire e per mantenere il dividendo anche in un "
                      "anno peggiore",
                "warn": "una quota alta, il dividendo ha poco margine se gli utili calano",
                "bad": "l'azienda distribuisce più di quanto guadagna e il dividendo è a rischio",
            }))
    else:
        checks.append(_na("payout_ratio", label,
                          "Non calcolabile: mancano i dividendi pagati o l'utile netto."))

    label = "Dividendi sulla cassa libera"
    if f.is_financial:
        pass  # a bank's cash flow moves with deposits and loans: no free cash to compare
    elif _finite(div) and div == 0:
        checks.append(_na("fcf_payout", label,
                          "L'azienda non ha pagato dividendi negli ultimi dodici mesi: il "
                          "controllo non si applica."))
    elif _finite(div) and _finite(fcf) and fcf <= 0:
        checks.append(_check(
            "fcf_payout", label, None, "cassa libera negativa", "bad",
            "La cassa libera è negativa ma l'azienda paga dividendi: li finanzia con debito o "
            "riserve."))
    elif _finite(r.get("fcf_payout")):
        p = float(r["fcf_payout"])
        checks.append(_graded(
            "fcf_payout", label, p, FCF_PAYOUT, higher_is_better=False, display=_pct(p, 0),
            measure=f"I dividendi assorbono {_art('il', _pct(p, 0))} della cassa libera",
            meanings={
                "ok": "il dividendo è pagato con la cassa che l'attività produce, con margine",
                "warn": "il dividendo usa quasi tutta la cassa libera",
                "bad": "il dividendo supera la cassa libera ed è finanziato con debito o riserve",
            }))
    else:
        checks.append(_na("fcf_payout", label,
                          "Non calcolabile: mancano i dividendi pagati o la cassa libera."))

    # Shares in issue at year end move only with issues and buybacks; Yahoo's average
    # diluted count can drift on its own.
    shares = _series(f, "shares_outstanding")
    if len(shares) < MIN_YEARS:
        shares = _series(f, "shares_diluted")
    change = _cagr(shares) if len(shares) >= MIN_YEARS else float("nan")
    label = "Numero di azioni"
    if _finite(change):
        if change < -SHARE_CHANGE[0]:
            measure = (f"Il numero di azioni è sceso in media {_art('del', _pct(-change))} l'anno: "
                       "l'azienda riacquista azioni e ogni socio possiede una fetta più grande")
        elif change <= SHARE_CHANGE[0]:
            measure = (f"Il numero di azioni è rimasto quasi invariato ({_pct(change)} l'anno): "
                       "nessuna diluizione rilevante")
        else:
            measure = (f"Il numero di azioni cresce in media {_art('del', _pct(change))} l'anno: ogni "
                       "socio possiede una fetta un po' più piccola")
        status = _status(change, SHARE_CHANGE, higher_is_better=False)
        tail = {"ok": "", "warn": ", una leggera diluizione",
                "bad": ", una diluizione forte dei soci esistenti"}[status]
        checks.append(_check("share_change", label, change, f"{_pct(change)} l'anno", status,
                             f"{measure}{tail}."))
    else:
        checks.append(_na("share_change", label,
                          f"Non calcolabile: servono almeno {MIN_YEARS} anni con il numero di "
                          "azioni."))
    checks.append(_dividend_check(f, dividends))
    return checks


# --------------------------------------------------------------------------- classic scores


def _last_two(t: pd.DataFrame, keys: tuple[str, ...]) -> tuple[Any, Any] | None:
    """Index labels of the last fiscal year with ``keys`` and the year before it."""
    if t.empty:
        return None
    usable = t.dropna(subset=list(keys), how="any")
    if usable.empty:
        return None
    last = usable.index[-1]
    pos = t.index.get_loc(last)
    if pos == 0:
        return None
    return last, t.index[pos - 1]


def _signal(key: str, label: str, passed: bool | None, value: float | None, display: str,
            yes: str, no: str, missing: str) -> Check:
    if passed is None:
        return _na(key, label, missing)
    return _check(key, label, value, display, "ok" if passed else "bad",
                  f"{yes if passed else no}.")


def _gt(a: float, b: float) -> bool | None:
    return bool(a > b) if _finite(a) and _finite(b) else None


def _piotroski_strong(score: int | None, available: int) -> bool:
    return score is not None and available >= PIOTROSKI_MIN_AVAILABLE and \
        score * PIOTROSKI_SIGNALS >= PIOTROSKI_STRONG * available


def _piotroski_weak(score: int | None, available: int) -> bool:
    return score is not None and available >= PIOTROSKI_MIN_AVAILABLE and \
        score * PIOTROSKI_SIGNALS <= PIOTROSKI_WEAK * available


def piotroski(f: Fundamentals) -> dict:
    """Piotroski F-score: nine pass/fail signals comparing the last two fiscal years."""
    out: dict = {"score": None, "available": 0, "components": [], "text": ""}
    if f.is_empty():
        out["text"] = "Non applicabile: lo strumento non ha bilanci aziendali."
        return out
    t = f.annual
    pair = _last_two(t, ("net_income", "total_assets"))
    if pair is None:
        out["text"] = "Non calcolabile: servono almeno due bilanci annuali."
        return out
    cur, prev = pair
    r = fund.ratios(f, "annual")
    v = t.loc[cur]
    p = t.loc[prev]
    rc, rp = r.loc[cur], r.loc[prev]
    miss = "Non valutabile: mancano i dati di uno dei due anni."

    lev_key = "long_term_debt" if _finite(v["long_term_debt"]) and _finite(p["long_term_debt"]) \
        else "total_debt"
    avg_assets = t["total_assets"].pipe(lambda s: ((s + s.shift(1)) / 2).where(
        s.shift(1).notna(), s))
    lev_c = v[lev_key] / avg_assets.loc[cur] if _finite(avg_assets.loc[cur]) else np.nan
    lev_p = p[lev_key] / avg_assets.loc[prev] if _finite(avg_assets.loc[prev]) else np.nan
    if _finite(lev_c) and _finite(lev_p):
        lev_pass: bool | None = bool(lev_c < lev_p or (lev_c == 0 and lev_p == 0))
    else:
        lev_pass = None

    share_key = "shares_outstanding" if _finite(v["shares_outstanding"]) and \
        _finite(p["shares_outstanding"]) else "shares_diluted"
    sc, sp = v[share_key], p[share_key]
    shares_pass = bool(sc <= sp * (1 + PIOTROSKI_SHARE_TOLERANCE)) \
        if _finite(sc) and _finite(sp) and sp > 0 else None
    share_delta = sc / sp - 1 if shares_pass is not None else None

    # Piotroski scales income and sales by the assets at the start of each year; when the
    # earlier year has no opening balance both years use the ratio table instead.
    opening = t["total_assets"].shift(1)
    o_c, o_p = opening.loc[cur], opening.loc[prev]
    if _finite(o_c) and _finite(o_p) and o_c > 0 and o_p > 0:
        roa_c, roa_p = v["net_income"] / o_c, p["net_income"] / o_p
        turn_c, turn_p = v["revenue"] / o_c, p["revenue"] / o_p
    else:
        roa_c, roa_p = rc["roa"], rp["roa"]
        turn_c, turn_p = rc["asset_turnover"], rp["asset_turnover"]
    ocf, ni = v["operating_cash_flow"], v["net_income"]
    cash_missing = miss
    if f.is_financial:
        # Deposits and loans flow through a bank's operating cash: its sign says nothing.
        ocf = np.nan
        cash_missing = ("Non significativo per banche e assicurazioni: la loro cassa operativa "
                        "si muove con depositi e prestiti dei clienti.")
    components = [
        _signal("f_roa_positive", "Utile positivo sull'attivo", _gt(roa_c, 0), roa_c,
                _pct(roa_c, 2) if _finite(roa_c) else "n/d",
                "L'ultimo esercizio si è chiuso in utile",
                "L'ultimo esercizio non ha prodotto utile", miss),
        _signal("f_cfo_positive", "Cassa operativa positiva", _gt(ocf, 0), ocf,
                "positiva" if _finite(ocf) and ocf > 0 else "negativa",
                "L'attività ha generato cassa nell'ultimo esercizio",
                "L'attività ha consumato cassa nell'ultimo esercizio", cash_missing),
        _signal("f_roa_up", "Redditività dell'attivo in aumento", _gt(roa_c, roa_p), roa_c,
                f"{_pct(roa_c, 2)} da {_pct(roa_p, 2)}" if _finite(roa_c) and _finite(roa_p)
                else "n/d",
                "Il rendimento dell'attivo è migliorato rispetto all'anno prima",
                "Il rendimento dell'attivo non è migliorato rispetto all'anno prima", miss),
        _signal("f_cfo_over_income", "Cassa superiore all'utile", _gt(ocf, ni),
                ocf - ni if _finite(ocf) and _finite(ni) else None,
                "sì" if _finite(ocf) and _finite(ni) and ocf > ni else "no",
                "La cassa operativa supera l'utile: gli utili sono incassati davvero",
                "L'utile supera la cassa operativa: parte dei guadagni non è ancora incassata",
                cash_missing),
        _signal("f_leverage_down", "Debito a lungo termine in calo", lev_pass, lev_c,
                f"{_pct(lev_c)} da {_pct(lev_p)} dell'attivo" if lev_pass is not None else "n/d",
                "Il debito a lungo termine pesa meno sull'attivo rispetto all'anno prima",
                "Il debito a lungo termine pesa di più sull'attivo rispetto all'anno prima", miss),
        _signal("f_current_ratio_up", "Liquidità corrente in aumento",
                _gt(rc["current_ratio"], rp["current_ratio"]), rc["current_ratio"],
                f"{_num(rc['current_ratio'])} da {_num(rp['current_ratio'])}"
                if _finite(rc["current_ratio"]) and _finite(rp["current_ratio"]) else "n/d",
                "La liquidità a breve è migliorata rispetto all'anno prima",
                "La liquidità a breve non è migliorata rispetto all'anno prima",
                "Non valutabile: mancano attività o passività correnti (normale per banche e "
                "assicurazioni)."),
        _signal("f_no_new_shares", "Nessuna nuova azione emessa", shares_pass, share_delta,
                _pct(share_delta) if share_delta is not None else "n/d",
                "Il numero di azioni non è aumentato: i soci non sono stati diluiti",
                "Il numero di azioni è aumentato: l'azienda ha raccolto capitale dai soci", miss),
        _signal("f_gross_margin_up", "Margine lordo in aumento",
                _gt(rc["gross_margin"], rp["gross_margin"]), rc["gross_margin"],
                f"{_pct(rc['gross_margin'])} da {_pct(rp['gross_margin'])}"
                if _finite(rc["gross_margin"]) and _finite(rp["gross_margin"]) else "n/d",
                "Il margine lordo è migliorato rispetto all'anno prima",
                "Il margine lordo non è migliorato rispetto all'anno prima",
                "Non valutabile: manca il margine lordo (normale per banche e assicurazioni)."),
        _signal("f_asset_turnover_up", "Rotazione dell'attivo in aumento",
                _gt(turn_c, turn_p), turn_c,
                f"{_num(turn_c)} da {_num(turn_p)}"
                if _finite(turn_c) and _finite(turn_p) else "n/d",
                "In rapporto all'attivo l'azienda produce più ricavi dell'anno prima",
                "In rapporto all'attivo l'azienda produce meno ricavi dell'anno prima",
                miss),
    ]
    available = sum(c.status != "na" for c in components)
    score = sum(c.status == "ok" for c in components)
    out["components"] = [asdict(c) for c in components]
    out["available"] = available
    out["year"] = cur.date().isoformat()
    if available == 0:
        out["text"] = "Non calcolabile: nessuno dei nove segnali ha dati sufficienti."
        return out
    out["score"] = int(score)
    if _piotroski_strong(score, available):
        verdict = "un quadro solido e in miglioramento"
    elif _piotroski_weak(score, available):
        verdict = "un quadro debole o in peggioramento"
    else:
        verdict = "un quadro misto"
    out["text"] = (f"Punteggio di Piotroski {score} su {available} segnali valutabili (su 9): "
                   f"confrontando gli ultimi due bilanci annuali emerge {verdict}.")
    return out


def _is_manufacturer(f: Fundamentals) -> bool:
    if f.sector in ALTMAN_MANUFACTURING_SECTORS:
        return True
    return f.sector == "Technology" and f.industry in ALTMAN_HARDWARE_INDUSTRIES


def _zone(z: float, zones: tuple[float, float]) -> str:
    safe, distress = zones
    return "safe" if z > safe else "distress" if z < distress else "grey"


_ZONE_TEXT = {
    "safe": "zona sicura: secondo questo modello statistico il rischio di gravi difficoltà "
            "finanziarie nei prossimi due anni è basso",
    "grey": "zona grigia: segnali misti, il modello non si sbilancia",
    "distress": "zona di pericolo: i conti somigliano a quelli di aziende finite in gravi "
                "difficoltà, da approfondire",
}


def altman(f: Fundamentals, market_cap: float | None = None) -> dict:
    """Altman Z (manufacturers, with market value) or Z'' (everyone else, book value).

    ``market_cap`` must already be in the statement currency. Not computed for
    banks and insurers.
    """
    out: dict = {"z": None, "variant": None, "zone": None, "terms": {}, "text": ""}
    if f.is_empty():
        out["text"] = "Non applicabile: lo strumento non ha bilanci aziendali."
        return out
    if f.is_financial:
        out["text"] = ("Non calcolato: lo Z di Altman è pensato per aziende industriali e non "
                       "descrive banche e assicurazioni.")
        return out
    ebit = f.latest("ebit")
    if not _finite(ebit):
        ebit = f.latest("operating_income")
    values = {
        "working_capital": f.latest("working_capital"),
        "total_assets": f.latest("total_assets"),
        "retained_earnings": f.latest("retained_earnings"),
        "ebit": ebit,
        "total_liabilities": f.latest("total_liabilities"),
        "revenue": f.latest("revenue"),
        "equity": f.latest("equity"),
    }
    manufacturer = _is_manufacturer(f)
    use_z = manufacturer and _finite(market_cap) and float(market_cap) > 0
    needed = ["working_capital", "total_assets", "retained_earnings", "ebit",
              "total_liabilities"]
    needed += ["revenue"] if use_z else ["equity"]
    missing = [fund.LINE_ITEMS[k].label.lower() for k in needed if not _finite(values[k])]
    ta, tl = values["total_assets"], values["total_liabilities"]
    if missing or ta <= 0 or tl <= 0:
        detail = ", ".join(missing) if missing else "attivo o passività non positivi"
        out["text"] = f"Non calcolabile: mancano dati necessari ({detail})."
        return out
    if use_z:
        spec = [("wc_ta", "Capitale circolante / attivo", values["working_capital"] / ta, 1.2),
                ("re_ta", "Utili non distribuiti / attivo", values["retained_earnings"] / ta, 1.4),
                ("ebit_ta", "EBIT / attivo", values["ebit"] / ta, 3.3),
                ("mve_tl", "Capitalizzazione / passività", float(market_cap) / tl, 0.6),
                ("sales_ta", "Ricavi / attivo", values["revenue"] / ta, 1.0)]
        variant, zones = "Z", ALTMAN_Z_ZONES
    else:
        spec = [("wc_ta", "Capitale circolante / attivo", values["working_capital"] / ta, 6.56),
                ("re_ta", "Utili non distribuiti / attivo", values["retained_earnings"] / ta, 3.26),
                ("ebit_ta", "EBIT / attivo", values["ebit"] / ta, 6.72),
                ("bve_tl", "Patrimonio netto / passività", values["equity"] / tl, 1.05)]
        variant, zones = "Z2", ALTMAN_Z2_ZONES
    terms = {k: {"label": lab, "ratio": float(x), "weight": w, "contribution": float(w * x)}
             for k, lab, x, w in spec}
    z = float(sum(t["contribution"] for t in terms.values()))
    zone = _zone(z, zones)
    out.update(z=z, variant=variant, zone=zone, terms=terms)
    safe, distress = zones
    model = ("modello Z originale per aziende manifatturiere" if variant == "Z"
             else "modello Z'' per aziende non manifatturiere, basato sul valore contabile")
    extra = ""
    if manufacturer and not use_z:
        extra = (" È stato usato il modello Z'' perché la capitalizzazione di borsa non è "
                 "disponibile.")
    out["text"] = (f"Z di Altman {_num(z)} ({model}; sicura sopra {_num(safe)}, pericolo sotto "
                   f"{_num(distress)}): {_ZONE_TEXT[zone]}. È una stima statistica, non una "
                   f"certezza.{extra}")
    return out


def beneish(f: Fundamentals) -> dict:
    """Beneish M-score (eight variables) on the last two fiscal years."""
    out: dict = {"m": None, "flag": None, "terms": {}, "text": ""}
    if f.is_empty():
        out["text"] = "Non applicabile: lo strumento non ha bilanci aziendali."
        return out
    if f.is_financial:
        out["text"] = ("Non calcolato: il modello di Beneish è pensato per aziende industriali e "
                       "non descrive banche e assicurazioni.")
        return out
    t = f.annual
    pair = _last_two(t, ("revenue", "total_assets"))
    if pair is None:
        out["text"] = "Non calcolabile: servono due bilanci annuali con ricavi e attivo."
        return out
    cur, prev = pair
    c, p = t.loc[cur], t.loc[prev]

    def ratio(a: float, b: float) -> float:
        return float(a / b) if _finite(a) and _finite(b) and b != 0 else float("nan")

    def gm(row: pd.Series) -> float:
        gp = row["gross_profit"]
        return ratio(gp, row["revenue"])

    def soft_assets(row: pd.Series) -> float:
        return 1.0 - ratio(row["current_assets"] + row["net_ppe"], row["total_assets"])

    def dep_rate(row: pd.Series) -> float:
        return ratio(row["depreciation"], row["depreciation"] + row["net_ppe"])

    def leverage(row: pd.Series) -> float:
        ltd = row["long_term_debt"] if _finite(row["long_term_debt"]) else 0.0
        return ratio(row["current_liabilities"] + ltd, row["total_assets"])

    raw = {
        "dsri": ratio(ratio(c["receivables"], c["revenue"]), ratio(p["receivables"], p["revenue"])),
        "gmi": ratio(gm(p), gm(c)),
        "aqi": ratio(soft_assets(c), soft_assets(p)),
        "sgi": ratio(c["revenue"], p["revenue"]),
        "depi": ratio(dep_rate(p), dep_rate(c)),
        "sgai": ratio(ratio(c["sga"], c["revenue"]), ratio(p["sga"], p["revenue"])),
        "tata": ratio(c["net_income"] - c["operating_cash_flow"], c["total_assets"]),
        "lvgi": ratio(leverage(c), leverage(p)),
    }
    if not _finite(raw["sgi"]) or not _finite(raw["tata"]):
        out["text"] = ("Non calcolabile: mancano i ricavi o la cassa operativa di uno dei due "
                       "anni.")
        return out
    neutral = [k for k, x in raw.items() if not _finite(x)]
    if len(neutral) > BENEISH_MAX_NEUTRAL:
        out["text"] = (f"Non calcolabile: mancano troppi dati ({len(neutral)} variabili su 8 "
                       "non misurabili).")
        return out
    labels = {
        "dsri": "Crediti su ricavi (indice)", "gmi": "Margine lordo (indice)",
        "aqi": "Qualità dell'attivo (indice)", "sgi": "Crescita dei ricavi (indice)",
        "depi": "Ritmo degli ammortamenti (indice)", "sgai": "Spese generali su ricavi (indice)",
        "tata": "Utile non incassato su attivo", "lvgi": "Leva finanziaria (indice)",
    }
    terms = {}
    for k, x in raw.items():
        value = 1.0 if k in neutral else float(x)
        terms[k] = {"label": labels[k], "value": value,
                    "coefficient": BENEISH_COEFFICIENTS[k],
                    "contribution": BENEISH_COEFFICIENTS[k] * value, "neutral": k in neutral}
    m = BENEISH_INTERCEPT + sum(t["contribution"] for t in terms.values())
    flag = bool(m > BENEISH_THRESHOLD)
    out.update(m=float(m), flag=flag, terms=terms, year=cur.date().isoformat())
    if flag:
        text = (f"M di Beneish {_num(m)}: sopra la soglia di {_num(BENEISH_THRESHOLD)}, il modello "
                "trova caratteristiche simili a quelle di aziende che hanno gonfiato gli utili. "
                "Non è una prova: spesso dipende da forte crescita o da acquisizioni, ma merita "
                "un controllo.")
    else:
        text = (f"M di Beneish {_num(m)}: sotto la soglia di {_num(BENEISH_THRESHOLD)}, nessun "
                "segnale statistico di utili gonfiati.")
    if neutral:
        names = ", ".join(labels[k].lower() for k in neutral)
        text += f" Variabili non misurabili, poste neutre (pari a 1): {names}."
    out["text"] = text
    return out


# --------------------------------------------------------------------------- report

_SHORT_BAD = {
    "current_ratio": "Liquidità corta: le attività a breve valgono solo {d} volte i debiti a breve.",
    "quick_ratio": "Senza il magazzino la liquidità non copre i debiti a breve ({d}).",
    "cash_ratio": "Poca cassa rispetto ai debiti a breve ({d}).",
    "debt_to_equity": "Debito elevato rispetto al patrimonio ({d}).",
    "net_debt_to_ebitda": "Debito netto pesante rispetto al margine operativo ({d}).",
    "interest_coverage": "Gli interessi pesano molto sul risultato operativo ({d}).",
    "roe": "Rendimento del patrimonio basso ({d}).",
    "roa": "Rendimento dell'attivo basso ({d}).",
    "roic": "Il capitale investito rende poco ({d}).",
    "operating_margin": "Margine operativo sottile ({d}).",
    "net_margin": "Margine netto sottile ({d}).",
    "fcf_positive_years": "Cassa libera spesso negativa ({d} anni positivi).",
    "fcf_conversion": "Gli utili diventano poca cassa ({d}).",
    "accruals_ratio": "Gran parte dell'utile non è ancora cassa ({d} dell'attivo).",
    "profit_years": "Perdite frequenti ({d} anni in utile).",
    "revenue_trend": "Ricavi in calo ({d}).",
    "margin_stability": "Margini molto instabili ({d}).",
    "payout_ratio": "Dividendo non coperto dagli utili ({d}).",
    "fcf_payout": "Dividendo non coperto dalla cassa libera ({d}).",
    "share_change": "Forte diluizione degli azionisti ({d}).",
    "dividend_continuity": "Dividendo tagliato o sospeso di recente.",
}
_SHORT_GOOD = {
    "current_ratio": "Liquidità ampia ({d}).",
    "quick_ratio": "Scadenze a breve coperte anche senza il magazzino ({d}).",
    "cash_ratio": "Riserva di cassa robusta ({d} dei debiti a breve).",
    "debt_to_equity": "Debito contenuto rispetto al patrimonio ({d}).",
    "net_debt_to_ebitda": "Debito netto basso rispetto al margine operativo ({d}).",
    "interest_coverage": "Interessi ampiamente coperti ({d}).",
    "roe": "Rendimento del patrimonio elevato ({d}).",
    "roa": "Buon rendimento dell'attivo ({d}).",
    "roic": "Il capitale investito rende bene ({d}).",
    "operating_margin": "Margine operativo ampio ({d}).",
    "net_margin": "Margine netto elevato ({d}).",
    "fcf_positive_years": "Cassa libera positiva ogni anno ({d}).",
    "fcf_conversion": "Gli utili si trasformano in cassa ({d}).",
    "accruals_ratio": "Utili sostenuti da cassa vera.",
    "profit_years": "Sempre in utile negli anni disponibili ({d}).",
    "revenue_trend": "Ricavi in crescita ({d}).",
    "margin_stability": "Margini stabili ({d}).",
    "payout_ratio": "Dividendo ben coperto dagli utili ({d}).",
    "fcf_payout": "Dividendo ben coperto dalla cassa libera ({d}).",
    "share_change": "Nessuna diluizione degli azionisti ({d}).",
    "dividend_continuity": "Dividendo regolare ({d}).",
}

_TREND_METRICS: tuple[tuple[str, str, bool, str], ...] = (
    ("operating_margin", "Margine operativo", True, "pct"),
    ("net_margin", "Margine netto", True, "pct"),
    ("roe", "Rendimento del patrimonio (ROE)", True, "pct"),
    ("roic", "Rendimento del capitale investito (ROIC)", True, "pct"),
    ("fcf_margin", "Margine di cassa libera", True, "pct"),
    ("roa", "Rendimento dell'attivo (ROA)", True, "pct"),
    ("debt_to_equity", "Debito su patrimonio", False, "ratio"),
    ("current_ratio", "Liquidità corrente", True, "ratio"),
    ("interest_coverage", "Copertura degli interessi", True, "ratio"),
)
_FINANCIAL_TREND = ("net_margin", "roe", "roa")
_INDUSTRIAL_TREND = tuple(k for k, *_ in _TREND_METRICS if k != "roa")


def _trend(f: Fundamentals, r: pd.DataFrame) -> dict:
    out: dict[str, list[str]] = {"improving": [], "deteriorating": []}
    if r.empty:
        return out
    keys = _FINANCIAL_TREND if f.is_financial else _INDUSTRIAL_TREND
    for key, label, higher, kind in _TREND_METRICS:
        if key not in keys:
            continue
        s = r[key]
        if len(s) < 2 or not _finite(s.iloc[-1]):
            continue
        last = float(s.iloc[-1])
        before = s.iloc[:-1].dropna()
        if before.empty:
            continue
        avg = float(before.mean())
        if kind == "pct":
            change = last - avg
            moved = abs(change) >= TREND_ABS_CHANGE
            fmt = _pct
        else:
            if avg <= 0:
                continue
            change = last / avg - 1.0
            moved = abs(change) >= TREND_REL_CHANGE
            fmt = _num
        if not moved:
            continue
        better = (change > 0) == higher
        word = "in miglioramento" if better else "in peggioramento"
        phrase = (f"{label} {word}: {fmt(last)} nell'ultimo esercizio contro {fmt(avg)} in "
                  "media negli esercizi precedenti.")
        out["improving" if better else "deteriorating"].append(phrase)
    return out


def _empty_pillars() -> dict:
    return {k: {"label": v, "score": None, "weight": PILLAR_WEIGHTS[k], "checks": [],
                "skipped": False} for k, v in PILLARS.items()}


def _grade(score: float | None, coverage: float) -> str | None:
    if score is None or coverage < MIN_COVERAGE_FOR_GRADE:
        return None
    for grade, floor in GRADE_BANDS:
        if score >= floor:
            return grade
    return "E"


def report(f: Fundamentals, *, market_cap: float | None = None,
           dividends: pd.DataFrame | None = None) -> HealthReport:
    """The full health scorecard of one company.

    ``market_cap`` must be in the statement currency (``analyse`` converts it).
    ``dividends`` is the optional output of ``fundamentals.dividend_history``;
    without it the dividend record is read from the statements.
    """
    as_of = f.as_of()
    if f.is_empty():
        return HealthReport(
            ticker=f.ticker, name=f.name, as_of=None, currency=f.currency, applicable=False,
            note=("Questo strumento non ha bilanci aziendali (ETF, criptovaluta, indice o "
                  "valuta): l'analisi di salute non si applica."),
            piotroski=piotroski(f), altman=altman(f), beneish=beneish(f),
            pillars=_empty_pillars(), score=None, grade=None, coverage=0.0)

    r_ttm = _ttm_ratios(f)
    r_annual = fund.ratios(f, "annual")
    groups: dict[str, list[Check]] = {
        "liquidity": _liquidity_checks(f, r_ttm),
        "leverage": _leverage_checks(f, r_ttm),
        "profitability": _profitability_checks(f, r_ttm),
        "cash_quality": _cash_quality_checks(f, r_ttm),
        "stability": _stability_checks(f, r_annual),
        "shareholders": _shareholder_checks(f, r_ttm, dividends),
    }
    notes = []
    skipped: set[str] = set()
    if f.is_financial:
        skipped = set(FINANCIAL_SKIPPED_PILLARS)
        notes.append(
            "Banca, assicurazione o società finanziaria: liquidità, debito e qualità della cassa "
            "non si leggono come per un'azienda industriale (i depositi dei clienti sono debiti "
            "per mestiere) e sono stati esclusi, come gli indici di Altman e Beneish. Il voto si "
            "basa su redditività (ROE e ROA), stabilità degli utili, dividendi e diluizione.")
    if f.is_reit:
        notes.append(
            "Società immobiliare quotata (REIT): il debito è strutturalmente alto perché gli "
            "immobili si finanziano a prestito e gli utili contabili sono ridotti dagli "
            "ammortamenti; gli indici di debito vanno letti con questo in mente.")

    pillars: dict[str, dict] = {}
    total_checks = 0
    computed = 0
    for key, checks in groups.items():
        entry = {"label": PILLARS[key], "score": None, "weight": PILLAR_WEIGHTS[key],
                 "checks": [], "skipped": key in skipped}
        if key not in skipped:
            entry["checks"] = [asdict(c) for c in checks]
            points = [STATUS_POINTS[c.status] for c in checks if c.status in STATUS_POINTS]
            total_checks += len(checks)
            computed += len(points)
            if points:
                entry["score"] = float(np.mean(points))
        pillars[key] = entry
    coverage = computed / total_checks if total_checks else 0.0
    scored = {k: p["score"] for k, p in pillars.items() if p["score"] is not None}
    score = None
    if scored:
        weight = sum(PILLAR_WEIGHTS[k] for k in scored)
        score = float(sum(PILLAR_WEIGHTS[k] * s for k, s in scored.items()) / weight)
    grade = _grade(score, coverage)
    if grade is None and score is not None:
        notes.append(f"Voto non assegnato: solo {_art('il', _pct(coverage, 0))} dei controlli è "
                     "calcolabile con i dati disponibili.")

    pio = piotroski(f)
    alt = altman(f, market_cap)
    ben = beneish(f)

    order = sorted(groups, key=lambda k: -PILLAR_WEIGHTS[k])
    red_flags: list[str] = []
    strengths: list[str] = []
    for key in order:
        if key in skipped:
            continue
        for c in groups[key]:
            if c.status == "bad":
                red_flags.append(_SHORT_BAD.get(c.key, "{d}").format(d=c.display))
    if alt.get("zone") == "distress":
        red_flags.append(f"Z di Altman in zona di pericolo ({_num(alt['z'])}).")
    if ben.get("flag"):
        red_flags.append(f"M di Beneish sopra la soglia ({_num(ben['m'])}): conti da verificare.")
    if _piotroski_weak(pio["score"], pio["available"]):
        red_flags.append(f"Punteggio di Piotroski basso ({pio['score']} su {pio['available']}).")
    if alt.get("zone") == "safe":
        strengths.append(f"Z di Altman in zona sicura ({_num(alt['z'])}).")
    if _piotroski_strong(pio["score"], pio["available"]):
        strengths.append(f"Punteggio di Piotroski alto ({pio['score']} su {pio['available']}).")
    best = [c for key in order if key not in skipped for c in groups[key] if c.status == "ok"]
    strengths += [_SHORT_GOOD.get(c.key, "{d}").format(d=c.display)
                  for c in best[:MAX_STRENGTHS]]

    notes.append("Lettura dei bilanci passati (ultimi dodici mesi e ultimi esercizi annuali): "
                 "descrive la solidità di oggi, non prevede il prezzo dell'azione.")
    return HealthReport(
        ticker=f.ticker, name=f.name, as_of=as_of, currency=f.currency, applicable=True,
        note=" ".join(notes), piotroski=pio, altman=alt, beneish=ben, pillars=pillars,
        score=score, grade=grade, coverage=float(coverage), strengths=strengths,
        red_flags=red_flags, trend=_trend(f, r_annual))


def _market_cap(store: MarketStore, f: Fundamentals, info: dict, ticker: str,
                offline: bool) -> tuple[float | None, str]:
    """Market capitalisation in the statement currency, with a note when it is missing."""
    cap = info.get("marketCap")
    cap = float(cap) if _finite(cap) and float(cap) > 0 else None
    if cap is None:
        shares = f.latest("shares_outstanding")
        try:
            prices = store.prices(ticker, offline=offline)
            close = float(prices["close"].iloc[-1]) * store.price_scale(ticker, offline=offline)
        except (DataNotCached, NoMarketDataError, KeyError, IndexError):
            close = float("nan")
        if _finite(shares) and _finite(close) and shares > 0 and close > 0:
            cap = shares * close
    if cap is None:
        return None, "capitalizzazione di borsa non disponibile"
    if f.price_currency and f.currency and f.price_currency != f.currency:
        try:
            rate = store.fx(f.price_currency, f.currency, offline=offline).dropna()
            cap = cap * float(rate.iloc[-1])
        except (DataNotCached, NoMarketDataError, ValueError, IndexError):
            return None, (f"cambio {f.price_currency}/{f.currency} non disponibile per "
                          "convertire la capitalizzazione")
    return cap, ""


def analyse(store: MarketStore, ticker: str, *, offline: bool = False) -> HealthReport:
    """Load the statements, market value and dividend record of a ticker and score them."""
    f = fund.load(store, ticker, offline=offline)
    if f.is_empty():
        return report(f)
    info = store.info(ticker, offline=offline)
    cap, cap_note = _market_cap(store, f, info, ticker, offline)
    try:
        dividends = fund.dividend_history(store.prices(ticker, offline=offline))
    except (DataNotCached, NoMarketDataError):
        dividends = None
    rep = report(f, market_cap=cap, dividends=dividends)
    if cap_note and not f.is_financial:
        rep.note = f"{rep.note} Nota: {cap_note}."
    return rep
