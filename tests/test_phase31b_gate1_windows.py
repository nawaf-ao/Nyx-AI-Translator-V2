"""Windows evidence from real NT handles. Every object lives under tmp_path."""

import os
import subprocess
import sys

import pytest

from nyx_ai_translator.storage import removal, windows
from nyx_ai_translator.storage.ownership import Workspace
from phase31_support import inventory
from phase31b_support import link_directory, victim_tree


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows handle semantics")


def resource(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir()
    root = parent / "work"
    worker = Workspace(root, "private", "test")
    child = root / "generated"
    child.write_bytes(b"generated")
    worker.remember(child)
    worker.close()
    return worker, root, child


def collect(worker, **options):
    return removal.collect(worker.id, worker.plan.root, worker.category, worker.operation, **options)


@pytest.mark.parametrize("where", ["parent", "root", "file"])
def test_second_process_cannot_rename_pinned_object(tmp_path, where):
    worker, root, child = resource(tmp_path)
    subject = {"parent": root.parent, "root": root, "file": child}[where]
    attempted = []

    def compete(event, path):
        if event != "pinned" or path != child:
            return
        result = subprocess.run(
            [sys.executable, "-I", "-c", """
import os, sys
try:
    os.rename(sys.argv[1], sys.argv[1] + ".moved")
except OSError as exc:
    print(exc.winerror)
else:
    raise AssertionError("rename succeeded")
""", str(subject)], check=True, capture_output=True, text=True, timeout=15,
        )
        attempted.append(result.stdout.strip())

    assert collect(worker, hook=compete).status == "ok"
    assert attempted == ["32"]
    assert not root.exists()


@pytest.mark.parametrize("where", ["parent", "root"])
def test_existing_junction_or_swapped_directory_cannot_be_collected(tmp_path, where):
    worker, root, _ = resource(tmp_path)
    victim = tmp_path / "unrelated"
    before = victim_tree(victim)
    swap = root.parent if where == "parent" else root
    swap.rename(tmp_path / "original")
    link_directory(victim, swap)
    assert collect(worker).status == "blocked"
    assert inventory(victim) == before
    assert (tmp_path / "original").is_dir()


def test_redirected_home_drive_uses_local_profile_boundary(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    local = profile / "AppData" / "Local"
    local.mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(profile))
    monkeypatch.setenv("HOMEDRIVE", "Z:")
    monkeypatch.setenv("HOMEPATH", r"\domain-home")
    monkeypatch.setenv("APPDATA", str(profile / "AppData" / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    worker, root, _ = resource(local)
    original = windows.pin
    pinned = []

    def check(path, **access):
        if path == profile or path in profile.parents:
            raise PermissionError("profile listing denied")
        pinned.append(path)
        return original(path, **access)

    monkeypatch.setattr(windows, "pin", check)
    assert collect(worker).status == "ok"
    assert pinned[0] == profile / "AppData"
    assert root.parent in pinned and root in pinned


def test_persistent_sharing_violation_preserves_bytes(tmp_path):
    worker, root, child = resource(tmp_path)
    before = inventory(root)
    with child.open("rb"):
        assert collect(worker).status == "busy"
        assert collect(worker).status == "busy"
    assert inventory(root) == before
    assert collect(worker).status == "ok"


def test_windows_disposition_failure_has_no_name_based_fallback(tmp_path, monkeypatch):
    worker, root, child = resource(tmp_path)
    before = inventory(root)
    def denied(handle):
        raise PermissionError("injected")
    monkeypatch.setattr(windows, "dispose", denied)
    assert collect(worker).status == "blocked"
    assert child.is_file() and inventory(root) == before


def test_read_only_user_hardlink_is_preserved(tmp_path):
    worker, root, child = resource(tmp_path)
    outside = tmp_path / "foreign"
    os.link(child, outside)
    before = inventory(root)
    assert collect(worker).status == "blocked"
    assert inventory(root) == before and outside.read_bytes() == b"generated"
