"""Which systemd units are enabled, so start by themselves?

systemd starts nearly everything on Ubuntu and Debian: services, timers (systemd's own
cron jobs), sockets and more. It calls all of these "units". An *enabled* unit starts at
boot, so a new one is worth knowing about: a package may have added it, or someone who
wants their program to survive a reboot.

We ask `systemctl` for the list, as JSON. That works without root.

Units of a single user (`systemctl --user`) are not covered.
"""

import json
import re
import subprocess

SYSTEMCTL = ["systemctl", "list-unit-files", "--state=enabled", "--output=json", "--no-pager"]
SYSTEMCTL_TIMEOUT = 30  # seconds


class UnitsError(Exception):
    """systemctl couldn't tell us (missing, failed, or took too long)."""


def list_units() -> list[str]:
    """Every enabled unit, sorted, like "ssh.service". Raises UnitsError if we can't tell."""
    try:
        done = subprocess.run(SYSTEMCTL, capture_output=True, text=True, timeout=SYSTEMCTL_TIMEOUT)
    except FileNotFoundError:
        raise UnitsError("systemctl not found") from None
    except subprocess.TimeoutExpired:
        raise UnitsError(f"systemctl took longer than {SYSTEMCTL_TIMEOUT} s") from None
    if done.returncode != 0:
        last = (done.stderr.strip().splitlines() or ["no error message"])[-1]
        raise UnitsError(f"systemctl failed (exit {done.returncode}): {last}")
    return parse_units(done.stdout)


def parse_units(output: str) -> list[str]:
    """Turn systemctl's JSON into a sorted list of unit names."""
    try:
        names = {without_revision(unit["unit_file"]) for unit in json.loads(output)}
    except (ValueError, TypeError, KeyError):
        raise UnitsError("systemctl gave an answer we can't read") from None
    return sorted(names)


def without_revision(name: str) -> str:
    """Leave the revision number out of snap units: "snap-core24-2307.mount" -> "snap-core24.mount".

    Snap packages update themselves, and each update brings a unit with a new number.
    Comparing the numbers would report a change every few days that nobody made.
    """
    return re.sub(r"^(snap-.+)-x?\d+\.mount$", r"\1.mount", name)
