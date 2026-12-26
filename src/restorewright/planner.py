"""Decide which backups to test next."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from restorewright.api import Api, segment
from restorewright.config import Config

DAY = 86400
NEVER_TESTED_DAYS = 365.0


@dataclass(frozen=True)
class Backup:
    volid: str
    vmid: int
    kind: str  # "qemu" or "lxc"
    created: int
    size: int
    storage: str


@dataclass(frozen=True)
class Coverage:
    vmid: int
    name: str
    newest: Backup | None
    backup_age_days: float | None
    last_result: str
    last_pass_days: float | None
    stale: bool


@dataclass(frozen=True)
class Choice:
    backup: Backup
    score: float
    reason: str


def _kind(item: Mapping[str, Any]) -> str:
    kind = str(item.get("subtype") or "")
    if kind in ("qemu", "lxc"):
        return kind
    text = str(item["volid"])
    if "vzdump-lxc-" in text or "/ct/" in text:
        return "lxc"
    return "qemu"


def backups(api: Api, config: Config) -> list[Backup]:
    found: list[Backup] = []
    for storage in config.backup_storages:
        path = f"/nodes/{config.node}/storage/{segment(storage)}/content"
        for item in api.call("GET", path, {"content": "backup"}):
            if item.get("vmid") is None:
                continue
            found.append(
                Backup(
                    volid=str(item["volid"]),
                    vmid=int(item["vmid"]),
                    kind=_kind(item),
                    created=int(item.get("ctime", 0)),
                    size=int(item.get("size", 0)),
                    storage=storage,
                )
            )
    return found


def newest_per_guest(items: Iterable[Backup]) -> dict[int, Backup]:
    newest: dict[int, Backup] = {}
    for item in items:
        if item.vmid not in newest or item.created > newest[item.vmid].created:
            newest[item.vmid] = item
    return newest


def coverage(
    api: Api, config: Config, history: Iterable[Mapping[str, Any]], now: float
) -> list[Coverage]:
    """Every guest in the cluster, including the ones nobody backs up."""
    newest = newest_per_guest(backups(api, config))
    names = {
        int(r["vmid"]): str(r.get("name", ""))
        for r in api.call("GET", "/cluster/resources", {"type": "vm"})
        if not r.get("template") and not config.owns(int(r["vmid"]))
    }
    last: dict[int, Mapping[str, Any]] = {}
    passed: dict[int, float] = {}
    for entry in history:
        if entry["result"] == "inconclusive":
            continue  # says nothing about the backup
        last[entry["vmid"]] = entry
        if entry["result"] == "passed":
            passed[entry["vmid"]] = entry["finished"]
    rows = []
    for vmid in sorted(set(names) | {v for v in newest if not config.owns(v)}):
        backup = newest.get(vmid)
        age = None if backup is None else max(now - backup.created, 0) / DAY
        rows.append(
            Coverage(
                vmid=vmid,
                name=names.get(vmid, "(no longer exists)"),
                newest=backup,
                backup_age_days=age,
                last_result=last[vmid]["result"] if vmid in last else "never",
                last_pass_days=(now - passed[vmid]) / DAY if vmid in passed else None,
                # A guest that was deleted is not expected to have fresh backups.
                stale=vmid in names and (age is None or age > config.max_age_days),
            )
        )
    return rows


def choose(config: Config, rows: Iterable[Coverage], only: Iterable[int] = ()) -> list[Choice]:
    """Rank guests: past failures first, then the longest untested, by weight."""
    wanted = set(only)
    choices: list[Choice] = []
    for row in rows:
        policy = config.policy(row.vmid)
        if row.newest is None or (wanted and row.vmid not in wanted):
            continue
        if not wanted and (policy.skip or row.newest.size > config.max_size_gb * 1e9):
            continue
        days = NEVER_TESTED_DAYS if row.last_pass_days is None else row.last_pass_days
        score = days * policy.weight
        if row.last_result == "failed":
            score += 1e6
            reason = "failed last time"
        elif row.last_pass_days is None:
            reason = "never passed a test"
        else:
            reason = f"last passed {days:.0f} days ago"
        if policy.weight != 1:
            reason += f", weight {policy.weight:g}"
        choices.append(Choice(row.newest, score, reason))
    choices.sort(key=lambda c: (-c.score, c.backup.vmid))
    return choices if wanted else choices[: config.max_guests]
