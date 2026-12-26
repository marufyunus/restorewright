"""Run one restore drill from start to clean finish."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from restorewright.api import Api, ApiError, TaskFailed, segment, wait_task
from restorewright.config import Config
from restorewright.isolation import hazards, remedy
from restorewright.planner import Backup

TAG = "restorewright"
LEVELS = ("none", "restored", "booted", "responsive", "checked")


class Inconclusive(RuntimeError):
    """The drill could not run. This says nothing about the backup itself."""


class BackupFailed(RuntimeError):
    """The backup was tested and did not meet expectations."""


@dataclass
class Outcome:
    run: str
    vmid: int
    volid: str
    backup_created: int
    test_vmid: int = 0
    result: str = "inconclusive"
    level: str = "none"
    detail: str = ""
    started: float = 0.0
    finished: float = 0.0
    seconds: dict[str, float] = field(default_factory=dict)
    checks: list[dict[str, Any]] = field(default_factory=list)
    cleanup: str = "not needed"

    @property
    def recovery_seconds(self) -> float:
        return self.seconds.get("restore", 0.0) + self.seconds.get("boot", 0.0)

    def as_entry(self) -> dict[str, Any]:
        return dict(self.__dict__)


class Engine:
    def __init__(
        self,
        api: Api,
        config: Config,
        *,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        say: Callable[[str], None] = lambda _: None,
    ) -> None:
        self.api, self.config = api, config
        self.clock, self.now, self.sleep, self.say = clock, now, sleep, say

    def _task(self, upid: Any, timeout: float) -> None:
        if upid:
            wait_task(
                self.api, self.config.node, str(upid), timeout, clock=self.clock, sleep=self.sleep
            )

    def _guest(self, kind: str, vmid: int) -> str:
        return f"/nodes/{self.config.node}/{kind}/{vmid}"

    def free_vmid(self) -> int:
        used = {int(r["vmid"]) for r in self.api.call("GET", "/cluster/resources", {"type": "vm"})}
        for vmid in range(self.config.vmid_first, self.config.vmid_last + 1):
            if vmid not in used:
                return vmid
        raise Inconclusive("no free VMID in the reserved range, try 'restorewright cleanup'")

    def drill(self, backup: Backup) -> Outcome:
        out = Outcome(
            run=uuid.uuid4().hex[:12],
            vmid=backup.vmid,
            volid=backup.volid,
            backup_created=backup.created,
            started=self.now(),
        )
        created = False
        try:
            if self.config.owns(backup.vmid):
                raise Inconclusive("this backup belongs to the reserved VMID range")
            out.test_vmid = self.free_vmid()
            self.say(f"restoring {backup.volid} as {out.test_vmid}")
            self._restore(backup, out)
            created = True
            out.level = "restored"
            self._isolate(backup, out)
            self._boot(backup, out)
            self._judge_time(backup, out)
            out.result, out.detail = "passed", f"reached level '{out.level}'"
        except BackupFailed as exc:
            out.result, out.detail = "failed", str(exc)
        except (Inconclusive, ApiError, TimeoutError) as exc:
            out.result, out.detail = "inconclusive", str(exc)
        finally:
            # Runs on Ctrl-C as well, so a test copy is not left behind.
            if created:
                out.cleanup = self._clean(backup.kind, out.test_vmid)
            out.finished = self.now()
        return out

    def _restore(self, backup: Backup, out: Outcome) -> None:
        params: dict[str, Any] = {
            "vmid": out.test_vmid,
            "storage": self.config.restore_storage,
            "unique": 1,
        }
        if backup.kind == "qemu":
            params["archive"] = backup.volid
        else:
            params.update(ostemplate=backup.volid, restore=1)
        begin = self.clock()
        # Without 'force', Proxmox refuses to overwrite an existing guest. If
        # this call is refused, nothing was created and nothing is cleaned up.
        upid = self.api.call("POST", f"/nodes/{self.config.node}/{backup.kind}", params)
        try:
            self._task(upid, self.config.restore_timeout)
        except TaskFailed as exc:
            raise BackupFailed(
                f"restore failed: {exc}. Check that VMID {out.test_vmid} is not left over"
            ) from exc
        except (TimeoutError, KeyboardInterrupt):
            self._abort(str(upid))
            out.cleanup = f"restore was stopped, check VMID {out.test_vmid} by hand"
            raise
        out.seconds["restore"] = round(self.clock() - begin, 1)

    def _abort(self, upid: str) -> None:
        try:
            self.api.call("DELETE", f"/nodes/{self.config.node}/tasks/{segment(upid)}")
        except ApiError as exc:
            self.say(f"could not stop the restore task: {exc}")

    def _isolate(self, backup: Backup, out: Outcome) -> None:
        path = f"{self._guest(backup.kind, out.test_vmid)}/config"
        change = remedy(self.api.call("GET", path), self.config.restore_storage)
        change["tags"] = TAG
        change["description"] = f"{TAG} run {out.run}, test copy of {backup.vmid}. Safe to delete."
        self.api.call("PUT", path, change)
        left = hazards(self.api.call("GET", path), self.config.restore_storage)
        if left:
            raise Inconclusive(f"not started, isolation incomplete: {'; '.join(left)}")

    def _boot(self, backup: Backup, out: Outcome) -> None:
        policy = self.config.policy(backup.vmid)
        base = self._guest(backup.kind, out.test_vmid)
        config = self.api.call("GET", f"{base}/config")
        needed = int(config.get("memory", 512)) * 2**20
        free = int(self.api.call("GET", f"/nodes/{self.config.node}/status")["memory"]["free"])
        if free < needed:
            raise Inconclusive(
                f"needs {needed / 2**30:.1f} GB of memory, {self.config.node} has "
                f"{free / 2**30:.1f} GB free"
            )
        self.say(f"starting {out.test_vmid} with its network disconnected")
        begin = self.clock()
        try:
            self._task(self.api.call("POST", f"{base}/status/start"), self.config.boot_timeout)
        except TaskFailed as exc:
            raise BackupFailed(f"did not start: {exc}") from exc

        agent = backup.kind == "qemu" and str(config.get("agent", "0")).split(",")[0] in (
            "1",
            "enabled=1",
        )
        if policy.require_agent and not agent:
            raise Inconclusive("checks need the QEMU guest agent, which this guest does not enable")
        if agent:
            self._wait_for_agent(base)
            out.seconds["boot"] = round(self.clock() - begin, 1)
            out.level = "responsive"
            self._checks(base, policy.checks, out)
        else:
            self.sleep(self.config.settle_seconds)
            if self.api.call("GET", f"{base}/status/current").get("status") != "running":
                raise BackupFailed("started, then stopped by itself")
            out.seconds["boot"] = round(self.clock() - begin, 1)
            out.level = "booted"

    def _wait_for_agent(self, base: str) -> None:
        deadline = self.clock() + self.config.boot_timeout
        while True:
            try:
                self.api.call("POST", f"{base}/agent/ping")
                return
            except ApiError:
                if self.api.call("GET", f"{base}/status/current").get("status") != "running":
                    raise BackupFailed("stopped before the guest agent answered") from None
            if self.clock() >= deadline:
                raise BackupFailed(
                    f"guest agent did not answer within {self.config.boot_timeout:g} seconds"
                )
            self.sleep(5)

    def _checks(self, base: str, commands: tuple[tuple[str, ...], ...], out: Outcome) -> None:
        for command in commands:
            code = self._exec(base, command)
            out.checks.append({"command": list(command), "exit_code": code})
            self.say(f"check {' '.join(command)}: {'ok' if code == 0 else 'failed'}")
        bad = [" ".join(c["command"]) for c in out.checks if c["exit_code"] != 0]
        if bad:
            raise BackupFailed(f"check failed: {'; '.join(bad)}")
        if commands:
            out.level = "checked"

    def _exec(self, base: str, command: tuple[str, ...]) -> int | None:
        """Exit code, or None if the command never finished. Output is not stored,
        because it could contain data from inside the guest."""
        pid = self.api.call("POST", f"{base}/agent/exec", {"command": list(command)})["pid"]
        deadline = self.clock() + self.config.check_timeout
        while self.clock() < deadline:
            status = self.api.call("GET", f"{base}/agent/exec-status", {"pid": pid})
            if status.get("exited"):
                return int(status.get("exitcode", 1))
            self.sleep(1)
        return None

    def _judge_time(self, backup: Backup, out: Outcome) -> None:
        limit = self.config.policy(backup.vmid).rto_minutes
        if limit is not None and out.recovery_seconds > limit * 60:
            raise BackupFailed(
                f"recovery took {out.recovery_seconds / 60:.1f} minutes, the target is {limit:g}"
            )

    def _clean(self, kind: str, vmid: int) -> str:
        try:
            self.destroy(kind, vmid)
        except (ApiError, TimeoutError) as exc:
            self.say(f"cleanup of {vmid} failed: {exc}")
            return f"failed: {exc}"
        return "done"

    def destroy(self, kind: str, vmid: int) -> None:
        if not self.config.owns(vmid):
            raise ApiError(f"refusing to delete {vmid}, it is outside the reserved range")
        base = self._guest(kind, vmid)
        if self.api.call("GET", f"{base}/status/current").get("status") != "stopped":
            self._task(self.api.call("POST", f"{base}/status/stop"), 120)
        self._task(self.api.call("DELETE", base, {"purge": 1}), 600)

    def leftovers(self) -> list[tuple[str, int, str]]:
        """Test copies from interrupted runs: in range, on this node, and tagged."""
        found = []
        for res in self.api.call("GET", "/cluster/resources", {"type": "vm"}):
            vmid = int(res["vmid"])
            tags = str(res.get("tags", "")).replace(",", ";").split(";")
            if self.config.owns(vmid) and TAG in tags and res.get("node") == self.config.node:
                found.append((str(res["type"]), vmid, str(res.get("name", ""))))
        return found
