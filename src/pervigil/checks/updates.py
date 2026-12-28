"""Updates check: are package updates waiting, and does the server need a reboot?

Two separate results, because they need different actions:
  - "updates": packages waiting to be installed (install them),
  - "reboot":  something already installed only takes effect after a restart.

How we find pending updates
---------------------------
We ask apt to *simulate* a full upgrade:

    apt-get --simulate dist-upgrade

A simulation changes nothing and works without root. It reads the package lists
apt already has on disk, so it never touches the network (unattended-upgrades or
`apt update` keeps those lists fresh). Each package it would install prints a
line starting with "Inst", for example:

    Inst libc6 [2.39-0ubuntu8.3] (2.39-0ubuntu8.4 Ubuntu:24.04/noble-updates,
         Ubuntu:24.04/noble-security [amd64])

The part in round brackets lists where the new version comes from; if any of
those sources is a "-security" one, it is a security update.

Why apt-get and not apt? `apt` prints "WARNING: apt does not have a stable CLI
interface": its output may change between releases. `apt-get` is the stable
interface meant for scripts. It also leaves out Ubuntu's *phased* updates (rolled
out to a few machines at a time), which apt would refuse to install anyway, so
we don't nag about updates nobody can install yet.

How we know a reboot is needed
------------------------------
1. Ubuntu (and Debian with unattended-upgrades) creates the file
   /var/run/reboot-required after an update that needs a restart, and lists the
   packages responsible in /var/run/reboot-required.pkgs.
2. Debian doesn't always create that file, so we also compare the running kernel
   (`uname -r`) with the newest kernel image in /boot. We look at /boot and not
   /lib/modules: removing an old kernel can leave its /lib/modules folder behind,
   so /boot is the reliable list of installed kernels.
"""

import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

from pervigil.result import Result, Status

REBOOT_FLAG = Path("/var/run/reboot-required")
BOOT_DIR = Path("/boot")
APT_SIMULATE = ["apt-get", "--simulate", "dist-upgrade"]
APT_TIMEOUT = 120  # seconds; a simulation is normally done in a few seconds


class AptError(Exception):
    """apt-get couldn't tell us (missing, failed, or took too long)."""


def run_apt_simulation() -> str:
    """Run the simulation and return its output. Raises AptError instead of crashing."""
    # LC_ALL=C: English, untranslated output, so "Inst" is always "Inst".
    env = {**os.environ, "LC_ALL": "C"}
    try:
        done = subprocess.run(
            APT_SIMULATE, capture_output=True, text=True, timeout=APT_TIMEOUT, env=env
        )
    except FileNotFoundError:
        raise AptError("apt-get not found (Pervigil supports Debian and Ubuntu)") from None
    except subprocess.TimeoutExpired:
        raise AptError(f"apt-get took longer than {APT_TIMEOUT} s") from None
    if done.returncode != 0:
        # Show apt's own last error line, e.g. "E: Could not get lock ..."
        last = (done.stderr.strip().splitlines() or ["no error message"])[-1]
        raise AptError(f"apt-get failed (exit {done.returncode}): {last}")
    return done.stdout


def count_updates(simulation: str) -> tuple[int, int]:
    """Count the "Inst" lines in a simulation: (all updates, security updates)."""
    total = security = 0
    for line in simulation.splitlines():
        if not line.startswith("Inst "):
            continue
        total += 1
        # The sources sit inside the round brackets; the old version is in [square] ones.
        sources = line[line.find("(") :]
        if "-security" in sources.lower():
            security += 1
    return total, security


def check_updates(warn_count: int, simulate: Callable[[], str] = run_apt_simulation) -> Result:
    """Return one Result named "updates" with the number of pending updates.

    WARN when any security update is waiting, or when warn_count or more updates
    pile up. Never CRIT: pending updates are normal for a day or two.
    simulate is a parameter so tests can hand in sample apt output.
    """
    name = "updates"
    try:
        total, security = count_updates(simulate())
    except AptError as e:
        return Result(name, Status.UNKNOWN, None, f"can't check updates: {e}")

    if total == 0:
        return Result(name, Status.OK, 0, "no updates pending")
    status = Status.WARN if security or total >= warn_count else Status.OK
    return Result(name, status, total, f"{total} pending ({security} security)")


def check_reboot(
    flag: Path = REBOOT_FLAG, boot_dir: Path = BOOT_DIR, running: str | None = None
) -> Result:
    """Return one Result named "reboot": WARN if a restart is needed, OK if not.

    value is 1 when a reboot is needed and 0 when it isn't, so the digest can
    show trends with the same number field every check uses.
    flag, boot_dir and running (the running kernel) are parameters for tests.
    """
    name = "reboot"
    running = running or os.uname().release
    reasons = []

    if flag.exists():
        packages = _flagged_packages(flag.with_name(flag.name + ".pkgs"))
        reasons.append(f"required by {packages}" if packages else "required")

    newest = _newest_kernel(boot_dir)
    if newest and _version_key(newest) > _version_key(running):
        reasons.append(f"newer kernel {newest} installed, running {running}")

    if reasons:
        return Result(name, Status.WARN, 1, "reboot " + "; ".join(reasons))
    return Result(name, Status.OK, 0, "no reboot needed")


def _flagged_packages(pkgs_file: Path, limit: int = 3) -> str:
    """Package names from reboot-required.pkgs, without repeats: "libc6, dbus +2 more"."""
    try:
        lines = pkgs_file.read_text().splitlines()
    except OSError:
        return ""  # the list is optional; the flag file alone is enough
    names = list(dict.fromkeys(n.strip() for n in lines if n.strip()))  # unique, order kept
    shown = ", ".join(names[:limit])
    return shown + (f" +{len(names) - limit} more" if len(names) > limit else "")


def _newest_kernel(boot_dir: Path) -> str | None:
    """The highest kernel version with an image in /boot, e.g. "6.8.0-51-generic"."""
    try:
        versions = [p.name.removeprefix("vmlinuz-") for p in boot_dir.glob("vmlinuz-*")]
    except OSError:
        return None
    return max(versions, key=_version_key, default=None)


def _version_key(version: str) -> list[tuple[int, int, str]]:
    """Sort key that compares the numbers in a version as numbers.

    As plain text "6.8.0-100" sorts before "6.8.0-51" (because "1" < "5").
    Splitting into number and text pieces fixes that. Each piece becomes a tuple
    (kind, number, text) so a number and a word never get compared directly,
    which Python refuses to do (5 < "rt" is a TypeError).
    """
    pieces = [p for p in re.split(r"(\d+)", version) if p]
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in pieces]
