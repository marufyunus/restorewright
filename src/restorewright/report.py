"""Human-readable output."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from restorewright.planner import Choice, Coverage

_COLOUR = {"passed": "32", "failed": "31", "inconclusive": "33", "stale": "31", "ok": "32"}


def tag(word: str, colour: bool, width: int = 13) -> str:
    text = word.upper().ljust(width)
    return f"\033[1;{_COLOUR[word]}m{text}\033[0m" if colour and word in _COLOUR else text


def duration(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes}m {rest:02d}s" if minutes else f"{rest}s"


def outcome_line(entry: Mapping[str, Any], colour: bool) -> str:
    times = entry["seconds"]
    total = times.get("restore", 0) + times.get("boot", 0)
    line = f"{tag(entry['result'], colour)} {entry['vmid']:<6} {duration(total):>8}  "
    line += str(entry["detail"])
    if entry["cleanup"] not in ("done", "not needed"):
        line += f" [cleanup: {entry['cleanup']}]"
    return line


def plan_text(choices: Iterable[Choice]) -> str:
    rows = [
        f"{c.backup.vmid:<6} {c.backup.size / 1e9:>7.1f} GB  {c.reason:<36} {c.backup.volid}"
        for c in choices
    ]
    return "\n".join(rows) or "Nothing to test."


def coverage_text(rows: Iterable[Coverage], colour: bool) -> str:
    lines = [
        f"{'STATE':<7} {'VMID':<6} {'NAME':<20} {'NEWEST BACKUP':<15} {'LAST TEST':<14} LAST PASS"
    ]
    for row in rows:
        age = "none" if row.backup_age_days is None else f"{row.backup_age_days:.1f} days ago"
        seen = "never" if row.last_pass_days is None else f"{row.last_pass_days:.0f} days ago"
        state = tag("stale" if row.stale else "ok", colour, 7)
        lines.append(
            f"{state} {row.vmid:<6} {row.name[:20]:<20} {age:<15} {row.last_result:<14} {seen}"
        )
    return "\n".join(lines)


def _when(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, UTC).strftime("%Y-%m-%d %H:%M UTC")


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def markdown(entries: list[dict[str, Any]], head: str) -> str:
    counts = {
        r: sum(e["result"] == r for e in entries) for r in ("passed", "failed", "inconclusive")
    }
    lines = [
        "# Restore test report",
        "",
        f"{len(entries)} tests: {counts['passed']} passed, {counts['failed']} failed, "
        f"{counts['inconclusive']} inconclusive.",
        "",
        "| Finished | Guest | Result | Level | Restore | Boot | Detail |",
        "|---|---|---|---|---|---|---|",
    ]
    for entry in reversed(entries):
        times = entry["seconds"]
        lines.append(
            f"| {_when(entry['finished'])} | {entry['vmid']} | {entry['result']} "
            f"| {entry['level']} | {duration(times['restore']) if 'restore' in times else '-'} "
            f"| {duration(times['boot']) if 'boot' in times else '-'} | {_cell(entry['detail'])} |"
        )
    lines += ["", f"Ledger head: `{head}`", ""]
    return "\n".join(lines)
