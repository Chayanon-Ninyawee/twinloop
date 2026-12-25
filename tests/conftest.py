import os
from pathlib import Path

import pytest

from twinloop.log import EventLog


def pytest_xdist_auto_num_workers(config: pytest.Config) -> int:
    """How many tests run at once, unless you say it with -n. Most of them
    wait and don't compute. One at a time (0) for live tests, which use your
    login, and for tests picked by name, so that print and -s work."""
    if config.option.markexpr != "not live" or config.option.keyword or any("::" in a for a in config.option.file_or_dir or ()):
        return 0
    return min(os.process_cpu_count() or 1, 12)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    p = tmp_path / "proj"
    (p / "src").mkdir(parents=True)
    (p / "src" / "a.py").write_text("x = 1\n")
    return p


@pytest.fixture
def log(tmp_path: Path) -> EventLog:
    lg = EventLog(tmp_path / "logs")
    yield lg
    lg.close()


@pytest.fixture(autouse=True)
def _isolated_data(tmp_path_factory, monkeypatch):
    """Memory (XDG_DATA_HOME) and twinloop state never touch the real ones."""
    base = tmp_path_factory.mktemp("xdg")
    monkeypatch.setenv("XDG_DATA_HOME", str(base / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(base / "state"))
