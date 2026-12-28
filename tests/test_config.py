"""Tests for loading pervigil.toml.

`tmp_path` is a pytest helper: a fresh empty folder for each test, deleted afterwards.
"""

import pytest

from pervigil import config as config_module
from pervigil.config import Config, ConfigError, load_config


def write(tmp_path, text):
    path = tmp_path / "pervigil.toml"
    path.write_text(text)
    return path


def test_no_file_anywhere_gives_defaults(tmp_path, monkeypatch):
    # point the default location at a file that doesn't exist
    monkeypatch.setattr(config_module, "DEFAULT_CONFIG_PATH", tmp_path / "missing.toml")
    assert load_config() == Config()


def test_partial_file_keeps_other_defaults(tmp_path):
    cfg = load_config(write(tmp_path, '[disk]\npaths = ["/", "/mnt/storage"]\nwarn_percent = 85\n'))
    assert cfg.disk.paths == ["/", "/mnt/storage"]
    assert cfg.disk.warn_percent == 85
    assert cfg.disk.crit_percent == 90  # not in the file, so the default stays
    assert cfg.memory == Config().memory


def test_updates_threshold_can_be_changed(tmp_path):
    cfg = load_config(write(tmp_path, "[updates]\nwarn_count = 10\n"))
    assert cfg.updates.warn_count == 10
    assert cfg.disk == Config().disk


def test_cpu_temp_thresholds(tmp_path):
    assert (Config().cpu_temp.warn_celsius, Config().cpu_temp.crit_celsius) == (80, 90)
    cfg = load_config(write(tmp_path, "[cpu_temp]\nwarn_celsius = 70\ncrit_celsius = 85\n"))
    assert (cfg.cpu_temp.warn_celsius, cfg.cpu_temp.crit_celsius) == (70, 85)


def test_backups_are_off_until_paths_are_set(tmp_path):
    assert Config().backups.paths == []
    cfg = load_config(write(tmp_path, '[backups]\npaths = ["/srv/b", "~/b/*.zip"]\n'))
    assert cfg.backups.paths == ["/srv/b", "~/b/*.zip"]
    assert (cfg.backups.warn_hours, cfg.backups.crit_hours) == (26, 50)


def test_docker_check_can_be_turned_off(tmp_path):
    assert Config().docker.enabled is True
    cfg = load_config(write(tmp_path, "[docker]\nenabled = false\n"))
    assert cfg.docker.enabled is False


def test_explicit_path_must_exist(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.toml")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[disk\n", "not valid TOML"),
        ("[disk]\nwarn_precent = 85\n", "unknown setting"),  # typo is caught
        ("[dsk]\n", "unknown setting"),
        ("[disk]\nwarn_percent = 95\ncrit_percent = 90\n", "warn_percent < crit_percent"),
        ("[memory]\ncrit_percent = 150\n", "<= 100"),
        ('[memory]\nwarn_percent = "high"\n', "must be numbers"),
        ("[memory]\nwarn_percent = true\n", "must be numbers"),
        ("disk = 5\n", "must be a table"),
        ("[updates]\nwarn_count = 0\n", "whole number >= 1"),
        ("[updates]\nwarn_count = 2.5\n", "whole number >= 1"),
        ("[updates]\nwarn_count = true\n", "whole number >= 1"),
        ("[updates]\nwarn_percent = 80\n", "unknown setting"),
        ('[docker]\nenabled = "no"\n', "true or false"),
        ("[cpu_temp]\nwarn_celsius = 95\n", "warn_celsius < crit_celsius"),
        ("[cpu_temp]\ncrit_celsius = 200\n", "<= 150"),
        ('[cpu_temp]\nwarn_celsius = "hot"\n', "must be numbers"),
        ("[docker]\nenabled = 0\n", "true or false"),
        ("[backups]\nwarn_hours = 60\n", "warn_hours < crit_hours"),
        ("[backups]\nwarn_hours = 0\n", "warn_hours < crit_hours"),
        ("[backups]\ncrit_hours = true\n", "must be numbers"),
        ('[backups]\npaths = "/srv/b"\n', "must be a list"),
        ('[backups]\npaths = ["backups"]\n', "full paths"),
        ("[backups]\npaths = [1]\n", "full paths"),
        ('[disk]\npaths = "/mnt"\n', "must be a list"),
        ('[drift]\nignore = "tcp *"\n', "must be a list"),
        ('[drift]\nignore = ["127.0.0.1:8080"]\n', "entries like"),
    ],
)
def test_bad_config_is_rejected_with_a_clear_message(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message):
        load_config(write(tmp_path, text))
