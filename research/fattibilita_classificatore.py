"""Fattibilità di un classificatore che riconosce i trade buoni, con i costi eToro.

Domanda: un modello che guarda momentum, trend, volumi (OBV), volatilità e
contesto di mercato riesce a dire in anticipo se un acquisto toccherà prima
il take profit o lo stop loss, abbastanza spesso da pagare i costi?

Etichetta ("triple barrier"): acquisto all'apertura del giorno dopo il segnale,
take profit +1,5 ATR, stop loss -1,5 ATR, al massimo 20 barre. 1 = prima il
take profit, 0 = prima lo stop o scadenza. Se nella stessa barra toccano
entrambi, conta lo stop.

Modelli: regressione logistica, gradient boosting (alberi), rete neurale MLP.
Validazione walk-forward: per ogni anno 2019-2026 il modello si allena solo sui
dati precedenti (con 35 giorni di distacco, perché le etichette guardano 20
barre avanti) e viene giudicato sull'anno dopo, che non ha mai visto.

In più, sullo stesso universo allargato: le cinque regole swing di
esplorazione_strategie.py con i costi nuovi, e il costo intraday dei CFD.

Solo dati Yahoo, nessuna chiamata a modelli linguistici, nessun ordine.
Richiede scikit-learn (non è tra le dipendenze del progetto):
    pip install scikit-learn
Uso:
    .venv/Scripts/python.exe research/fattibilita_classificatore.py [cartella_output]
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import costi_etoro as ce
import esplorazione_strategie as es
import numpy as np
import pandas as pd
import yfinance as yf
from numpy.lib.stride_tricks import sliding_window_view

try:
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import roc_auc_score
    from sklearn.neural_network import MLPClassifier
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
except ImportError:  # pragma: no cover - messaggio per chi lancia lo script
    sys.exit("Serve scikit-learn: pip install scikit-learn")

ROOT = Path(__file__).resolve().parents[1]
UNIVERSES = ROOT / "tradingagents" / "market" / "universes"
START = "2012-01-01"
SPLIT = pd.Timestamp("2021-01-01")
TEST_YEARS = range(2019, 2027)
EMBARGO = pd.Timedelta(days=35)
STEP = 5  # una riga ogni 5 barre per strumento: etichette meno sovrapposte
K_TP, K_SL, HORIZON = 1.5, 1.5, 20

CFD = {
    "cfd_indici": ["^GSPC", "^NDX", "^DJI", "^GDAXI", "^STOXX50E", "FTSEMIB.MI", "^FTSE", "^N225"],
    "cfd_valute": ["EURUSD=X", "GBPUSD=X", "USDJPY=X", "AUDUSD=X", "USDCHF=X"],
    "cfd_metalli": ["GC=F", "SI=F"],
    "cfd_energia": ["CL=F", "NG=F"],
}


def read_universe(name: str) -> list[str]:
    return pd.read_csv(UNIVERSES / f"{name}.csv")["ticker"].dropna().astype(str).tolist()


def build_universe() -> dict[str, str]:
    """ticker -> classe di costo."""
    cls: dict[str, str] = {}
    for t in read_universe("etf_core"):
        cls[t] = "etf_ucits" if "." in t else "etf_usa_cfd"
    for t in read_universe("sp500") + read_universe("nasdaq100"):
        cls.setdefault(t, "azioni_usa")
    for t in read_universe("ftse_mib"):
        cls[t] = "azioni_ita"
    for t in read_universe("crypto"):
        cls[t] = "cripto"
    for c, ts in CFD.items():
        for t in ts:
            cls[t] = c
    return cls


def download_daily(tickers: list[str]) -> dict[str, pd.DataFrame]:
    out: dict[str, pd.DataFrame] = {}
    for i in range(0, len(tickers), 100):
        chunk = tickers[i:i + 100]
        raw = yf.download(chunk, start=START, interval="1d", group_by="ticker",
                          auto_adjust=True, progress=False, threads=True)
        missing = [t for t in chunk if t not in raw.columns.get_level_values(0)
                   or raw[t]["Close"].dropna().empty]
        if len(missing) > 10:  # probabile limite di Yahoo: un secondo tentativo più lento
            time.sleep(20)
            again = yf.download(missing, start=START, interval="1d", group_by="ticker",
                                auto_adjust=True, progress=False, threads=False)
            raw = raw.drop(columns=missing, level=0, errors="ignore").join(again, how="outer")
        for t in chunk:
            try:
                d = raw[t][["Open", "High", "Low", "Close", "Volume"]]
            except KeyError:
                continue
            d = d.dropna(subset=["Open", "High", "Low", "Close"])
            d = d[(d[["Open", "High", "Low", "Close"]] > 0).all(axis=1)].copy()
            if len(d) < 400:
                continue
            # barre sporche di Yahoo: massimo e minimo devono contenere apertura e chiusura
            d["High"] = d[["Open", "High", "Low", "Close"]].max(axis=1)
            d["Low"] = d[["Open", "High", "Low", "Close"]].min(axis=1)
            d.index = pd.DatetimeIndex(d.index).tz_localize(None).normalize()
            out[t] = d[~d.index.duplicated()]
        print(f"  scaricati {min(i + 100, len(tickers))}/{len(tickers)}", flush=True)
    return out


# ---------------------------------------------------------------- caratteristiche

def adx(h: pd.Series, lo: pd.Series, c: pd.Series, atr: pd.Series, n: int = 14):
    up, dn = h.diff(), -lo.diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=c.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=c.index)
    pdi = 100 * pdm.ewm(alpha=1 / n, adjust=False).mean() / atr
    mdi = 100 * mdm.ewm(alpha=1 / n, adjust=False).mean() / atr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False).mean(), (pdi - mdi)


def features(d: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
    """Solo informazioni note alla chiusura della barra t."""
    o, h, lo, c, v = (d[k] for k in ("Open", "High", "Low", "Close", "Volume"))
    atr = es.atr(d)
    lr = np.log(c).diff()
    vol20 = lr.rolling(20).std()
    f = pd.DataFrame(index=d.index)
    for n in (1, 5, 20, 60, 120, 250):
        f[f"mom_{n}"] = np.log(c / c.shift(n)) / (vol20 * np.sqrt(n))
    for n in (20, 50, 200):
        f[f"dist_sma{n}"] = (c - c.rolling(n).mean()) / atr
    sma50 = c.rolling(50).mean()
    f["pendenza_sma50"] = (sma50 - sma50.shift(10)) / atr
    f["rsi2"] = es.rsi(c, 2)
    f["rsi14"] = es.rsi(c, 14)
    mid, sd = c.rolling(20).mean(), c.rolling(20).std()
    f["bollinger_pctb"] = (c - (mid - 2 * sd)) / (4 * sd)
    bw = 4 * sd / mid
    f["bollinger_larghezza"] = bw / bw.rolling(120).mean()
    f["atr_pct"] = atr / c
    f["vol_rapporto"] = vol20 / lr.rolling(120).std()
    f["dist_max250"] = (c - h.rolling(250).max()) / atr
    f["dist_min250"] = (c - lo.rolling(250).min()) / atr
    hh, ll = h.rolling(20).max(), lo.rolling(20).min()
    f["donchian_pos"] = (c - ll) / (hh - ll)
    vmean = v.rolling(20).mean().where(lambda x: x > 0)
    f["volume_rel"] = np.log((v + 1) / (vmean + 1))
    obv = (np.sign(c.diff()).fillna(0) * v).cumsum()
    f["obv_pendenza"] = (obv - obv.shift(20)) / (vmean * 20)
    f["adx14"], f["di_diff"] = adx(h, lo, c, atr)
    f["gap"] = (o - c.shift(1)) / atr
    f["pos_nella_barra"] = (c - lo) / (h - lo)
    # RSI e ADX vanno da 0 a 100: il taglio a +-100 tocca solo i valori assurdi
    f = f.replace([np.inf, -np.inf], np.nan).clip(-100, 100)
    return f, atr


def market_context(daily: dict[str, pd.DataFrame]) -> pd.DataFrame:
    spy, vix = daily["SPY"], yf.download("^VIX", start=START, interval="1d",
                                         auto_adjust=True, progress=False)
    vix_c = vix["Close"].squeeze()
    vix_c.index = pd.DatetimeIndex(vix_c.index).tz_localize(None).normalize()
    c = spy["Close"]
    lr = np.log(c).diff()
    ctx = pd.DataFrame(index=spy.index)
    ctx["spy_mom20"] = np.log(c / c.shift(20)) / (lr.rolling(20).std() * np.sqrt(20))
    ctx["spy_dist_sma200"] = (c - c.rolling(200).mean()) / es.atr(spy)
    ctx["vix"] = vix_c.reindex(ctx.index).ffill()
    ctx["vix_var5"] = np.log(ctx["vix"] / ctx["vix"].shift(5))
    return ctx


# ---------------------------------------------------------------- etichette

def barrier_labels(d: pd.DataFrame, atr: pd.Series) -> pd.DataFrame:
    """Esito di un acquisto all'apertura di t+1 con take profit e stop in ATR."""
    o, h, lo, c = (d[k].to_numpy(float) for k in ("Open", "High", "Low", "Close"))
    n = len(d)
    out = pd.DataFrame(index=d.index, columns=["label", "ret", "bars", "nights"], dtype=float)
    m = n - HORIZON
    if m <= 0:
        return out
    entry = o[1:m + 1]
    a = atr.to_numpy(float)[:m]
    tp, sl = entry + K_TP * a, entry - K_SL * a
    win_h = sliding_window_view(h[1:], HORIZON)[:m]
    win_l = sliding_window_view(lo[1:], HORIZON)[:m]
    win_o = sliding_window_view(o[1:], HORIZON)[:m]
    win_c = sliding_window_view(c[1:], HORIZON)[:m]
    hit_tp, hit_sl = win_h >= tp[:, None], win_l <= sl[:, None]
    big = HORIZON + 1
    ftp = np.where(hit_tp.any(1), hit_tp.argmax(1), big)
    fsl = np.where(hit_sl.any(1), hit_sl.argmax(1), big)
    sl_first = (fsl < big) & (fsl <= ftp)
    tp_first = (ftp < big) & (ftp < fsl)
    rows = np.arange(m)
    ft, fs = np.minimum(ftp, HORIZON - 1), np.minimum(fsl, HORIZON - 1)
    exit_px = np.where(tp_first, np.maximum(win_o[rows, ft], tp),
                       np.where(sl_first, np.minimum(win_o[rows, fs], sl), win_c[:, -1]))
    bars = np.where(tp_first, ft + 1, np.where(sl_first, fs + 1, HORIZON))
    dates = d.index.to_numpy()
    nights = (dates[rows + bars] - dates[rows + 1]) / np.timedelta64(1, "D")
    ok = np.isfinite(a) & (a > 0)
    out.iloc[:m, 0] = np.where(ok, tp_first.astype(float), np.nan)
    out.iloc[:m, 1] = np.where(ok, exit_px / entry - 1, np.nan)
    out.iloc[:m, 2] = bars
    out.iloc[:m, 3] = nights
    return out


def build_dataset(daily: dict[str, pd.DataFrame], cls: dict[str, str],
                  ctx: pd.DataFrame) -> pd.DataFrame:
    parts = []
    for t, d in daily.items():
        f, atr = features(d)
        lab = barrier_labels(d, atr)
        x = f.join(lab)
        x = x.join(ctx.reindex(x.index, method="ffill"))
        x["ticker"], x["classe"] = t, cls[t]
        x["riga"] = np.arange(len(x))
        x = x[(x["riga"] % STEP == 0) & x["label"].notna() & x["dist_sma200"].notna()]
        parts.append(x)
    df = pd.concat(parts)
    df.index.name = "date"
    df = df.reset_index()
    rt = df["classe"].map(ce.round_trip)
    over = np.array([ce.overnight(k, n) for k, n in zip(df["classe"], df["nights"], strict=True)])
    df["costo"] = rt + over
    df["netto"] = df["ret"] - df["costo"]
    return df


# ---------------------------------------------------------------- modelli

def make_models() -> dict[str, object]:
    return {
        "logistica": make_pipeline(SimpleImputer(strategy="median"), StandardScaler(),
                                   LogisticRegression(C=0.5, max_iter=1000)),
        "alberi (gradient boosting)": HistGradientBoostingClassifier(
            learning_rate=0.05, max_iter=200, max_leaf_nodes=31, min_samples_leaf=200,
            l2_regularization=1.0, early_stopping=False, random_state=0),
        "rete neurale (MLP 64-32)": make_pipeline(
            SimpleImputer(strategy="median"), StandardScaler(),
            MLPClassifier(hidden_layer_sizes=(64, 32), alpha=1e-3, batch_size=1024,
                          learning_rate_init=1e-3, max_iter=60, early_stopping=True,
                          validation_fraction=0.1, n_iter_no_change=6, random_state=0)),
    }


def walk_forward(df: pd.DataFrame, feat_cols: list[str]) -> tuple[pd.DataFrame, pd.Series]:
    onehot = pd.get_dummies(df["classe"], prefix="classe", dtype=float)
    X_all = pd.concat([df[feat_cols].astype("float32"), onehot.astype("float32")], axis=1)
    cols = list(X_all.columns)
    y_all = df["label"].astype(int).to_numpy()
    preds = []
    last_coef = None
    for year in TEST_YEARS:
        t0 = pd.Timestamp(f"{year}-01-01")
        test = (df["date"] >= t0) & (df["date"] < pd.Timestamp(f"{year + 1}-01-01"))
        train = df["date"] < t0 - EMBARGO
        if test.sum() == 0:
            continue
        Xtr, ytr = X_all[train].to_numpy(), y_all[train]
        Xte = X_all[test].to_numpy()
        res = df.loc[test, ["date", "ticker", "classe", "label", "ret", "netto", "costo",
                            "atr_pct", "dist_sma200", "mom_60"]].copy()
        res["anno"] = year
        for name, model in make_models().items():
            t1 = time.time()
            model.fit(Xtr, ytr)
            res[name] = model.predict_proba(Xte)[:, 1]
            print(f"  {year} {name}: {len(ytr)} righe di addestramento, "
                  f"{test.sum()} di prova, {time.time() - t1:.0f}s", flush=True)
            if name == "logistica":
                last_coef = pd.Series(model[-1].coef_[0], index=cols)
        preds.append(res)
    return pd.concat(preds, ignore_index=True), last_coef


def evaluate(p: pd.DataFrame, models: list[str]) -> dict[str, pd.DataFrame]:
    out = {}
    rows = []
    for m in models:
        auc_all = roc_auc_score(p["label"], p[m])
        per_year = p.groupby("anno").apply(lambda g, m=m: roc_auc_score(g["label"], g[m]),
                                           include_groups=False)
        rows.append({"modello": m, "AUC_tutto": auc_all, "AUC_min_anno": per_year.min(),
                     "AUC_max_anno": per_year.max()})
    out["auc"] = pd.DataFrame(rows)

    # migliore 10% delle probabilità, dentro ogni anno e ogni classe
    def top(g: pd.DataFrame, m: str) -> pd.DataFrame:
        return g[g[m] >= g[m].quantile(0.9)]

    rows = []
    rule = (p["dist_sma200"] > 0) & (p["mom_60"] > 0)
    for k, g in p.groupby("classe"):
        base = {"classe": ce.CLASSES[k].label, "righe": len(g),
                "costo_medio_%": 100 * g["costo"].mean(),
                "pareggio_%": 100 * (0.5 + g["costo"].mean() / (2 * K_TP * g["atr_pct"].median())),
                "tutti_TP_%": 100 * g["label"].mean(), "tutti_netto_%": 100 * g["netto"].mean()}
        r = g[rule.loc[g.index]]
        base["regola_TP_%"] = 100 * r["label"].mean() if len(r) else np.nan
        base["regola_netto_%"] = 100 * r["netto"].mean() if len(r) else np.nan
        for m in models:
            tg = g.groupby("anno", group_keys=False).apply(lambda x, m=m: top(x, m),
                                                           include_groups=False)
            short = m.split(" ")[0]
            base[f"{short}_top10_TP_%"] = 100 * tg["label"].mean()
            base[f"{short}_top10_netto_%"] = 100 * tg["netto"].mean()
        rows.append(base)
    out["per_classe"] = pd.DataFrame(rows)

    # calibrazione: la probabilità detta dal modello contro quella vera
    rows = []
    for m in models:
        q = pd.qcut(p[m], 10, labels=False, duplicates="drop")
        g = p.groupby(q).agg(prob_media=(m, "mean"), TP_vero=("label", "mean"),
                             netto=("netto", "mean"), righe=("label", "size"))
        g.insert(0, "modello", m)
        g.index.name = "decile"
        rows.append(g.reset_index())
    cal = pd.concat(rows)
    cal[["prob_media", "TP_vero", "netto"]] *= 100
    out["calibrazione"] = cal

    # stabilità: top 10% per anno, tutte le classi tranne le cripto
    rows = []
    nc = p[p["classe"] != "cripto"]
    for year, g in nc.groupby("anno"):
        row = {"anno": year, "tutti_TP_%": 100 * g["label"].mean(),
               "tutti_netto_%": 100 * g["netto"].mean()}
        for m in models:
            tg = g.groupby("classe", group_keys=False).apply(lambda x, m=m: top(x, m),
                                                             include_groups=False)
            short = m.split(" ")[0]
            row[f"{short}_top10_TP_%"] = 100 * tg["label"].mean()
            row[f"{short}_top10_netto_%"] = 100 * tg["netto"].mean()
        rows.append(row)
    out["per_anno"] = pd.DataFrame(rows)
    return out


# ---------------------------------------------------------------- regole sull'universo largo

def rules_wide(daily: dict[str, pd.DataFrame], cls: dict[str, str]) -> dict[str, pd.DataFrame]:
    trades = []
    for t, d in daily.items():
        k = cls[t]
        di = es.add_indicators(d)
        drift = float(d["Close"].pct_change().mean())
        for name, tr in es.strategies(di, cost=ce.round_trip(k)).items():
            if tr.empty:
                continue
            nights = (tr["exit_date"] - tr["entry_date"]).dt.days
            tr = tr.assign(ret=tr["ret"] - ce.overnight(k, nights), ticker=t, classe=k,
                           strategia=name)
            tr["eccesso"] = tr["ret"] - drift * tr["days"]
            trades.append(tr)
    allt = pd.concat(trades, ignore_index=True)
    allt["periodo"] = np.where(allt["entry_date"] < SPLIT, "fino al 2020", "dal 2021")

    def agg(g: pd.DataFrame) -> pd.Series:
        s = es.stats(g)
        s["oltre_mercato_%"] = 100 * g["eccesso"].mean()
        return pd.Series(s)

    by_cls = allt.groupby(["strategia", "classe"]).apply(agg, include_groups=False)
    by_per = allt.groupby(["strategia", "classe", "periodo"]).apply(
        lambda g: pd.Series({"trade": len(g), "attesa_%": 100 * g["ret"].mean(),
                             "oltre_mercato_%": 100 * g["eccesso"].mean()}),
        include_groups=False).unstack("periodo")
    share = (allt.groupby(["strategia", "classe", "ticker"])["eccesso"].mean() > 0) \
        .groupby(["strategia", "classe"]).agg(["sum", "size"])
    share["quota_%"] = 100 * share["sum"] / share["size"]
    return {"regole_per_classe": by_cls, "regole_per_periodo": by_per,
            "regole_quota_titoli": share, "trade": allt}


# ---------------------------------------------------------------- intraday CFD

def intraday_costs(cls: dict[str, str]) -> pd.DataFrame:
    tickers = [t for ts in CFD.values() for t in ts] + ["SPY", "QQQ", "AAPL", "NVDA", "BTC-USD"]
    rows = []
    for label, kw in (("1h", {"period": "730d", "interval": "1h"}),
                      ("15m", {"period": "60d", "interval": "15m"})):
        data = es.download(tickers, **kw)
        for t, d in data.items():
            day = pd.Series(d.index.date, index=d.index)
            r = np.log(d["Close"]).diff()
            r[(day != day.shift(1)).to_numpy()] = np.nan
            rng = float(((d["High"] - d["Low"]) / d["Close"]).median())
            cost = ce.round_trip(cls.get(t, "azioni_usa"))
            rows.append({"ticker": t, "classe": ce.CLASSES[cls.get(t, "azioni_usa")].label,
                         "barra": label, "costo_giro_%": 100 * cost, "range_barra_%": 100 * rng,
                         "costo_in_barre": cost / rng if rng > 0 else np.nan,
                         "autocorr": r.autocorr(1)})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- main

def main(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    cls = build_universe()
    print(f"Universo: {len(cls)} strumenti. Scarico i giornalieri dal {START}...", flush=True)
    daily = download_daily(list(cls))
    cls = {t: k for t, k in cls.items() if t in daily}
    counts = pd.Series(cls).map(lambda k: ce.CLASSES[k].label).value_counts()
    counts.to_csv(out_dir / "universo.csv")
    print(counts.to_string(), flush=True)

    print("Regole swing sull'universo largo...", flush=True)
    rw = rules_wide(daily, cls)
    rw["trade"].to_csv(out_dir / "regole_trade.csv", index=False)

    print("Costruisco il dataset per il classificatore...", flush=True)
    ctx = market_context(daily)
    df = build_dataset(daily, cls, ctx)
    feat_cols = [c for c in df.columns if c not in {
        "date", "ticker", "classe", "riga", "label", "ret", "bars", "nights", "costo", "netto"}]
    print(f"  {len(df)} righe, {len(feat_cols)} caratteristiche", flush=True)
    preds, coef = walk_forward(df, feat_cols)
    preds.to_csv(out_dir / "previsioni.csv", index=False)
    models = list(make_models())
    ev = evaluate(preds, models)

    print("Costi intraday...", flush=True)
    intra = intraday_costs(cls)

    with open(out_dir / "riepilogo_ml.md", "w", encoding="utf-8") as f:
        f.write(f"Durata {time.time() - t0:.0f}s, {len(df)} righe, caratteristiche: "
                f"{', '.join(feat_cols)}\n\n")
        f.write("## Universo\n\n" + es.fmt(counts.to_frame("strumenti")) + "\n\n")
        f.write("## Classificatore: AUC (0,5 = caso)\n\n" + es.fmt(ev["auc"], index=False) + "\n\n")
        f.write("## Classificatore per classe (test 2019-2026)\n\n"
                + es.fmt(ev["per_classe"], index=False) + "\n\n")
        f.write("## Classificatore per anno (senza cripto)\n\n"
                + es.fmt(ev["per_anno"], index=False) + "\n\n")
        f.write("## Calibrazione\n\n" + es.fmt(ev["calibrazione"], index=False) + "\n\n")
        top = coef.reindex(coef.abs().sort_values(ascending=False).index).head(15)
        f.write("## Pesi della logistica (ultimo anno, variabili standardizzate)\n\n"
                + es.fmt(top.to_frame("peso")) + "\n\n")
        f.write("## Regole swing per classe\n\n" + es.fmt(rw["regole_per_classe"]) + "\n\n")
        per = rw["regole_per_periodo"]
        per.columns = [f"{a} {b}" for a, b in per.columns]
        f.write("## Regole swing per periodo\n\n" + es.fmt(per) + "\n\n")
        f.write("## Regole: quota di titoli con valore oltre il mercato\n\n"
                + es.fmt(rw["regole_quota_titoli"]) + "\n\n")
        f.write("## Costo intraday\n\n" + es.fmt(intra, index=False) + "\n")
    print(f"Fatto in {time.time() - t0:.0f}s. File in {out_dir}", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("research/output_ml"))
