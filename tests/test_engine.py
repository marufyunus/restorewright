from __future__ import annotations

from dataclasses import replace

import pytest

from restorewright import planner
from restorewright.api import ApiError
from restorewright.config import GuestPolicy
from restorewright.engine import Engine
from restorewright.simulated import CONFIG, SimulatedCluster


@pytest.fixture
def sim():
    return SimulatedCluster()


def drill(sim, vmid, config=CONFIG):
    engine = Engine(sim, config, clock=sim.clock, now=sim.now, sleep=sim.sleep)
    return engine.drill(planner.newest_per_guest(planner.backups(sim, config))[vmid])


def calls(sim, method, ending=""):
    return [(p, a) for m, p, a in sim.log if m == method and p.endswith(ending)]


def test_pass_with_checks(sim):
    out = drill(sim, 100)
    assert (out.result, out.level, out.cleanup) == ("passed", "checked", "done")
    assert out.seconds["restore"] >= 128
    assert sim.guests == {}


def test_restore_never_forces_and_makes_macs_unique(sim):
    drill(sim, 100)
    _, args = calls(sim, "POST", "/qemu")[0]
    assert "force" not in args
    assert args["unique"] == 1
    assert args["vmid"] == 9000


def config_at_start(sim, vmid):
    """Run a drill and return the guest config at the moment it was started."""
    seen = {}
    real = sim.call

    def spy(method, path, params=None):
        if path.endswith("/status/start"):
            seen.update(sim.guests[9000])
        return real(method, path, params)

    sim.call = spy
    return drill(sim, vmid), seen


def test_guest_is_isolated_before_it_starts(sim):
    _, seen = config_at_start(sim, 101)
    assert "link_down=1" in seen["net0"] and "link_down=1" in seen["net1"]
    assert seen["tags"] == "restorewright"


def test_host_folders_and_devices_are_detached_before_start(sim):
    assert "mp0" in sim.archived[102] and "hostpci0" in sim.archived[103]
    out, seen = config_at_start(sim, 102)
    assert (out.result, out.level) == ("passed", "booted")
    assert "mp0" not in seen and "rootfs" in seen
    _, seen = config_at_start(sim, 103)
    assert "hostpci0" not in seen


@pytest.mark.parametrize("key", ["args", "lxc"])
def test_unremovable_hazard_blocks_start(sim, key):
    sim.archived[100][key] = "something raw"
    out = drill(sim, 100)
    assert out.result == "inconclusive"
    assert "isolation incomplete" in out.detail
    assert not calls(sim, "POST", "/status/start")
    assert sim.guests == {}


def test_config_change_that_does_not_stick_blocks_start(sim):
    real = sim.call

    def ignores_updates(method, path, params=None):
        return None if method == "PUT" else real(method, path, params)

    sim.call = ignores_updates
    assert drill(sim, 100).result == "inconclusive"
    assert not calls(sim, "POST", "/status/start")
    assert sim.guests == {}


def test_failed_check_fails_the_backup(sim):
    out = drill(sim, 101)
    assert out.result == "failed"
    assert "PG_VERSION" in out.detail
    assert [c["exit_code"] for c in out.checks] == [0, 1]
    assert sim.guests == {}


def test_crash_after_boot(sim):
    out = drill(sim, 103)
    assert (out.result, out.detail) == ("failed", "started, then stopped by itself")
    assert sim.guests == {}


def test_failed_restore_deletes_nothing(sim):
    sim.restore_error[100] = "archive is corrupt"
    out = drill(sim, 100)
    assert out.result == "failed" and "corrupt" in out.detail
    assert not calls(sim, "DELETE")


def test_refused_restore_deletes_nothing(sim):
    # Someone takes the VMID between our lookup and our request.
    real = sim.call

    def race(method, path, params=None):
        if method == "POST" and path.endswith("/qemu"):
            sim.guests[9000] = {"_kind": "qemu", "name": "not-ours"}
        return real(method, path, params)

    sim.call = race
    out = drill(sim, 100)
    assert out.result == "inconclusive"
    assert sim.guests[9000]["name"] == "not-ours"
    assert not calls(sim, "DELETE")


def test_silent_agent_times_out(sim):
    sim.boot_seconds[100] = 10_000
    out = drill(sim, 100)
    assert out.result == "failed" and "agent did not answer" in out.detail


def test_low_memory_is_inconclusive(sim):
    sim.free_memory = 2**30
    out = drill(sim, 100)
    assert out.result == "inconclusive" and "memory" in out.detail
    assert sim.guests == {}


def test_recovery_time_target(sim):
    config = replace(CONFIG, guests={100: GuestPolicy(rto_minutes=1)})
    out = drill(sim, 100, config)
    assert out.result == "failed" and "target is 1" in out.detail


def test_checks_without_agent_are_inconclusive(sim):
    sim.archived[100]["agent"] = "0"
    assert drill(sim, 100).result == "inconclusive"


def test_restore_timeout_stops_the_task(sim):
    out = drill(sim, 100, replace(CONFIG, restore_timeout=10))
    assert out.result == "inconclusive"
    assert "by hand" in out.cleanup
    assert [p for p, _ in calls(sim, "DELETE")] and "/tasks/" in calls(sim, "DELETE")[0][0]


def test_interrupt_still_cleans_up(sim):
    real = sim.call

    def interrupt(method, path, params=None):
        if path.endswith("/agent/ping"):
            raise KeyboardInterrupt
        return real(method, path, params)

    sim.call = interrupt
    with pytest.raises(KeyboardInterrupt):
        drill(sim, 100)
    assert sim.guests == {}


def test_destroy_refuses_outside_the_range(sim):
    with pytest.raises(ApiError, match="refusing"):
        Engine(sim, CONFIG).destroy("qemu", 100)
    assert not calls(sim, "DELETE")


def test_full_range_is_inconclusive(sim):
    for vmid in range(9000, 9010):
        sim.guests[vmid] = {"_kind": "qemu"}
    out = drill(sim, 100)
    assert "no free VMID" in out.detail
    assert len(sim.guests) == 10


def test_leftovers_need_tag_and_range(sim):
    sim.guests[9000] = {"_kind": "qemu", "tags": "a;restorewright"}
    sim.guests[9001] = {"_kind": "qemu", "tags": "important"}
    sim.guests[8000] = {"_kind": "qemu", "tags": "restorewright"}
    assert [v for _, v, _ in Engine(sim, CONFIG).leftovers()] == [9000]
