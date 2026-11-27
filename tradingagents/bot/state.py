"""State file of the bot (docs/BOT_SPEC.md section 10): positions it opened, P&L, breaker.

``<bot dir>/stato.json`` is written atomically (temporary file in the same folder, then
``os.replace``). The bot only manages positions listed here: the demo account holds many
others that are not the bot's.

Single writer: every command that writes the state holds the run lock (``bot.lock``) for its whole
run, so the in-memory state of that run is the only owner. As a second line of defence the store
remembers the signature of the file it loaded or saved and refuses to overwrite a file that changed
under it (a writer that ignored the lock).

Pure bookkeeping: no network, no broker import.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from tradingagents import paths
from tradingagents.bot.config import BY_ID, FX_MAX, FX_MIN, BotError
from tradingagents.quant.bot_risk import (
    HARD_MAX_POSITION_EUR,
    HARD_MAX_POSITIONS,
    CircuitBreaker,
    RiskLimits,
)

ANOMALY_PREFIX = "ANOMALIA: "
PROCESSED_KEEP_DAYS = 60


def atomic_write_text(path: str | os.PathLike, text: str) -> None:
    """Write ``text`` to ``path`` so that readers see the old or the new content, never a mix."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp_name, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp_name)
        raise


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _whole(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _checked_entry(entry: dict, issues: list[str], what: str) -> None:
    """Make ``entry['size_eur']`` a finite, non-negative number; an invalid one counts at the maximum."""
    size = _number(entry.get("size_eur"))
    if size is None or size < 0:
        issues.append(f"{what}: importo non valido ({entry.get('size_eur')!r}), lo conto come "
                      f"{HARD_MAX_POSITION_EUR:g} €")
        size = HARD_MAX_POSITION_EUR
    entry["size_eur"] = size
    iid = _whole(entry.get("instrument_id"))
    if iid not in BY_ID or entry.get("ticker") != BY_ID[iid].yahoo:
        issues.append(f"{what}: strumento sconosciuto ({entry.get('ticker')!r}, {entry.get('instrument_id')!r})")


def _clean_breaker(raw: Mapping, issues: list[str]) -> dict:
    data = dict(raw)
    for name in ("hwm", "last_capital"):
        value = _number(data.get(name))
        if name in data and (value is None or (name == "hwm" and value <= 0)):
            issues.append(f"interruttore: valore non valido per {name} ({data[name]!r})")
            del data[name]
    for name in ("streak", "halted_updates"):
        if name in data and (_whole(data[name]) is None or data[name] < 0):
            issues.append(f"interruttore: valore non valido per {name} ({data[name]!r})")
            del data[name]
    if "halted" in data and not isinstance(data["halted"], bool):
        issues.append(f"interruttore: valore non valido per halted ({data['halted']!r})")
        data["halted"] = True
    if data.get("reason") is not None and not isinstance(data["reason"], str):
        data["reason"] = str(data["reason"])
    return data


@dataclass
class BotState:
    """What the bot knows between two runs.

    ``inflight``: orders whose send started but whose outcome was never recorded (an interruption, a
    crash). ``pending``: buy orders that came back partial, pending or unknown. Both count in the
    exposure and in the position slots until they are resolved (see ``reserved_eur``).
    ``issues`` is not saved: what loading found wrong in the file (the runner latches an anomaly).
    """

    positions: list[dict] = field(default_factory=list)
    realized_pnl_eur: float = 0.0
    breaker: dict | None = None
    last_decision_date: str | None = None
    last_eurusd: float | None = None
    last_eurusd_date: str | None = None
    closed_unreported: list[dict] = field(default_factory=list)
    processed: dict[str, dict] = field(default_factory=dict)
    inflight: list[dict] = field(default_factory=list)
    pending: list[dict] = field(default_factory=list)
    issues: list[str] = field(default_factory=list, repr=False, compare=False)

    def to_dict(self) -> dict:
        return {"version": 1, "positions": self.positions, "realized_pnl_eur": self.realized_pnl_eur,
                "breaker": self.breaker, "last_decision_date": self.last_decision_date,
                "last_eurusd": self.last_eurusd, "last_eurusd_date": self.last_eurusd_date,
                "closed_unreported": self.closed_unreported, "processed": self.processed,
                "inflight": self.inflight, "pending": self.pending}

    @classmethod
    def from_dict(cls, data: Any) -> BotState:
        if not isinstance(data, Mapping):
            raise BotError("Il file di stato non è un oggetto JSON.")
        positions = data.get("positions", [])
        closed = data.get("closed_unreported", [])
        processed = data.get("processed", {})
        inflight = data.get("inflight", [])
        pending = data.get("pending", [])
        lists_ok = all(isinstance(v, list) and all(isinstance(i, Mapping) for i in v)
                       for v in (positions, inflight, pending))
        if not lists_ok or not isinstance(closed, list) or not isinstance(processed, Mapping):
            raise BotError("Il file di stato ha una forma inattesa.")
        issues: list[str] = []
        clean: list[dict] = []
        seen: set[int] = set()
        for raw in positions:
            if isinstance(raw.get("position_id"), bool) or not isinstance(raw.get("position_id"), int):
                raise BotError("Una posizione del file di stato non ha un numero di posizione valido.")
            pos = dict(raw)
            pid = pos["position_id"]
            if pid in seen:
                issues.append(f"posizione {pid} ripetuta nel file di stato")
                continue
            seen.add(pid)
            what = f"posizione {pid}"
            cost = _number(pos.get("cost_eur"))
            if cost is None or cost < 0:
                issues.append(f"{what}: costo non valido ({pos.get('cost_eur')!r}), lo conto come "
                              f"{HARD_MAX_POSITION_EUR:g} €")
                pos["cost_eur"] = HARD_MAX_POSITION_EUR
            iid = _whole(pos.get("instrument_id"))
            if iid not in BY_ID or pos.get("ticker") != BY_ID[iid].yahoo:
                issues.append(f"{what}: strumento sconosciuto ({pos.get('ticker')!r}, {pos.get('instrument_id')!r})")
            for name in ("open_rate", "sl_rate", "tp_rate"):
                if _number(pos.get(name)) is None:
                    issues.append(f"{what}: valore non valido per {name} ({pos.get(name)!r})")
                    pos[name] = 0.0
            if pos.get("units") is not None and _number(pos.get("units")) is None:
                issues.append(f"{what}: valore non valido per units ({pos.get('units')!r})")
                pos["units"] = None
            if _whole(pos.get("bars_held")) is None or pos["bars_held"] < 0:
                pos["bars_held"] = 0
            clean.append(pos)
        if len(clean) > HARD_MAX_POSITIONS:
            issues.append(f"{len(clean)} posizioni nel file di stato: il massimo è {HARD_MAX_POSITIONS}")
        flights, waiting = [], []
        for label, source, target in (("ordine in volo", inflight, flights), ("ordine in attesa", pending, waiting)):
            for raw in source:
                entry = dict(raw)
                _checked_entry(entry, issues, f"{label} {entry.get('proposal_id') or entry.get('order_id') or '?'}")
                target.append(entry)
        realized = _number(data.get("realized_pnl_eur"))
        if realized is None and data.get("realized_pnl_eur") is not None:
            issues.append(f"risultato realizzato non valido ({data.get('realized_pnl_eur')!r})")
        last_fx = data.get("last_eurusd")
        if last_fx is not None and (_number(last_fx) is None or not FX_MIN <= _number(last_fx) <= FX_MAX):
            issues.append(f"ultimo cambio EUR/USD non valido ({last_fx!r})")
            last_fx = None
        breaker = _clean_breaker(data["breaker"], issues) if isinstance(data.get("breaker"), Mapping) else None
        return cls(positions=clean, realized_pnl_eur=realized or 0.0, breaker=breaker,
                   last_decision_date=data.get("last_decision_date"),
                   last_eurusd=None if last_fx is None else float(last_fx),
                   last_eurusd_date=data.get("last_eurusd_date"),
                   closed_unreported=[dict(c) for c in closed if isinstance(c, Mapping)],
                   processed={str(k): dict(v) for k, v in processed.items() if isinstance(v, Mapping)},
                   inflight=flights, pending=waiting, issues=issues)

    def find(self, position_id: int) -> dict | None:
        return next((p for p in self.positions if p.get("position_id") == position_id), None)

    def by_id(self) -> dict[int, dict]:
        return {p["position_id"]: p for p in self.positions}

    def remove(self, position_id: int) -> dict | None:
        found = self.find(position_id)
        if found is not None:
            self.positions = [p for p in self.positions if p is not found]
        return found

    # -- orders that left the bot but have no recorded outcome ------------------------------------

    def reserved_buys(self) -> list[dict]:
        """Buy orders in flight or waiting: their size counts in the exposure and they hold a slot."""
        return [*(e for e in self.pending), *(e for e in self.inflight if e.get("kind", "acquisto") == "acquisto")]

    def reserved_eur(self) -> float:
        return sum(_number(e.get("size_eur")) or HARD_MAX_POSITION_EUR for e in self.reserved_buys())

    def unresolved(self) -> bool:
        return bool(self.inflight or self.pending)

    def bought_on(self, day: date) -> int:
        """Buys sent on ``day`` (a Rome calendar day), from the proposals consumed by a send."""
        iso = day.isoformat()
        return sum(1 for item in self.processed.values()
                   if item.get("tipo") == "acquisto" and item.get("sent") is True and item.get("date") == iso)


def _signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


class StateStore:
    def __init__(self, path: str | os.PathLike | None = None) -> None:
        self._path = Path(path) if path is not None else None
        self._seen: tuple[int, int] | None = None
        self._seen_known = False

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else paths.bot_dir() / "stato.json"

    def load(self) -> BotState:
        self._seen, self._seen_known = _signature(self.path), True
        if not self.path.exists():
            return BotState()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise BotError(f"Non riesco a leggere il file di stato {self.path} ({type(exc).__name__}). "
                           "Non lo ricreo da solo: potrebbe contenere posizioni aperte. "
                           "Controllalo o ripristina una copia.") from None
        return BotState.from_dict(data)

    def save(self, state: BotState, *, today: str | date | None = None) -> None:
        if self._seen_known and _signature(self.path) != self._seen:
            raise BotError(f"Il file di stato {self.path} è cambiato mentre questo comando lavorava: un altro "
                           "processo lo ha scritto. Non lo sovrascrivo. Controlla che non giri un altro "
                           "comando del bot e rilancia.")
        if today is not None:
            horizon = date.fromisoformat(str(today)) if not isinstance(today, date) else today
            keep = {}
            for key, item in state.processed.items():
                try:
                    age = (horizon - date.fromisoformat(str(item.get("date")))).days
                except ValueError:
                    age = 0
                if age <= PROCESSED_KEEP_DAYS:
                    keep[key] = item
            state.processed = keep
        atomic_write_text(self.path, json.dumps(state.to_dict(), ensure_ascii=False, indent=2))
        self._seen, self._seen_known = _signature(self.path), True


# ---------------------------------------------------------------------------
# exposure and equity (EUR), with the conservative rate of spec 7.4
# ---------------------------------------------------------------------------


def live_exposure_eur(positions: Sequence[Mapping], live_by_id: Mapping[int, Mapping],
                      eurusd: float, fx_margin: float) -> float:
    """Sum over the bot's positions of ``max(cost, value)`` in EUR.

    The value of eToro is in USD and is converted as if the euro were worth ``fx_margin`` less
    (``value_usd / (eurusd * (1 - margin))``), which overstates the exposure. A position without
    a live value counts at its cost.
    """
    rate = float(eurusd) * (1.0 - float(fx_margin))
    total = 0.0
    for pos in positions:
        cost = _number(pos.get("cost_eur")) or 0.0
        value_usd = _number((live_by_id.get(pos.get("position_id")) or {}).get("value"))
        value_eur = value_usd / rate if value_usd is not None and rate > 0 else cost
        total += max(cost, value_eur)
    return total


def equity_eur(state: BotState, live_by_id: Mapping[int, Mapping], eurusd: float | None,
               budget_eur: float) -> float:
    """``budget + realized + unrealized`` in EUR (the plain rate, no margin).

    Positions without a live value, or with no rate to convert it, are carried at cost.
    """
    total = float(budget_eur) + float(state.realized_pnl_eur)
    if eurusd is None or not eurusd > 0:
        return total
    for pos in state.positions:
        cost = _number(pos.get("cost_eur")) or 0.0
        value_usd = _number((live_by_id.get(pos.get("position_id")) or {}).get("value"))
        if value_usd is not None:
            total += value_usd / eurusd - cost
    return total


# ---------------------------------------------------------------------------
# breaker helpers
# ---------------------------------------------------------------------------


def load_breaker(state: BotState, limits: RiskLimits) -> CircuitBreaker:
    if state.breaker:
        return CircuitBreaker.from_state(state.breaker, budget_eur=limits.budget_eur)
    return CircuitBreaker(budget_eur=limits.budget_eur)


def latch_anomaly(breaker: CircuitBreaker, reason: str) -> CircuitBreaker:
    """A breaker halted for an anomaly: no new buys and no sells until ``RIATTIVA``."""
    data = breaker.state()
    data.update(halted=True, reason=ANOMALY_PREFIX + reason, halted_updates=0)
    return CircuitBreaker.from_state(data, budget_eur=breaker.budget_eur)


def is_anomaly(breaker: CircuitBreaker) -> bool:
    return bool(breaker.halted and str(breaker.reason or "").startswith(ANOMALY_PREFIX))
