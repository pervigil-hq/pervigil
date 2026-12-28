"""Command-line entry point: what runs when you type `pervigil`.

Subcommands:
  pervigil collect          run the checks and print the results
  pervigil collect --json   the same, as JSON (for scripts and, later, the digest)
  pervigil drift            show what changed since the approved baseline
  pervigil drift --approve  make the current state the new baseline
"""

import argparse
import json
import sys
from pathlib import Path

from pervigil import __version__
from pervigil.baseline import BASELINE_PATH, BaselineError, load_baseline, save_baseline
from pervigil.checks.backups import check_backups
from pervigil.checks.cpu_temp import check_cpu_temp
from pervigil.checks.disk import check_disk
from pervigil.checks.docker import check_docker
from pervigil.checks.memory import check_memory
from pervigil.checks.updates import check_reboot, check_updates
from pervigil.config import Config, ConfigError, load_config
from pervigil.drift import check_drift, compare, is_ignored
from pervigil.result import Result, worst
from pervigil.snapshot import take_snapshot


def build_parser() -> argparse.ArgumentParser:
    """Describe the command line: program name, help text, options and subcommands.

    Kept separate from main() so tests can inspect the parser without running anything.
    """
    parser = argparse.ArgumentParser(
        prog="pervigil",
        description="A watchful morning report for your self-hosted server.",
    )
    # action="version" prints the text and exits, so no extra code is needed.
    parser.add_argument("--version", action="version", version=f"pervigil {__version__}")
    parser.add_argument(
        "--config", type=Path, help="path to pervigil.toml (default: ~/.config/pervigil/)"
    )

    sub = parser.add_subparsers(dest="command")
    collect = sub.add_parser("collect", help="run the checks and print the results")
    collect.add_argument("--json", action="store_true", help="print JSON instead of a table")

    drift = sub.add_parser("drift", help="show what changed since the approved baseline")
    choice = drift.add_mutually_exclusive_group()
    choice.add_argument("--diff", action="store_true", help="show the changes (the default)")
    choice.add_argument(
        "--approve", action="store_true", help="make the current state the new baseline"
    )
    return parser


def run_checks(config: Config) -> list[Result]:
    """Run every check with its settings from the config, in a fixed order."""
    results: list[Result] = []
    results += check_disk(config.disk.paths, config.disk.warn_percent, config.disk.crit_percent)
    results.append(check_memory(config.memory.warn_percent, config.memory.crit_percent))
    cpu = config.cpu_temp
    results += check_cpu_temp(cpu.warn_celsius, cpu.crit_celsius)  # [] without a CPU sensor
    results.append(check_updates(config.updates.warn_count))
    results.append(check_reboot())
    if config.docker.enabled:
        results += check_docker()  # [] when Docker isn't installed
    backups = config.backups
    results += check_backups(backups.paths, backups.warn_hours, backups.crit_hours)
    if config.drift.enabled:
        now = take_snapshot(config.docker.enabled)
        results.append(check_drift(BASELINE_PATH, config.drift.ignore, now))
    return results


def format_table(results: list[Result]) -> str:
    """Human-readable output: one line per check, worst status at the end."""
    # Names like "backup:/srv/backups/config" can be long: widen the column to fit.
    width = max([20, *(len(r.check) for r in results)])
    lines = [f"{r.status.value.upper():8} {r.check:{width}} {r.detail}" for r in results]
    lines.append(f"overall: {worst(results).value}")
    return "\n".join(lines)


def run_drift(config: Config, approve: bool) -> int:
    """The drift command: show the changes and, with approve, save the current state."""
    ignore = config.drift.ignore
    now = take_snapshot(config.docker.enabled)
    try:
        baseline = load_baseline(BASELINE_PATH)
    except BaselineError as e:
        if not approve:
            raise
        # Approving is also the way to repair a damaged baseline.
        print(f"replacing the old baseline: {e}")
        baseline = None
    approved = baseline.sections if baseline else {}

    # Show a section that was never approved in full, because all of it would be approved.
    for section, entries in now.sections.items():
        if section not in approved:
            print(f"{section} now ({len(entries)}):")
            for entry in entries:
                ignored = is_ignored(section, entry, ignore)
                print(f"  {entry}{'  (ignored by your config)' if ignored else ''}")

    if baseline is None:
        for section, problem in now.problems.items():
            print(f"can't check {section}: {problem}")
        question = "No baseline yet. If all of this belongs here"
    else:
        changes = compare(approved, now, ignore)
        print(f"{len(changes)} change(s) since the baseline of {baseline.approved}")
        for change in changes:
            print(f"  {change.status.value.upper():7} {change.text}")
        question = "If all of this was expected" if changes else None

    if approve:
        if now.problems:
            # Half a baseline would report the missing half as new later on.
            raise BaselineError(f"not approved: can't read {', '.join(now.problems)} (see above)")
        save_baseline(BASELINE_PATH, now.sections)
        counts = ", ".join(f"{len(entries)} {name}" for name, entries in now.sections.items())
        print(f"Approved as the new baseline: {counts}.")
    elif question:
        print(f"{question}: pervigil drift --approve")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse the arguments and run the chosen command.

    argv=None means "use the real command line" (sys.argv); tests pass a list instead.
    Returns the process exit code: 0 success, 1 the drift command couldn't
    do its job, 2 bad config or usage.
    """
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help()  # no subcommand given: show what is available
        return 0

    try:
        config = load_config(args.config)
    except ConfigError as e:
        print(f"pervigil: {e}", file=sys.stderr)
        return 2

    if args.command == "collect":
        results = run_checks(config)
        if args.json:
            payload = {"overall": worst(results).value, "results": [r.to_dict() for r in results]}
            print(json.dumps(payload, indent=2))
        else:
            print(format_table(results))
    elif args.command == "drift":
        try:
            return run_drift(config, approve=args.approve)
        except BaselineError as e:
            print(f"pervigil: {e}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    # Allows `python -m pervigil.cli` as well as the installed `pervigil` command.
    raise SystemExit(main())
