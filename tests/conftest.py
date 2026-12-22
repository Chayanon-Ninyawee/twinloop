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
