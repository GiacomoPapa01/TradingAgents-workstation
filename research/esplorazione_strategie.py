"""Analisi esplorativa: quali strumenti si prestano a quale famiglia di strategie.

Solo dati Yahoo (yfinance), nessuna chiamata a modelli, nessun ordine.
Non scrive nello store dell'utente: scarica in memoria.

Uso:
    .venv/Scripts/python.exe research/esplorazione_strategie.py [cartella_output]

Cosa misura
-----------
1. Profilo di ogni strumento (barre giornaliere dal 2016): volatilita' annua,
   ATR%, autocorrelazione, variance ratio (>1 = tende a proseguire, <1 = tende
   a tornare indietro), effetto regime sopra/sotto la media a 200 giorni.
2. Cinque regole "swing" semplici, provate trade per trade con entrata
   all'apertura del giorno dopo il segnale, stop e target controllati sui
   massimi/minimi, costi eToro tolti da ogni trade. Risultati separati per
   2016-2020 e 2021-oggi per vedere se reggono fuori dal primo periodo.
3. Barre intraday (1 ora, ultimi 730 giorni; 15 minuti, ultimi 60): quanto
   si muove una barra rispetto al costo di un giro completo, e un test di
   rimbalzo sulle bande di Bollinger orarie con e senza filtro del trend
   giornaliero (l'idea di "sovrapporre i timeframe").

Limiti: lista di titoli scelta oggi (i vincitori di oggi gonfiano i risultati
long), nessuna tassa, nessuna commissione overnight per CFD, slippage zero.
"""

from __future__ import annotations

import sys
from pathlib import Path

import costi_etoro as ce
import numpy as np
import pandas as pd
import yfinance as yf

UNIVERSE = {
    "Indici ETF": ["SPY", "QQQ", "IWM"],
    "Settori ETF": ["XLK", "XLE", "XLF", "XLU", "SMH"],
    "Difensivi ETF": ["TLT", "GLD"],
    "Azioni grandi": ["AAPL", "MSFT", "AMZN", "GOOGL", "META"],
    "Azioni alto beta": ["NVDA", "TSLA", "AMD", "PLTR", "COIN", "MSTR"],
    "Cripto": ["BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD"],
}
GROUP = {t: g for g, ts in UNIVERSE.items() for t in ts}
TICKERS = list(GROUP)
START = "2016-01-01"
SPLIT = pd.Timestamp("2021-01-01")
TRADE_SIZE_USD = 1000.0  # la commissione fissa di $1 per lato pesa in % su questa cifra


def kind(t: str) -> str:
    g = GROUP[t]
    if g == "Cripto":
        return "crypto"
    return "etf" if "ETF" in g else "stock"


def round_trip_cost(t: str) -> float:
    """Costo di entrata + uscita come frazione del nozionale (modello di costi_etoro.py).

    Gli ETF di questa lista sono tutti americani: per un cliente UE passano come CFD
    (0,15% per lato). La prima versione usava lo 0,04%, troppo poco.
    """
    k = kind(t)
    cls = {"crypto": "cripto", "etf": "etf_usa_cfd"}.get(k, "azioni_usa")
    return ce.round_trip(cls, TRADE_SIZE_USD)


def days_per_year(t: str) -> int:
    return 365 if kind(t) == "crypto" else 252


# ---------------------------------------------------------------- indicatori

def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev = df["Close"].shift(1)
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - prev).abs(),
                    (df["Low"] - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def rsi(close: pd.Series, n: int) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def variance_ratio(r: pd.Series, k: int) -> float:
    r = r.dropna()
    rk = r.rolling(k).sum().dropna()
    v1 = r.var()
    return float(rk.var() / (k * v1)) if v1 > 0 else np.nan


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    c = df["Close"]
    df["ATR"] = atr(df)
    df["SMA5"] = c.rolling(5).mean()
    df["SMA20"] = c.rolling(20).mean()
    df["SMA50"] = c.rolling(50).mean()
    df["SMA200"] = c.rolling(200).mean()
    sd = c.rolling(20).std()
    df["BB_up"] = df["SMA20"] + 2 * sd
    df["BB_lo"] = df["SMA20"] - 2 * sd
    df["BB_w"] = (df["BB_up"] - df["BB_lo"]) / df["SMA20"]
    df["RSI2"] = rsi(c, 2)
    df["HH20"] = df["High"].rolling(20).max().shift(1)
    df["LL10"] = df["Low"].rolling(10).min().shift(1)
    return df


# ---------------------------------------------------------------- simulatore

def simulate(df: pd.DataFrame, entry: pd.Series, *, exit_sig: pd.Series | None = None,
             stop_atr: float | None = None, tp_atr: float | None = None,
             trail_atr: float | None = None, max_hold: int = 20, cost: float = 0.0) -> pd.DataFrame:
    """Un trade long alla volta. Segnali letti sulla chiusura del giorno t, esecuzione
    all'apertura di t+1. Se nello stesso giorno toccano sia stop sia target, conta lo stop."""
    o, h, lo, c = (df[k].to_numpy(float) for k in ("Open", "High", "Low", "Close"))
    a = df["ATR"].to_numpy(float)
    ent = entry.fillna(False).to_numpy(bool)
    ex = exit_sig.fillna(False).to_numpy(bool) if exit_sig is not None else np.zeros(len(df), bool)
    idx = df.index
    trades = []
    i, n = 0, len(df)
    while i < n - 1:
        if not ent[i] or not np.isfinite(a[i]):
            i += 1
            continue
        j = i + 1
        px_in = o[j]
        risk = a[i]
        stop = px_in - stop_atr * risk if stop_atr else -np.inf
        tp = px_in + tp_atr * risk if tp_atr else np.inf
        peak = px_in
        px_out, why, k = None, "", j
        while k < n:
            if trail_atr:
                stop = max(stop, peak - trail_atr * risk)
            if lo[k] <= stop:
                px_out, why = min(o[k], stop), "stop"
                break
            if h[k] >= tp:
                px_out, why = max(o[k], tp), "target"
                break
            peak = max(peak, c[k])
            if k - j + 1 >= max_hold:
                px_out, why = c[k], "tempo"
                break
            if ex[k] and k + 1 < n:
                k += 1
                px_out, why = o[k], "segnale"
                break
            k += 1
        if px_out is None:
            break  # trade ancora aperto a fine serie: non contato
        trades.append({"entry_date": idx[j], "exit_date": idx[k], "days": k - j + 1,
                       "ret": px_out / px_in - 1 - cost, "why": why})
        i = k  # niente sovrapposizioni
    return pd.DataFrame(trades)


def stats(tr: pd.DataFrame) -> dict:
    if tr.empty:
        return {"trade": 0}
    r = tr["ret"]
    wins, losses = r[r > 0], r[r <= 0]
    gross_loss = -losses.sum()
    return {
        "trade": len(r),
        "vincenti_%": 100 * len(wins) / len(r),
        "media_vinc_%": 100 * wins.mean() if len(wins) else 0.0,
        "media_perd_%": 100 * losses.mean() if len(losses) else 0.0,
        "attesa_%": 100 * r.mean(),
        "profit_factor": wins.sum() / gross_loss if gross_loss > 0 else np.inf,
        "giorni_medi": tr["days"].mean(),
        "peggiore_%": 100 * r.min(),
    }


def strategies(df: pd.DataFrame, t: str | None = None,
               cost: float | None = None) -> dict[str, pd.DataFrame]:
    """Le cinque regole; il costo di un giro si passa esplicito o si ricava dal ticker."""
    cost = round_trip_cost(t) if cost is None else cost
    c = df["Close"]
    up = c > df["SMA200"]
    out = {}
    # A. Breakout di Donchian a 20 giorni nel trend, uscita con stop mobile 3 ATR.
    out["A breakout 20g + trend"] = simulate(
        df, (c > df["HH20"]) & up, exit_sig=c < df["LL10"], trail_atr=3.0,
        max_hold=120, cost=cost)
    # B. Pullback RSI(2) < 10 nel trend (Connors), esce sopra la media a 5.
    out["B pullback RSI2 + trend"] = simulate(
        df, (df["RSI2"] < 10) & up, exit_sig=c > df["SMA5"], stop_atr=3.0,
        max_hold=10, cost=cost)
    # C. Chiusura sotto la banda di Bollinger inferiore nel trend, esce alla media a 20.
    out["C rimbalzo Bollinger + trend"] = simulate(
        df, (c < df["BB_lo"]) & up, exit_sig=c > df["SMA20"], stop_atr=2.5,
        max_hold=15, cost=cost)
    # D. Compressione di volatilita' poi rottura della banda superiore.
    squeeze = df["BB_w"].shift(1) <= df["BB_w"].shift(1).rolling(120).quantile(0.15)
    out["D squeeze + rottura"] = simulate(
        df, squeeze & (c > df["BB_up"]), trail_atr=2.5, max_hold=60, cost=cost)
    # E. Controllo: entrate a caso, take profit = stop loss = 1.5 ATR.
    rng = np.random.default_rng(7)
    rand = pd.Series(rng.random(len(df)) < 0.15, index=df.index) & df["SMA200"].notna()
    out["E controllo: caso, TP=SL"] = simulate(
        df, rand, stop_atr=1.5, tp_atr=1.5, max_hold=20, cost=cost)
    return out


# ---------------------------------------------------------------- download

def download(tickers, **kw) -> dict[str, pd.DataFrame]:
    raw = yf.download(tickers, group_by="ticker", auto_adjust=True, progress=False,
                      threads=True, **kw)
    out = {}
    for t in tickers:
        try:
            d = raw[t][["Open", "High", "Low", "Close", "Volume"]].dropna()
        except KeyError:
            continue
        if len(d) > 50:
            out[t] = d
    return out


# ---------------------------------------------------------------- profili

def profile(t: str, df: pd.DataFrame) -> dict:
    dpy = days_per_year(t)
    r = np.log(df["Close"]).diff()
    up = (df["Close"] > df["SMA200"]).shift(1)
    valid = df["SMA200"].shift(1).notna()
    r_up, r_dn = r[valid & up.astype(bool)], r[valid & ~up.astype(bool)]
    return {
        "gruppo": GROUP[t],
        "dal": df.index[0].date().isoformat(),
        "vol_annua_%": 100 * r.std() * np.sqrt(dpy),
        "ATR_%": 100 * (df["ATR"] / df["Close"]).median(),
        "autocorr_1g": r.autocorr(1),
        "VR_5g": variance_ratio(r, 5),
        "VR_20g": variance_ratio(r, 20),
        "giorni_sopra_SMA200_%": 100 * len(r_up) / max(1, len(r_up) + len(r_dn)),
        "rend_annuo_sopra_%": 100 * r_up.mean() * dpy,
        "rend_annuo_sotto_%": 100 * r_dn.mean() * dpy,
        "vol_sopra_%": 100 * r_up.std() * np.sqrt(dpy),
        "vol_sotto_%": 100 * r_dn.std() * np.sqrt(dpy),
        "costo_giro_%": 100 * round_trip_cost(t),
        "buy_hold_annuo_%": 100 * r.mean() * dpy,
    }


# ---------------------------------------------------------------- intraday

def intraday_profile(t: str, d: pd.DataFrame) -> dict:
    d = d.copy()
    day = d.index.tz_convert("America/New_York").date if kind(t) != "crypto" else d.index.date
    r = np.log(d["Close"]).diff()
    first_bar = pd.Series(day, index=d.index) != pd.Series(day, index=d.index).shift(1)
    r[first_bar.to_numpy()] = np.nan  # niente salti notturni
    rng = ((d["High"] - d["Low"]) / d["Close"]).median()
    cost = round_trip_cost(t)
    return {"range_barra_%": 100 * rng, "mossa_media_%": 100 * r.abs().median(),
            "costo/range": cost / rng if rng > 0 else np.nan, "autocorr": r.autocorr(1)}


def hourly_bollinger(t: str, h: pd.DataFrame, daily: pd.DataFrame) -> dict[str, dict]:
    """Rimbalzo sulle bande orarie, con e senza filtro di trend sul giornaliero."""
    h = add_indicators(h)
    if kind(t) == "crypto":
        dates = pd.Index(h.index.tz_convert("UTC").date)
    else:
        dates = pd.Index(h.index.tz_convert("America/New_York").date)
    trend_d = (daily["Close"] > daily["SMA50"]).shift(1)  # vale per il giorno dopo
    trend_d.index = pd.Index(trend_d.index.date)
    trend_h = pd.Series(trend_d.reindex(dates).to_numpy(), index=h.index).astype("boolean")
    trend_h = trend_h.fillna(False).astype(bool)
    cost = round_trip_cost(t)
    sig = h["Close"] < h["BB_lo"]
    base = {"exit_sig": h["Close"] > h["SMA20"], "stop_atr": 2.0, "max_hold": 24, "cost": cost}
    return {"senza filtro": stats(simulate(h, sig, **base)),
            "con trend giornaliero": stats(simulate(h, sig & trend_h, **base)),
            "lordo (costo 0)": stats(simulate(h, sig & trend_h, **{**base, "cost": 0.0}))}


# ---------------------------------------------------------------- main

def fmt(df: pd.DataFrame, index: bool = True) -> str:
    """Tabella Markdown senza dipendenze extra (tabulate non e' installato)."""
    d = df.reset_index() if index else df

    def cell(v) -> str:
        if isinstance(v, (float, np.floating)):
            return "" if not np.isfinite(v) else f"{v:.2f}"
        return str(v)

    head = "| " + " | ".join(map(str, d.columns)) + " |"
    sep = "|" + "---|" * len(d.columns)
    body = ["| " + " | ".join(cell(v) for v in row) + " |" for row in d.itertuples(index=False)]
    return "\n".join([head, sep, *body])


def main(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    pd.set_option("display.width", 220)
    print("Scarico i giornalieri...", flush=True)
    daily = {t: add_indicators(d) for t, d in download(TICKERS, start=START, interval="1d").items()}

    prof = pd.DataFrame({t: profile(t, d) for t, d in daily.items()}).T
    prof.to_csv(out_dir / "profili.csv")

    rows, per_trade = [], []
    for t, d in daily.items():
        for name, tr in strategies(d, t).items():
            if tr.empty:
                continue
            tr = tr.assign(ticker=t, gruppo=GROUP[t], strategia=name)
            per_trade.append(tr)
            for period, part in (("2016-2020", tr[tr.entry_date < SPLIT]),
                                 ("2021-oggi", tr[tr.entry_date >= SPLIT]), ("tutto", tr)):
                rows.append({"ticker": t, "gruppo": GROUP[t], "strategia": name,
                             "periodo": period, **stats(part)})
    allt = pd.concat(per_trade, ignore_index=True)
    allt.to_csv(out_dir / "trade.csv", index=False)
    by_ticker = pd.DataFrame(rows)
    by_ticker.to_csv(out_dir / "strategie_per_ticker.csv", index=False)

    def agg(g: pd.DataFrame) -> pd.Series:
        return pd.Series(stats(g))

    by_group = allt.groupby(["strategia", "gruppo"]).apply(agg, include_groups=False)
    allt["periodo"] = np.where(allt.entry_date < SPLIT, "2016-2020", "2021-oggi")
    by_period = allt.groupby(["strategia", "gruppo", "periodo"]).apply(
        agg, include_groups=False)[["trade", "vincenti_%", "attesa_%", "profit_factor"]]
    by_group.to_csv(out_dir / "strategie_per_gruppo.csv")
    by_period.to_csv(out_dir / "strategie_per_periodo.csv")

    print("Scarico le barre orarie (730 giorni) e a 15 minuti (60 giorni)...", flush=True)
    intra_rows, hb_rows = [], []
    hourly = download(TICKERS, period="730d", interval="1h")
    m15 = download(TICKERS, period="60d", interval="15m")
    for t in TICKERS:
        row = {"gruppo": GROUP[t], "costo_giro_%": 100 * round_trip_cost(t)}
        for label, src in (("1h", hourly), ("15m", m15)):
            if t in src:
                for k, v in intraday_profile(t, src[t]).items():
                    row[f"{label} {k}"] = v
        intra_rows.append(pd.Series(row, name=t))
        if t in hourly and t in daily:
            for variant, s in hourly_bollinger(t, hourly[t], daily[t]).items():
                hb_rows.append({"ticker": t, "gruppo": GROUP[t], "variante": variant, **s})
    intra = pd.DataFrame(intra_rows)
    intra.to_csv(out_dir / "intraday.csv")
    hb = pd.DataFrame(hb_rows)
    hb.to_csv(out_dir / "bollinger_orario.csv", index=False)

    with open(out_dir / "riepilogo.md", "w", encoding="utf-8") as f:
        f.write("## Profili\n\n" + fmt(prof) + "\n\n")
        f.write("## Strategie per gruppo (tutto il periodo)\n\n" + fmt(by_group) + "\n\n")
        f.write("## Strategie per periodo\n\n" + fmt(by_period) + "\n\n")
        f.write("## Intraday\n\n" + fmt(intra) + "\n\n")
        f.write("## Bollinger orario\n\n" + fmt(hb, index=False) + "\n")
    print(f"Fatto. File in {out_dir}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("research/output"))
