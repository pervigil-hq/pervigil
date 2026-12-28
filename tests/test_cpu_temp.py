"""Tests for the CPU temperature check. These are written first: they describe
what "done" means. Run them with:   .venv/bin/pytest tests/test_cpu_temp.py -v

Each test builds a fake /sys/class/hwmon inside a temporary folder (tmp_path),
with the same file names and contents (millidegrees, trailing newline) as the
real one, so the expected numbers are known exactly on every machine.
"""

import pytest

from pervigil.checks.cpu_temp import HWMON, check_cpu_temp
from pervigil.result import Status


def add_chip(hwmon, number, name, temps):
    """Create hwmon/hwmon<number> with a name file and temperature files.

    temps maps the sensor number to (millidegrees, label); label None = no label file.
    Example: add_chip(hwmon, 1, "k10temp", {1: (39500, "Tctl"), 3: (42000, "Tccd1")})
    """
    folder = hwmon / f"hwmon{number}"
    folder.mkdir(parents=True)
    (folder / "name").write_text(f"{name}\n")
    for n, (millidegrees, label) in temps.items():
        (folder / f"temp{n}_input").write_text(f"{millidegrees}\n")
        if label is not None:
            (folder / f"temp{n}_label").write_text(f"{label}\n")
    return folder


def run(hwmon, warn_at=80, crit_at=90):
    return check_cpu_temp(warn_at=warn_at, crit_at=crit_at, hwmon_dir=hwmon)


# TODO 1, 2, 3, 5: the normal case -------------------------------------------


def test_amd_reports_the_hottest_reading(tmp_path):
    # Like the author's server: the motherboard zone plus an AMD CPU.
    add_chip(tmp_path, 0, "acpitz", {1: (39000, None)})
    add_chip(tmp_path, 1, "k10temp", {1: (39500, "Tctl"), 3: (42000, "Tccd1")})
    [result] = run(tmp_path)
    assert result.check == "cpu_temp"
    assert result.value == 42.0
    assert result.status == Status.OK
    assert result.detail == "42.0 °C (k10temp Tccd1)"


def test_intel_warns_when_hot(tmp_path):
    add_chip(tmp_path, 3, "coretemp", {1: (85000, "Package id 0"), 2: (71000, "Core 0")})
    [result] = run(tmp_path)
    assert result.value == 85.0
    assert result.status == Status.WARN
    assert result.detail == "85.0 °C (coretemp Package id 0)"


def test_crit_at_the_crit_threshold(tmp_path):
    add_chip(tmp_path, 0, "k10temp", {1: (90000, "Tctl")})
    [result] = run(tmp_path)
    assert result.status == Status.CRIT


def test_value_is_rounded_to_one_decimal(tmp_path):
    add_chip(tmp_path, 0, "coretemp", {1: (47625, "Package id 0")})
    [result] = run(tmp_path)
    assert result.value == 47.6


def test_hottest_across_two_cpus(tmp_path):
    # A server with two CPU sockets has two coretemp folders.
    add_chip(tmp_path, 0, "coretemp", {1: (55000, "Package id 0")})
    add_chip(tmp_path, 1, "coretemp", {1: (61000, "Package id 1")})
    [result] = run(tmp_path)
    assert result.detail == "61.0 °C (coretemp Package id 1)"


# TODO 1: only CPU drivers count ----------------------------------------------


def test_hotter_non_cpu_sensors_are_ignored(tmp_path):
    # An NVMe drive or a graphics card can be hotter than the CPU, but this is the CPU check.
    add_chip(tmp_path, 0, "nvme", {1: (71000, "Composite")})
    add_chip(tmp_path, 1, "amdgpu", {1: (88000, "edge")})
    add_chip(tmp_path, 2, "k10temp", {1: (40000, "Tctl")})
    [result] = run(tmp_path)
    assert result.value == 40.0


def test_folder_numbers_dont_matter(tmp_path):
    # hwmon numbers can change between reboots; only the name file decides.
    add_chip(tmp_path, 7, "k10temp", {1: (50000, "Tctl")})
    [result] = run(tmp_path)
    assert result.value == 50.0


# TODO 1: nothing to watch -----------------------------------------------------


def test_no_cpu_sensor_gives_no_result(tmp_path):
    # Typical virtual machine: maybe a motherboard zone, no CPU driver.
    add_chip(tmp_path, 0, "acpitz", {1: (30000, None)})
    assert run(tmp_path) == []


def test_no_hwmon_folders_at_all_gives_no_result(tmp_path):
    assert run(tmp_path) == []
    assert run(tmp_path / "does-not-exist") == []


# TODO 3: readings without a label ---------------------------------------------


def test_reading_without_label_uses_its_short_name(tmp_path):
    add_chip(tmp_path, 0, "cpu_thermal", {0: (52300, None)})  # Raspberry Pi style
    [result] = run(tmp_path)
    assert result.detail == "52.3 °C (cpu_thermal temp0)"


# TODO 4: bad files ------------------------------------------------------------


def test_one_bad_reading_is_skipped(tmp_path):
    folder = add_chip(tmp_path, 0, "k10temp", {1: (45000, "Tctl")})
    (folder / "temp2_input").write_text("garbage\n")
    [result] = run(tmp_path)
    assert result.value == 45.0


def test_cpu_sensor_without_usable_readings_is_unknown(tmp_path):
    folder = add_chip(tmp_path, 0, "k10temp", {})
    (folder / "temp1_input").write_text("\n")  # empty: int("") raises ValueError
    [result] = run(tmp_path)
    assert result.status == Status.UNKNOWN
    assert result.value is None
    assert result.detail.startswith("can't read")


# Readings that can't be real ---------------------------------------------------


def test_impossibly_hot_reading_is_ignored(tmp_path):
    # Without the filter, max() would pick the broken sensor and raise a false alarm.
    add_chip(tmp_path, 0, "k10temp", {1: (200000, "Tctl"), 3: (45000, "Tccd1")})
    [result] = run(tmp_path)
    assert result.status == Status.OK
    assert result.detail == "45.0 °C (k10temp Tccd1)"


@pytest.mark.parametrize("millidegrees", [-20000, 0, 150000, 200000])
def test_only_impossible_readings_is_unknown(tmp_path, millidegrees):
    add_chip(tmp_path, 0, "k10temp", {1: (millidegrees, "Tctl")})
    [result] = run(tmp_path)
    assert result.status == Status.UNKNOWN
    assert result.value is None


def test_dangerously_hot_but_possible_is_still_crit(tmp_path):
    add_chip(tmp_path, 0, "k10temp", {1: (110000, "Tctl")})
    [result] = run(tmp_path)
    assert (result.status, result.value) == (Status.CRIT, 110.0)


# The real machine -------------------------------------------------------------


def test_real_machine_does_not_crash():
    # Works anywhere: on a VM (and GitHub's test runners) this is usually [].
    results = check_cpu_temp(warn_at=80, crit_at=90, hwmon_dir=HWMON)
    assert len(results) <= 1
    if results:
        assert results[0].check == "cpu_temp"


@pytest.mark.parametrize(
    "warn_at, crit_at, expected", [(30, 40, Status.WARN), (20, 30, Status.CRIT)]
)
def test_thresholds_come_from_the_caller(tmp_path, warn_at, crit_at, expected):
    add_chip(tmp_path, 0, "k10temp", {1: (35000, "Tctl")})
    [result] = run(tmp_path, warn_at, crit_at)
    assert result.status == expected
