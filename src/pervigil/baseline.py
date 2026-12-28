"""The baseline: what this machine looked like when a person last said "this is right".

It is one small JSON file in the user's own folder:

    {
      "version": 1,
      "approved": "2026-12-28T20:15:00+08:00",
      "ports": ["tcp 0.0.0.0:22"],
      "units": ["ssh.service"],
      "containers": ["jellyfin jellyfin/jellyfin:latest"]
    }

A section can be missing, for example containers when the Docker check is turned off.

Only `pervigil drift --approve` writes it. The previous one is kept next to it as
baseline.previous.json, in case an approval turns out to be a mistake.
"""

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pervigil.snapshot import SECTIONS

BASELINE_PATH = Path.home() / ".local" / "state" / "pervigil" / "baseline.json"
VERSION = 1  # raise this when the format changes in a way older code can't read


class BaselineError(Exception):
    """The baseline file exists but can't be used."""


@dataclass(frozen=True)
class Baseline:
    approved: str  # when, as an ISO date and time
    sections: dict[str, list[str]]  # like Snapshot.sections


def load_baseline(path: Path) -> Baseline | None:
    """Read the baseline. None means nobody has approved one yet."""
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except OSError as e:
        raise BaselineError(f"can't read {path}: {e.strerror or e}") from None
    except ValueError:  # not JSON, or not even text
        raise BaselineError(f"{path} is damaged: not valid JSON") from None

    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise BaselineError(f"{path} isn't a version {VERSION} baseline")
    approved = data.get("approved")
    if not isinstance(approved, str):
        raise BaselineError(f"{path} is damaged: the approval date is missing")
    sections = {name: data[name] for name in SECTIONS if name in data}
    for name, entries in sections.items():
        if not isinstance(entries, list) or not all(isinstance(e, str) for e in entries):
            raise BaselineError(f"{path} is damaged: {name} must be a list of texts")
    return Baseline(approved, sections)


def save_baseline(path: Path, sections: dict[str, list[str]]) -> None:
    """Write a new baseline, keeping the old one as baseline.previous.json."""
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    text = json.dumps({"version": VERSION, "approved": now, **sections}, indent=2)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write to a second file first, then swap it in. If the power fails halfway,
        # the old baseline is still whole.
        new = path.with_name("baseline.new.json")
        new.write_text(text + "\n")
        new.chmod(0o600)  # what runs here is nobody else's business
        if path.exists():
            os.replace(path, path.with_name("baseline.previous.json"))
        os.replace(new, path)
    except OSError as e:
        raise BaselineError(f"can't write {path}: {e.strerror or e}") from None
