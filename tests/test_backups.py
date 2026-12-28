"""Tests for the backup freshness check.

Every test uses a fixed "now" and sets the files' modified times with os.utime,
so ages are exact and nothing depends on how fast the test runs.
"""

import os

import pytest

from pervigil.checks.backups import check_backups
from pervigil.cli import format_table
from pervigil.result import Result, Status

NOW = 1_800_000_000  # any fixed moment, in seconds


def make(path, hours_old, content="data"):
    """Create a file (and its folders) that was last modified hours_old hours before NOW."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    modified = NOW - hours_old * 3600
    os.utime(path, (modified, modified))
    return path


def run(path, warn_at=26, crit_at=50):
    [result] = check_backups([str(path)], warn_at, crit_at, now=NOW)
    return result


# --- how old is the newest backup? --------------------------------------------


def test_no_paths_gives_no_results():
    assert check_backups([], 26, 50) == []


def test_newest_file_decides(tmp_path):
    make(tmp_path / "monday.tar.gz", 66)
    make(tmp_path / "wednesday.tar.gz", 18)
    make(tmp_path / "tuesday.tar.gz", 42)
    result = run(tmp_path)
    assert result.check == f"backup:{tmp_path}"
    assert result.status == Status.OK
    assert result.value == 18.0
    assert result.detail == "newest is 18.0 hours old (wednesday.tar.gz)"


@pytest.mark.parametrize(
    "hours, status",
    [(25.9, Status.OK), (26, Status.WARN), (49.9, Status.WARN), (50, Status.CRIT)],
)
def test_thresholds(tmp_path, hours, status):
    make(tmp_path / "b.zip", hours)
    assert run(tmp_path).status == status


def test_old_backups_are_shown_in_days(tmp_path):
    make(tmp_path / "b.zip", 84)
    assert run(tmp_path).detail == "newest is 3.5 days old (b.zip)"


def test_each_path_gets_its_own_result(tmp_path):
    make(tmp_path / "a" / "a.zip", 1)
    make(tmp_path / "b" / "b.zip", 100)
    results = check_backups([str(tmp_path / "a"), str(tmp_path / "b")], 26, 50, now=NOW)
    assert [r.status for r in results] == [Status.OK, Status.CRIT]


# --- files that must not make old backups look fresh ----------------------------


@pytest.mark.parametrize("name, content", [("new.zip", ""), (".b.zip.x7Yq", "half a copy")])
def test_empty_and_hidden_files_dont_count(tmp_path, name, content):
    make(tmp_path / "b.zip", 60)
    make(tmp_path / name, 1, content)
    assert run(tmp_path).detail == "newest is 2.5 days old (b.zip)"


def test_subfolders_are_only_searched_with_a_double_star(tmp_path):
    make(tmp_path / "old.zip", 60)
    make(tmp_path / "sub" / "new.zip", 2)
    assert run(tmp_path).value == 60.0
    assert run(tmp_path / "**" / "*.zip").value == 2.0


def test_pattern_ignores_a_log_next_to_the_backups(tmp_path):
    make(tmp_path / "b.tar.gz", 60)
    make(tmp_path / "backup.log", 0)
    assert run(tmp_path / "*.tar.gz").status == Status.CRIT


def test_file_from_the_future_is_unknown(tmp_path):
    make(tmp_path / "b.zip", -48)
    result = run(tmp_path)
    assert result.status == Status.UNKNOWN
    assert "dated in the future" in result.detail


def test_slightly_fast_clock_is_fine(tmp_path):
    make(tmp_path / "b.zip", -0.5)
    result = run(tmp_path)
    assert (result.status, result.value) == (Status.OK, 0.0)


# --- what a path can be ---------------------------------------------------------


def test_single_file(tmp_path):
    assert run(make(tmp_path / "db.dump", 5)).value == 5.0


def test_folder_with_brackets_in_its_name_is_not_a_pattern(tmp_path):
    make(tmp_path / "backups [nas]" / "b.zip", 5)
    assert run(tmp_path / "backups [nas]").value == 5.0


def test_home_folder_shortcut(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    make(tmp_path / "backups" / "b.zip", 5)
    assert run("~/backups").value == 5.0


# --- nothing there, or can't look -------------------------------------------------


def test_empty_folder_is_crit(tmp_path):
    for path in (tmp_path, tmp_path / "*.zip"):
        result = run(path)
        assert (result.status, result.detail) == (Status.CRIT, "no backup files found")


@pytest.mark.parametrize("path", ["missing", "missing/*.zip", "missing/**/*.zip"])
def test_missing_folder_is_unknown(tmp_path, path):
    # Often a drive that isn't mounted: we can't say anything about the backups on it.
    result = run(tmp_path / path)
    assert result.status == Status.UNKNOWN
    assert result.detail.startswith("can't read")


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
@pytest.mark.parametrize("mode", [0o000, 0o400])  # can't list; can list but not look at files
@pytest.mark.parametrize("pattern", ["", "*.zip"])
def test_no_permission_is_unknown(tmp_path, mode, pattern):
    folder = make(tmp_path / "private" / "b.zip", 1).parent
    folder.chmod(mode)
    try:
        assert run(folder / pattern).status == Status.UNKNOWN
    finally:
        folder.chmod(0o700)  # so pytest can clean up


def test_broken_link_is_skipped(tmp_path):
    make(tmp_path / "b.zip", 5)
    (tmp_path / "latest").symlink_to(tmp_path / "deleted.zip")
    assert run(tmp_path).value == 5.0


def test_table_columns_line_up_with_long_names():
    results = [
        Result("memory", Status.OK, 1, "DETAIL"),
        Result("backup:/srv/backups/config", Status.OK, 1, "DETAIL"),
    ]
    first, second, _ = format_table(results).splitlines()
    assert first.index("DETAIL") == second.index("DETAIL")
