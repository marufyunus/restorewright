"""A pretend cluster on a pretend clock, for demos and tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from restorewright.api import ApiError
from restorewright.config import Config, GuestPolicy

NOW = 1_800_000_000
DAY = 86400

CONFIG = Config(
    node="pve1",
    backup_storages=("pbs",),
    restore_storage="scratch",
    vmid_first=9000,
    vmid_last=9009,
    max_guests=5,
    guests={
        100: GuestPolicy(
            weight=3,
            rto_minutes=15,
            checks=(("systemctl", "is-active", "nginx"),),
            require_agent=True,
        ),
        101: GuestPolicy(
            weight=2, checks=(("pg_isready",), ("test", "-s", "/srv/db/PG_VERSION")),
            require_agent=True,
        ),
    },
)  # fmt: skip


def _backup(vmid: int, kind: str, age: float, gigabytes: float) -> dict[str, Any]:
    created = int(NOW - age * DAY)
    word = "vm" if kind == "qemu" else "ct"
    return {
        "volid": f"pbs:backup/{word}/{vmid}/{created}",
        "vmid": vmid,
        "subtype": kind,
        "ctime": created,
        "size": int(gigabytes * 1e9),
        "content": "backup",
    }


class SimulatedCluster:
    def __init__(self) -> None:
        self.time = 0.0
        self.log: list[tuple[str, str, dict[str, Any]]] = []
        self.live = {
            100: ("qemu", "web-1"),
            101: ("qemu", "db-1"),
            102: ("lxc", "dns-1"),
            103: ("qemu", "legacy-erp"),
            104: ("qemu", "new-app"),
        }
        self.backups = [
            _backup(100, "qemu", 0.3, 32),
            _backup(100, "qemu", 1.3, 32),
            _backup(101, "qemu", 0.3, 80),
            _backup(102, "lxc", 0.3, 4),
            _backup(103, "qemu", 9, 40),
        ]
        self.archived: dict[int, dict[str, Any]] = {
            100: {"name": "web-1", "memory": 4096, "agent": "1", "onboot": 1,
                  "scsi0": "scratch:vm-disk-0,size=32G", "ide2": "isos:iso/setup.iso,media=cdrom",
                  "net0": "virtio=BC:24:11:00:00:01,bridge=vmbr0"},
            101: {"name": "db-1", "memory": 16384, "agent": "enabled=1,fstrim_cloned_disks=1",
                  "scsi0": "scratch:vm-disk-0,size=80G",
                  "net0": "virtio=BC:24:11:00:00:02,bridge=vmbr0",
                  "net1": "virtio=BC:24:11:00:00:03,bridge=vmbr1"},
            102: {"hostname": "dns-1", "memory": 512, "rootfs": "scratch:subvol-0,size=8G",
                  "mp0": "/tank/zones,mp=/etc/zones", "net0": "name=eth0,bridge=vmbr0,ip=dhcp"},
            103: {"name": "legacy-erp", "memory": 8192, "hostpci0": "0000:01:00.0",
                  "sata0": "scratch:vm-disk-0,size=40G",
                  "net0": "e1000=BC:24:11:00:00:04,bridge=vmbr0"},
        }  # fmt: skip
        self.guests: dict[int, dict[str, Any]] = {}
        self.running: set[int] = set()
        self.booted_at: dict[int, float] = {}
        self.tasks: dict[str, tuple[float, str]] = {}
        self.free_memory = 64 * 2**30
        # Behaviour that tests can change, keyed by the original VMID.
        self.restore_error: dict[int, str] = {}
        self.boot_seconds: dict[int, float] = {}
        self.crashes: set[int] = {103}
        self.failing_checks: set[str] = {"test -s /srv/db/PG_VERSION"}
        self.origin: dict[int, int] = {}

    def clock(self) -> float:
        return self.time

    def now(self) -> float:
        return NOW + self.time

    def sleep(self, seconds: float) -> None:
        self.time += seconds

    def _start_task(self, seconds: float, outcome: str = "OK") -> str:
        upid = f"UPID:pve1:{len(self.tasks):08X}:task:"
        self.tasks[upid] = (self.time + seconds, outcome)
        return upid

    def call(self, method: str, path: str, params: Mapping[str, Any] | None = None) -> Any:
        args = dict(params or {})
        self.log.append((method, path, args))
        parts = path.strip("/").split("/")
        if path == "/cluster/resources":
            return self._resources()
        if parts[2:] == ["status"]:
            return {"memory": {"free": self.free_memory}}
        if parts[2] == "storage":
            return self.backups
        if parts[2] == "tasks":
            upid = parts[3].replace("%3A", ":")
            ends, outcome = self.tasks[upid]
            if method == "DELETE" or self.time < ends:
                return {"status": "running"}
            return {"status": "stopped", "exitstatus": outcome}
        if len(parts) == 3 and method == "POST":
            return self._restore(parts[2], args)
        vmid, tail = int(parts[3]), "/".join(parts[4:])
        if vmid not in self.guests:
            raise ApiError(f"guest {vmid} does not exist", 500)
        return self._guest_call(method, vmid, tail, args)

    def _resources(self) -> list[dict[str, Any]]:
        live = [
            {"vmid": v, "type": k, "name": n, "node": "pve2"} for v, (k, n) in self.live.items()
        ]
        tests = [
            {"vmid": v, "type": c["_kind"], "name": c.get("name", ""), "node": "pve1",
             "tags": c.get("tags", "")}
            for v, c in self.guests.items()
        ]  # fmt: skip
        return live + tests

    def _restore(self, kind: str, args: dict[str, Any]) -> str:
        vmid = int(args["vmid"])
        if vmid in self.guests or vmid in self.live:
            raise ApiError(f"unable to restore: {vmid} already exists", 500)
        volid = args.get("archive") or args["ostemplate"]
        backup = next(b for b in self.backups if b["volid"] == volid)
        source = backup["vmid"]
        seconds = backup["size"] / 250e6
        if source in self.restore_error:
            return self._start_task(seconds, self.restore_error[source])
        self.guests[vmid] = {**self.archived[source], "_kind": kind}
        self.origin[vmid] = source
        return self._start_task(seconds)

    def _guest_call(self, method: str, vmid: int, tail: str, args: dict[str, Any]) -> Any:
        source = self.origin.get(vmid, vmid)
        config = self.guests[vmid]
        crashed = source in self.crashes and self.time - self.booted_at.get(vmid, 0) > 5
        if tail == "config" and method == "GET":
            return {k: v for k, v in config.items() if k != "_kind"}
        if tail == "config":
            for key in str(args.pop("delete", "")).split(","):
                config.pop(key, None)
            config.update(args)
            return None
        if tail == "status/start":
            self.running.add(vmid)
            self.booted_at[vmid] = self.time
            return self._start_task(2)
        if tail == "status/stop":
            self.running.discard(vmid)
            return self._start_task(2)
        if tail == "status/current":
            up = vmid in self.running and not crashed
            return {"status": "running" if up else "stopped"}
        if tail == "agent/ping":
            if self.time - self.booted_at[vmid] < self.boot_seconds.get(source, 25) or crashed:
                raise ApiError("QEMU guest agent is not running", 500)
            return {}
        if tail == "agent/exec":
            self.last_command = " ".join(args["command"])
            return {"pid": 1}
        if tail == "agent/exec-status":
            return {"exited": 1, "exitcode": int(self.last_command in self.failing_checks)}
        if tail == "" and method == "DELETE":
            if vmid in self.running and not crashed:
                raise ApiError("guest is running", 500)
            del self.guests[vmid]
            self.running.discard(vmid)
            return self._start_task(3)
        raise ApiError(f"the simulator does not know {method} {tail}", 501)
