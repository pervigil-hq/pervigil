"""Which ports are open on this machine, and who can reach them?

A program that waits for connections "listens" on a port. Every listening port is
a door into the machine, so a new one that nobody expected is worth knowing about.

We ask `ss` (part of every Ubuntu and Debian install) for the list. It works without
root. One line looks like this:

    tcp   LISTEN 0      4096         0.0.0.0:22        0.0.0.0:*

The fifth column is the address and port the program listens on. We keep the protocol
and that column, "tcp 0.0.0.0:22", and call it an entry.

The address decides who can reach the port:
    127.0.0.1, [::1]       only programs on this machine (loopback)
    100.64.x.x and similar only your own devices, if you use Tailscale
    0.0.0.0, [::], *       every network the machine is connected to
    anything else          the network that address belongs to

High ports
----------
When a program doesn't care which port it gets, Linux hands out a random one from a
fixed range (usually 32768-60999). Those change at every start, so:
- UDP in that range is left out: nearly all of it is programs *asking* something
  (a DNS lookup, for example), not services.
- TCP on loopback in that range is left out: editors and developer tools open and
  close those all day, and only this machine can reach them.
- Other TCP ports in that range are kept. drift.py handles the ones that move.
"""

import ipaddress
import subprocess
from pathlib import Path

SS = ["ss", "--no-header", "--listening", "--numeric", "--tcp", "--udp"]
SS_TIMEOUT = 30  # seconds
PORT_RANGE_FILE = Path("/proc/sys/net/ipv4/ip_local_port_range")
USUAL_PORT_RANGE = (32768, 60999)

# Addresses Tailscale gives to devices.
TAILSCALE = [
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fd7a:115c:a1e0::/48"),
]


class PortsError(Exception):
    """ss couldn't tell us (missing, failed, or took too long)."""


def run_ss() -> str:
    """Run ss and return its output. Raises PortsError instead of crashing."""
    try:
        done = subprocess.run(SS, capture_output=True, text=True, timeout=SS_TIMEOUT)
    except FileNotFoundError:
        raise PortsError("ss not found (it is in the iproute2 package)") from None
    except subprocess.TimeoutExpired:
        raise PortsError(f"ss took longer than {SS_TIMEOUT} s") from None
    if done.returncode != 0:
        last = (done.stderr.strip().splitlines() or ["no error message"])[-1]
        raise PortsError(f"ss failed (exit {done.returncode}): {last}")
    return done.stdout


def high_port_range(path: Path = PORT_RANGE_FILE) -> tuple[int, int]:
    """The range Linux picks random ports from: (first, last)."""
    try:
        first, last = path.read_text().split()
        return int(first), int(last)
    except (OSError, ValueError):
        return USUAL_PORT_RANGE


def parse_ports(ss_output: str, high_ports: tuple[int, int]) -> list[str]:
    """Turn ss output into a sorted list of entries like "tcp 0.0.0.0:22"."""
    entries = set()  # a set, because several sockets can share one address and port
    for line in ss_output.splitlines():
        columns = line.split()
        if len(columns) < 5:
            continue
        entry = f"{columns[0]} {columns[4]}"
        if is_high_port(entry, high_ports) and (entry.startswith("udp") or is_loopback(entry)):
            continue
        entries.add(entry)
    return sorted(entries)


def list_ports() -> list[str]:
    """Every listening port on this machine. Raises PortsError if we can't find out."""
    return parse_ports(run_ss(), high_port_range())


def is_high_port(entry: str, high_ports: tuple[int, int]) -> bool:
    port = entry.rpartition(":")[2]  # the text after the last ":"
    return port.isdigit() and high_ports[0] <= int(port) <= high_ports[1]


def is_loopback(entry: str) -> bool:
    """Can only this machine reach it?"""
    address = _ip_address(entry)
    return address is not None and address.is_loopback


def is_tailscale(entry: str) -> bool:
    address = _ip_address(entry)
    return address is not None and any(address in network for network in TAILSCALE)


def _ip_address(entry: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The address of an entry, or None if it isn't a plain address (like "*").

    "udp 127.0.0.53%lo:53" -> 127.0.0.53      "tcp [::1]:631" -> ::1
    """
    text = entry.partition(" ")[2].rpartition(":")[0]
    text = text.partition("%")[0].strip("[]")  # "%lo" is the network card it is tied to
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    # "::ffff:127.0.0.1" is an IPv4 address written as IPv6: judge the IPv4 one.
    return getattr(address, "ipv4_mapped", None) or address
