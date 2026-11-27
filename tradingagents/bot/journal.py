"""Append-only decision journal of the bot (docs/BOT_SPEC.md section 10).

One JSON line per event in ``<bot dir>/registro-YYYY-MM.jsonl``. The journal only receives
results the bot computed or that the broker desk returned; as a second line of defence fields
with secret-looking names are dropped and the values of the eToro keys are masked.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tradingagents import paths
from tradingagents.quant.util import to_jsonable

EVENTS = frozenset({"candidato", "scartato", "proposta", "anteprima", "conferma", "invio", "esito",
                    "uscita", "interruttore", "riattivazione", "riconciliazione", "errore"})
PHASES = ("sera", "mattina", "riconciliazione", "comando")
_SECRET_NAME_PARTS = ("key", "secret", "password", "authorization", "cookie", "token")
_SECRET_VARIABLES = ("ETORO_API_KEY", "ETORO_USER_KEY")


def _secret_values() -> tuple[str, ...]:
    """The eToro key values, as set and stripped (a ``.env`` loader may have trimmed spaces or a newline)."""
    found: list[str] = []
    for name in _SECRET_VARIABLES:
        raw = os.environ.get(name)
        for value in (raw, raw.strip() if raw else raw):
            if value and value not in found:
                found.append(value)
    # longest first, so that a raw value is replaced before the stripped one it contains
    return tuple(sorted(found, key=len, reverse=True))


def _scrub(value: Any, secrets: tuple[str, ...]) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _scrub(v, secrets) for k, v in value.items()
                if not any(part in str(k).lower() for part in _SECRET_NAME_PARTS)}
    if isinstance(value, (list, tuple)):
        return [_scrub(v, secrets) for v in value]
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "***")
    return value


class Journal:
    def __init__(self, directory: str | os.PathLike | None = None, *, run_id: str | None = None,
                 now: Callable[[], datetime] | None = None) -> None:
        self._directory = Path(directory) if directory is not None else None
        self._now = now or (lambda: datetime.now(timezone.utc))
        stamp = self._now().strftime("%Y%m%dT%H%M%S")
        self.run_id = run_id or f"{stamp}-{uuid.uuid4().hex[:6]}"
        self._lock = threading.Lock()

    @property
    def directory(self) -> Path:
        return self._directory if self._directory is not None else paths.bot_dir()

    @property
    def path(self) -> Path:
        return self.directory / f"registro-{self._now():%Y-%m}.jsonl"

    def write(self, phase: str, event: str, **fields: Any) -> None:
        if phase not in PHASES:
            raise ValueError(f"Fase del registro sconosciuta: {phase!r}.")
        if event not in EVENTS:
            raise ValueError(f"Evento del registro sconosciuto: {event!r}.")
        when = self._now()
        line = {"run_id": self.run_id, "ts": when.astimezone(timezone.utc).isoformat(), "phase": phase,
                "event": event, **fields}
        secrets = _secret_values()
        text = json.dumps(to_jsonable(_scrub(line, secrets), digits=None), ensure_ascii=False)
        for secret in secrets:
            text = text.replace(secret, "***")
        with self._lock:
            target = self.path
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "a", encoding="utf-8", newline="\n") as handle:
                handle.write(text + "\n")
