"""Ticker validation shared by the store, the universes and the dashboard."""

from __future__ import annotations

import re

from tradingagents.dataflows.symbol_utils import normalize_symbol

# Yahoo symbols: letters, digits, dot, dash, equals, caret (^GSPC, GC=F, EURUSD=X, BRK-B, ENI.MI).
TICKER_RE = re.compile(r"^[A-Z0-9^][A-Z0-9.\-=^]{0,19}$")


def normalise_ticker(raw: str) -> str:
    """The canonical Yahoo symbol for what a user typed, or ``ValueError``.

    Strips and upper-cases, maps broker aliases (``XAUUSD`` to ``GC=F``,
    ``BTCUSD`` to ``BTC-USD``...) and rejects anything that is not a plausible
    symbol, so the result is always safe to show, to store and to send to
    Yahoo.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Ticker mancante: scrivi un simbolo, per esempio NVDA, ENI.MI o BTC-USD.")
    ticker = normalize_symbol(raw.strip().upper())
    # A trailing dot is never a Yahoo symbol, and on Windows "ABC." and "ABC" are the same folder.
    if not TICKER_RE.match(ticker) or set(ticker) <= {".", "-", "=", "^"} or ticker.endswith("."):
        raise ValueError(
            f"Ticker non valido: {raw.strip()!r}. Usa lettere, numeri, punto, trattino, "
            "= oppure ^ (per esempio NVDA, ENI.MI, BTC-USD, ^GSPC)."
        )
    return ticker
