"""Each publication scenario runs locally and on the owner's linkless repository volume."""
from contextlib import contextmanager
from pathlib import Path
import platform
import shutil
import time
from uuid import uuid4

import pytest

from nyx_ai_translator import core
from phase31_support import FIXTURES


@contextmanager
def repo_work():
    """Keep real-volume tests in the ignored cache, with inherited Windows permissions."""
    cache = Path(__file__).resolve().parents[1] / ".orchestrator" / "pytest"
    cache.mkdir(parents=True, exist_ok=True)
    if cache.resolve() != cache:
        raise RuntimeError("Repository test cache is redirected")
    work = cache / f"nyx-drive-{uuid4().hex}"
    work.mkdir()
    try:
        yield work
    finally:
        # A Windows handle can linger briefly after a child process exits.
        # Never sweep another run's directory. Surface persistent cleanup failures.
        for attempt in range(5):
            try:
                shutil.rmtree(work)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.1)


# Process races exercise the real repository volume when available.
process_volume = pytest.mark.parametrize(
    "root", ["F" if Path(__file__).resolve().parents[1].drive.upper() == "F:" else "local"], indirect=True,
)


@pytest.fixture(params=["local", "F"])
def root(request, tmp_path, monkeypatch):
    platform.system()
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "settings")
    if request.param == "local":
        yield tmp_path
        return
    repo = Path(__file__).resolve().parents[1]
    if repo.drive.upper() != "F:":
        pytest.skip("requires the real F: repository volume")
    with repo_work() as folder:
        yield folder


def sample(directory, suffix=".srt", label="Beacon"):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / ("episode.en" + suffix)
    path.write_bytes((FIXTURES / ("ten" + suffix)).read_bytes().replace(b"Beacon", label.encode()))
    return path
