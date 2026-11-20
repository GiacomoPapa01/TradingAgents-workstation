"""Instant, free quantitative snapshot of a ticker for the dashboard.

No model is called. Prices, company information and the calendar come from
the :class:`~tradingagents.market.store.MarketStore`. Every figure is a plain
number the page formats; ``checks`` are rule-of-thumb flags with their
reasoning spelled out in Italian. They describe the present, they do not
predict anything.

Price levels (price, 52-week range, moving averages, RSI, ATR) are read from
the ``close`` column, the price the market actually quoted. Returns over a
horizon, volatility and drawdown are read from ``adj_close``, which also
counts the dividends, so a payment does not look like a loss.
"""

from __future__ import annotations

import logging
import math
from datetime import date, datetime, timezone
from typing import Any

import numpy as np
import pandas as pd

from tradingagents.quant import indicators as ind
from tradingagents.quant.util import periods_per_year

logger = logging.getLogger(__name__)

# Calendar horizons for the return table (label -> how far back).
HORIZONS: dict[str, pd.DateOffset] = {
    "1s": pd.DateOffset(weeks=1),
    "1m": pd.DateOffset(months=1),
    "3m": pd.DateOffset(months=3),
    "6m": pd.DateOffset(months=6),
    "1a": pd.DateOffset(years=1),
}
FUND_TYPES = {"ETF", "MUTUALFUND", "INDEX"}
FUND_KINDS = {"etf", "fund", "index"}
_QUOTE_TYPE_KINDS = {
    "EQUITY": "stock", "ETF": "etf", "MUTUALFUND": "fund", "MONEYMARKET": "fund",
    "CRYPTOCURRENCY": "crypto", "INDEX": "index", "CURRENCY": "fx", "FUTURE": "future",
}
_NO_CALENDAR_KINDS = {"crypto", "fx", "index", "future"}
_COLUMN_NAMES = {
    "open": "open", "high": "high", "low": "low", "close": "close",
    "adj close": "adj_close", "adj_close": "adj_close", "adjclose": "adj_close",
    "volume": "volume",
}

# Kept for callers of the old module: the snapshot now uses the toolkit's RSI.
rsi = ind.rsi


def _num(value: Any) -> float | None:
    """A finite float, or ``None`` for missing, NaN or non-numeric values."""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _pct_it(x: float, signed: bool = False) -> str:
    text = f"{x * 100:+.1f}" if signed else f"{x * 100:.1f}"
    return text.replace(".", ",") + "%"


def _num_it(x: float, digits: int = 1) -> str:
    return f"{x:.{digits}f}".replace(".", ",")


MONTHS_IT = ("gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic")


def _date_it(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {MONTHS_IT[d.month - 1]} {d.year}"


def _frame(ohlcv: pd.DataFrame, price_scale: float = 1.0) -> pd.DataFrame:
    """Store-style columns (open, high, low, close, adj_close, volume) on a naive date index.

    Accepts both the store's lower-case columns and Yahoo's capitalised ones.
    """
    df = ohlcv.copy()
    date_col = next((c for c in df.columns if str(c).lower() == "date"), None)
    if date_col is not None:
        df[date_col] = pd.to_datetime(df[date_col], errors="coerce")
        df = df.dropna(subset=[date_col]).set_index(date_col)
    df = df.rename(columns={c: _COLUMN_NAMES[str(c).strip().lower()] for c in df.columns
                            if str(c).strip().lower() in _COLUMN_NAMES})
    df = df.loc[:, ~df.columns.duplicated()]
    if "close" not in df.columns:
        raise ValueError("OHLCV frame has no close column")
    df.index = pd.DatetimeIndex(pd.to_datetime(df.index))
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    df = df.sort_index()
    df = df.loc[~df.index.duplicated(keep="last")]
    for col in ("open", "high", "low", "close", "adj_close", "volume"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    df = df.loc[df["close"].notna() & (df["close"] > 0)]
    if df.empty:
        raise ValueError("OHLCV frame has no usable closes")
    if "adj_close" not in df.columns:
        df["adj_close"] = df["close"]
    else:
        adj = df["adj_close"]
        df["adj_close"] = adj.where(adj.notna() & (adj > 0), df["close"])
    scale = float(price_scale or 1.0)
    if scale != 1.0:
        for col in ("open", "high", "low", "close", "adj_close"):
            if col in df.columns:
                df[col] = df[col] * scale
    return df


def _horizon_return(adj: pd.Series, offset: pd.DateOffset) -> float | None:
    """Return from the last close at or before ``last date - offset`` to the last close."""
    target = adj.index[-1] - offset
    past = adj.loc[adj.index <= target]
    if past.empty:
        return None
    return _num(float(adj.iloc[-1]) / float(past.iloc[-1]) - 1)


def technicals(df: pd.DataFrame) -> tuple[dict[str, Any], dict[str, list]]:
    """Price, returns, averages, momentum and risk figures plus the chart series."""
    close = df["close"]
    adj = df["adj_close"]
    price = float(close.iloc[-1])
    prev = float(close.iloc[-2]) if len(close) > 1 else None
    out: dict[str, Any] = {
        "price": price,
        "prev_close": prev,
        "change_1d": (float(adj.iloc[-1]) / float(adj.iloc[-2]) - 1) if len(adj) > 1 else None,
        "last_date": close.index[-1].strftime("%Y-%m-%d"),
        "rows": int(len(close)),
    }
    for label, offset in HORIZONS.items():
        out[f"ret_{label}"] = _horizon_return(adj, offset)

    year = df.loc[df.index > df.index[-1] - pd.DateOffset(years=1)]
    high = year["high"] if "high" in year.columns and year["high"].notna().any() else year["close"]
    low = year["low"] if "low" in year.columns and year["low"].notna().any() else year["close"]
    hi, lo = _num(high.max()), _num(low.min())
    out["high_52w"], out["low_52w"] = hi, lo
    out["from_high_52w"] = (price / hi - 1) if hi else None
    out["range_pos_52w"] = ((price - lo) / (hi - lo)) if hi and lo is not None and hi > lo else None

    sma50 = ind.sma(close, 50)
    sma200 = ind.sma(close, 200)
    s50, s200 = _num(sma50.iloc[-1]), _num(sma200.iloc[-1])
    out["sma50"], out["sma200"] = s50, s200
    out["vs_sma50"] = (price / s50 - 1) if s50 else None
    out["vs_sma200"] = (price / s200 - 1) if s200 else None
    out["rsi14"] = _num(ind.rsi(close, 14).iloc[-1])
    out["macd_hist"] = _num(ind.macd(close)["hist"].iloc[-1])

    ppy = periods_per_year(adj.index)
    ppy = ppy if math.isfinite(ppy) else 252.0
    logret = np.log(adj).diff().dropna()
    out["vol_30d"] = (
        _num(logret.iloc[-30:].std() * math.sqrt(ppy)) if len(logret) >= 10 else None
    )
    year_adj = year["adj_close"]
    out["max_dd_1y"] = _num((year_adj / year_adj.cummax() - 1).min())

    out["atr14"] = out["atr14_pct"] = None
    if {"high", "low"} <= set(df.columns) and df["high"].notna().any():
        atr = _num(ind.atr(df["high"], df["low"], close, 14).iloc[-1])
        out["atr14"] = atr
        out["atr14_pct"] = (atr / price) if atr else None

    out["volume"] = out["avg_volume_30d"] = None
    if "volume" in df.columns:
        out["volume"] = _num(df["volume"].iloc[-1])
        out["avg_volume_30d"] = _num(df["volume"].iloc[-30:].mean())

    def rounded(values: pd.Series) -> list[float | None]:
        return [None if v is None else round(v, 4) for v in (_num(x) for x in values)]

    window = len(year)
    series = {
        "dates": [d.strftime("%Y-%m-%d") for d in year.index],
        "close": rounded(year["close"]),
        "sma50": rounded(sma50.iloc[-window:]),
        "sma200": rounded(sma200.iloc[-window:]),
    }
    return out, series


def _as_date(item: Any) -> date | None:
    if item is None:
        return None
    if isinstance(item, datetime):
        return item.date()
    if isinstance(item, date):
        return item
    try:
        ts = pd.Timestamp(item)
    except Exception:
        return None
    return None if pd.isna(ts) else ts.date()


def _iso(item: Any) -> str | None:
    d = _as_date(item)
    return d.isoformat() if d else None


def _items(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _calendar_value(calendar: dict, store_key: str, yahoo_key: str) -> Any:
    """A calendar field from the store's layout, falling back to Yahoo's raw one."""
    value = calendar.get(store_key)
    if value in (None, [], ""):
        value = calendar.get(yahoo_key)
    if value in (None, [], ""):
        value = (calendar.get("yahoo") or {}).get(yahoo_key) if isinstance(
            calendar.get("yahoo"), dict) else None
    return value


def _earnings_dates(info: dict, calendar: dict, today: date) -> tuple[str | None, str | None]:
    """(next earnings date, last earnings date) from the calendar and ``info``."""
    dates: list[date] = []
    for item in _items(_calendar_value(calendar, "earnings_dates", "Earnings Date")):
        d = _as_date(item)
        if d:
            dates.append(d)
    ts = _num(info.get("earningsTimestamp"))
    if ts:
        dates.append(datetime.fromtimestamp(ts, tz=timezone.utc).date())
    future = sorted(d for d in dates if d >= today)
    past = sorted(d for d in dates if d < today)
    return (future[0].isoformat() if future else None, past[-1].isoformat() if past else None)


def kind_from_info(info: dict | None, ticker: str = "") -> str:
    """stock, etf, fund, crypto, index, fx or future, from Yahoo's quote type or the symbol."""
    kind = _QUOTE_TYPE_KINDS.get(str((info or {}).get("quoteType") or "").upper())
    if kind:
        return kind
    t = ticker.upper()
    if t.endswith(("-USD", "-EUR", "-USDT", "-USDC", "-GBP", "-BTC", "-ETH")):
        return "crypto"
    if t.endswith("=X"):
        return "fx"
    if t.endswith("=F"):
        return "future"
    if t.startswith("^"):
        return "index"
    return "stock"


def fundamentals(info: dict, calendar: dict | None, today: date, *, kind: str | None = None,
                 currency: str | None = None, price_scale: float = 1.0) -> dict[str, Any]:
    """Valuation, profitability, balance sheet, dividend, analyst and event fields.

    yfinance serves ``dividendYield`` and ``debtToEquity`` as percentages and
    everything else as fractions; both are normalised to fractions here.
    Target prices follow ``price_scale`` like the closes (pence become pounds).
    """
    info = info or {}
    calendar = calendar or {}
    g = info.get
    quote_type = str(g("quoteType") or "").upper()
    is_fund = quote_type in FUND_TYPES or (kind or "") in FUND_KINDS
    dy = _num(g("dividendYield"))
    dividend_yield = (dy / 100) if dy is not None else None
    if is_fund and _num(g("yield")) is not None:
        dividend_yield = _num(g("yield"))
    dte = _num(g("debtToEquity"))
    next_earnings, last_earnings = _earnings_dates(info, calendar, today)
    summary = str(g("longBusinessSummary") or "").strip()
    if len(summary) > 700:
        summary = summary[:700].rsplit(" ", 1)[0] + "…"
    scale = float(price_scale or 1.0)

    def scaled(key: str) -> float | None:
        value = _num(g(key))
        return None if value is None else value * scale

    return {
        "name": g("longName") or g("shortName") or "",
        "sector": g("sector") or "",
        "industry": g("industry") or "",
        "currency": currency or g("currency") or "USD",
        "quote_currency": g("currency") or currency or "USD",
        "price_scale": scale,
        "exchange": g("exchange") or "",
        "quote_type": quote_type,
        "is_fund": is_fund,
        "market_cap": _num(g("marketCap")),
        "pe_trailing": _num(g("trailingPE")),
        "pe_forward": _num(g("forwardPE")),
        "peg": _num(g("trailingPegRatio")) or _num(g("pegRatio")),
        "price_to_book": _num(g("priceToBook")),
        "eps_trailing": _num(g("trailingEps")),
        "eps_forward": _num(g("forwardEps")),
        "dividend_yield": dividend_yield,
        "payout_ratio": _num(g("payoutRatio")),
        "beta": _num(g("beta")),
        "profit_margin": _num(g("profitMargins")),
        "operating_margin": _num(g("operatingMargins")),
        "roe": _num(g("returnOnEquity")),
        "debt_to_equity": (dte / 100) if dte is not None else None,
        "current_ratio": _num(g("currentRatio")),
        "revenue_growth": _num(g("revenueGrowth")),
        "earnings_growth": _num(g("earningsGrowth")),
        "revenue": _num(g("totalRevenue")),
        "free_cash_flow": _num(g("freeCashflow")),
        "target_mean": scaled("targetMeanPrice"),
        "target_high": scaled("targetHighPrice"),
        "target_low": scaled("targetLowPrice"),
        "analyst_count": _num(g("numberOfAnalystOpinions")),
        "recommendation": str(g("recommendationKey") or "").replace("_", " "),
        "short_pct_float": _num(g("shortPercentOfFloat")),
        "total_assets": _num(g("totalAssets")),
        "expense_ratio": _num(g("expenseRatio")) if _num(g("expenseRatio")) is not None
        else _num(g("netExpenseRatio")),
        "category": g("category") or "",
        "fund_family": g("fundFamily") or "",
        "return_3y_avg": _num(g("threeYearAverageReturn")),
        "next_earnings": next_earnings,
        "last_earnings": last_earnings,
        "ex_dividend_date": _iso(_calendar_value(calendar, "ex_dividend_date", "Ex-Dividend Date")),
        "dividend_date": _iso(_calendar_value(calendar, "dividend_date", "Dividend Date")),
        "summary": summary,
    }


def build_checks(t: dict[str, Any], f: dict[str, Any], today: date) -> list[dict[str, str]]:
    """Rule-of-thumb flags: ``ok`` / ``warn`` / ``bad`` / ``na`` with the reasoning."""
    checks: list[dict[str, str]] = []

    def add(key: str, label: str, status: str, text: str) -> None:
        checks.append({"key": key, "label": label, "status": status, "text": text})

    s50, s200 = t.get("sma50"), t.get("sma200")
    if s200 is not None and s50 is not None:
        above = t["vs_sma200"] > 0
        golden = s50 > s200
        if above and golden:
            add("trend", "Trend", "ok",
                f"Prezzo {_pct_it(t['vs_sma200'], True)} sopra la media a 200 giorni e media a 50 sopra "
                "quella a 200: tendenza di lungo periodo positiva.")
        elif not above and not golden:
            add("trend", "Trend", "bad",
                f"Prezzo {_pct_it(t['vs_sma200'], True)} rispetto alla media a 200 giorni e media a 50 "
                "sotto quella a 200: tendenza di lungo periodo negativa. Comprare qui è andare contro corrente.")
        else:
            add("trend", "Trend", "warn",
                "Segnali contrastanti: prezzo e medie mobili a 50 e 200 giorni non puntano nella stessa direzione.")
    else:
        add("trend", "Trend", "na", "Storico troppo breve per la media a 200 giorni.")

    r = t.get("rsi14")
    if r is None:
        add("momentum", "Momentum", "na", "RSI non calcolabile.")
    elif r > 70:
        add("momentum", "Momentum", "warn",
            f"RSI a 14 giorni {r:.0f}: ipercomprato. Dopo rialzi così rapidi una pausa o un ritracciamento sono frequenti.")
    elif r < 30:
        add("momentum", "Momentum", "warn",
            f"RSI a 14 giorni {r:.0f}: ipervenduto. Il titolo è stato scaricato con forza; capire perché prima di comprare.")
    else:
        add("momentum", "Momentum", "ok", f"RSI a 14 giorni {r:.0f}: zona neutra, nessun eccesso recente.")

    fh = t.get("from_high_52w")
    if fh is not None:
        if fh < -0.20:
            add("drawdown", "Distanza dal massimo", "warn",
                f"Il prezzo è {_pct_it(-fh)} sotto il massimo a 52 settimane: serve una ragione precisa per "
                "credere che il mercato si sbagli.")
        elif fh > -0.05:
            add("drawdown", "Distanza dal massimo", "ok",
                f"A {_pct_it(-fh)} dal massimo a 52 settimane: il mercato sta premiando il titolo.")
        else:
            add("drawdown", "Distanza dal massimo", "ok", f"A {_pct_it(-fh)} dal massimo a 52 settimane.")

    v = t.get("vol_30d")
    if v is not None:
        if v > 0.40:
            add("volatility", "Volatilità", "warn",
                f"Volatilità annualizzata {_pct_it(v)}: oscillazioni ampie, una posizione piccola basta per avere "
                "esposizione.")
        elif v > 0.25:
            add("volatility", "Volatilità", "ok", f"Volatilità annualizzata {_pct_it(v)}: nella norma di un'azione.")
        else:
            add("volatility", "Volatilità", "ok", f"Volatilità annualizzata {_pct_it(v)}: contenuta.")

    if f.get("is_fund"):
        add("valuation", "Valutazione", "na", "Non si applica a un fondo o ETF: guarda costi, patrimonio e indice replicato.")
    elif f.get("kind") == "crypto":
        add("valuation", "Valutazione", "na",
            "Una criptovaluta non ha utili né bilanci: il prezzo dipende solo da domanda e offerta.")
    else:
        pe = f.get("pe_forward")
        eps = f.get("eps_forward")
        if (eps is not None and eps <= 0) or (pe is not None and pe < 0):
            add("valuation", "Valutazione", "bad", "Utili attesi negativi: si compra una promessa, non un flusso di utili.")
        elif pe is None:
            add("valuation", "Valutazione", "na", "P/E atteso non disponibile.")
        elif pe > 35:
            add("valuation", "Valutazione", "warn",
                f"P/E atteso {pe:.0f}: valutazione cara, il prezzo sconta già una crescita elevata.")
        elif pe < 12:
            add("valuation", "Valutazione", "ok",
                f"P/E atteso {pe:.0f}: valutazione bassa. Capire se è un'occasione o se il mercato vede un problema.")
        else:
            add("valuation", "Valutazione", "ok", f"P/E atteso {pe:.0f}: valutazione nella norma.")

        pm = f.get("profit_margin")
        if pm is not None:
            if pm < 0:
                add("profitability", "Redditività", "bad", f"Margine netto {_pct_it(pm)}: l'azienda è in perdita.")
            else:
                add("profitability", "Redditività", "ok", f"Margine netto {_pct_it(pm)}.")

        de = f.get("debt_to_equity")
        if de is not None:
            if de > 1.5:
                add("debt", "Debito", "warn",
                    f"Debito pari a {_num_it(de)} volte il patrimonio netto: bilancio pesante, sensibile ai tassi.")
            else:
                add("debt", "Debito", "ok", f"Debito pari a {_num_it(de)} volte il patrimonio netto.")

        rg = f.get("revenue_growth")
        if rg is not None:
            if rg < 0:
                add("growth", "Crescita", "warn", f"Ricavi in calo del {_pct_it(-rg)} sull'anno.")
            else:
                add("growth", "Crescita", "ok", f"Ricavi in crescita del {_pct_it(rg)} sull'anno.")

    dy = f.get("dividend_yield")
    po = f.get("payout_ratio")
    if not dy:
        add("dividend", "Dividendo", "na", "Nessun dividendo: il rendimento dipende solo dal prezzo.")
    elif po is not None and po > 1:
        add("dividend", "Dividendo", "warn",
            f"Rendimento {_pct_it(dy)}, ma distribuisce più del 100% degli utili: dividendo a rischio taglio.")
    else:
        extra = f", payout {_pct_it(po)} degli utili" if po is not None else ""
        add("dividend", "Dividendo", "ok", f"Rendimento {_pct_it(dy)}{extra}.")

    ne = f.get("next_earnings")
    if ne:
        days = (date.fromisoformat(ne) - today).days
        if days <= 14:
            when = {0: "oggi", 1: "domani"}.get(days, f"tra {days} giorni")
            add("events", "Eventi", "warn",
                f"Trimestrale {when} ({_date_it(ne)}): intorno ai risultati il prezzo può "
                "saltare del 5–10% in un giorno.")
        else:
            add("events", "Eventi", "ok", f"Prossima trimestrale il {_date_it(ne)}, tra {days} giorni.")
    elif f.get("last_earnings"):
        add("events", "Eventi", "ok",
            f"Ultima trimestrale il {_date_it(f['last_earnings'])}; la prossima non è ancora in calendario.")

    tm, price = f.get("target_mean"), t.get("price")
    if tm and price:
        up = tm / price - 1
        n = int(f["analyst_count"]) if f.get("analyst_count") else None
        who = f"{n} analisti" if n else "gli analisti"
        add("analysts", "Analisti", "ok" if up > 0 else "warn",
            f"Target medio di {who}: {_num_it(tm, 2)} ({_pct_it(up, True)} dal prezzo attuale). "
            "I target seguono il prezzo più di quanto lo anticipino.")

    sp = f.get("short_pct_float")
    if sp is not None and sp > 0.10:
        add("short", "Posizioni corte", "warn",
            f"Il {_pct_it(sp)} del flottante è venduto allo scoperto: titolo controverso, movimenti bruschi possibili.")
    return checks


def compute_snapshot(
    ticker: str,
    ohlcv: pd.DataFrame,
    info: dict | None,
    calendar: dict | None = None,
    today: date | None = None,
    *,
    name: str | None = None,
    kind: str | None = None,
    currency: str | None = None,
    price_scale: float = 1.0,
) -> dict[str, Any]:
    """Assemble the snapshot from already-loaded data (pure, testable).

    ``ohlcv`` may use the store's columns (``close``, ``adj_close``...) or
    Yahoo's (``Close``, ``Adj Close``...); without an adjusted column the
    returns are measured on the close.
    """
    today = today or date.today()
    info = info or {}
    df = _frame(ohlcv, price_scale)
    tech, series = technicals(df)
    kind = kind or kind_from_info(info, ticker)
    fund = fundamentals(info, calendar, today, kind=kind, currency=currency,
                        price_scale=price_scale)
    fund["kind"] = kind
    display_name = name or fund["name"] or ticker.upper()
    return {
        "ticker": ticker.upper(),
        "name": display_name,
        "kind": kind,
        "as_of": today.isoformat(),
        "technicals": tech,
        "fundamentals": fund,
        "checks": build_checks(tech, fund, today),
        "series": series,
    }


def load_snapshot(store: Any, ticker: str, *, today: date | None = None,
                  offline: bool = False) -> dict[str, Any]:
    """Read prices, information and calendar from ``store`` and build the snapshot.

    Raises ``NoMarketDataError`` for unknown symbols and ``DataNotCached``
    when ``offline`` and the prices were never downloaded. Missing
    information or calendar only leave the matching fields empty.
    """
    from tradingagents.market.symbols import normalise_ticker

    canon = normalise_ticker(ticker)
    prices = store.prices(canon, offline=offline)
    try:
        info = store.info(canon, offline=offline) or {}
    except Exception as exc:  # information is a nicety, never a blocker
        logger.info("snapshot %s: no information (%s)", canon, exc)
        info = {}
    kind = store.kind(canon, offline=True)
    calendar: dict = {}
    if kind not in _NO_CALENDAR_KINDS:
        try:
            calendar = store.calendar(canon, offline=offline) or {}
        except Exception as exc:
            logger.info("snapshot %s: no calendar (%s)", canon, exc)
    return compute_snapshot(
        canon, prices, info, calendar, today or date.today(),
        name=store.name(canon, offline=True), kind=kind,
        currency=store.currency(canon, offline=True),
        price_scale=store.price_scale(canon, offline=True),
    )
