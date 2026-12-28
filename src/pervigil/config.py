"""Load the settings from pervigil.toml, falling back to safe defaults.

Pervigil works without any config file: every setting has a default. A config
file only needs the values someone wants to change, for example:

    [disk]
    paths = ["/", "/mnt/storage"]
    warn_percent = 85

Unknown settings are an error rather than silently ignored, so a typo like
`warn_precent` is caught instead of leaving the default in place unnoticed.
"""

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

# Where Pervigil looks when no --config path is given.
DEFAULT_CONFIG_PATH = Path.home() / ".config" / "pervigil" / "pervigil.toml"


class ConfigError(Exception):
    """The config file exists but can't be used (bad TOML, typo, impossible value)."""


@dataclass(frozen=True)
class DiskConfig:
    paths: list[str] = field(default_factory=lambda: ["/"])  # mount points to check
    warn_percent: float = 80
    crit_percent: float = 90


@dataclass(frozen=True)
class MemoryConfig:
    warn_percent: float = 85
    crit_percent: float = 95


@dataclass(frozen=True)
class UpdatesConfig:
    warn_count: int = 50  # warn when this many updates are waiting (security ones always warn)


@dataclass(frozen=True)
class CpuTempConfig:
    warn_celsius: float = 80
    crit_celsius: float = 90


@dataclass(frozen=True)
class DockerConfig:
    enabled: bool = True  # false: skip the check (e.g. you won't give Pervigil the docker group)


@dataclass(frozen=True)
class BackupsConfig:
    paths: list[str] = field(default_factory=list)  # empty: the check is off
    warn_hours: float = 26  # a daily backup plus two hours of slack
    crit_hours: float = 50  # two daily backups missed


@dataclass(frozen=True)
class DriftConfig:
    enabled: bool = True
    ignore: list[str] = field(default_factory=list)  # e.g. ["tcp 127.0.0.1:*", "unit apt-*"]


@dataclass(frozen=True)
class Config:
    disk: DiskConfig = field(default_factory=DiskConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    updates: UpdatesConfig = field(default_factory=UpdatesConfig)
    cpu_temp: CpuTempConfig = field(default_factory=CpuTempConfig)
    docker: DockerConfig = field(default_factory=DockerConfig)
    backups: BackupsConfig = field(default_factory=BackupsConfig)
    drift: DriftConfig = field(default_factory=DriftConfig)


def load_config(path: Path | None = None) -> Config:
    """Read the config file and return a Config.

    - path given: that file must exist.
    - no path: use DEFAULT_CONFIG_PATH if it exists, otherwise all defaults.
    """
    if path is None:
        if not DEFAULT_CONFIG_PATH.exists():
            return Config()
        path = DEFAULT_CONFIG_PATH

    try:
        with path.open("rb") as f:  # tomllib needs the file opened in binary mode
            raw = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {path}") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path} is not valid TOML: {e}") from None

    _reject_unknown(raw, {f.name for f in fields(Config)}, where="top level")
    disk = _build_section(DiskConfig, raw.get("disk", {}), "disk")
    memory = _build_section(MemoryConfig, raw.get("memory", {}), "memory")
    updates = _build_section(UpdatesConfig, raw.get("updates", {}), "updates")
    cpu_temp = _build_section(CpuTempConfig, raw.get("cpu_temp", {}), "cpu_temp")
    docker = _build_section(DockerConfig, raw.get("docker", {}), "docker")
    backups = _build_section(BackupsConfig, raw.get("backups", {}), "backups")
    drift = _build_section(DriftConfig, raw.get("drift", {}), "drift")
    return Config(
        disk=disk,
        memory=memory,
        updates=updates,
        cpu_temp=cpu_temp,
        docker=docker,
        backups=backups,
        drift=drift,
    )


def _build_section(cls, values: dict, name: str):
    """Create one config section (e.g. DiskConfig) from its TOML table, then check it."""
    if not isinstance(values, dict):
        raise ConfigError(f"[{name}] must be a table")
    _reject_unknown(values, {f.name for f in fields(cls)}, where=f"[{name}]")
    section = cls(**values)  # settings not given keep their defaults
    if hasattr(section, "warn_percent"):  # the "how full is it?" sections
        _check_thresholds(section.warn_percent, section.crit_percent, name)
    if hasattr(section, "warn_celsius"):
        _check_celsius(section.warn_celsius, section.crit_celsius, name)
    if hasattr(section, "warn_hours"):
        _check_hours(section.warn_hours, section.crit_hours, name)
    if hasattr(section, "paths"):
        _check_paths(section.paths, name)
    if hasattr(section, "ignore"):
        _check_ignore(section.ignore, name)
    if hasattr(section, "warn_count"):
        _check_count(section.warn_count, name)
    if hasattr(section, "enabled") and not isinstance(section.enabled, bool):
        raise ConfigError(f"[{name}] enabled must be true or false, got {section.enabled!r}")
    return section


def _reject_unknown(values: dict, allowed: set[str], where: str) -> None:
    unknown = sorted(set(values) - allowed)
    if unknown:
        raise ConfigError(f"unknown setting(s) in {where}: {', '.join(unknown)}")


def _check_numbers(warn: float, crit: float, name: str) -> None:
    for value in (warn, crit):
        # bool is a subclass of int in Python, so `true` would sneak through without this
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ConfigError(f"[{name}] thresholds must be numbers, got {value!r}")


def _check_thresholds(warn: float, crit: float, name: str) -> None:
    """Thresholds must be numbers between 0 and 100, and warn must come before crit."""
    _check_numbers(warn, crit, name)
    if not 0 <= warn < crit <= 100:
        raise ConfigError(
            f"[{name}] needs 0 <= warn_percent < crit_percent <= 100 (got {warn} and {crit})"
        )


def _check_celsius(warn: float, crit: float, name: str) -> None:
    """Temperature thresholds: numbers, warn below crit, and crit at most 150 °C."""
    _check_numbers(warn, crit, name)
    if not 0 < warn < crit <= 150:
        raise ConfigError(
            f"[{name}] needs 0 < warn_celsius < crit_celsius <= 150 (got {warn} and {crit})"
        )


def _check_hours(warn: float, crit: float, name: str) -> None:
    """Age thresholds: numbers above 0, warn before crit. No upper limit (monthly backups)."""
    _check_numbers(warn, crit, name)
    if not 0 < warn < crit:
        raise ConfigError(f"[{name}] needs 0 < warn_hours < crit_hours (got {warn} and {crit})")


def _check_paths(paths: list[str], name: str) -> None:
    """Paths must be a list of full paths.

    Without the list check, paths = "/mnt" would be read letter by letter: "/", "m", ...
    A relative path would depend on the folder Pervigil happens to be started from.
    """
    if not isinstance(paths, list):
        raise ConfigError(f'[{name}] paths must be a list, like ["/some/path"], got {paths!r}')
    for path in paths:
        if not isinstance(path, str) or not path.startswith(("/", "~/")):
            raise ConfigError(f"[{name}] paths must be full paths starting with /, got {path!r}")


def _check_ignore(patterns: list[str], name: str) -> None:
    """Ignore patterns start with what they are about: "tcp", "udp", "unit" or "container".

    A pattern without that word would never match anything, so say so right away.
    """
    kinds = ("tcp ", "udp ", "unit ", "container ")
    if not isinstance(patterns, list):
        raise ConfigError(f"[{name}] ignore must be a list, got {patterns!r}")
    for pattern in patterns:
        if not isinstance(pattern, str) or not pattern.startswith(kinds):
            raise ConfigError(
                f'[{name}] ignore needs entries like "tcp 127.0.0.1:8080" or '
                f'"unit apt-*", got {pattern!r}'
            )


def _check_count(count: int, name: str) -> None:
    """A count threshold must be a whole number of at least 1."""
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ConfigError(f"[{name}] warn_count must be a whole number >= 1, got {count!r}")
