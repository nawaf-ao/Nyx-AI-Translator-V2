import json
from pathlib import Path

import pytest

from scripts.build_publish_staging import (
    ROOT_DIRECTORIES,
    ROOT_FILES,
    build_publish_staging,
)


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def staged(tmp_path_factory):
    destination = tmp_path_factory.mktemp("stage") / "publish"
    return destination, build_publish_staging(ROOT, destination)


def test_publish_staging_uses_only_explicit_root_allowlist(staged) -> None:
    destination, files = staged
    root_names = {item.name for item in destination.iterdir()}
    assert root_names == {
        *ROOT_FILES,
        *ROOT_DIRECTORIES,
        "PUBLISH_ALLOWLIST.json",
        "PUBLISH_MANIFEST.sha256",
    }
    assert files
    for excluded in (".hermes", ".interface-design", ".venv", "Media test", "dist", "build"):
        assert not (destination / excluded).exists()
    assert not list(destination.rglob("*.pyc"))
    assert not list(destination.rglob("__pycache__"))


def test_publish_manifest_matches_every_staged_file(staged) -> None:
    destination, _ = staged
    manifest_paths = {
        line.split("  ", 1)[1]
        for line in (destination / "PUBLISH_MANIFEST.sha256").read_text(encoding="utf-8").splitlines()
    }
    actual_paths = {
        path.relative_to(destination).as_posix()
        for path in destination.rglob("*")
        if path.is_file() and path.name != "PUBLISH_MANIFEST.sha256"
    }
    assert manifest_paths == actual_paths
    allowlist = json.loads((destination / "PUBLISH_ALLOWLIST.json").read_text(encoding="utf-8"))
    assert (destination / ".gitattributes").read_bytes() == (ROOT / ".gitattributes").read_bytes()
    assert allowlist["root_files"] == list(ROOT_FILES)
    assert allowlist["root_directories"] == list(ROOT_DIRECTORIES)


def test_publish_builder_refuses_nested_or_implicit_replacement(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="outside"):
        build_publish_staging(ROOT, ROOT / ".nested-publish-test")
    destination = tmp_path / "publish"
    destination.mkdir()
    with pytest.raises(FileExistsError):
        build_publish_staging(ROOT, destination)
