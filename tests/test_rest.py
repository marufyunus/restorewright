from __future__ import annotations

import json
import tomllib

import pytest

from restorewright import config, planner
from restorewright.api import ApiError, HttpApi, TaskFailed, segment, wait_task
from restorewright.cli import main
from restorewright.isolation import hazards, remedy
from restorewright.ledger import GENESIS, Ledger, LedgerError
from restorewright.simulated import CONFIG, DAY, NOW, SimulatedCluster

RISKY = {
    "net0": "virtio=BC:24:11:00:00:01,bridge=vmbr0,link_down=0",
    "hostpci0": "0000:01:00.0",
    "usb0": "host=1234:5678",
    "serial0": "/dev/ttyS0",
    "serial1": "socket",
    "virtiofs0": "shared",
    "hookscript": "local:snippets/hook.sh",
    "scsi0": "scratch:vm-9000-disk-0,size=8G",
    "scsi1": "/dev/disk/by-id/ata-LIVE,size=1T",
    "mp0": "/tank/data,mp=/data",
    "ide2": "isos:iso/a.iso,media=cdrom",
    "ide0": "scratch:vm-9000-cloudinit,media=cdrom",
    "scsihw": "virtio-scsi-single",
    "onboot": 1,
}


def test_remedy_clears_every_fixable_hazard():
    assert len(hazards(RISKY, "scratch")) == 10
    change = remedy(RISKY, "scratch")
    after = dict(RISKY)
    for key in change.pop("delete").split(","):
        del after[key]
    after.update(change)
    assert hazards(after, "scratch") == []
    assert after["scsi0"] == RISKY["scsi0"]
    assert after["net0"].count("link_down") == 1


def test_disk_on_another_storage_is_a_hazard():
    assert hazards({"scsi0": "production:vm-100-disk-0"}, "scratch") == ["scsi0 is not on scratch"]


def entry(vmid, result, days_ago):
    return {"vmid": vmid, "result": result, "finished": NOW - days_ago * DAY}


def test_ranking_prefers_failures_then_neglect():
    sim = SimulatedCluster()
    history = [entry(100, "passed", 5), entry(101, "passed", 50), entry(102, "failed", 1)]
    rows = planner.coverage(sim, CONFIG, history, NOW)
    # 102 failed. 103 was never tested (365). 101 is 50 x 2. 100 is 5 x 3.
    assert [c.backup.vmid for c in planner.choose(CONFIG, rows)] == [102, 103, 101, 100]


def test_inconclusive_does_not_count_as_tested():
    sim = SimulatedCluster()
    rows = planner.coverage(sim, CONFIG, [entry(100, "inconclusive", 0)], NOW)
    assert next(r for r in rows if r.vmid == 100).last_result == "never"


def test_coverage_flags_old_and_missing_backups():
    rows = {r.vmid: r for r in planner.coverage(SimulatedCluster(), CONFIG, [], NOW)}
    assert rows[104].newest is None and rows[104].stale
    assert rows[103].stale and not rows[100].stale


def test_ledger_detects_edits_and_removals(tmp_path):
    ledger = Ledger(tmp_path / "l.jsonl")
    assert ledger.read() == ([], GENESIS)
    for i in range(3):
        head = ledger.append({"n": i})
    assert ledger.read() == ([{"n": 0}, {"n": 1}, {"n": 2}], head)
    lines = ledger.path.read_text().splitlines()
    edited = json.loads(lines[1])
    edited["entry"]["n"] = 9
    for bad in ([lines[0], json.dumps(edited), lines[2]], [lines[0], lines[2]], ["{"]):
        ledger.path.write_text("\n".join(bad) + "\n")
        with pytest.raises(LedgerError):
            ledger.read()


def test_ledger_allows_one_run_at_a_time(tmp_path):
    ledger = Ledger(tmp_path / "l.jsonl")
    with ledger.lock(), pytest.raises(LedgerError), ledger.lock():
        pass


def test_example_config_is_valid():
    cfg = config.parse(tomllib.loads(config.EXAMPLE))
    assert cfg.policy(100).require_agent
    assert cfg.policy(105).skip
    assert cfg.policy(999) == config.GuestPolicy()


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("[9000, 9099]", "[9099, 9000]"),
        ("[9000, 9099]", "[1, 50]"),
        ("max_guests = 3", "max_gests = 3"),
        ('backup_storages = ["pbs"]', 'backup_storages = "pbs"'),
        ('[["systemctl", "is-active", "nginx"]]', '["systemctl is-active nginx"]'),
        ("weight = 3", "weight = 0"),
        ('node = "pve1"', ""),
    ],
)
def test_bad_config_is_rejected(old, new):
    assert old in config.EXAMPLE
    with pytest.raises(config.ConfigError):
        config.parse(tomllib.loads(config.EXAMPLE.replace(old, new)))


def test_task_warnings_count_as_success():
    sim = SimulatedCluster()
    ok, bad = sim._start_task(5, "WARNINGS: 1"), sim._start_task(5, "command failed")
    wait_task(sim, "pve1", ok, 60, clock=sim.clock, sleep=sim.sleep)
    with pytest.raises(TaskFailed):
        wait_task(sim, "pve1", bad, 60, clock=sim.clock, sleep=sim.sleep)


def test_api_requires_tls_and_quotes_segments():
    with pytest.raises(ApiError, match="https"):
        HttpApi("http://pve.example.com:8006", "t")
    assert segment("UPID:pve1:/x") == "UPID%3Apve1%3A%2Fx"


def test_cli_simulation(capsys):
    assert main(["--simulate", "run"]) == 1
    out = capsys.readouterr().out
    assert "PASSED" in out and "FAILED" in out
    assert main(["--simulate", "run", "--only", "100"]) == 0
    assert main(["--simulate", "run", "--only", "104"]) == 2
    assert main(["--simulate", "coverage", "--exit-code"]) == 1
    assert main(["--simulate", "cleanup"]) == 0


def test_cli_init_verify_report(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RESTOREWRIGHT_TOKEN", raising=False)
    assert main(["init"]) == 0
    assert main(["init"]) == 2  # never overwrites
    assert main(["plan"]) == 2  # no token
    sim_entry = {"finished": NOW, "vmid": 100, "result": "passed", "level": "checked",
                 "seconds": {"restore": 61}, "detail": "a|b"}  # fmt: skip
    Ledger(tmp_path / "restorewright.jsonl").append(sim_entry)
    capsys.readouterr()
    assert main(["verify"]) == 0 and main(["report"]) == 0
    text = capsys.readouterr().out
    assert "1 entries, chain intact" in text and "1m 01s" in text and "a\\|b" in text
