import os
import time
from datetime import datetime
from pathlib import Path
from shutil import rmtree
from types import SimpleNamespace
from unittest.mock import Mock

from conftest import choose_basetemp, clean_old_runs, pytest_configure


def test_basetemp_is_fresh_and_repo_local(tmp_path, monkeypatch):
    monkeypatch.setattr("conftest.datetime", Mock(now=lambda: datetime(2026, 12, 1, 12)))
    monkeypatch.setattr("conftest.os.getpid", lambda: 100)
    config = SimpleNamespace(rootpath=tmp_path, option=SimpleNamespace(basetemp=None))

    pytest_configure(config)
    root = tmp_path / ".pytest_runs"
    first = root / "run-20261201-120000-100"
    assert config.option.basetemp == str(first)
    assert not first.exists()
    first.mkdir()

    monkeypatch.setattr("conftest.os.getpid", lambda: 101)
    second = choose_basetemp(root)
    assert second == root / "run-20261201-120000-101"
    assert not second.exists()
    monkeypatch.setattr("conftest.os.getpid", lambda: 100)
    assert choose_basetemp(root) == root / "run-20261201-120001-100"
    assert first.is_dir()


def test_parent_mkdir_uses_inherited_permissions(tmp_path, monkeypatch):
    mkdir = Mock()
    monkeypatch.setattr(Path, "mkdir", mkdir)
    config = SimpleNamespace(rootpath=tmp_path, option=SimpleNamespace(basetemp=None))

    pytest_configure(config)

    mkdir.assert_called_once_with(parents=True, exist_ok=True)


def test_explicit_basetemp_wins(tmp_path):
    config = SimpleNamespace(rootpath=tmp_path, option=SimpleNamespace(basetemp="custom"))

    pytest_configure(config)

    assert config.option.basetemp == "custom"
    assert not (tmp_path / ".pytest_runs").exists()


def test_cleanup_skips_locked_runs_and_preserves_other_contents(tmp_path, monkeypatch):
    root = tmp_path / ".pytest_runs"
    root.mkdir()
    locked = root / "run-20261201-120000-100"
    stale = root / "run-20261201-120000-101"
    fresh = root / "run-20261201-120000-102"
    legacy = root / "test_legacy0"
    for folder in (locked, stale, fresh, legacy):
        folder.mkdir()
    old = time.time() - 25 * 60 * 60
    for folder in (locked, stale, legacy):
        os.utime(folder, (old, old))

    def remove(path):
        if path == locked:
            raise PermissionError("locked")
        rmtree(path)

    monkeypatch.setattr("conftest.shutil.rmtree", remove)

    clean_old_runs(root)

    assert set(root.iterdir()) == {locked, fresh, legacy}
