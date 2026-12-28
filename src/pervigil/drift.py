"""Drift: what changed since a person last said "this is right"?

The other checks ask "is this value bad?". Drift asks "is this *different*?". An open
port isn't good or bad by itself; what matters is whether someone expected it. Only a
person can know that, so Pervigil reports every difference and a person approves it:

    pervigil drift             show what changed since the baseline
    pervigil drift --approve   make the current state the new baseline

How serious a change is follows fixed rules:
    new port that other machines can reach   CRIT
    new port only on this machine            WARN
    new port only on your Tailscale network  WARN
    a port that disappeared                  WARN

Ports that move
---------------
Some programs get a new random high port at every start (see ports.py). After a reboot
that looks like one port gone and one new, on the same address. We treat such a pair as
one port that moved, and say nothing. A high port *without* a partner that disappeared
is still reported, so an extra listener can't hide behind this rule.
"""

import re
from dataclasses import dataclass
from pathlib import Path

from pervigil.baseline import BaselineError, load_baseline
from pervigil.ports import (
    PortsError,
    high_port_range,
    is_high_port,
    is_loopback,
    is_tailscale,
    list_ports,
)
from pervigil.result import Result, Status, severity

MAX_NAMED = 5  # name at most this many changes in the result, then "+N more"


@dataclass(frozen=True)
class Change:
    status: Status
    text: str  # e.g. "new port tcp 0.0.0.0:4444 (other machines can reach it)"


def compare_ports(
    before: list[str], now: list[str], ignore: list[str], high_ports: tuple[int, int]
) -> list[Change]:
    """List the differences between two port lists, most serious first."""
    # Applied to both sides, so a new ignore rule works at once, without a new approval.
    old = {entry for entry in before if not is_ignored(entry, ignore)}
    current = {entry for entry in now if not is_ignored(entry, ignore)}
    new, gone = _without_moved_ports(current - old, old - current, high_ports)

    changes = [_new_port(entry) for entry in sorted(new)]
    changes += [Change(Status.WARN, f"port gone {entry}") for entry in sorted(gone)]
    return sorted(changes, key=lambda change: severity(change.status), reverse=True)


def is_ignored(entry: str, patterns: list[str]) -> bool:
    """Does the entry match one of the ignore patterns? "*" stands for any text."""
    # re.escape makes every character mean itself; then we give "*" its meaning back.
    # (fnmatch would read the [ ] of an IPv6 address as a wildcard.)
    return any(re.fullmatch(re.escape(p).replace(r"\*", ".*"), entry) for p in patterns)


def _new_port(entry: str) -> Change:
    if is_loopback(entry):
        return Change(Status.WARN, f"new port {entry} (only this machine can reach it)")
    if is_tailscale(entry):
        return Change(Status.WARN, f"new port {entry} (your Tailscale network can reach it)")
    # Also the answer for an address we don't understand: better one alarm too many.
    return Change(Status.CRIT, f"new port {entry} (other machines can reach it)")


def _without_moved_ports(
    new: set[str], gone: set[str], high_ports: tuple[int, int]
) -> tuple[set[str], set[str]]:
    """Remove pairs of (gone, new) high ports on the same address: one port that moved."""
    new, gone = set(new), set(gone)
    for old_entry in sorted(gone):
        if not is_high_port(old_entry, high_ports):
            continue
        address = old_entry.rpartition(":")[0]  # "tcp 0.0.0.0"
        for new_entry in sorted(new):
            if new_entry.rpartition(":")[0] == address and is_high_port(new_entry, high_ports):
                gone.remove(old_entry)
                new.remove(new_entry)
                break  # one gone port excuses one new port, not more
    return new, gone


def check_drift(baseline_path: Path, ignore: list[str], ports=list_ports) -> Result:
    """The "drift" line in `pervigil collect`: how many differences, and which."""
    name = "drift"
    try:
        baseline = load_baseline(baseline_path)
        if baseline is None:
            return Result(name, Status.UNKNOWN, None, "no baseline yet: run `pervigil drift`")
        changes = compare_ports(baseline.ports, ports(), ignore, high_port_range())
    except (BaselineError, PortsError) as e:
        return Result(name, Status.UNKNOWN, None, f"can't check for changes: {e}")

    if not changes:
        return Result(name, Status.OK, 0, f"no changes since {baseline.approved[:10]}")
    named = [change.text for change in changes[:MAX_NAMED]]
    if len(changes) > MAX_NAMED:
        named.append(f"+{len(changes) - MAX_NAMED} more")
    # Sorted most serious first, so the first change has the overall status.
    return Result(name, changes[0].status, len(changes), "; ".join(named))
