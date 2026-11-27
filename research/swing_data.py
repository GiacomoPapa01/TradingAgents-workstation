"""Scaricamento dati storici giornalieri per la ricerca swing (snapshot 2026-11-27).

Solo scaricamento e controlli di qualita'. Nessuna analisi, nessuna strategia.
Un ticker alla volta, pausa di 0.3 s tra le richieste, un retry per ticker.
I CSV gia' presenti non vengono riscaricati. Gli UCITS sono copiati dallo
snapshot del bot (nessun nuovo download) e sottoposti agli stessi controlli.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

START = "2005-01-03"
END_EXCL = "2026-11-28"  # yfinance: end esclusivo, quindi include il 2026-11-27
PAUSE_S = 0.3
OUT_DIR = Path(r"C:\Users\gaiak\.tradingagents\ricerca\swing\snapshot-20261127")
UCITS_SRC = Path(r"C:\Users\gaiak\.tradingagents\bot\data\snapshot-20261127")
COLUMNS = ["Date", "Open", "High", "Low", "Close", "Volume"]

GROUPS = {
    "azioni": ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "AVGO", "TSLA", "JPM", "V", "MA", "UNH", "XOM", "JNJ", "PG", "HD", "COST", "WMT", "KO", "PEP", "MRK", "ABBV", "LLY", "CVX", "BAC", "CRM", "ORCL", "NFLX", "AMD", "ADBE", "CSCO", "TMO", "MCD", "ABT", "DIS", "CAT", "GE", "IBM", "QCOM", "TXN", "INTU", "AMGN", "HON", "LOW", "NKE", "SBUX", "BA", "T", "VZ", "PFE", "INTC"],
    "settoriali": ["XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLI", "XLU", "XLB", "XLRE", "XLC"],
    "indice_paese_materie": ["SPY", "QQQ", "IWM", "DIA", "EFA", "EEM", "VGK", "EWJ", "EWG", "EWZ", "FXI", "TLT", "IEF", "GLD", "SLV", "USO"],
    "macro": ["^VIX", "^IRX"],
}
FILE_NAME = {"^VIX": "_VIX", "^IRX": "_IRX"}
UCITS = [
    "CSPX.L", "IWDA.AS", "EIMI.L", "CNDX.L", "EXS1.DE", "VGWD.DE", "XY4P.DE",
    "EXSA.DE", "IGLN.L", "IUSN.DE", "EUNA.DE", "EURUSD_X",
]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fetch(ticker: str) -> pd.DataFrame:
    import yfinance as yf

    df = yf.Ticker(ticker).history(start=START, end=END_EXCL, auto_adjust=True)
    if df is None or df.empty:
        raise RuntimeError("nessuna riga restituita da Yahoo")
    df = df[["Open", "High", "Low", "Close", "Volume"]].copy()
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    df.index = idx.normalize()
    df.index.name = "Date"
    df = df.reset_index()
    df["Date"] = df["Date"].dt.strftime("%Y-%m-%d")
    return df[COLUMNS]


def download_one(ticker: str, name: str, errors: list[str]) -> str:
    path = OUT_DIR / f"{name}.csv"
    if path.exists():
        return "esistente"
    for attempt in (1, 2):  # primo tentativo + un solo retry
        try:
            df = fetch(ticker)
            df.to_csv(path, index=False, lineterminator="\n")
            time.sleep(PAUSE_S)
            return "ok" if attempt == 1 else "ok_al_retry"
        except Exception as exc:  # noqa: BLE001 - errore registrato, non fatale
            errors.append(f"tentativo {attempt}: {type(exc).__name__}: {exc}")
            time.sleep(PAUSE_S)
    return "fallito"


def quality_row(path: Path, ticker: str, group: str) -> dict:
    df = pd.read_csv(path)
    if list(df.columns) != COLUMNS:
        raise ValueError(f"colonne inattese: {list(df.columns)}")
    df["Date"] = pd.to_datetime(df["Date"])
    df = df.sort_values("Date").reset_index(drop=True)

    prices = ["Open", "High", "Low", "Close"]
    bad_px = (df[prices].isna() | (df[prices] <= 0)).any(axis=1)
    ohlc_bad = (
        (df["High"] < df["Low"]) | (df["Close"] < df["Low"]) | (df["Close"] > df["High"])
    )
    ret = (df["Close"] / df["Close"].shift(1) - 1).replace([np.inf, -np.inf], np.nan)
    absret = ret.abs()
    if absret.notna().any():
        i = absret.idxmax()
        max_abs_pct = round(float(absret[i]) * 100, 2)
        max_date = df.loc[i, "Date"].strftime("%Y-%m-%d")
    else:
        max_abs_pct, max_date = float("nan"), ""

    d = df["Date"].values.astype("datetime64[D]")
    if len(d) > 1:
        gaps = np.clip(np.busday_count(d[:-1] + np.timedelta64(1, "D"), d[1:]), 0, None)
    else:
        gaps = np.array([0])
    bdays = pd.bdate_range(df["Date"].min(), df["Date"].max())
    n_missing = int((~bdays.isin(df["Date"])).sum())

    return {
        "ticker": ticker,
        "gruppo": group,
        "righe_totali": len(df),
        "giorni_feriali_mancanti": n_missing,
        "righe_volume_zero": int((df["Volume"] == 0).sum()),
        "righe_prezzi_nulli_o_non_positivi": int(bad_px.sum()),
        "righe_ohlc_incoerenti": int(ohlc_bad.sum()),
        "righe_data_duplicata": int(df["Date"].duplicated().sum()),
        "salto_max_abs_pct": max_abs_pct,
        "data_salto_max": max_date,
        "salti_oltre_25pct": int((absret > 0.25).sum()),
        "buchi_oltre_5gg_lavorativi": int((gaps > 5).sum()),
        "max_buco_gg_lavorativi": int(gaps.max()),
    }


def main() -> None:
    t0 = time.time()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ucits_dir = OUT_DIR / "ucits"
    ucits_dir.mkdir(exist_ok=True)

    # entries: (gruppo, chiave, path_locale, file_relativo, errori)
    entries = []
    status: dict[str, str] = {}

    for group, tickers in GROUPS.items():
        for t in tickers:
            name = FILE_NAME.get(t, t)
            errs: list[str] = []
            status[name] = download_one(t, name, errs)
            print(f"{group:22s} {t:10s} -> {status[name]}", flush=True)
            entries.append((group, name, OUT_DIR / f"{name}.csv", f"{name}.csv", errs))

    for t in UCITS:
        src = UCITS_SRC / f"{t}.csv"
        dst = ucits_dir / f"{t}.csv"
        errs = []
        try:
            if not dst.exists():
                shutil.copy2(src, dst)
                status[t] = "copiato_da_bot"
            else:
                status[t] = "esistente"
            if sha256(src) != sha256(dst):
                errs.append("sha256 copia diverso dalla sorgente")
        except Exception as exc:  # noqa: BLE001
            errs.append(f"copia: {type(exc).__name__}: {exc}")
            status[t] = "fallito"
        print(f"{'ucits':22s} {t:10s} -> {status[t]}", flush=True)
        entries.append(("ucits", t, dst, f"ucits/{t}.csv", errs))

    manifest_tickers = {}
    quality_rows = []
    for group, key, path, rel, errs in entries:
        if not path.exists():
            manifest_tickers[key] = {
                "gruppo": group, "file": rel, "prima_data": None, "ultima_data": None,
                "righe": 0, "sha256": None, "errori": errs or ["file assente"],
            }
            continue
        df = pd.read_csv(path, usecols=["Date"])
        manifest_tickers[key] = {
            "gruppo": group,
            "file": rel,
            "prima_data": str(df["Date"].min()),
            "ultima_data": str(df["Date"].max()),
            "righe": int(len(df)),
            "sha256": sha256(path),
            "errori": errs,
        }
        quality_rows.append(quality_row(path, key, group))

    manifest = {
        "snapshot": "20261127",
        "generato": datetime.now().isoformat(timespec="seconds"),
        "periodo_richiesto": [START, "2026-11-27"],
        "fonte": "Yahoo Finance via yfinance Ticker.history(auto_adjust=True); UCITS da snapshot bot",
        "nota": "giorni_feriali_mancanti include le festivita' di borsa",
        "ticker": manifest_tickers,
    }
    (OUT_DIR / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    pd.DataFrame(quality_rows).to_csv(OUT_DIR / "qualita.csv", index=False, lineterminator="\n")

    ok = [k for k, v in status.items() if v in ("ok", "ok_al_retry")]
    ex = [k for k, v in status.items() if v in ("esistente", "copiato_da_bot")]
    ko = [k for k, v in status.items() if v == "fallito"]
    print(f"scaricati ok: {len(ok)} {ok}")
    print(f"esistenti/copiati: {len(ex)}")
    print(f"falliti: {len(ko)} {ko}")
    print(f"tempo: {time.time() - t0:.1f} s")


if __name__ == "__main__":
    main()
