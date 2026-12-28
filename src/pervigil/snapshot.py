"""A snapshot: the parts of this machine that drift detection compares.

It has up to three sections, each a list of short texts:
    ports        "tcp 0.0.0.0:22"
    units        "ssh.service"
    containers   "jellyfin jellyfin/jellyfin:latest"   (name, then image)

If a section can't be read, the others still count. The reason goes into `problems`, so
nobody mistakes "couldn't look" for "everything is gone".
"""

from dataclasses import dataclass, field

from pervigil.checks.docker import DockerError, list_containers
from pervigil.ports import PortsError, list_ports
from pervigil.units import UnitsError, list_units

SECTIONS = ("ports", "units", "containers")


@dataclass(frozen=True)
class Snapshot:
    sections: dict[str, list[str]]
    problems: dict[str, str] = field(default_factory=dict)  # section -> why it can't be read


def take_snapshot(docker_enabled: bool = True) -> Snapshot:
    """Look at this machine now. Never raises: what fails ends up in `problems`."""
    readers = {"ports": list_ports, "units": list_units}
    if docker_enabled:
        readers["containers"] = _containers

    sections, problems = {}, {}
    for section, read in readers.items():
        try:
            sections[section] = read()
        except (PortsError, UnitsError, DockerError) as e:
            problems[section] = str(e)
    return Snapshot(sections, problems)


def _containers() -> list[str]:
    # No Docker on this machine means no containers: an empty list. If Docker is
    # installed later, its containers are then reported as new.
    return container_entries(list_containers() or [])


def container_entries(infos: list[dict]) -> list[str]:
    """Turn container details from Docker into sorted "name image" entries.

    Config.Image is the image as it was asked for ("jellyfin/jellyfin:latest"). The plain
    container list shows an ID instead once a newer image with that name is downloaded.
    """
    entries = []
    for info in infos:
        name = info.get("Name", "?").lstrip("/")  # Docker names start with "/"
        image = (info.get("Config") or {}).get("Image", "?")
        entries.append(f"{name} {image}")
    return sorted(entries)
