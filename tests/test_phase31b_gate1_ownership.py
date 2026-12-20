"""Injected races and failure outcomes for Gate 1, entirely in disposable trees."""

import json
from pathlib import Path
import stat

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core, data_lifecycle as lifecycle
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.ocr.config import default_component_dir
from nyx_ai_translator.storage import leases, ownership, removal
from phase31_support import estimate_guard, inventory
from phase31b_support import managed_cache, managed_download, victim_tree


@pytest.fixture
def workspace(tmp_path):
    work = ownership.Workspace(tmp_path / "owned", "preparation", "synthetic")
    path = work.plan.root / "output"
    path.write_bytes(b"temporary")
    work.remember(path)
    work.close()
    return work


def collect(work, **kwargs):
    return removal.collect(work.id, work.plan.root, work.category, work.operation, **kwargs)


def test_scan_accepts_plain_directory_but_refuses_mount(tmp_path, monkeypatch):
    child = tmp_path / "child"
    child.mkdir()
    nested = child / "file"
    nested.write_bytes(b"data")

    def unsupported(path):
        raise NotImplementedError

    # Windows pathlib lacks mount detection on Python 3.11.
    monkeypatch.setattr(type(tmp_path), "is_mount", unsupported)
    assert set(ownership.scan(tmp_path).entries) == {child, nested}
    monkeypatch.setattr(ownership.os.path, "ismount", lambda path: path == child)
    with pytest.raises(ValueError, match="Entry changed"):
        ownership.scan(tmp_path)


def test_workspace_never_adopts_unexpected_playback_folders(tmp_path):
    root = tmp_path / "session"
    work = ownership.Workspace(root, "playback", "synthetic")
    try:
        tracks = work.folder(root / "tracks")
        assert work.folder(tracks) == tracks
        unexpected = tracks / "drafts"
        unexpected.mkdir()
        with pytest.raises(ValueError, match="Unexpected"):
            work.folder(unexpected)
        assert unexpected not in work.plan.entries
    finally:
        work.close()
    assert collect(work).status == "blocked"
    assert unexpected.is_dir()


def test_known_entries_only(workspace):
    root = workspace.plan.root
    before = victim_tree(root / "untouched")
    outcome = collect(workspace)
    assert outcome.status == "partial" and outcome.files == 1
    assert inventory(root / "untouched") == before
    assert not (root / "output").exists()


@pytest.mark.parametrize("damage", ["missing", "corrupt", "copied", "operation", "category", "truncated"])
def test_invalid_registration_never_grants_authority(workspace, damage):
    path = ownership.record_path(workspace.id)
    before = inventory(workspace.plan.root)
    if damage == "missing":
        path.unlink()
    elif damage == "corrupt":
        path.write_bytes(b"bad\n")
    elif damage == "copied":
        old = path.rename(path.with_suffix(".old"))
        path.write_bytes(old.read_bytes())
    elif damage == "operation":
        workspace.operation = "different"
    elif damage == "category":
        workspace.category = "different"
    else:
        path.write_bytes(path.read_bytes()[:-2])
    assert collect(workspace).status == "blocked"
    assert inventory(workspace.plan.root) == before


@pytest.mark.parametrize("boundary", ["inventory", "before_pin"])
@pytest.mark.parametrize("swap", ["root", "file"])
def test_substitution_refused_before_acquisition(workspace, tmp_path, boundary, swap):
    root = workspace.plan.root
    victim = tmp_path / "victim"
    before = victim_tree(victim)
    original = tmp_path / "old"
    changed = []

    def replace(event, path):
        if event == boundary and path == root:
            changed.append(path)
            if swap == "root":
                root.rename(original)
                victim.rename(root)
            else:
                (root / "output").rename(original)
                (victim / "sentinel").rename(root / "output")

    assert collect(workspace, hook=replace).status == "blocked"
    assert changed == [root]
    if swap == "root":
        assert inventory(root) == before
    else:
        assert (root / "output").read_bytes() == b"private synthetic data"


def test_changed_registration_after_pin_preserves_everything(workspace):
    root = workspace.plan.root
    before = inventory(root)

    def inject(event, path):
        if event == "pinned" and path == root / "output":
            ownership.record_path(workspace.id).write_bytes(b"changed")

    assert collect(workspace, hook=inject).status == "blocked"
    assert inventory(root) == before


def test_unexpected_new_child_blocks_directory_removal(workspace):
    root = workspace.plan.root
    def inject(event, path):
        if event == "after_child":
            victim_tree(root)
    outcome = collect(workspace, hook=inject)
    assert (outcome.status, outcome.files, outcome.size) == ("partial", 1, 9)
    assert (root / "sentinel").read_bytes() == b"private synthetic data"


def test_failed_lock_or_unsupported_backend_preserves_result(workspace, monkeypatch):
    before = inventory(workspace.plan.root)
    def deny(*args):
        raise PermissionError("lock unavailable")
    with monkeypatch.context() as patch:
        patch.setattr(leases, "_lock", deny)
        assert collect(workspace).status == "blocked"
    monkeypatch.setattr(removal, "supported", lambda: False)
    assert collect(workspace).status == "unsupported"
    assert inventory(workspace.plan.root) == before
    monkeypatch.setattr(removal.shutil.rmtree, "avoids_symlink_attacks", False)
    assert not removal.posix_supported()


@pytest.mark.parametrize("mode", [stat.S_IFIFO, stat.S_IFSOCK, stat.S_IFCHR, stat.S_IFLNK])
def test_special_entries_are_unverifiable(mode, tmp_path):
    import os
    values = list(tmp_path.lstat())
    values[0] = mode
    with pytest.raises(ValueError):
        ownership.stamp(os.stat_result(values))


@pytest.fixture
def cache(tmp_path, monkeypatch):
    for name in ("LOCALAPPDATA", "XDG_DATA_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "profile"))
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    root = default_component_dir()
    text = managed_cache(root)
    managed_download(root, monkeypatch)
    return root, text


def clean(root, category="ocr-cache", **kw):
    return lifecycle.cleanup(category, confirmed=True, components_root=root,
                             config_root=core.config_dir(), cfg=core.default_config(), **kw)


def test_replaced_child_between_enumeration_and_inspection(cache):
    root, text = cache
    def inject(event, path):
        if event == "enumerated" and path == text:
            path.rename(path.with_suffix(".original"))
            path.write_bytes(b"replacement")
    with pytest.raises(lifecycle.CleanupError):
        clean(root, _hook=inject)
    assert text.read_bytes() == b"replacement" and text.with_suffix(".original").exists()


@pytest.mark.parametrize("category", ["ocr-cache", "ocr-downloads"])
def test_unexpected_items_and_recovery_preserved(cache, category):
    root, _ = cache
    target = root / category.removeprefix("ocr-")
    (target / "finished.srt.recovery").write_bytes(b"paid")
    before = inventory(target)
    snapshot = lifecycle.inventory(core.config_dir(), core.default_config())
    row = next(item for item in snapshot["entries"] if item["id"] == category)
    files = [path for path in target.rglob("*") if path.is_file()]
    assert not row["cleanup_allowed"] and row["cleanup_status"] == "blocked"
    assert row["file_count"] == len(files)
    assert row["size_bytes"] == sum(path.stat().st_size for path in files)
    with pytest.raises(lifecycle.CleanupError, match="unrecognized"):
        clean(root, category)
    assert inventory(target) == before


def test_unsupported_inventory_and_cleanup_agree(cache, monkeypatch):
    root, _ = cache
    before = inventory(root)
    monkeypatch.setattr(removal, "supported", lambda: False)
    data = lifecycle.inventory(core.config_dir(), core.default_config())
    row = next(entry for entry in data["entries"] if entry["id"] == "ocr-cache")
    assert not row["cleanup_allowed"] and row["cleanup_status"] == "unsupported"
    with pytest.raises(lifecycle.CleanupError) as exc:
        clean(root)
    assert exc.value.status == "unsupported" and str(exc.value) == row["note"]
    assert inventory(root) == before


def test_gui_confirmation_bound_to_displayed_inventory(cache):
    root, text = cache
    with estimate_guard(), TestClient(create_app(config_loader=core.default_config)) as client:
        client.get("/")
        snapshot = client.get("/api/data/inventory").json()
        row = next(entry for entry in snapshot["entries"] if entry["id"] == "ocr-cache")
        assert row["cleanup_allowed"] and row["file_count"] == 2
        original = root / "moved"
        (root / "cache").rename(original)
        managed_cache(root)
        victim = inventory(root)
        response = client.post("/api/data/cleanup", json={
            "category": "ocr-cache", "confirmed": True, "revision": row["revision"],
        })
        assert response.status_code == 400 and response.json()["error"] == lifecycle.CHANGED
        assert text.exists() and inventory(root) == victim


def test_partial_cleanup_reports_only_removed_files(cache):
    root, _ = cache
    removed = []

    def inject(event, path):
        if event == "pinned" and removed:
            raise PermissionError
        if event == "after_child":
            removed.append(path)

    result = clean(root, _hook=inject)
    assert result["status"] == "partial" and result["note"] == lifecycle.PARTIAL
    assert result["removed_files"] == len(removed) == 1
    assert not removed[0].exists() and len(list(removed[0].parent.iterdir())) == 1


def test_outcome_strings_are_localized():
    for lang in ("en", "ar"):
        path = Path(core.__file__).parent / "gui" / "static" / "locales" / (lang + ".json")
        strings = json.loads(path.read_bytes())["strings"]
        for note in (lifecycle.BUSY, lifecycle.PARTIAL, lifecycle.CHANGED, lifecycle.UNKNOWN, lifecycle.UNSUPPORTED):
            assert strings[note] and (strings[note] == note) == (lang == "en")
