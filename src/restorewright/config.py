"""Configuration file handling."""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EXAMPLE = """\
# restorewright configuration. The API token comes from RESTOREWRIGHT_TOKEN.

[proxmox]
url = "https://pve1.example.com:8006"
ca_file = "/etc/pve/pve-root-ca.pem"

[drill]
node = "pve1"                     # where test restores run
backup_storages = ["pbs"]         # where backups are read from
restore_storage = "local-zfs"     # where test disks are written
vmid_range = [9000, 9099]         # reserve this range for restorewright only
max_guests = 3                    # guests per run
max_size_gb = 200                 # skip larger backups
max_age_days = 2                  # an older newest backup counts as stale
ledger = "restorewright.jsonl"

# Optional settings per guest.
[guests.100]
weight = 3                        # test more often than others
rto_minutes = 15                  # fail if restore and boot take longer
checks = [["systemctl", "is-active", "nginx"]]

[guests.105]
skip = true
"""


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class GuestPolicy:
    weight: float = 1.0
    rto_minutes: float | None = None
    checks: tuple[tuple[str, ...], ...] = ()
    skip: bool = False
    require_agent: bool = False


@dataclass(frozen=True)
class Config:
    node: str
    backup_storages: tuple[str, ...]
    restore_storage: str
    vmid_first: int
    vmid_last: int
    url: str = ""
    ca_file: str | None = None
    max_guests: int = 3
    max_size_gb: float = 200
    max_age_days: float = 2
    restore_timeout: float = 7200
    boot_timeout: float = 300
    check_timeout: float = 60
    settle_seconds: float = 30
    ledger: str = "restorewright.jsonl"
    guests: Mapping[int, GuestPolicy] = field(default_factory=dict)

    def policy(self, vmid: int) -> GuestPolicy:
        return self.guests.get(vmid, GuestPolicy())

    def owns(self, vmid: int) -> bool:
        return self.vmid_first <= vmid <= self.vmid_last


def _policy(name: str, raw: Mapping[str, Any]) -> GuestPolicy:
    unknown = set(raw) - {"weight", "rto_minutes", "checks", "skip", "require_agent"}
    if unknown:
        raise ConfigError(f"guests.{name}: unknown setting {', '.join(sorted(unknown))}")
    checks = raw.get("checks", [])
    if not isinstance(checks, list) or not all(
        isinstance(c, list) and c and all(isinstance(part, str) for part in c) for c in checks
    ):
        raise ConfigError(f"guests.{name}: checks must be a list of commands, each a list of words")
    weight = float(raw.get("weight", 1))
    if weight <= 0:
        raise ConfigError(f"guests.{name}: weight must be above zero (use skip = true to exclude)")
    rto = raw.get("rto_minutes")
    return GuestPolicy(
        weight=weight,
        rto_minutes=None if rto is None else float(rto),
        checks=tuple(tuple(c) for c in checks),
        skip=bool(raw.get("skip", False)),
        # A command can only run through the agent, so checks imply it.
        require_agent=bool(raw.get("require_agent", False)) or bool(checks),
    )


_OPTIONAL = {
    "max_guests": int,
    "max_size_gb": float,
    "max_age_days": float,
    "restore_timeout": float,
    "boot_timeout": float,
    "check_timeout": float,
    "settle_seconds": float,
    "ledger": str,
}


def parse(raw: Mapping[str, Any]) -> Config:
    try:
        drill, proxmox = raw["drill"], raw["proxmox"]
        first, last = (int(v) for v in drill["vmid_range"])
        required = {"node", "backup_storages", "restore_storage", "vmid_range"}
        unknown = set(drill) - required - set(_OPTIONAL)
        if unknown:
            raise ConfigError(f"drill: unknown setting {', '.join(sorted(unknown))}")
        if not 100 <= first <= last:
            raise ConfigError("drill.vmid_range must be [first, last], starting at 100 or above")
        stores = drill["backup_storages"]
        if not isinstance(stores, list) or not stores:
            raise ConfigError("drill.backup_storages must be a non-empty list")
        config = Config(
            node=str(drill["node"]),
            backup_storages=tuple(str(s) for s in stores),
            restore_storage=str(drill["restore_storage"]),
            vmid_first=first,
            vmid_last=last,
            url=str(proxmox["url"]),
            ca_file=proxmox.get("ca_file"),
            guests={int(k): _policy(k, v) for k, v in raw.get("guests", {}).items()},
            **{k: cast(drill[k]) for k, cast in _OPTIONAL.items() if k in drill},
        )
    except ConfigError:
        raise
    except KeyError as exc:
        raise ConfigError(f"missing setting {exc}") from exc
    except (TypeError, ValueError, AttributeError) as exc:
        raise ConfigError(f"invalid configuration: {exc}") from exc
    if config.max_guests < 1:
        raise ConfigError("drill.max_guests must be at least 1")
    return config


def load(path: Path) -> Config:
    try:
        return parse(tomllib.loads(path.read_text(encoding="utf-8")))
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc.strerror}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"cannot parse {path}: {exc}") from exc
