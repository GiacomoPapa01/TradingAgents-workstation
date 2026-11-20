"""Built-in ticker universes and the user's watchlists.

A universe is a curated list shipped with the project (an index, a set of
ETFs, the main cryptocurrencies); a watchlist is a named list the user keeps in
``<market root>/watchlists.json``. ``resolve`` turns whatever a person typed
(tickers, ``@universe``, ``#watchlist``, a text file) into a clean ticker list.
"""

from __future__ import annotations

import csv
import json
import os
import re
import tempfile
import threading
from collections.abc import Sequence
from pathlib import Path

from tradingagents import paths
from tradingagents.market.symbols import normalise_ticker

UNIVERSE_DIR = Path(__file__).resolve().parent / "universes"
_INDEX_FILE = "index.json"
_HEADER_FIELDS = {"ticker", "symbol", "simbolo"}


def _index() -> list[dict]:
    with open(UNIVERSE_DIR / _INDEX_FILE, encoding="utf-8") as fh:
        return json.load(fh)


def builtin_universes() -> list[dict]:
    """The shipped universes: key, label, description, count, as_of and source."""
    return [
        {k: entry.get(k) for k in ("key", "label", "description", "count", "as_of", "source")}
        for entry in _index()
    ]


def load_universe(key: str) -> list[dict]:
    """Constituents of a built-in universe: ticker, name and, when known, sector."""
    key = str(key).strip().lstrip("@").lower()
    entry = next((e for e in _index() if e["key"] == key), None)
    if entry is None:
        known = ", ".join(e["key"] for e in _index())
        raise ValueError(f"Universo sconosciuto: {key!r}. Universi disponibili: {known}.")
    rows: list[dict] = []
    with open(UNIVERSE_DIR / entry["file"], encoding="utf-8", newline="") as fh:
        for rec in csv.DictReader(fh):
            row = {"ticker": rec["ticker"].strip(), "name": (rec.get("name") or "").strip()}
            for extra in ("sector", "country", "currency"):
                value = (rec.get(extra) or "").strip()
                if value:
                    row[extra] = value
            rows.append(row)
    return rows


def _dedupe(tickers: Sequence[str]) -> list[str]:
    seen: dict[str, None] = {}
    for raw in tickers:
        seen.setdefault(normalise_ticker(raw), None)
    return list(seen)


def _lenient(values: list) -> list[str]:
    """Tickers from a hand-edited file: normalised and de-duplicated, unusable entries skipped."""
    seen: dict[str, None] = {}
    for raw in values:
        try:
            seen.setdefault(normalise_ticker(raw), None)
        except ValueError:
            continue
    return list(seen)


class Watchlists:
    """Named ticker lists persisted as JSON, written atomically."""

    def __init__(self, root: str | os.PathLike | None = None):
        self.root = Path(root) if root is not None else paths.market_dir()
        self.path = self.root / "watchlists.json"
        self._lock = threading.RLock()

    def _read(self) -> dict[str, list[str]]:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            str(name): _lenient(value)
            for name, value in data.items()
            if isinstance(value, list)
        }

    def _write(self, data: dict[str, list[str]]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".watchlists-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @staticmethod
    def _clean_name(name: str) -> str:
        cleaned = " ".join(name.strip().lstrip("#").split()) if isinstance(name, str) else ""
        if not cleaned:
            raise ValueError("Nome della lista mancante: scegli un nome per la watchlist.")
        return cleaned

    def _lookup(self, data: dict[str, list[str]], name: str) -> str | None:
        wanted = self._clean_name(name)
        if wanted in data:
            return wanted
        folded = wanted.casefold()
        return next((n for n in data if n.casefold() == folded), None)

    def names(self) -> list[str]:
        """Names of the saved lists, sorted."""
        with self._lock:
            return sorted(self._read(), key=str.casefold)

    def get(self, name: str) -> list[str]:
        """Tickers of a list (names match ignoring case); ``ValueError`` when it does not exist."""
        with self._lock:
            data = self._read()
            found = self._lookup(data, name)
            if found is None:
                raise ValueError(f"Watchlist inesistente: {self._clean_name(name)!r}.")
            return list(data[found])

    def save(self, name: str, tickers: Sequence[str]) -> list[str]:
        """Create or replace a list; tickers are normalised and de-duplicated, order kept."""
        if isinstance(tickers, str):
            tickers = [tickers]
        cleaned = _dedupe(tickers)
        with self._lock:
            data = self._read()
            key = self._lookup(data, name) or self._clean_name(name)
            data[key] = cleaned
            self._write(data)
        return list(cleaned)

    def add(self, name: str, ticker: str) -> list[str]:
        """Append a ticker (creating the list when needed); an existing ticker is not repeated."""
        symbol = normalise_ticker(ticker)
        with self._lock:
            data = self._read()
            key = self._lookup(data, name) or self._clean_name(name)
            current = data.get(key, [])
            if symbol not in current:
                current = [*current, symbol]
            data[key] = current
            self._write(data)
            return list(current)

    def remove(self, name: str, ticker: str) -> list[str]:
        """Drop a ticker from a list; removing one that is not there is not an error."""
        symbol = normalise_ticker(ticker)
        with self._lock:
            data = self._read()
            key = self._lookup(data, name)
            if key is None:
                raise ValueError(f"Watchlist inesistente: {self._clean_name(name)!r}.")
            data[key] = [t for t in data[key] if t != symbol]
            self._write(data)
            return list(data[key])

    def delete(self, name: str) -> None:
        """Delete a list; a list that does not exist is ignored."""
        with self._lock:
            data = self._read()
            key = self._lookup(data, name)
            if key is not None:
                del data[key]
                self._write(data)


def _tokens(spec: str | Sequence[str] | None) -> list[str]:
    if spec is None:
        return []
    if isinstance(spec, str):
        return [t.strip() for t in spec.split(",") if t.strip()]
    out: list[str] = []
    for item in spec:
        if isinstance(item, str):
            out.extend(_tokens(item))
        elif item is None or (isinstance(item, float) and item != item):
            continue
        else:
            raise ValueError(f"Ticker non valido: {item!r}. Scrivi i ticker come testo, "
                             "per esempio NVDA o ENI.MI.")
    return out


def _looks_like_path(token: str) -> bool:
    return any(c in token for c in ("/", "\\")) or token.lower().endswith((".txt", ".lst", ".csv"))


def _read_ticker_file(token: str) -> list[str]:
    path = Path(token).expanduser()
    if not path.is_file():
        raise ValueError(f"File non trovato: {token!r}. Indica un file di testo con un ticker per riga.")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"Impossibile leggere il file {token!r}: {exc}") from exc
    if path.suffix.lower() == ".csv":
        return _csv_tickers(text)
    out: list[str] = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        out.extend(part.strip() for part in re.split(r"[,;]", line) if part.strip())
    return out


def _csv_tickers(text: str) -> list[str]:
    """The ticker column of a CSV table: the one headed ticker/symbol, else the first column."""
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    if not lines:
        return []
    delimiter = max((",", ";", "\t"), key=lines[0].count)
    rows = [[cell.strip() for cell in row] for row in csv.reader(lines, delimiter=delimiter)]
    rows = [row for row in rows if any(row)]
    if not rows:
        return []
    column = 0
    header = [cell.lower() for cell in rows[0]]
    named = [i for i, cell in enumerate(header) if cell in _HEADER_FIELDS]
    if named:
        column, rows = named[0], rows[1:]
    return [row[column] for row in rows if len(row) > column and row[column]]


def resolve(spec: str | Sequence[str], watchlists: Watchlists | None = None) -> list[str]:
    """Normalised, de-duplicated tickers for a mixed specification.

    Each comma-separated item may be a ticker, ``@key`` (built-in universe),
    ``#name`` (saved watchlist) or the path of a text file with one ticker per
    line (``#`` starts a comment); from a ``.csv`` file only the ticker column
    is read (headed ticker/symbol, else the first). ``None`` items are skipped.
    Order is kept; invalid text raises ``ValueError``.
    """
    lists = watchlists
    found: list[str] = []
    for token in _tokens(spec):
        if token.startswith("@"):
            found.extend(row["ticker"] for row in load_universe(token[1:]))
        elif token.startswith("#"):
            lists = lists or Watchlists()
            found.extend(lists.get(token[1:]))
        elif _looks_like_path(token):
            found.extend(_read_ticker_file(token))
        else:
            found.append(token)
    return _dedupe(found)
