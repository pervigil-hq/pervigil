"""Tests for drift detection: reading ports and units, comparing, the baseline, the command."""

import ipaddress
import json
import sys

import pytest

from pervigil import cli, ports, snapshot, units
from pervigil.baseline import BaselineError, load_baseline, save_baseline
from pervigil.checks.docker import DockerError
from pervigil.drift import check_drift, compare, is_ignored
from pervigil.ports import PortsError, high_port_range, parse_ports, run_ss
from pervigil.result import Status
from pervigil.snapshot import Snapshot, container_entries, take_snapshot
from pervigil.units import UnitsError, list_units, parse_units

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


def compare_section(section, before, now, ignore=()):
    """Compare one section; returns (status, text) pairs, easy to read in an assert."""
    changes = compare({section: before}, Snapshot({section: now}), list(ignore), HIGH)
    return [(change.status, change.text) for change in changes]


def compare_ports(before, now, ignore=()):
    return compare_section("ports", before, now, ignore)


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


# --- reading units and containers -------------------------------------------------


def test_parse_units_leaves_out_snap_revisions():
    names = ["ssh.service", "snap-core24-2322.mount", "snap-core24-2307.mount", "snap-x-x1.mount"]
    output = json.dumps([{"unit_file": name, "state": "enabled"} for name in names])
    assert parse_units(output) == ["snap-core24.mount", "snap-x.mount", "ssh.service"]


@pytest.mark.parametrize("output", ["not json", "[1]", '[{"name": "x"}]', "3"])
def test_odd_systemctl_answer(output):
    with pytest.raises(UnitsError, match="can't read"):
        parse_units(output)


def test_systemctl_problems_become_units_error(monkeypatch):
    monkeypatch.setattr(units, "SYSTEMCTL", ["no-such-program-pervigil-test"])
    with pytest.raises(UnitsError, match="not found"):
        list_units()
    monkeypatch.setattr(units, "SYSTEMCTL", [sys.executable, "-c", "raise SystemExit('broken')"])
    with pytest.raises(UnitsError, match=r"exit 1\): broken"):
        list_units()


def test_container_entries_use_the_image_name():
    infos = [
        {"Name": "/web", "Image": "sha256:abc", "Config": {"Image": "nginx:1.29"}},
        {"Name": "/db", "Config": {"Image": "postgres:17"}},
    ]
    assert container_entries(infos) == ["db postgres:17", "web nginx:1.29"]


@pytest.fixture
def fake_readers(monkeypatch):
    monkeypatch.setattr(snapshot, "list_ports", lambda: ["tcp 0.0.0.0:22"])
    monkeypatch.setattr(snapshot, "list_units", lambda: ["ssh.service"])
    monkeypatch.setattr(snapshot, "list_containers", lambda: None)  # Docker not installed


def test_snapshot_without_docker(fake_readers):
    assert take_snapshot().sections["containers"] == []
    assert "containers" not in take_snapshot(docker_enabled=False).sections


def test_snapshot_keeps_the_other_sections_when_one_fails(fake_readers, monkeypatch):
    def broken():
        raise DockerError("permission denied")

    monkeypatch.setattr(snapshot, "list_containers", broken)
    now = take_snapshot()
    assert list(now.sections) == ["ports", "units"]
    assert now.problems == {"containers": "permission denied"}


# --- comparing -------------------------------------------------------------------


def test_no_difference():
    assert compare_ports(["tcp 0.0.0.0:22"], ["tcp 0.0.0.0:22"]) == []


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
    [(found, text)] = compare_ports([], [entry])
    assert found == status
    assert text.startswith(f"new port {entry} (") and who in text


def test_most_serious_change_comes_first():
    before = ["tcp 0.0.0.0:80"]
    now = ["tcp 127.0.0.1:9000", "tcp 10.0.0.5:9000"]
    assert [status for status, _ in compare_ports(before, now)] == [
        Status.CRIT,
        Status.WARN,
        Status.WARN,
    ]


def test_moved_high_port_is_not_a_change():
    # Tailscale after a reboot: same address, another random port.
    assert compare_ports([f"tcp {TAILNET}:47737"], [f"tcp {TAILNET}:51002"]) == []


def test_extra_high_port_is_reported_even_when_another_one_moved():
    changes = compare_ports(["tcp 0.0.0.0:40000"], ["tcp 0.0.0.0:41000", "tcp 0.0.0.0:42000"])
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
    assert len(compare_ports([before], [now])) == 2


def test_units():
    changes = compare_section(
        "units", ["cron.service", "ssh.service"], ["evil.timer", "ssh.service"]
    )
    assert changes == [
        (Status.WARN, "unit now enabled evil.timer"),
        (Status.WARN, "unit no longer enabled cron.service"),
    ]


def test_containers():
    before = ["db postgres:16", "old busybox", "web nginx:1.29"]
    now = ["db postgres:17", "miner evil/miner:latest", "web nginx:1.29"]
    assert compare_section("containers", before, now) == [
        (Status.WARN, "container db changed image: postgres:16 -> postgres:17"),
        (Status.WARN, "new container miner (evil/miner:latest)"),
        (Status.WARN, "container gone old"),
    ]


def test_section_that_cannot_be_read_is_unknown_not_gone():
    approved = {"ports": [], "containers": ["db postgres:17"]}
    now = Snapshot({"ports": ["tcp *:4444"]}, {"containers": "permission denied"})
    changes = compare(approved, now, [], HIGH)
    assert [change.status for change in changes] == [Status.CRIT, Status.UNKNOWN]
    assert changes[1].text == "can't check containers: permission denied"


def test_section_missing_on_one_side():
    # Never approved: say so. Turned off in the config: say nothing.
    assert compare({}, Snapshot({"containers": ["a b"]}), [])[0].status == Status.UNKNOWN
    assert compare({"containers": ["a b"]}, Snapshot({}), []) == []


@pytest.mark.parametrize(
    "section, entry, pattern, expected",
    [
        ("ports", "tcp 127.0.0.1:12269", "tcp 127.0.0.1:*", True),
        ("ports", "tcp [::1]:631", "tcp [::1]:631", True),
        ("ports", "tcp 127.0.0.1:80", "tcp 127.0.0.1:8", False),  # must match completely
        ("ports", "tcp 127x0.0.1:80", "tcp 127.0.0.1:80", False),  # "." is just a dot
        ("units", "apt-daily.timer", "unit apt-*", True),
        ("units", "apt-daily.timer", "container apt-*", False),
        ("containers", "test-1 busybox", "container test-1", True),  # the image doesn't matter
        ("containers", "web test-1", "container test-1", False),
    ],
)
def test_ignore_patterns(section, entry, pattern, expected):
    assert is_ignored(section, entry, [pattern]) is expected


def test_ignore_works_on_both_sides():
    # A port already in the baseline doesn't become "gone".
    assert compare_ports(["tcp 127.0.0.1:1"], ["tcp 127.0.0.1:2"], ["tcp 127.0.0.1:*"]) == []


# --- the baseline file ---------------------------------------------------------------


def test_save_and_load(tmp_path):
    path = tmp_path / "new-folder" / "baseline.json"
    first = {"ports": ["tcp 0.0.0.0:22"], "units": ["ssh.service"], "containers": []}
    save_baseline(path, first)
    assert load_baseline(path).sections == first
    assert path.stat().st_mode & 0o777 == 0o600

    save_baseline(path, {"ports": []})  # a section can be missing
    assert load_baseline(path).sections == {"ports": []}
    assert load_baseline(path.with_name("baseline.previous.json")).sections == first


@pytest.mark.parametrize(
    "content",
    [
        b"{ half a file",
        b"\xff\xfe",
        b"[]",
        b'{"version": 99, "approved": "x", "ports": []}',
        b'{"version": 1, "ports": []}',
        b'{"version": 1, "approved": "x", "ports": [1]}',
        b'{"version": 1, "approved": "x", "units": "ssh"}',
    ],
)
def test_damaged_baseline(tmp_path, content):
    path = tmp_path / "baseline.json"
    path.write_bytes(content)
    with pytest.raises(BaselineError):
        load_baseline(path)
    assert check_drift(path, [], Snapshot({})).status == Status.UNKNOWN


# --- the result in `pervigil collect` ----------------------------------------------------


def test_result_without_baseline_is_unknown(tmp_path):
    result = check_drift(tmp_path / "none.json", [], Snapshot({}))
    assert result.status == Status.UNKNOWN
    assert "pervigil drift" in result.detail


def test_result_ok_and_changed(tmp_path):
    path = tmp_path / "baseline.json"
    save_baseline(path, {"ports": ["tcp 0.0.0.0:22"]})
    result = check_drift(path, [], Snapshot({"ports": ["tcp 0.0.0.0:22"]}))
    assert (result.status, result.value) == (Status.OK, 0)

    many = ["tcp 0.0.0.0:22", *(f"tcp 127.0.0.1:{n}" for n in range(1, 7)), "tcp *:4444"]
    result = check_drift(path, [], Snapshot({"ports": many}))
    assert (result.status, result.value) == (Status.CRIT, 7)
    assert result.detail.startswith("new port tcp *:4444")
    assert result.detail.endswith("; +2 more")


# --- the drift command -----------------------------------------------------------------------


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A pretend server: change server.now to change what is running on it."""

    class Server:
        now = Snapshot({"ports": ["tcp 0.0.0.0:22"], "units": ["ssh.service"]})
        baseline = tmp_path / "baseline.json"

        def drift(self, *options):
            return cli.main(["--config", str(config), "drift", *options])

    config = tmp_path / "pervigil.toml"
    config.write_text("")
    server = Server()
    monkeypatch.setattr(cli, "BASELINE_PATH", server.baseline)
    monkeypatch.setattr(cli, "take_snapshot", lambda docker_enabled: server.now)
    return server


def test_looking_never_approves(server, capsys):
    assert server.drift() == 0
    assert server.drift("--diff") == 0
    out = capsys.readouterr().out
    assert "tcp 0.0.0.0:22" in out and "ssh.service" in out and "No baseline yet" in out
    assert not server.baseline.exists()


def test_approve_then_change_then_approve(server, capsys):
    server.drift("--approve")
    server.drift()
    assert "0 change(s)" in capsys.readouterr().out

    server.now = Snapshot({"ports": ["tcp 0.0.0.0:22", "tcp 0.0.0.0:4444"], "units": []})
    server.drift()
    out = capsys.readouterr().out
    assert "CRIT    new port tcp 0.0.0.0:4444" in out
    assert "WARN    unit no longer enabled ssh.service" in out

    server.drift("--approve")  # shows what it accepts
    assert "new port tcp 0.0.0.0:4444" in capsys.readouterr().out
    assert load_baseline(server.baseline).sections == server.now.sections


def test_new_section_is_shown_in_full_before_approving(server, capsys):
    server.drift("--approve")
    capsys.readouterr()
    server.now = Snapshot({**server.now.sections, "containers": ["web nginx"]})
    server.drift()
    out = capsys.readouterr().out
    assert "  web nginx" in out and "containers were never approved" in out
    assert "ssh.service" not in out  # approved already, so not listed again


def test_cannot_approve_half_a_snapshot(server, capsys):
    server.now = Snapshot({"ports": []}, {"units": "systemctl not found"})
    assert server.drift("--approve") == 1
    assert "not approved: can't read units" in capsys.readouterr().err
    assert not server.baseline.exists()


def test_damaged_baseline_is_an_error_until_approved(server, capsys):
    server.baseline.write_text("damaged")
    assert server.drift() == 1
    assert "not valid JSON" in capsys.readouterr().err
    assert server.drift("--approve") == 0
    assert load_baseline(server.baseline).sections == server.now.sections


def test_diff_and_approve_together_is_refused(server):
    with pytest.raises(SystemExit):
        server.drift("--diff", "--approve")


def test_real_machine():
    # Needs ss and systemctl, which Ubuntu and Debian (and GitHub's runners) have.
    now = take_snapshot(docker_enabled=False)
    assert now.problems == {}
    assert all(entry.startswith(("tcp ", "udp ")) for entry in now.sections["ports"])
    assert now.sections["units"]
