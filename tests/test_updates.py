"""Tests for the updates and reboot checks.

apt is never run here: the tests hand in sample `apt-get --simulate` output,
and fake /boot and reboot-required files in a temporary folder (tmp_path).
"""

import sys

import pytest

from pervigil.checks import updates
from pervigil.checks.updates import (
    AptError,
    _version_key,
    check_reboot,
    check_updates,
    count_updates,
)
from pervigil.result import Status

# Trimmed real-world simulation output: two normal updates, one security update,
# and the lines apt prints around them that must not be counted.
SIMULATION = """\
NOTE: This is only a simulation!
      apt-get needs root privileges for real execution.
Reading package lists...
Building dependency tree...
Calculating upgrade...
The following packages will be upgraded:
  libc6 tmux vim
3 upgraded, 0 newly installed, 0 to remove and 0 not upgraded.
Inst libc6 [2.39-0ubuntu8.3] (2.39-0ubuntu8.4 {UPD}, Ubuntu:24.04/noble-security [amd64])
Inst tmux [3.4-1ubuntu0.1] (3.4-1ubuntu0.2 Ubuntu:24.04/noble-updates [amd64])
Inst vim [2:9.1.0016-1ubuntu7.5] (2:9.1.0016-1ubuntu7.6 Ubuntu:24.04/noble-updates [amd64])
Conf libc6 (2.39-0ubuntu8.4 Ubuntu:24.04/noble-updates, Ubuntu:24.04/noble-security [amd64])
Conf tmux (3.4-1ubuntu0.2 Ubuntu:24.04/noble-updates [amd64])
Conf vim (2:9.1.0016-1ubuntu7.6 Ubuntu:24.04/noble-updates [amd64])
""".replace("{UPD}", "Ubuntu:24.04/noble-updates")  # keeps the long libc6 line under 100 chars

NOTHING_TO_DO = """\
Reading package lists...
Building dependency tree...
Calculating upgrade...
0 upgraded, 0 newly installed, 0 to remove and 0 not upgraded.
"""


# ---- counting ---------------------------------------------------------------


def test_count_only_inst_lines_and_spot_security():
    assert count_updates(SIMULATION) == (3, 1)


def test_debian_security_source_counts_as_security():
    line = (
        "Inst openssl [3.0.15-1~deb12u1] "
        "(3.0.16-1~deb12u1 Debian-Security:12/stable-security [amd64])"
    )
    assert count_updates(line) == (1, 1)


def test_security_in_the_package_name_is_not_a_security_update():
    # Only the sources in (round brackets) count, not the package name.
    line = "Inst python3-security-tools [1.0] (1.1 Ubuntu:24.04/noble-updates [all])"
    assert count_updates(line) == (1, 0)


# ---- check_updates ------------------------------------------------------------


def test_no_updates_is_ok_with_zero():
    result = check_updates(warn_count=50, simulate=lambda: NOTHING_TO_DO)
    assert result.check == "updates"
    assert result.status == Status.OK
    assert result.value == 0
    assert result.detail == "no updates pending"


def test_a_pending_security_update_warns():
    result = check_updates(warn_count=50, simulate=lambda: SIMULATION)
    assert result.status == Status.WARN
    assert result.value == 3
    assert result.detail == "3 pending (1 security)"


def test_a_few_normal_updates_are_ok():
    normal_only = "\n".join(line for line in SIMULATION.splitlines() if "security" not in line)
    result = check_updates(warn_count=50, simulate=lambda: normal_only)
    assert result.status == Status.OK
    assert result.detail == "2 pending (0 security)"


def test_many_normal_updates_warn_at_the_threshold():
    lines = "\n".join(f"Inst pkg{i} [1] (2 Ubuntu:24.04/noble-updates [amd64])" for i in range(5))
    assert check_updates(warn_count=5, simulate=lambda: lines).status == Status.WARN
    assert check_updates(warn_count=6, simulate=lambda: lines).status == Status.OK


def test_apt_problem_is_unknown_not_a_crash():
    def broken():
        raise AptError("apt-get not found (Pervigil supports Debian and Ubuntu)")

    result = check_updates(warn_count=50, simulate=broken)
    assert result.status == Status.UNKNOWN
    assert result.value is None
    assert result.detail == (
        "can't check updates: apt-get not found (Pervigil supports Debian and Ubuntu)"
    )


# ---- check_reboot -------------------------------------------------------------


@pytest.fixture
def boot(tmp_path):
    """A fake /boot with two kernels installed."""
    d = tmp_path / "boot"
    d.mkdir()
    for version in ("6.8.0-51-generic", "6.8.0-100-generic"):
        (d / f"vmlinuz-{version}").touch()
    (d / "vmlinuz").touch()  # the unversioned symlink Ubuntu keeps; must be ignored
    return d


def test_running_the_newest_kernel_without_flag_is_ok(tmp_path, boot):
    result = check_reboot(
        flag=tmp_path / "reboot-required", boot_dir=boot, running="6.8.0-100-generic"
    )
    assert result.check == "reboot"
    assert result.status == Status.OK
    assert result.value == 0
    assert result.detail == "no reboot needed"


def test_newer_kernel_installed_warns_even_without_the_flag(tmp_path, boot):
    # Version-aware: 100 is newer than 51, although "1" sorts before "5" as text.
    result = check_reboot(
        flag=tmp_path / "reboot-required", boot_dir=boot, running="6.8.0-51-generic"
    )
    assert result.status == Status.WARN
    assert result.value == 1
    assert result.detail == (
        "reboot newer kernel 6.8.0-100-generic installed, running 6.8.0-51-generic"
    )


def test_flag_file_warns_and_names_packages_once(tmp_path, boot):
    flag = tmp_path / "reboot-required"
    flag.write_text("*** System restart required ***\n")
    (tmp_path / "reboot-required.pkgs").write_text("libc6\nlibc6\ndbus\nlinux-base\nsystemd\n")
    result = check_reboot(flag=flag, boot_dir=boot, running="6.8.0-100-generic")
    assert result.status == Status.WARN
    assert result.detail == "reboot required by libc6, dbus, linux-base +1 more"


def test_flag_without_package_list_still_warns(tmp_path, boot):
    flag = tmp_path / "reboot-required"
    flag.touch()
    result = check_reboot(flag=flag, boot_dir=boot, running="6.8.0-100-generic")
    assert result.status == Status.WARN
    assert result.detail == "reboot required"


def test_flag_and_new_kernel_are_both_reported(tmp_path, boot):
    flag = tmp_path / "reboot-required"
    flag.touch()
    result = check_reboot(flag=flag, boot_dir=boot, running="6.8.0-51-generic")
    assert result.detail == (
        "reboot required; newer kernel 6.8.0-100-generic installed, running 6.8.0-51-generic"
    )


def test_no_kernels_in_boot_is_not_a_reboot(tmp_path):
    # e.g. inside a container: no /boot images, no flag -> nothing to report
    empty = tmp_path / "boot"
    empty.mkdir()
    result = check_reboot(
        flag=tmp_path / "reboot-required", boot_dir=empty, running="6.8.0-51-generic"
    )
    assert result.status == Status.OK


# ---- version ordering ---------------------------------------------------------


@pytest.mark.parametrize(
    ("older", "newer"),
    [
        ("6.8.0-51-generic", "6.8.0-100-generic"),
        ("6.1.0-28-amd64", "6.1.0-30-amd64"),
        ("6.9.0-1-generic", "6.10.0-1-generic"),
    ],
)
def test_version_key_compares_numbers_as_numbers(older, newer):
    assert _version_key(older) < _version_key(newer)


def test_version_key_never_compares_a_number_with_a_word():
    # Would raise TypeError with a naive key: position 5 is a number in one, text in the other.
    _version_key("6.1.0-28-amd64") < _version_key("6.1.0-rt-amd64")  # noqa: B015


# ---- running apt-get (no real apt needed) -------------------------------------


def test_missing_apt_get_becomes_a_clear_error(monkeypatch):
    monkeypatch.setattr(updates, "APT_SIMULATE", ["pervigil-no-such-program"])
    with pytest.raises(AptError, match="apt-get not found"):
        updates.run_apt_simulation()


def test_failing_apt_get_reports_its_last_error_line(monkeypatch):
    # A stand-in for apt-get that prints an error and exits with code 100, like apt does.
    script = "import sys; print('E: Could not get lock', file=sys.stderr); sys.exit(100)"
    monkeypatch.setattr(updates, "APT_SIMULATE", [sys.executable, "-c", script])
    with pytest.raises(AptError, match=r"exit 100\): E: Could not get lock"):
        updates.run_apt_simulation()
