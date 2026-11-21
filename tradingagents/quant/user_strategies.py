"""The folder of your own strategies: created with a readable example the first time."""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

README = """\
LE TUE STRATEGIE
================
Ogni file .py in questa cartella e' una strategia tua. Compare da sola nella scheda
"Strategie" della dashboard (premi "Rileggi i file" dopo aver salvato una modifica).

Una strategia e' una funzione che riceve i prezzi (una riga per giorno, una colonna per
titolo) e restituisce i PESI che vuoi avere: numeri tra 0 e 1, la somma di ogni riga al
massimo 1 (il resto resta in liquidita'). Una decisione presa nel giorno t puo' usare solo
i prezzi fino a t: il backtest la esegue il giorno dopo.

Guarda esempio_momentum.py: e' una strategia completa da copiare e cambiare. I file il cui
nome inizia con _ vengono ignorati. Se un file ha un errore, la dashboard lo segnala e
continua con gli altri.

Strumenti utili da  tradingagents.quant.strategies :
  strategy(...)        il decoratore che registra la tua funzione
  Param(...)           un parametro regolabile dalla pagina (nome, etichetta, valore, min, max, passo)
  period_ends(idx, f)  posizioni dei giorni di ribilanciamento ("monthly", "quarterly", "yearly")
  decisions(...)       trasforma "cosa voglio a ogni scadenza" nella tabella dei pesi
Indicatori pronti in  tradingagents.quant.indicators  (sma, roc, momentum, rsi, atr, ...).
"""

EXAMPLE = '''\
"""Momentum con filtro di trend: compra i titoli piu' forti, ma solo se sono sopra la media lunga.

A ogni scadenza classifica i titoli per rendimento degli ultimi `lookback` giorni, prende i
primi `top_n` e li tiene in parti uguali. Un titolo sotto la sua media mobile a `trend` giorni
non viene comprato: quella parte resta in liquidita'. E' un esempio da copiare e cambiare.
"""

import numpy as np

from tradingagents.quant import indicators as ind
from tradingagents.quant.strategies import Param, decisions, period_ends, strategy


@strategy(
    key="momentum_con_trend",                      # nome interno: lettere, numeri e _
    label="Momentum con filtro di trend",
    description=(
        "Tiene in parti uguali i titoli con il rendimento migliore negli ultimi mesi, ma solo "
        "quelli che stanno sopra la loro media mobile lunga. Se nessuno la supera resta in liquidita'."
    ),
    scope="multi",                                 # "multi" = sceglie tra piu' titoli, "single" = uno solo
    params=(
        Param("top_n", "Quanti titoli tenere", 3, 1, 50, 1),
        Param("lookback", "Giorni di osservazione", 126, 5, 504, 1),
        Param("trend", "Media mobile del filtro (giorni)", 200, 20, 400, 1),
        Param("rebalance", "Riclassifica ogni", "monthly", choices=("monthly", "quarterly", "yearly")),
    ),
)
def build(prices, top_n, lookback, trend, rebalance):
    score = np.column_stack([ind.roc(prices[c], lookback).to_numpy() for c in prices.columns])
    above = np.column_stack([(prices[c] > ind.sma(prices[c], trend)).to_numpy() for c in prices.columns])
    m = prices.shape[1]

    def choose(i):                                 # i = posizione del giorno di decisione
        row = score[i]
        if np.isnan(row).any():
            return None                            # storico ancora troppo corto: nessuna decisione
        weights = np.zeros(m)
        ranked = [j for j in np.argsort(-row, kind="stable") if above[i, j]][:top_n]
        for j in ranked:
            weights[j] = 1.0 / top_n               # i posti non riempiti restano in liquidita'
        return weights

    return decisions(prices, period_ends(prices.index, rebalance), choose, keep_all=False)
'''


def ensure_folder(folder: str | Path) -> Path:
    """Create the folder with the README and the example if it does not exist yet."""
    folder = Path(folder)
    if not folder.exists():
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "LEGGIMI.txt").write_text(README, encoding="utf-8")
        (folder / "esempio_momentum.py").write_text(EXAMPLE, encoding="utf-8")
    return folder


# --------------------------------------------------------------------------- saved strategies

SAVED_FILE = "mie_strategie.json"


def _slug(name: str) -> str:
    out = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return out[:40]


class SavedStrategies:
    """Your strategies with the parameters, tickers and budget you chose, in one JSON file.

    A saved strategy is a rule (built-in or from your folder) plus a choice of tickers, values
    for its parameters and the dollars you assign to it. It is what you backtest again and
    what proposes orders for your eToro account.
    """

    def __init__(self, folder: str | Path) -> None:
        self.path = Path(folder) / SAVED_FILE
        self._lock = threading.Lock()

    def _read(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []

    def _write(self, rows: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".saved-", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(rows, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def list(self) -> list[dict]:
        with self._lock:
            return self._read()

    def get(self, sid: str) -> dict:
        for row in self.list():
            if row.get("id") == sid:
                return row
        raise KeyError(sid)

    def save(self, *, name: str, key: str, tickers: list[str], params: dict[str, Any],
             budget_usd: float, note: str = "", sid: str | None = None) -> dict:
        name = str(name or "").strip()
        if not 1 <= len(name) <= 60:
            raise ValueError("Dai un nome alla strategia (da 1 a 60 caratteri).")
        if not tickers:
            raise ValueError("Indica almeno un titolo.")
        if isinstance(budget_usd, bool) or not isinstance(budget_usd, (int, float)) or not 0 < budget_usd <= 1e9:
            raise ValueError("Il budget deve essere un importo in dollari maggiore di zero.")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            rows = self._read()
            if sid is None:
                base = _slug(name) or "strategia"
                sid, n = base, 2
                taken = {r.get("id") for r in rows}
                while sid in taken:
                    sid, n = f"{base}-{n}", n + 1
            old = next((r for r in rows if r.get("id") == sid), None)
            row = {"id": sid, "name": name, "key": key, "tickers": list(tickers),
                   "params": dict(params), "budget_usd": float(budget_usd), "note": str(note)[:300],
                   "created": (old or {}).get("created", now), "updated": now}
            self._write([r for r in rows if r.get("id") != sid] + [row])
            return row

    def delete(self, sid: str) -> None:
        with self._lock:
            rows = self._read()
            kept = [r for r in rows if r.get("id") != sid]
            if len(kept) == len(rows):
                raise KeyError(sid)
            self._write(kept)
