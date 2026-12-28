"""Tests for drift detection: reading ss output, the baseline file, comparing, the command."""

import ipaddress
import json
import sys

import pytest

from pervigil import cli, ports
from pervigil.baseline import BaselineError, load_baseline, save_baseline
from pervigil.drift import check_drift, compare_ports, is_ignored
from pervigil.ports import PortsError, high_port_range, list_ports, parse_ports, run_ss
from pervigil.result import Status

HIGH = (32768, 60999)
# An example address from Tailscale's range, calculated so that no address that looks
# like someone's real one ends up in this public repository.
TAILNET = str(ipaddress.ip_network("100.64.0.0/10")[1])

SS_OUTPUT = f"""\
udp   UNCONN 0      0            127.0.0.53%lo:53         0.0.0.0:*
udp   UNCONN 0      0                  0.0.0.0:43321      0.0.0.0:*
tcp   LISTEN 0      4096               0.0.0.0:22         0.0.0.0:*
tcp   LISTEN 0      4096               0.0.0.0:22         0.0.0.0:*
tcp   LISTEN 0      4096                  [::]:22            [::]:*
tcp   LISTEN 0      511              127.0.0.1:38809      0.0.0.0:*
tcp   LISTEN 0      4096             {TAILNET}:47737      0.0.0.0:*
tcp   LISTEN 0      4096                     *:8096             *:*
"""


def compare(before, now, ignore=()):
    """Compare two port lists; returns (status, text) pairs, easy to read in an assert."""
    changes = compare_ports(before, now, list(ignore), HIGH)
    return [(change.status, change.text) for change in changes]


# --- reading ss ----------------------------------------------------------------


def test_parse_ports():
    # Left out: the double line, the random UDP port, the random loopback TCP port.
    assert parse_ports(SS_OUTPUT, HIGH) == [
        "tcp *:8096",
        "tcp 0.0.0.0:22",
        f"tcp {TAILNET}:47737",
        "tcp [::]:22",
        "udp 127.0.0.53%lo:53",
    ]


def test_high_port_range(tmp_path):
    file = tmp_path / "range"
    file.write_text("40000\t50000\n")
    assert high_port_range(file) == (40000, 50000)
    file.write_text("odd\n")
    assert high_port_range(file) == ports.USUAL_PORT_RANGE
    assert high_port_range(tmp_path / "missing") == ports.USUAL_PORT_RANGE


def test_ss_problems_become_ports_error(monkeypatch):
    monkeypatch.setattr(ports, "SS", ["no-such-program-pervigil-test"])
    with pytest.raises(PortsError, match="not found"):
        run_ss()
    monkeypatch.setattr(ports, "SS", [sys.executable, "-c", "raise SystemExit('broken')"])
    with pytest.raises(PortsError, match=r"exit 1\): broken"):
        run_ss()


# --- comparing -------------------------------------------------------------------


def test_no_difference():
    assert compare(["tcp 0.0.0.0:22"], ["tcp 0.0.0.0:22"]) == []


@pytest.mark.parametrize(
    "entry, status, who",
    [
        ("tcp 0.0.0.0:4444", Status.CRIT, "other machines"),
        ("tcp *:4444", Status.CRIT, "other machines"),
        ("tcp [::]:4444", Status.CRIT, "other machines"),
        ("tcp 10.0.0.5:4444", Status.CRIT, "other machines"),
        ("udp [fe80::1]%eth0:546", Status.CRIT, "other machines"),
        ("tcp something-odd:4444", Status.CRIT, "other machines"),
        ("tcp 127.0.0.1:4444", Status.WARN, "only this machine"),
        ("udp 127.0.0.53%lo:53", Status.WARN, "only this machine"),
        ("tcp [::1]:4444", Status.WARN, "only this machine"),
        ("tcp [::ffff:127.0.0.1]:4444", Status.WARN, "only this machine"),
        (f"tcp {TAILNET}:4444", Status.WARN, "Tailscale"),
        ("tcp [fd7a:115c:a1e0::1]:4444", Status.WARN, "Tailscale"),
    ],
)
def test_new_port_is_judged_by_who_can_reach_it(entry, status, who):
    [(found, text)] = compare([], [entry])
    assert found == status
    assert text.startswith(f"new port {entry} (") and who in text


def test_most_serious_change_comes_first():
    before = ["tcp 0.0.0.0:80"]
    now = ["tcp 127.0.0.1:9000", "tcp 10.0.0.5:9000"]
    assert [status for status, _ in compare(before, now)] == [
        Status.CRIT,
        Status.WARN,
        Status.WARN,
    ]


def test_moved_high_port_is_not_a_change():
    # Tailscale after a reboot: same address, another random port.
    assert compare([f"tcp {TAILNET}:47737"], [f"tcp {TAILNET}:51002"]) == []


def test_extra_high_port_is_reported_even_when_another_one_moved():
    changes = compare(["tcp 0.0.0.0:40000"], ["tcp 0.0.0.0:41000", "tcp 0.0.0.0:42000"])
    assert len(changes) == 1
    assert changes[0][0] == Status.CRIT


@pytest.mark.parametrize(
    "before, now",
    [
        ("tcp 127.0.0.1:40000", "tcp 0.0.0.0:41000"),  # another address: now reachable!
        ("tcp 0.0.0.0:8080", "tcp 0.0.0.0:41000"),  # the old one wasn't a random port
        ("tcp 0.0.0.0:40000", "tcp 0.0.0.0:8080"),  # the new one isn't a random port
    ],
)
def test_these_are_not_moved_ports(before, now):
    assert len(compare([before], [now])) == 2


def test_ignore_patterns():
    assert is_ignored("tcp 127.0.0.1:12269", ["tcp 127.0.0.1:*"])
    assert is_ignored("tcp [::1]:631", ["tcp [::1]:631"])
    assert not is_ignored("tcp 127.0.0.1:80", ["tcp 127.0.0.1:8"])  # must match completely
    assert not is_ignored("tcp 127x0.0.1:80", ["tcp 127.0.0.1:80"])  # "." is just a dot
    # Works on both sides: a port already in the baseline doesn't become "gone".
    assert compare(["tcp 127.0.0.1:1"], ["tcp 127.0.0.1:2"], ["tcp 127.0.0.1:*"]) == []


# --- the baseline file ---------------------------------------------------------------


def test_save_and_load(tmp_path):
    path = tmp_path / "new-folder" / "baseline.json"
    save_baseline(path, ["tcp 0.0.0.0:22"])
    assert load_baseline(path).ports == ["tcp 0.0.0.0:22"]
    assert path.stat().st_mode & 0o777 == 0o600

    save_baseline(path, ["tcp 0.0.0.0:80"])
    assert load_baseline(path).ports == ["tcp 0.0.0.0:80"]
    assert load_baseline(path.with_name("baseline.previous.json")).ports == ["tcp 0.0.0.0:22"]


@pytest.mark.parametrize(
    "content",
    [
        b"{ half a file",
        b"\xff\xfe",
        b"[]",
        b'{"version": 99, "approved": "x", "ports": []}',
        b'{"version": 1, "approved": "x"}',
        b'{"version": 1, "approved": "x", "ports": [1]}',
    ],
)
def test_damaged_baseline(tmp_path, content):
    path = tmp_path / "baseline.json"
    path.write_bytes(content)
    with pytest.raises(BaselineError):
        load_baseline(path)
    assert check_drift(path, [], ports=list).status == Status.UNKNOWN


# --- the result in `pervigil collect` ----------------------------------------------------


def test_result_without_baseline_is_unknown(tmp_path):
    result = check_drift(tmp_path / "none.json", [], ports=list)
    assert result.status == Status.UNKNOWN
    assert "pervigil drift" in result.detail


def test_result_ok_and_changed(tmp_path):
    path = tmp_path / "baseline.json"
    save_baseline(path, ["tcp 0.0.0.0:22"])
    result = check_drift(path, [], ports=lambda: ["tcp 0.0.0.0:22"])
    assert (result.status, result.value) == (Status.OK, 0)

    many = ["tcp 0.0.0.0:22", *(f"tcp 127.0.0.1:{n}" for n in range(1, 7)), "tcp *:4444"]
    result = check_drift(path, [], ports=lambda: many)
    assert (result.status, result.value) == (Status.CRIT, 7)
    assert result.detail.startswith("new port tcp *:4444")
    assert result.detail.endswith("; +2 more")


def test_result_when_ss_fails_is_unknown(tmp_path):
    def broken():
        raise PortsError("ss not found")

    path = tmp_path / "baseline.json"
    save_baseline(path, [])
    result = check_drift(path, [], ports=broken)
    assert (result.status, result.value) == (Status.UNKNOWN, None)


# --- the drift command -----------------------------------------------------------------------


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A pretend server: change server.ports to open and close ports."""

    class Server:
        ports = ["tcp 0.0.0.0:22"]
        baseline = tmp_path / "baseline.json"

        def drift(self, *options):
            return cli.main(["--config", str(config), "drift", *options])

    config = tmp_path / "pervigil.toml"
    config.write_text("")
    server = Server()
    monkeypatch.setattr(cli, "BASELINE_PATH", server.baseline)
    monkeypatch.setattr(cli, "list_ports", lambda: server.ports)
    return server


def test_looking_never_approves(server, capsys):
    assert server.drift() == 0
    assert server.drift("--diff") == 0
    assert "tcp 0.0.0.0:22" in capsys.readouterr().out
    assert not server.baseline.exists()


def test_approve_then_change_then_approve(server, capsys):
    server.drift("--approve")
    server.drift()
    assert "0 change(s)" in capsys.readouterr().out

    server.ports = ["tcp 0.0.0.0:22", "tcp 0.0.0.0:4444"]
    server.drift()
    assert "CRIT  new port tcp 0.0.0.0:4444" in capsys.readouterr().out

    server.drift("--approve")  # shows what it accepts
    assert "new port tcp 0.0.0.0:4444" in capsys.readouterr().out
    assert json.loads(server.baseline.read_text())["ports"] == server.ports


def test_damaged_baseline_is_an_error_until_approved(server, capsys):
    server.baseline.write_text("damaged")
    assert server.drift() == 1
    assert "not valid JSON" in capsys.readouterr().err
    assert server.drift("--approve") == 0
    assert load_baseline(server.baseline).ports == server.ports


def test_diff_and_approve_together_is_refused(server):
    with pytest.raises(SystemExit):
        server.drift("--diff", "--approve")


def test_real_machine():
    # Needs ss, which Ubuntu and Debian (and GitHub's runners) have.
    assert all(entry.startswith(("tcp ", "udp ")) for entry in list_ports())
