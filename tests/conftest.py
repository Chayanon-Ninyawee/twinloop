from pathlib import Path

import pytest

from twinloop.log import EventLog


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
