"""The decision journal: what was decided, why, and how it looks today.

Writing the reason down before acting, and checking it later against simply
holding the benchmark, is the cheapest protection against fooling oneself.
"""

from __future__ import annotations

import json
import math
import os
import secrets
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pandas as pd

from tradingagents.advisor.holdings import DATA_ERRORS, _num
from tradingagents.advisor.profile import advisor_root, write_text_atomic
from tradingagents.market.symbols import normalise_ticker
from tradingagents.quant.util import to_jsonable

if TYPE_CHECKING:
    from tradingagents.market.store import MarketStore

__all__ = ["ACTIONS", "JournalEntry", "Journal", "store_today"]

ACTIONS = ("compra", "vendi", "mantieni", "non comprare", "ribilancia")
# Decisions that keep the investor out of the instrument: a rise afterwards is a missed gain.
_STAY_OUT = ("vendi", "non comprare")


def _pct(x: float, digits: int = 1) -> str:
    sign = "+" if x > 0 else ""
    return f"{sign}{_num(x * 100.0, digits)}%"


def _iso_day(value: Any, what: str) -> str | None:
    if value in (None, ""):
        return None
    try:
        return pd.Timestamp(str(value)).date().isoformat()
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Data non valida per {what}: {value!r}. Usa il formato AAAA-MM-GG.") \
            from exc


def _opt_float(value: Any, what: str) -> float | None:
    if value is None or value == "":
        return None
    try:
        out = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{what} deve essere un numero.") from exc
    if not math.isfinite(out) or out < 0:
        raise ValueError(f"{what} deve essere un numero zero o positivo.")
    return out


def new_id() -> str:
    """A short random identifier (8 hexadecimal characters)."""
    return secrets.token_hex(4)


@dataclass
class JournalEntry:
    """One decision with its thesis, the risks seen at the time and a date to review it."""

    id: str
    created_at: str
    ticker: str
    action: str
    amount: float | None
    price: float | None
    currency: str
    thesis: str
    risks: str
    review_on: str | None
    verdict: str = ""
    tags: list[str] = field(default_factory=list)

    def validate(self) -> JournalEntry:
        """A checked copy (ticker normalised, dates in ISO form); ``ValueError`` in Italian."""
        if self.action not in ACTIONS:
            raise ValueError(f"Azione {self.action!r} sconosciuta: usa una tra "
                             f"{', '.join(ACTIONS)}.")
        created = self.created_at or datetime.now(UTC).isoformat(timespec="seconds")
        try:
            pd.Timestamp(created)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Data di creazione non valida: {created!r}.") from exc
        tags = self.tags
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",")]
        tags = list(tags) if isinstance(tags, (list, tuple)) else []
        return JournalEntry(
            id=str(self.id or new_id()), created_at=str(created),
            ticker=normalise_ticker(self.ticker), action=self.action,
            amount=_opt_float(self.amount, "L'importo"), price=_opt_float(self.price, "Il prezzo"),
            currency=str(self.currency or "").strip().upper(),
            thesis=str(self.thesis or ""), risks=str(self.risks or ""),
            review_on=_iso_day(self.review_on, "la revisione"), verdict=str(self.verdict or ""),
            tags=[str(t) for t in tags if str(t).strip()],
        )

    def to_dict(self) -> dict:
        """JSON-safe dictionary."""
        return to_jsonable(asdict(self), digits=None)

    @classmethod
    def from_dict(cls, data: Mapping) -> JournalEntry:
        """A validated entry from a mapping; unknown keys are ignored."""
        if not isinstance(data, Mapping):
            raise ValueError("Una voce del diario deve essere un dizionario di campi.")
        tags = data.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",")]
        return cls(
            id=str(data.get("id") or ""), created_at=str(data.get("created_at") or ""),
            ticker=str(data.get("ticker") or ""), action=str(data.get("action") or ""),
            amount=data.get("amount"), price=data.get("price"),
            currency=str(data.get("currency") or ""), thesis=str(data.get("thesis") or ""),
            risks=str(data.get("risks") or ""), review_on=data.get("review_on") or None,
            verdict=str(data.get("verdict") or ""), tags=list(tags),
        ).validate()


def store_today(store: Any) -> pd.Timestamp:
    """Today's date as the store's clock sees it (naive, midnight)."""
    clock = getattr(store, "_clock", None)
    try:
        now = clock() if callable(clock) else datetime.now(UTC)
    except Exception:  # noqa: BLE001 - a broken clock falls back to the system one
        now = datetime.now(UTC)
    return pd.Timestamp(now.date())


class Journal:
    """``<advisor dir>/journal.jsonl``: one JSON object per line, appended; rewritten on removal."""

    FILENAME = "journal.jsonl"

    def __init__(self, root: str | os.PathLike | None = None):
        self.root = advisor_root(root)
        self.path = self.root / self.FILENAME

    def _read(self) -> list[JournalEntry]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return []
        out: list[JournalEntry] = []
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                out.append(JournalEntry.from_dict(json.loads(line)))
            except (ValueError, TypeError):
                continue
        return out

    @staticmethod
    def _line(entry: JournalEntry) -> str:
        return json.dumps(entry.to_dict(), ensure_ascii=False, allow_nan=False)

    def add(self, entry: JournalEntry) -> JournalEntry:
        """Validate and append ``entry`` (an id and a creation time are added when missing)."""
        clean = entry.validate()
        existing = {e.id for e in self._read()}
        while clean.id in existing:
            clean = JournalEntry(**{**asdict(clean), "id": new_id()})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        needs_newline = False
        try:
            with open(self.path, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                if handle.tell() > 0:
                    handle.seek(-1, os.SEEK_END)
                    needs_newline = handle.read(1) != b"\n"
        except OSError:
            pass
        with open(self.path, "a", encoding="utf-8", newline="") as handle:
            handle.write(("\n" if needs_newline else "") + self._line(clean) + "\n")
        return clean

    def entries(self) -> list[JournalEntry]:
        """Every readable entry, newest first (damaged lines are skipped)."""
        rows = list(enumerate(self._read()))
        rows.sort(key=lambda pair: (_sort_key(pair[1].created_at), pair[0]), reverse=True)
        return [e for _, e in rows]

    def get(self, entry_id: str) -> JournalEntry | None:
        """The entry with ``entry_id``, ``None`` when absent."""
        return next((e for e in self._read() if e.id == entry_id), None)

    def remove(self, entry_id: str) -> None:
        """Delete one entry; ``KeyError`` with an Italian message when it does not exist."""
        rows = self._read()
        kept = [e for e in rows if e.id != entry_id]
        if len(kept) == len(rows):
            raise KeyError(f"Nessuna voce del diario con codice {entry_id!r}.")
        write_text_atomic(self.path, "".join(self._line(e) + "\n" for e in kept))

    def evaluate(self, store: MarketStore, *, benchmark: str, offline: bool = False) -> list[dict]:
        """Every entry with how the instrument and the benchmark did since the decision.

        Adds ``price_then`` (the entry's own price when given, else the close
        on or before the entry date), ``price_now`` (latest close),
        ``return_since`` and ``benchmark_return_since`` (total return through
        ``adj_close``, dividends included, each in its own currency), ``excess``,
        ``days``, ``due`` (the review date has passed) and an Italian ``text``.
        """
        today = store_today(store)
        bench = normalise_ticker(benchmark)
        bench_px = None
        try:
            bench_px = store.prices(bench, offline=offline)
        except DATA_ERRORS:
            bench_px = None
        out: list[dict] = []
        for e in self.entries():
            out.append(_evaluate_one(store, e, bench, bench_px, today, offline))
        return to_jsonable(out)


def _sort_key(created: str) -> pd.Timestamp:
    try:
        ts = pd.Timestamp(created)
    except (TypeError, ValueError):
        return pd.Timestamp.min
    return ts.tz_convert(None) if ts.tzinfo is not None else ts


def _on_or_before(s: pd.Series, when: pd.Timestamp) -> tuple[float, pd.Timestamp] | None:
    s = s.dropna()
    s = s[s > 0]
    past = s.loc[:when]
    if past.empty:
        return None
    return float(past.iloc[-1]), pd.Timestamp(past.index[-1])


def _evaluate_one(store: MarketStore, e: JournalEntry, bench: str, bench_px: pd.DataFrame | None,
                  today: pd.Timestamp, offline: bool) -> dict:
    day = _sort_key(e.created_at).normalize()
    row: dict[str, Any] = {
        **asdict(e), "date": day.date().isoformat(), "price_then": None, "price_now": None,
        "price_currency": None, "return_since": None, "benchmark": bench,
        "benchmark_return_since": None, "excess": None,
        "days": int((today - day).days), "due": bool(e.review_on and
                                                     pd.Timestamp(e.review_on) <= today),
        "text": "",
    }
    try:
        px = store.prices(e.ticker, offline=offline)
        scale = float(store.price_scale(e.ticker, offline=offline))
        row["price_currency"] = store.currency(e.ticker, offline=offline)
    except DATA_ERRORS:
        row["text"] = f"Prezzi di {e.ticker} non disponibili: impossibile valutare la decisione."
        return row
    then_close = _on_or_before(px["close"], day)
    then_adj = _on_or_before(px["adj_close"], day)
    now_close = _on_or_before(px["close"], today)
    now_adj = _on_or_before(px["adj_close"], today)
    if not (then_close and then_adj and now_close and now_adj):
        row["text"] = (f"Non ci sono prezzi di {e.ticker} alla data della decisione: impossibile "
                       "valutarla.")
        return row
    price_then = e.price if e.price else then_close[0] * scale
    row["price_then"] = price_then
    row["price_now"] = now_close[0] * scale
    # Total return from the day's close, rescaled for an entry price different from that close.
    ret = (now_adj[0] / then_adj[0]) * (then_close[0] * scale / price_then) - 1.0
    row["return_since"] = ret
    bench_ret = None
    if bench_px is not None:
        b0 = _on_or_before(bench_px["adj_close"], day)
        b1 = _on_or_before(bench_px["adj_close"], today)
        if b0 and b1:
            bench_ret = b1[0] / b0[0] - 1.0
    row["benchmark_return_since"] = bench_ret
    if bench_ret is not None:
        row["excess"] = ret - bench_ret
    row["text"] = _entry_text(e, ret, bench, bench_ret, row["days"], row["due"])
    return row


def _entry_text(e: JournalEntry, ret: float, bench: str, bench_ret: float | None, days: int,
                due: bool) -> str:
    when = "oggi" if days <= 0 else ("ieri" if days == 1 else f"{days} giorni fa")
    parts = [f"Decisione «{e.action}» su {e.ticker} presa {when}: da allora il titolo ha reso "
             f"{_pct(ret)} (dividendi compresi)"]
    if bench_ret is not None:
        parts[0] += f", il benchmark {bench} {_pct(bench_ret)}."
    else:
        parts[0] += f"; il benchmark {bench} non è disponibile per il confronto."
    if e.action in _STAY_OUT:
        if ret > 0:
            parts.append(f"Restando fuori hai rinunciato a {_pct(ret)}.")
        else:
            parts.append(f"Restando fuori hai evitato {_pct(ret)}.")
    elif bench_ret is not None and e.action in ("compra", "mantieni"):
        diff = ret - bench_ret
        if diff >= 0:
            parts.append(f"Ha fatto meglio del benchmark di {_num(diff * 100, 1)} punti.")
        else:
            parts.append(f"Ha fatto peggio del benchmark di {_num(-diff * 100, 1)} punti: tenere "
                         "il fondo indice sarebbe stato più semplice.")
    if days < 365:
        parts.append("Su meno di un anno il risultato dice poco sulla bontà della decisione.")
    if due:
        parts.append("È arrivata la data di revisione: rileggi la tesi e chiediti se vale ancora.")
    return " ".join(parts)
