"""Backup freshness check: when was the last backup made?

Backups usually fail quietly: a cron job breaks, a drive isn't mounted, and nobody
notices until the day a backup is needed. This check looks at the newest backup
file and asks one question: is it older than it should be?

It is optional. Pervigil can't guess where backups live, so without any paths in
the config there is nothing to check and no result:

    [backups]
    paths = ["/srv/backups/config", "/srv/backups/db/*.sql.gz"]
    warn_hours = 26
    crit_hours = 50

The defaults fit a daily backup with two hours of slack: one missed backup is a
WARN, two in a row are a CRIT.

What a path can be
------------------
- a folder:    the files directly inside it (not in subfolders),
- a pattern:   "*.zip" matches names, "**" also searches subfolders,
- one file:    for a backup that is overwritten every time.

Subfolders are not searched unless you ask, because "the newest file anywhere" is
easy to fool: a log file next to the backups is rewritten on every run, even when
the backup itself fails, and would make old backups look fresh.

For the same reason some files never count as a backup:
- empty files: a backup that failed right after it started often leaves one,
- hidden files (names starting with "."): rsync and others use those for
  half-finished copies.

What this check can't tell you
------------------------------
A fresh file is not proof of a good backup. Only restoring one proves that.
"""

import glob
import os
import stat
import time

from pervigil.result import Result, Status, status_for_percent

SECONDS_PER_HOUR = 3600
CLOCK_SLACK = 1  # hours a file may lie in the future before we stop trusting its date


def check_backups(
    paths: list[str], warn_at: float, crit_at: float, now: float | None = None
) -> list[Result]:
    """Return one Result per path, e.g. "backup:/srv/backups", with the age in hours.

    now is the current time in seconds; tests pass a fixed one.
    """
    if now is None:
        now = time.time()
    return [_check_one(path, warn_at, crit_at, now) for path in paths]


def _check_one(path: str, warn_at: float, crit_at: float, now: float) -> Result:
    name = f"backup:{path}"
    try:
        newest = _newest_file(_find_files(os.path.expanduser(path)))  # "~" -> home folder
    except OSError as e:  # folder missing, drive not mounted, no permission, ...
        return Result(name, Status.UNKNOWN, None, f"can't read {path}: {e.strerror or e}")

    if newest is None:
        # We could look, and there is nothing there: that's a fact, not an UNKNOWN.
        return Result(name, Status.CRIT, None, "no backup files found")

    modified, file = newest
    hours = round((now - modified) / SECONDS_PER_HOUR, 1)
    filename = os.path.basename(file)
    if hours < -CLOCK_SLACK:
        # Such a file would look "fresh" until its date has passed, hiding missed backups.
        return Result(
            name, Status.UNKNOWN, None, f"{filename} is dated in the future: check the clock"
        )

    hours = max(hours, 0.0)
    # status_for_percent only compares a number with two limits, so hours work too.
    status = status_for_percent(hours, warn_at, crit_at)
    return Result(name, status, hours, f"newest is {_age_text(hours)} old ({filename})")


def _find_files(path: str) -> list[str]:
    """List what a configured path points at. Raises OSError if we can't look there."""
    if os.path.isdir(path):
        return [os.path.join(path, n) for n in os.listdir(path) if not n.startswith(".")]

    if _has_wildcard(path):
        # glob returns an empty list for a missing or unreadable folder. That would look
        # like "no backups", so list the part before the first wildcard ourselves:
        # listdir raises an error if it can't.
        folder = path
        while _has_wildcard(folder):
            folder = os.path.dirname(folder)
        os.listdir(folder)
        return glob.glob(path, recursive=True)

    os.stat(path)  # a single file: raises FileNotFoundError if it isn't there
    return [path]


def _has_wildcard(path: str) -> bool:
    return any(character in path for character in "*?[")


def _newest_file(files: list[str]) -> tuple[float, str] | None:
    """Return (modified time, path) of the newest real, non-empty file, or None."""
    candidates = []
    for file in files:
        try:
            info = os.stat(file)
        except FileNotFoundError:
            continue  # deleted since we listed it (backup rotation), or a broken link
        if stat.S_ISREG(info.st_mode) and info.st_size > 0:  # S_ISREG: a file, not a folder
            candidates.append((info.st_mtime, file))
    return max(candidates, default=None)


def _age_text(hours: float) -> str:
    """Hours up to two days, then days: "18.6 hours", "3.5 days"."""
    if hours < 48:
        return f"{hours:.1f} hours"
    return f"{hours / 24:.1f} days"
