"""An append-only record of every drill, chained with SHA-256.

Each line holds the hash of the line before it. Editing, removing or reordering
a past entry breaks the chain. Cutting entries off the end does not, so store
the head hash somewhere else if that matters to you.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

GENESIS = "0" * 64


class LedgerError(RuntimeError):
    pass


def _digest(prev: str, entry: dict[str, Any]) -> str:
    body = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(f"{prev}\n{body}".encode()).hexdigest()


class Ledger:
    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self) -> tuple[list[dict[str, Any]], str]:
        """Return all entries and the head hash, checking the chain on the way."""
        entries: list[dict[str, Any]] = []
        head = GENESIS
        if not self.path.exists():
            return entries, head
        with self.path.open(encoding="utf-8") as handle:
            for number, line in enumerate(handle, 1):
                try:
                    row = json.loads(line)
                    entry, prev, digest = row["entry"], row["prev"], row["hash"]
                except (json.JSONDecodeError, KeyError, TypeError) as exc:
                    raise LedgerError(f"{self.path} line {number} is damaged") from exc
                if prev != head or digest != _digest(prev, entry):
                    raise LedgerError(f"{self.path} line {number} breaks the hash chain")
                entries.append(entry)
                head = digest
        return entries, head

    def append(self, entry: dict[str, Any]) -> str:
        _, head = self.read()
        digest = _digest(head, entry)
        row = json.dumps({"prev": head, "hash": digest, "entry": entry}, sort_keys=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(row + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return digest

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Allow one run at a time per ledger."""
        with open(f"{self.path}.lock", "w", encoding="utf-8") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise LedgerError("another restorewright run is using this ledger") from exc
            yield
