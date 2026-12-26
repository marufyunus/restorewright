"""Rules that keep a restored copy away from production.

A restored guest is a clone of a live one. Started as is, it would claim the
same addresses, attach the same USB stick and mount the same host folders.
``hazards`` lists every reason a config is not safe to start. ``remedy`` works
out the change that removes them. The engine applies the remedy, reads the
config back, and only starts the guest once ``hazards`` returns nothing.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_NET = re.compile(r"^net\d+$")
_DISK = re.compile(r"^(?:scsi|virtio|sata|ide|efidisk|tpmstate|mp)\d+$|^rootfs$")
# Settings that hand the guest something belonging to the host.
_HOST_ACCESS = re.compile(r"^(?:hostpci|usb|serial|parallel|virtiofs|dev)\d+$|^hookscript$")


def _options(value: Any) -> dict[str, str]:
    pairs = (part.partition("=") for part in str(value).split(","))
    return {key: val for key, sep, val in pairs if sep}


def _is_cdrom(value: Any) -> bool:
    return _options(value).get("media") == "cdrom"


def _volume(value: Any) -> str:
    first = str(value).split(",", 1)[0]
    return first.removeprefix("volume=").removeprefix("file=")


def hazards(config: Mapping[str, Any], restore_storage: str) -> list[str]:
    found: list[str] = []
    for key, value in sorted(config.items()):
        if _NET.match(key):
            if _options(value).get("link_down") != "1":
                found.append(f"{key} is connected")
        elif _HOST_ACCESS.match(key):
            if str(value) != "socket":  # a serial socket is internal to the VM process
                found.append(f"{key} gives access to the host")
        elif key == "args":
            found.append("args passes raw options to QEMU")
        elif key == "lxc":
            found.append("raw lxc settings are present")
        elif _DISK.match(key):
            volume = _volume(value)
            if _is_cdrom(value):
                if volume != "none" and "cloudinit" not in volume:
                    found.append(f"{key} has media inserted")
            elif not volume.startswith(f"{restore_storage}:"):
                found.append(f"{key} is not on {restore_storage}")
    if str(config.get("onboot", "0")) == "1":
        found.append("onboot is set")
    return found


def remedy(config: Mapping[str, Any], restore_storage: str) -> dict[str, Any]:
    """Parameters for a config update that clears every hazard it safely can.

    ``args`` and raw ``lxc`` settings are left alone on purpose: they need root
    to change, so such guests are reported as not testable.
    """
    change: dict[str, Any] = {"onboot": 0}
    drop: list[str] = []
    for key, value in sorted(config.items()):
        if _NET.match(key):
            parts = [p for p in str(value).split(",") if not p.startswith("link_down=")]
            change[key] = ",".join([*parts, "link_down=1"])
        elif _HOST_ACCESS.match(key) and str(value) != "socket":
            drop.append(key)
        elif _DISK.match(key):
            volume = _volume(value)
            if _is_cdrom(value):
                if volume != "none" and "cloudinit" not in volume:
                    change[key] = "none,media=cdrom"
            elif volume.startswith("/"):  # bind mount or passed-through device
                drop.append(key)
    if drop:
        change["delete"] = ",".join(drop)
    return change
