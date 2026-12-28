"""CPU temperature check: how hot is the processor right now?

How Linux reports temperatures
------------------------------
Hardware sensors show up under /sys/class/hwmon/, one folder per sensor chip.
Like /proc/meminfo, these aren't real files: the kernel makes up the contents
each time you read them. On the author's server (an AMD CPU):

    /sys/class/hwmon/hwmon0/name           "acpitz"     <- motherboard zone, not the CPU
    /sys/class/hwmon/hwmon0/temp1_input    "39000"
    /sys/class/hwmon/hwmon1/name           "k10temp"    <- the AMD CPU driver
    /sys/class/hwmon/hwmon1/temp1_input    "39500"
    /sys/class/hwmon/hwmon1/temp1_label    "Tctl"
    /sys/class/hwmon/hwmon1/temp3_input    "42000"
    /sys/class/hwmon/hwmon1/temp3_label    "Tccd1"

Three things to know:
1. Every file ends with a newline ("k10temp\n"), so strip it before comparing.
2. Temperatures are in *millidegrees* Celsius: "42000" means 42.0 °C.
3. The folder numbers (hwmon0, hwmon1) are not fixed: they can swap after a
   reboot. So we never pick a folder by number; we read each folder's `name`
   and only keep the ones whose driver is a known CPU driver (CPU_DRIVERS).

A chip can have several temperatures (one per core, or per chiplet). Each one is
a tempN_input file, sometimes with a tempN_label next to it that says what it
measures. Some have no label: then we call it by its number, e.g. "temp2".

Which number do we report? The **hottest** CPU reading. A warning is about the
part that is closest to trouble, not the average.

No CPU sensor at all is normal in a virtual machine (it has no real CPU to
measure). Then there is nothing to watch, so the check returns no result, the
same rule as the Docker check: only stay quiet with good evidence there's
nothing to watch.
"""

from pathlib import Path

from pervigil.result import Result, Status, status_for_percent

HWMON = Path("/sys/class/hwmon")

# Drivers that measure the CPU itself:
#   coretemp    Intel
#   k10temp     AMD
#   zenpower    AMD (an alternative driver some people install)
#   cpu_thermal Raspberry Pi and other ARM boards
CPU_DRIVERS = {"coretemp", "k10temp", "zenpower", "cpu_thermal"}

# Readings outside these limits (in °C) can't be real: the sensor is broken or not connected.
# The top is far above any real emergency (CPUs shut themselves down at roughly 100-115 °C),
# so a CPU that really is too hot is still reported.
LOWEST_POSSIBLE = 0
HIGHEST_POSSIBLE = 150


def check_cpu_temp(warn_at: float, crit_at: float, hwmon_dir: Path = HWMON) -> list[Result]:
    """Return [] if there is no CPU sensor, otherwise one Result named "cpu_temp".

    hwmon_dir is a parameter so tests can hand in a fake folder instead of the real one.

    Expected results (the tests check these exactly):
      - no CPU sensor folder at all:  []  (an empty list)
      - otherwise a list with one Result:
          check:  "cpu_temp"
          value:  the hottest reading in °C, rounded to 1 decimal (e.g. 42.0)
          status: from status_for_percent(value, warn_at, crit_at)
          detail: "42.0 °C (k10temp Tccd1)"   (driver name, then the label)
      - a CPU sensor exists but none of its readings can be used:
          status UNKNOWN, value None, detail starting with "can't read"
    """
    # Finds the CPU sensor folders, if not found returns safely.
    cpu_folders = []
    for folder in hwmon_dir.glob("hwmon*"):
        try:
            name = (folder / "name").read_text().strip()
        except OSError:
            continue
        if name in CPU_DRIVERS:
            cpu_folders.append((name, folder))
    if not cpu_folders:
        return []
    # reads every temp value in those folders and finds corresponding label.
    readings = []
    for driver, folder in cpu_folders:
        for input_file in folder.glob("temp*_input"):
            try:
                celsius = int(input_file.read_text()) / 1000
            except (OSError, ValueError):
                continue
            # Broken sensors can report values like 200 °C. We report the hottest reading,
            # so one of those would cause a false alarm.
            if not LOWEST_POSSIBLE < celsius < HIGHEST_POSSIBLE:
                continue
            label_file = folder / input_file.name.replace("_input", "_label")
            try:
                label = label_file.read_text().strip()
            except OSError:
                label = input_file.name.removesuffix("_input")
            readings.append((celsius, driver, label))
    # No usable reading at all: report UNKNOWN, not a guess.
    if not readings:
        return [
            Result(
                "cpu_temp",
                Status.UNKNOWN,
                None,
                f"can't read a CPU temperature from {cpu_folders[0][0]}",
            )
        ]
    # Builds the result based on the hottest readings.
    celsius, driver, label = max(readings)
    value = round(celsius, 1)
    status = status_for_percent(value, warn_at, crit_at)
    return [Result("cpu_temp", status, value, f"{value:.1f} °C ({driver} {label})")]
