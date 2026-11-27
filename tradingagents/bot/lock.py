"""Exclusive run lock of the bot (one command that writes state or sends at a time).

``decidi``, ``esegui`` and ``riattiva`` hold ``<bot dir>/bot.lock`` for their whole run. The file is
created with ``O_CREAT | O_EXCL`` so two processes can never both own it, and it holds the process id
and the UTC start time. A lock that is already there is never broken automatically: the process may
have crashed, but it may also be running, and a second ``esegui`` could send the same order twice.
The message tells the user how to remove it after checking.

Because a run owns the lock from the first read of the state file to the last write, its in-memory
state is the only owner of the file for that time (see ``state.StateStore``).
"""

from __future__ import annotations

import contextlib
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType

from tradingagents import paths
from tradingagents.bot.config import BotError

LOCK_NAME = "bot.lock"


def lock_path() -> Path:
    return paths.bot_dir() / LOCK_NAME


class RunLock:
    """Context manager: acquire on enter (or raise ``BotError``), release on exit."""

    def __init__(self, path: str | os.PathLike | None = None, *, command: str = "") -> None:
        self._path = Path(path) if path is not None else None
        self._command = command
        self._token = uuid.uuid4().hex
        self._held = False

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else lock_path()

    def acquire(self) -> None:
        target = self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            handle = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise BotError(self._busy_message(target)) from None
        except OSError as exc:
            raise BotError(f"Non riesco a creare il file di blocco {target} ({type(exc).__name__}): "
                           "senza blocco il bot non parte.") from None
        try:
            stamp = datetime.now(timezone.utc).isoformat()
            text = f"pid={os.getpid()}\nutc={stamp}\ncomando={self._command}\ntoken={self._token}\n"
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                out.write(text)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(target)
            raise
        self._held = True

    def release(self) -> None:
        """Remove the lock file, but only if it is still the one this run created."""
        if not self._held:
            return
        self._held = False
        target = self.path
        try:
            if f"token={self._token}" in target.read_text(encoding="utf-8"):
                target.unlink()
        except OSError:
            pass

    def __enter__(self) -> RunLock:
        self.acquire()
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                 tb: TracebackType | None) -> None:
        self.release()

    @staticmethod
    def _busy_message(target: Path) -> str:
        try:
            details = " ".join(target.read_text(encoding="utf-8").split())
        except OSError:
            details = "contenuto non leggibile"
        return (f"Un altro comando del bot sembra in corso: esiste il file di blocco {target} ({details}). "
                "Due comandi insieme potrebbero inviare lo stesso ordine due volte, quindi non parto. "
                "Controlla che nessun altro 'decidi', 'esegui' o 'riattiva' sia attivo (finestre del "
                "terminale aperte, processi python in Gestione attività). Se sei sicuro che non ce ne sia "
                "nessuno, per esempio dopo un arresto improvviso del PC, cancella a mano quel file e "
                "rilancia: il bot non lo rimuove da solo. Se l'ultimo comando è stato interrotto, "
                "controlla anche su eToro (Portafoglio e Ordini) prima di rilanciare. Il blocco vale solo se ogni "
                "comando usa la stessa cartella dati: TRADINGAGENTS_BOT_DIR e TRADINGAGENTS_HOME devono restare "
                "uguali per tutte le esecuzioni (cambiandoli si avrebbero due registri e due blocchi separati).")
