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
    # TODO 1: Find the CPU sensor folders.
    #   - hwmon_dir.glob("hwmon*") gives every sensor folder (like `ls /sys/class/hwmon`).
    #   - Read each folder's "name" file: (folder / "name").read_text().strip()
    #   - Keep only folders whose name is in CPU_DRIVERS.
    #   - If the name file can't be read (OSError), skip that folder.
    #   - If no CPU folder is found: return []   (nothing to watch, e.g. a VM)
    #   Hint: a list of (driver_name, folder) pairs is handy for the next steps.

    # TODO 2: Read every temperature in those folders.
    #   - folder.glob("temp*_input") gives temp1_input, temp3_input, ...
    #   - int(text) turns "42000\n" into 42000 (int() ignores the newline),
    #     then divide by 1000 for °C.
    #   - Collect (celsius, driver_name, label) for each reading. TODO 3 finds the label.

    # TODO 3: Find the label for each reading.
    #   - temp3_input's label lives in temp3_label in the same folder.
    #     input_file.name.replace("_input", "_label") gives the label's file name.
    #   - No label file? Use the short name instead: "temp3"
    #     (input_file.name.removesuffix("_input")).

    # TODO 4: Don't let one bad file break the check.
    #   - Reading can fail (OSError) and int() can fail on odd text (ValueError).
    #     Catch both with  except (OSError, ValueError):  and skip that reading.
    #   - If *no* reading was usable: return a list with one UNKNOWN Result,
    #     value None, detail like "can't read a CPU temperature from k10temp".

    # TODO 5: Build the Result from the hottest reading.
    #   - max() on a list of tuples compares the first item first, so with
    #     (celsius, driver, label) tuples, max(readings) is the hottest one.
    #   - Round to 1 decimal. Use status_for_percent for the status: despite its
    #     name it only compares a number with two thresholds, so it works for °C too.
    #   - detail: f"{value:.1f} °C ({driver} {label})"
    #   - Remember the function returns a *list*: [Result(...)]

    raise NotImplementedError("TODO: write check_cpu_temp (see TODO 1-5)")
