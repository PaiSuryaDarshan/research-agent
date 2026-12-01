import os
import re
import shutil
import stat
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest


RUN_ROOT = ".pytest_runs"
RUN_FOLDER = re.compile(r"run-[0-9]{8}-[0-9]{6}-[0-9]+")


def choose_basetemp(root: Path) -> Path:
    timestamp = datetime.now()
    pid = os.getpid()
    while True:
        candidate = root / f"run-{timestamp:%Y%m%d-%H%M%S}-{pid}"
        try:
            candidate.lstat()
        except FileNotFoundError:
            return candidate
        # A process ID can be reused within the same second.
        timestamp += timedelta(seconds=1)


def clean_old_runs(root: Path) -> None:
    cutoff = time.time() - 24 * 60 * 60
    try:
        for path in root.iterdir():
            if not RUN_FOLDER.fullmatch(path.name):
                continue
            try:
                info = path.lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_mtime >= cutoff:
                    continue
                if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                shutil.rmtree(path)
            except OSError:
                pass
    except OSError:
        pass


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    if config.option.basetemp is None:
        root = config.rootpath / RUN_ROOT
        root.mkdir(parents=True, exist_ok=True)
        config.option.basetemp = str(choose_basetemp(root))


def pytest_sessionstart(session: pytest.Session) -> None:
    clean_old_runs(session.config.rootpath / RUN_ROOT)
