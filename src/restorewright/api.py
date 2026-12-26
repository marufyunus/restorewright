"""A small Proxmox VE API client built on the standard library."""

from __future__ import annotations

import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any, Protocol


class ApiError(RuntimeError):
    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class TaskFailed(ApiError):
    """Proxmox accepted the task, but the task did not end well."""


class Api(Protocol):
    def call(self, method: str, path: str, params: Mapping[str, Any] | None = None) -> Any: ...


class HttpApi:
    def __init__(self, url: str, token: str, ca_file: str | None = None) -> None:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            raise ApiError("proxmox.url must start with https://")
        self._base = f"https://{parts.netloc}/api2/json"
        self._token = token
        self._ssl = ssl.create_default_context(cafile=ca_file)

    def call(self, method: str, path: str, params: Mapping[str, Any] | None = None) -> Any:
        url, body = self._base + path, None
        encoded = urllib.parse.urlencode(params or {}, doseq=True)
        if method in ("GET", "DELETE"):
            url += f"?{encoded}" if encoded else ""
        else:
            body = encoded.encode()
        request = urllib.request.Request(
            url, data=body, method=method, headers={"Authorization": f"PVEAPIToken={self._token}"}
        )
        try:
            with urllib.request.urlopen(request, timeout=60, context=self._ssl) as reply:
                return json.load(reply).get("data")
        except urllib.error.HTTPError as exc:
            detail = exc.read(2000).decode(errors="replace").strip()
            raise ApiError(
                f"{method} {path}: HTTP {exc.code} {exc.reason} {detail}".rstrip(), exc.code
            ) from exc
        except (OSError, ValueError) as exc:
            raise ApiError(f"{method} {path}: {exc}") from exc


def segment(value: Any) -> str:
    """Quote one path segment. Task ids and volume ids contain ':' and '/'."""
    return urllib.parse.quote(str(value), safe="")


def wait_task(
    api: Api,
    node: str,
    upid: str,
    timeout: float,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Block until a Proxmox task ends. Raise if it failed or ran out of time."""
    deadline = clock() + timeout
    while True:
        status = api.call("GET", f"/nodes/{node}/tasks/{segment(upid)}/status")
        if status.get("status") == "stopped":
            outcome = str(status.get("exitstatus", "unknown"))
            # Proxmox reports success with remarks as "WARNINGS: n".
            if outcome == "OK" or outcome.startswith("WARNINGS"):
                return
            raise TaskFailed(f"task ended with: {outcome}")
        if clock() >= deadline:
            raise TimeoutError(f"task still running after {timeout:g} seconds")
        sleep(2)
