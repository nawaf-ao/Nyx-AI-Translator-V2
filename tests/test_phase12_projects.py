from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.projects import (
    PROJECT_SCHEMA_VERSION,
    ProjectDefaults,
    ProjectError,
    ProjectStore,
)


def test_project_create_open_and_expected_layout(tmp_path: Path) -> None:
    store = ProjectStore.create(
        tmp_path,
        "One Piece",
        season="East Blue",
        defaults=ProjectDefaults(target_languages=("ar", "fr"), translation_style="anime"),
    )
    assert store.path.name == "One Piece.nyx-project"
    assert ProjectStore.open(store.path).load().season == "East Blue"
    assert store.load().defaults.target_languages == ("ar", "fr")
    assert {
        "project.json", "glossary.json", "translation-memory.sqlite3",
        "project-history.sqlite3", "benchmarks.sqlite3", "exports", "reports",
    } <= {item.name for item in store.path.iterdir()}
    assert store.doctor()["status"] == "ok"


@pytest.mark.parametrize(
    "name",
    ["", ".", "..", "../escape", r"..\escape", "bad:name", "bad\x00name", "trail. "],
)
def test_project_rejects_hostile_names(tmp_path: Path, name: str) -> None:
    with pytest.raises(ProjectError):
        ProjectStore.create(tmp_path, name)


def test_project_rejects_future_schema_and_recovers_backup(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "One Piece")
    accepted = store.load()
    store.update({"notes": "backup seed"})
    payload = accepted.as_dict()
    payload["schema_version"] = PROJECT_SCHEMA_VERSION + 1
    store.manifest_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ProjectError, match="newer"):
        store.load()

    # A malformed primary is recoverable from the last accepted backup.
    store.manifest_path.write_text("{broken", encoding="utf-8")
    recovered = store.load()
    assert recovered.name == "One Piece"
    assert json.loads(store.manifest_path.read_text(encoding="utf-8"))["name"] == "One Piece"


def test_project_never_persists_credentials(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "One Piece")
    with pytest.raises(ProjectError, match="credentials"):
        store.update({"notes": "safe", "api_key": "secret"})
    with pytest.raises(ProjectError, match="credentials"):
        store.update({"defaults": {"provider": "openrouter", "token": "secret"}})
    assert "secret" not in store.manifest_path.read_text(encoding="utf-8")


def test_project_binding_precedence_is_explicit_then_project(tmp_path: Path) -> None:
    store = ProjectStore.create(
        tmp_path,
        "One Piece",
        defaults=ProjectDefaults(provider="free:auto", quality="refined", target_languages=("ja",)),
    )
    bound = store.bind_job_payload({"input_path": "episode.srt", "quality": "fast"})
    assert bound["quality"] == "fast"
    assert bound["provider"] == "free:auto"
    assert bound["target_languages"] == ("ja",)
    assert bound["glossary"] == str(store.glossary_path)
    assert bound["translation_memory"] == str(store.memory_path)
    assert bound["project_path"] == str(store.path)


def test_project_lifecycle_preserves_external_media(tmp_path: Path) -> None:
    media = tmp_path / "episode.srt"
    media.write_text("1\n00:00:00,000 --> 00:00:01,000\nHi\n", encoding="utf-8")
    store = ProjectStore.create(tmp_path, "One Piece")
    duplicate = store.duplicate(tmp_path, "One Piece Copy")
    assert duplicate.load().project_id != store.load().project_id
    assert store.archive().status == "archived"
    assert store.archive(False).status == "active"
    assert store.mark_deleted().status == "deleted"
    assert media.is_file()

    relocated_parent = tmp_path / "relocated"
    relocated = duplicate.relocate(relocated_parent)
    assert relocated.load().name == "One Piece Copy"
    assert media.is_file()


def test_project_concurrent_writes_remain_valid(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "One Piece")
    failures: list[Exception] = []

    def edit(index: int) -> None:
        try:
            current = store.load()
            store.save(replace(current, notes=f"writer {index}"))
        except Exception as exc:  # pragma: no cover - asserted below
            failures.append(exc)

    threads = [threading.Thread(target=edit, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not failures
    assert store.load().notes.startswith("writer ")
    assert not list(store.path.glob("*.tmp"))


def test_project_history_records_fingerprint_without_file_contents(tmp_path: Path) -> None:
    source = tmp_path / "episode.srt"
    source.write_text("private movie dialogue", encoding="utf-8")
    store = ProjectStore.create(tmp_path, "One Piece")
    store.record_job(
        job_id="job-1",
        input_path=source,
        provider="free:auto",
        model=None,
        state="completed",
        output_path=tmp_path / "episode.ar.srt",
        qa={"status": "pass"},
        usage={"request_count": 1},
    )
    rows = store.jobs()
    assert rows[0]["source_fingerprint"] == ProjectStore.source_fingerprint(source)
    assert rows[0]["usage"]["request_count"] == 1
    assert b"private movie dialogue" not in store.history_path.read_bytes()


def test_project_gui_lifecycle_and_job_binding(tmp_path: Path) -> None:
    config = core.default_config()

    def load() -> dict:
        return config

    def save(value: dict) -> None:
        config.clear()
        config.update(value)

    source = tmp_path / "episode.srt"
    source.write_text("1\n00:00:00,000 --> 00:00:01,000\nHi\n", encoding="utf-8")
    app = create_app(
        session_token="phase12",
        config_loader=load,
        config_saver=save,
        job_db_path=tmp_path / "gui.sqlite3",
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/").status_code == 200
        created = client.post(
            "/api/projects",
            json={
                "parent_path": str(tmp_path),
                "name": "One Piece",
                "season": "1",
                "defaults": {
                    "provider": "free:auto",
                    "quality": "refined",
                    "target_languages": ["ar"],
                },
            },
        )
        assert created.status_code == 200
        project_path = created.json()["path"]
        assert client.get("/api/projects").json()["projects"][0]["name"] == "One Piece"
        job = client.post(
            "/api/jobs",
            json={
                "project_path": project_path,
                "input_path": str(source),
                "estimate_only": True,
                "estimate_cost": True,
                "quality": "fast",
            },
        )
        assert job.status_code == 200
        record = app.state.nyx_runtime.jobs.get(job.json()["id"])
        assert record is not None
        assert record.spec.quality == "fast"
        assert record.spec.provider == "free:auto"
        assert record.spec.glossary == str(Path(project_path) / "glossary.json")
        doctor = client.get("/api/projects/doctor", params={"path": project_path})
        assert doctor.json()["status"] == "ok"
        archived = client.post(
            "/api/projects/lifecycle",
            json={"path": project_path, "action": "archive"},
        )
        archived_payload = archived.json()
        assert archived_payload.get("status") == "archived", archived_payload


def test_project_open_waits_for_active_edit_lock(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "Concurrent Project")
    entered = threading.Event()
    release = threading.Event()
    failures: list[Exception] = []

    def active_edit() -> None:
        try:
            with store.edit_lock():
                entered.set()
                assert release.wait(timeout=5)
        except Exception as exc:  # pragma: no cover - asserted below
            failures.append(exc)

    worker = threading.Thread(target=active_edit)
    worker.start()
    assert entered.wait(timeout=5)

    opened: list[ProjectStore] = []

    def reopen() -> None:
        try:
            opened.append(ProjectStore.open(store.path))
        except Exception as exc:  # pragma: no cover - asserted below
            failures.append(exc)

    opener = threading.Thread(target=reopen)
    opener.start()
    assert opener.is_alive()
    release.set()
    worker.join(timeout=5)
    opener.join(timeout=5)
    assert failures == []
    assert len(opened) == 1
    assert opened[0].load().name == "Concurrent Project"


def test_project_gui_lifecycle_uses_accessible_in_page_dialog() -> None:
    root = Path(__file__).parents[1]
    html = (root / "nyx_ai_translator/gui/static/index.html").read_text(encoding="utf-8")
    script = (root / "nyx_ai_translator/gui/static/nyx.js").read_text(encoding="utf-8")

    assert 'id="projectLifecycleDialog"' in html
    assert 'aria-labelledby="projectLifecycleDialogTitle"' in html
    assert 'id="projectLifecycleDialogInput"' in html
    assert 'id="consistencyActionDialog"' in html
    assert 'id="consistencyActionDialogInput"' in html
    assert "dialog.showModal()" in script
    assert "pendingProjectLifecycleAction" in script
    assert "pendingConsistencyAction" in script
    assert "window.prompt" not in script
    lifecycle_script = script[
        script.index("function openProjectLifecycleDialog"):
        script.index("function terminologySourceKey")
    ]
    assert "window.prompt" not in lifecycle_script
    assert "window.confirm" not in lifecycle_script


def test_non_project_gui_spec_remains_backward_compatible(tmp_path: Path) -> None:
    source = tmp_path / "episode.srt"
    source.write_text("1\n00:00:00,000 --> 00:00:01,000\nHi\n", encoding="utf-8")
    payload = {"input_path": str(source), "provider": "free:auto"}
    spec = GuiJobSpec.from_mapping(payload)
    assert spec.project_path is None
    assert spec.as_dict()["project_path"] is None


def test_stale_lock_recovery_and_sanitized_diagnostics(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "One Piece")
    lock = store.path / ".nyx.lock"
    lock.write_text(json.dumps({"pid": 999999, "time": time.time() - 1000}), encoding="utf-8")
    reopened = ProjectStore.open(store.path)
    assert not lock.exists()
    destination = tmp_path / "diagnostics.json"
    reopened.export_diagnostics(destination)
    payload = json.loads(destination.read_text(encoding="utf-8-sig"))
    assert payload["privacy"] == {
        "credentials_included": False,
        "subtitle_text_included": False,
        "media_paths_included": False,
    }
    encoded = destination.read_text(encoding="utf-8-sig").casefold()
    assert "api_key" not in encoded
    assert str(tmp_path).casefold() not in encoded
