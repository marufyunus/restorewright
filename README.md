# restorewright

[![CI](https://github.com/marufyunus/restorewright/actions/workflows/ci.yml/badge.svg)](https://github.com/marufyunus/restorewright/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)

**A backup you have never restored is a guess.**

restorewright takes your Proxmox VE backups, restores them as throwaway guests with the
network disconnected, boots them, runs your checks inside, then deletes them. Every result
goes into a tamper-evident log.

![A simulated run](docs/run.svg)

## Try it without a cluster

You need Python 3.11 or newer, on Linux or macOS. There are no other dependencies.

```console
pip install git+https://github.com/marufyunus/restorewright
restorewright --simulate coverage
restorewright --simulate run
```

`--simulate` uses a built-in pretend cluster and touches nothing real.

## How a test works

1. **Choose.** Guests that failed last time go first, then those untested for longest,
   adjusted by the weight you give them.
2. **Restore** the newest backup into a VMID range you reserve for this tool.
3. **Isolate.** Disconnect every network card, and detach host devices and host folders. Then
   read the settings back. If anything is still connected, the guest is not started.
4. **Boot**, and wait for the QEMU guest agent.
5. **Check.** Run your commands inside the guest, such as `systemctl is-active nginx`.
6. **Delete** the copy and record the result, with restore and boot times.

| Level reached | What it proves |
|---|---|
| `restored` | The archive is readable and complete |
| `booted` | The guest starts and stays up |
| `responsive` | The operating system is up and its agent answers |
| `checked` | Your own checks passed |

A result is `passed`, `failed` or `inconclusive`. Inconclusive means the test could not run, for
example because memory was short. It never counts as a pass.

## Set it up

```console
restorewright init                                  # writes restorewright.toml
export RESTOREWRIGHT_TOKEN='restore@pve!wright=<secret>'
restorewright plan                                  # shows what would be tested
restorewright run --only 100                        # start with one unimportant guest
```

The token needs `VM.Allocate`, `VM.Config.*`, `VM.PowerMgmt`, `VM.Audit` and guest agent rights
on the test guests, `Datastore.AllocateSpace` on the restore storage, read access to the backup
storage, and `Sys.Audit`. See [permissions and safety](docs/safety.md).

Then schedule it, for example nightly:

```console
0 3 * * *  restorewright -c /etc/restorewright.toml run
```

## Commands

| Command | Purpose |
|---|---|
| `coverage` | Every guest, its newest backup and its last test, including guests with no backup |
| `plan` | What the next run would test |
| `run` | Run the tests |
| `report -o report.md` | Markdown report for an audit or a wiki |
| `verify` | Check that no past result was altered |
| `cleanup` | Find and remove copies left by an interrupted run |

Exit codes for `run`: `0` all passed, `1` a backup failed, `2` usage or connection error,
`3` something was inconclusive or needs cleaning up.

![Coverage in the simulated cluster](docs/coverage.svg)

## Status

This is an early release. The logic is covered by tests against a simulated cluster. **It has
not yet been proven on a wide range of live clusters, and it creates and deletes guests.** Try it
on a lab cluster first and read [permissions and safety](docs/safety.md).

## License

[Apache 2.0](LICENSE). Copyright 2026 Maruf Yunus.

Not affiliated with Proxmox Server Solutions GmbH.
