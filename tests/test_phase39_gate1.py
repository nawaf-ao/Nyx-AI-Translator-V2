"""Project JSON recovery and overlapping edits. All inputs are synthetic."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.projects import ProjectDefaults, ProjectError, ProjectStore, TerminologyManager
from nyx_ai_translator.projects.cast import read_sheet, review_sheet


def test_interrupted_repair_keeps_backup_and_preview_read_only(tmp_path, monkeypatch):
    store = ProjectStore.create(tmp_path, "Example", notes="مرحبا")
    path = store.manifest_path
    good = path.read_bytes()
    store.update({"notes": "second"})
    backup = path.with_suffix(".json.bak")
    path.write_bytes(b"{")
    assert ProjectStore.open(store.path, preview=True).load().notes == "مرحبا"
    assert path.read_bytes() == b"{" and backup.read_bytes() == good

    with monkeypatch.context() as patch:
        def interrupt(src, dst):
            assert dst == path
            raise OSError("simulated interruption")
        patch.setattr(os, "replace", interrupt)
        with pytest.raises(OSError, match="interruption"):
            store.load()
    assert backup.read_bytes() == good
    for broken in (b"{", b"\xff"):
        path.write_bytes(broken)
        assert store.load().notes == "مرحبا"
        assert path.read_bytes() == backup.read_bytes() == good
    assert not list(store.path.glob("*.tmp"))


@pytest.mark.parametrize("name,bad", [
    ("project", {"schema_version": 999}), ("project", []),
    ("glossary", {"schema_version": 1, "entries": [42]}),
    ("cast", {"version": 1, "cast": [False]}),
])
def test_invalid_backup_never_promoted(tmp_path, name, bad):
    store = ProjectStore.create(tmp_path, "Example")
    path = store.path / f"{name}.json"
    backup = path.with_suffix(".json.bak")
    path.write_bytes(b"{")
    backup.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ProjectError):
        if name == "project":
            store.load()
        elif name == "cast":
            read_sheet(store)
        else:
            TerminologyManager(store).glossary_entries()
    assert path.read_bytes() == b"{"
    assert json.loads(backup.read_bytes()) == bad


def test_failed_backup_write_keeps_both_versions(tmp_path, monkeypatch):
    store = ProjectStore.create(tmp_path, "Example")
    path = store.manifest_path
    backup = path.with_suffix(".json.bak")
    old = path.read_bytes()
    store.update({"season": "2"})
    current = path.read_bytes()
    replace = os.replace

    def partial_copy(src, dst):
        dst.write_bytes(b"{")
        raise OSError("cannot publish backup")

    def interrupt(src, dst):
        if dst == backup:
            raise OSError("cannot publish backup")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", interrupt)
    monkeypatch.setattr(shutil, "copy2", partial_copy)
    with pytest.raises(OSError, match="publish backup"):
        store.update({"season": "3"})
    assert path.read_bytes() == current and backup.read_bytes() == old
    assert not list(store.path.glob("*.tmp"))


@pytest.mark.parametrize("glossary", [False, True])
def test_disjoint_patches_survive_overlapping_reads(tmp_path, monkeypatch, glossary):
    first = ProjectStore.create(tmp_path, "Example")
    second = ProjectStore.open(first.path)
    read, done = Event(), Event()
    if glossary:
        left, right = TerminologyManager(first), TerminologyManager(second)
        row = left.upsert_glossary({"source_term": "a", "target_term": "x"})
        owner, method = left, "glossary_entries"
    else:
        owner, method = first, "load"
    original = getattr(owner, method)

    def overlap(*args, **kwargs):
        value = original(*args, **kwargs)
        if not read.is_set():
            read.set()
            done.wait(0.25)  # A protected writer must wait for the first to commit.
        return value

    def concurrent_edit():
        assert read.wait(5)
        if glossary:
            right.upsert_glossary({"source_term": "b", "target_term": "y"})
        else:
            second.update({"season": "2"})
        done.set()

    monkeypatch.setattr(owner, method, overlap)
    with ThreadPoolExecutor(1) as pool:
        other = pool.submit(concurrent_edit)
        if glossary:
            left.set_glossary_status(row.id, "approved")
        else:
            first.update({"notes": "first"})
        other.result(timeout=10)
    if glossary:
        assert {e.source_term: e.status for e in right.glossary_entries()} == {"a": "approved", "b": "proposed"}
    else:
        assert (second.load().notes, second.load().season) == ("first", "2")


def test_comparison_default_retains_only_compatible_model(tmp_path):
    store = ProjectStore.create(tmp_path, "Example", defaults=ProjectDefaults(
        provider="local:ollama", model="local-model", quality="refined", bilingual=True))
    with closing(sqlite3.connect(store.benchmarks_path)) as db:
        db.executemany("INSERT INTO comparison_results(comparison_id,route,status) VALUES('test',?,'completed')",
                       [("ollama",), ("openrouter",)])
        db.commit()
    app = create_app(session_token="test", config_loader=core.default_config, job_db_path=tmp_path / "jobs.sqlite3")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        for route, model in (("ollama", "local-model"), ("openrouter", None)):
            response = client.post("/api/projects/comparisons/rate", json={
                "project_path": str(store.path), "comparison_id": "test", "route": route,
                "rating": 5, "set_project_default": True,
            })
            assert response.status_code == 200
            defaults = store.load().defaults
            assert defaults.provider == route and defaults.quality == "refined" and defaults.bilingual
            assert defaults.model == model


@pytest.mark.slow
def test_cross_process_patch_or_busy_then_release(tmp_path, monkeypatch):
    store = ProjectStore.create(tmp_path, "Example")
    child = [sys.executable, "-B", "-c", """
import os, sys
from pathlib import Path
from nyx_ai_translator.projects import ProjectError, ProjectStore
s = ProjectStore.open(Path(sys.argv[1]))
if sys.argv[2] == "exit":
    with s.edit_lock():
        os._exit(0)
try:
    s.update({"season": "2"})
except ProjectError as exc:
    if "busy" not in str(exc):
        raise
    sys.exit(3)
""", str(store.path)]
    results = []
    load = store.load

    def overlap():
        manifest = load()
        if not results:
            results.append(subprocess.run([*child, "edit"], timeout=15).returncode)
        return manifest

    monkeypatch.setattr(store, "load", overlap)
    store.update({"notes": "parent"})
    assert results == [3]  # Contention must be explicit, never a successful lost edit.
    assert load().notes == "parent"
    subprocess.run([*child, "exit"], timeout=15, check=True)
    store.update({"season": "3"})
    assert load().season == "3"
    assert not (store.path / ".nyx.lock").exists()


def test_cast_repair_and_approval_only_for_existing_cast(tmp_path):
    store = ProjectStore.create(tmp_path, "Example")
    for name in ("A", "B"):
        value = [{"name": name, "gender": "male"}]
        token = review_sheet(store, value)["approval"]
        review_sheet(store, value, approval=token)
    path = store.path / "cast.json"
    path.write_bytes(b"{")
    preview = review_sheet(store, value)
    assert path.read_bytes() == b"{"
    assert read_sheet(store)["cast"][0]["name"] == "A"
    assert path.read_bytes() == path.with_suffix(".json.bak").read_bytes()

    review_sheet(store, value, approval=preview["approval"])
    with pytest.raises(ProjectError, match="Preview again"):
        review_sheet(store, value, approval=preview["approval"])
    path.unlink()  # Optional cast was removed. Do not send a historical cast instead.
    assert not read_sheet(store)["cast"]


def test_agent_project_check_covers_cast_backup(tmp_path, monkeypatch):
    from pathlib import Path
    from nyx_ai_translator.agent.security import AgentPathNotAllowedError, AgentPathPolicy

    root = tmp_path / "projects"
    root.mkdir()
    policy = AgentPathPolicy.from_roots([root])
    resolve = Path.resolve

    def redirected(self, *args, **kwargs):
        if self.name == "cast.json.bak":
            return tmp_path / "outside"
        return resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", redirected)
    with pytest.raises(AgentPathNotAllowedError):
        policy.check_project(root / "Example.nyx-project")
