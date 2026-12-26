"""Command line entry point."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

from restorewright import __version__, config, planner, report
from restorewright.api import Api, ApiError, HttpApi
from restorewright.engine import Engine
from restorewright.ledger import Ledger, LedgerError
from restorewright.simulated import CONFIG, SimulatedCluster

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_INCONCLUSIVE = 0, 1, 2, 3


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="restorewright", description="Prove that Proxmox VE backups restore."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-c", "--config", type=Path, default=Path("restorewright.toml"))
    parser.add_argument(
        "--simulate", action="store_true", help="use a built-in pretend cluster, touch nothing real"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, text: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=text, description=text)

    add("init", "Write an example configuration file.")
    cov = add("coverage", "Show every guest, its newest backup and its last test.")
    cov.add_argument("--exit-code", action="store_true", help="exit 1 if any guest is stale")
    for name, text in (
        ("plan", "Show what the next run would test. Changes nothing."),
        ("run", "Restore, boot, check and delete the chosen guests."),
    ):
        add(name, text).add_argument(
            "--only", type=int, action="append", default=[], metavar="VMID"
        )
    rep = add("report", "Write a Markdown report from the ledger.")
    rep.add_argument("-o", "--output", type=Path)
    add("verify", "Check that the ledger has not been altered.")
    clean = add("cleanup", "List test copies left by interrupted runs.")
    clean.add_argument("--yes", action="store_true", help="delete them")
    return parser


def _run_drills(engine: Engine, choices: list[planner.Choice], ledger: Ledger, colour: bool) -> int:
    results = []
    for choice in choices:
        entry = engine.drill(choice.backup).as_entry()
        ledger.append(entry)
        results.append(entry)
        print(report.outcome_line(entry, colour), flush=True)
    if any(e["result"] == "failed" for e in results):
        return EXIT_FAILED
    if any(e["result"] == "inconclusive" or e["cleanup"] not in ("done", "not needed")
           for e in results):  # fmt: skip
        return EXIT_INCONCLUSIVE
    return EXIT_OK


def _with_cluster(
    args: argparse.Namespace, cfg: config.Config, engine: Engine, ledger: Ledger
) -> int:
    colour = sys.stdout.isatty() and "NO_COLOR" not in os.environ
    if args.command == "cleanup":
        left = engine.leftovers()
        for kind, vmid, name in left:
            if args.yes:
                engine.destroy(kind, vmid)
            print(f"{'deleted' if args.yes else 'found'} {vmid} {name}".rstrip())
        if not left:
            print("Nothing to clean up.")
        elif not args.yes:
            print("Run again with --yes to delete them.")
        return EXIT_OK

    history, _ = ledger.read()
    rows = planner.coverage(engine.api, cfg, history, engine.now())
    if args.command == "coverage":
        print(report.coverage_text(rows, colour))
        return EXIT_FAILED if args.exit_code and any(r.stale for r in rows) else EXIT_OK
    missing = set(args.only) - {r.vmid for r in rows if r.newest}
    if missing:
        raise config.ConfigError(f"no backup found for {', '.join(map(str, sorted(missing)))}")
    choices = planner.choose(cfg, rows, args.only)
    if args.command == "plan" or not choices:
        print(report.plan_text(choices))
        return EXIT_OK
    with ledger.lock():
        return _run_drills(engine, choices, ledger, colour)


def _dispatch(args: argparse.Namespace, scratch: Path) -> int:
    if args.command == "init":
        with open(args.config, "x", encoding="utf-8") as handle:
            handle.write(config.EXAMPLE)
        print(f"wrote {args.config}")
        return EXIT_OK

    cfg = CONFIG if args.simulate else config.load(args.config)
    ledger = Ledger(scratch / "ledger.jsonl" if args.simulate else Path(cfg.ledger))
    if args.command in ("report", "verify"):
        entries, head = ledger.read()
        if args.command == "verify":
            print(f"{len(entries)} entries, chain intact, head {head}")
        elif args.output:
            args.output.write_text(report.markdown(entries, head), encoding="utf-8")
        else:
            print(report.markdown(entries, head), end="")
        return EXIT_OK

    def say(text: str) -> None:
        print(f"  {text}", file=sys.stderr, flush=True)

    if args.simulate:
        sim = SimulatedCluster()
        engine = Engine(sim, cfg, clock=sim.clock, now=sim.now, sleep=sim.sleep, say=say)
    else:
        token = os.environ.get("RESTOREWRIGHT_TOKEN", "")
        if not token:
            raise ApiError("set RESTOREWRIGHT_TOKEN to user@realm!tokenid=secret")
        api: Api = HttpApi(cfg.url, token, cfg.ca_file)
        engine = Engine(api, cfg, clock=time.monotonic, say=say)
    return _with_cluster(args, cfg, engine, ledger)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        with tempfile.TemporaryDirectory(prefix="restorewright-") as scratch:
            return _dispatch(args, Path(scratch))
    except (config.ConfigError, ApiError, LedgerError, TimeoutError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
