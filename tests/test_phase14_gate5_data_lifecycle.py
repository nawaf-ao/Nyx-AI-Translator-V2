from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator import data_lifecycle
from phase31b_support import managed_cache
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
from nyx_ai_translator.gui.jobs import (
    GUI_DB_SCHEMA_VERSION,
    MAX_HISTORY_PAGE_SIZE,
    GuiJobService,
    JobRecord,
)


def _patch_config_path(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    monkeypatch.setattr(core, "config_path", lambda: path)


def _source(tmp_path: Path) -> Path:
    path = tmp_path / "gate5.en.srt"
    path.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nHello\n",
        encoding="utf-8",
    )
    return path


def _spec(source: Path, *, provider: str = "free") -> GuiJobSpec:
    return GuiJobSpec(
        input_path=str(source),
        provider=provider,
        target_languages=("ar",),
    )


def test_default_and_legacy_configuration_migrate_atomically(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "config.json"
    legacy = {
        "general": {"default_target_language": "fr"},
        "providers": {"free": {"enabled": True}},
    }
    path.write_text(json.dumps(legacy), encoding="utf-8")
    _patch_config_path(monkeypatch, path)

    cfg = core.load_config()

    assert core.default_config()["schema_version"] == core.CONFIG_SCHEMA_VERSION == 2
    assert cfg["schema_version"] == 2
    assert cfg["general"]["default_target_language"] == "fr"
    assert json.loads(path.read_text(encoding="utf-8"))["schema_version"] == 2
    assert json.loads(core.config_backup_path(path).read_text(encoding="utf-8")) == legacy


def test_legacy_default_credit_is_resolved_in_memory_but_custom_credit_is_preserved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "config.json"
    saved = core.default_config()
    saved["general"]["translator_note_text"] = "Translated by Nyx-AI-Translator"
    path.write_text(json.dumps(saved), encoding="utf-8")
    _patch_config_path(monkeypatch, path)

    migrated = core.load_config()

    assert migrated["general"]["translator_note_text"] == core.DEFAULT_TRANSLATOR_NOTE
    assert json.loads(path.read_text(encoding="utf-8"))["general"][
        "translator_note_text"
    ] == "Translated by Nyx-AI-Translator"

    custom = core.default_config()
    custom["general"]["translator_note_text"] = "My studio credit"
    core.save_config(custom)
    assert core.load_config()["general"]["translator_note_text"] == "My studio credit"


def test_configuration_save_keeps_last_valid_backup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "config.json"
    _patch_config_path(monkeypatch, path)
    first = core.default_config()
    first["general"]["default_target_language"] = "es"
    core.save_config(first)
    second = copy.deepcopy(first)
    second["general"]["default_target_language"] = "ja"
    core.save_config(second)

    assert json.loads(path.read_text(encoding="utf-8"))["general"][
        "default_target_language"
    ] == "ja"
    assert json.loads(core.config_backup_path(path).read_text(encoding="utf-8"))[
        "general"
    ]["default_target_language"] == "es"
    assert not list(tmp_path.glob("*.tmp"))


def test_corrupt_configuration_recovers_from_backup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "config.json"
    backup = core.config_backup_path(path)
    path.write_text("{broken", encoding="utf-8")
    recovered = core.default_config()
    recovered["general"]["default_target_language"] = "de"
    backup.write_text(json.dumps(recovered), encoding="utf-8")
    _patch_config_path(monkeypatch, path)

    with pytest.warns(RuntimeWarning, match="recovered invalid configuration"):
        cfg = core.load_config()

    assert cfg["_runtime"]["config_status"] == "recovered-from-backup"
    assert cfg["general"]["default_target_language"] == "de"
    assert json.loads(path.read_text(encoding="utf-8"))["schema_version"] == 2
    assert json.loads(backup.read_text(encoding="utf-8"))["general"][
        "default_target_language"
    ] == "de"


def test_future_configuration_is_refused_without_overwrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "config.json"
    future = {"schema_version": 999, "general": {"default_target_language": "xx"}}
    original = json.dumps(future)
    path.write_text(original, encoding="utf-8")
    _patch_config_path(monkeypatch, path)

    with pytest.warns(RuntimeWarning, match="refused newer configuration"):
        cfg = core.load_config()

    assert cfg["_runtime"]["config_status"] == "future-version-refused"
    assert cfg["general"]["default_target_language"] == "ar"
    assert path.read_text(encoding="utf-8") == original
    assert not core.config_backup_path(path).exists()


def test_transferable_settings_are_secret_free_and_keep_current_credentials() -> None:
    cfg = core.default_config()
    provider = cfg["providers"]["openrouter"]
    provider.update(
        enabled=True,
        api_key="gate5-never-export",
        credential_mode="plaintext",
        credential_ref="private-vault-reference",
        model="openai/test",
    )

    exported = core.export_transferable_settings(cfg)
    encoded = json.dumps(exported, ensure_ascii=False)

    assert exported["kind"] == "nyx-transferable-settings"
    assert "gate5-never-export" not in encoded
    assert "private-vault-reference" not in encoded
    assert "api_key" not in encoded
    assert "credential_ref" not in encoded
    exported["general"]["default_target_language"] = "it"
    imported = core.import_transferable_settings(exported, cfg)
    assert imported["general"]["default_target_language"] == "it"
    assert imported["providers"]["openrouter"]["api_key"] == "gate5-never-export"
    assert imported["providers"]["openrouter"]["credential_ref"] == (
        "private-vault-reference"
    )

    exported["schema_version"] = 999
    with pytest.raises(core.FutureConfigVersionError):
        core.import_transferable_settings(exported, cfg)


def test_inventory_is_content_free_and_protects_user_owned_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_root = tmp_path / "config"
    components = tmp_path / "components"
    project = tmp_path / "One-Piece-private-project"
    glossary = tmp_path / "secret-glossary.json"
    memory = tmp_path / "private-memory.sqlite3"
    project.mkdir()
    (project / "episode.txt").write_text("PRIVATE-SUBTITLE-CONTENT", encoding="utf-8")
    glossary.write_text("PRIVATE-GLOSSARY-CONTENT", encoding="utf-8")
    memory.write_text("PRIVATE-MEMORY-CONTENT", encoding="utf-8")
    (components / "cache").mkdir(parents=True)
    (components / "cache" / "derived.bin").write_bytes(b"x" * 32)
    cfg = core.default_config()
    cfg["ocr"]["components_dir"] = str(components)
    cfg["projects"]["recent"] = [str(project)]
    cfg["general"]["glossary"] = str(glossary)
    cfg["general"]["translation_memory"] = str(memory)
    monkeypatch.setattr(
        data_lifecycle,
        "default_log_directory",
        lambda root: root / "logs",
    )

    result = data_lifecycle.inventory(config_root, cfg)
    encoded = json.dumps(result)
    entries = {item["id"]: item for item in result["entries"]}

    assert result["content_inspected"] is False
    assert "PRIVATE-SUBTITLE-CONTENT" not in encoded
    assert "PRIVATE-GLOSSARY-CONTENT" not in encoded
    assert "PRIVATE-MEMORY-CONTENT" not in encoded
    assert entries["projects"]["protected_user_data"] is True
    assert entries["glossaries"]["cleanup_allowed"] is False
    assert entries["translation-memory"]["cleanup_allowed"] is False
    assert entries["ocr-cache"]["size_bytes"] is None
    assert entries["ocr-cache"]["cleanup_allowed"] is False
    assert entries["ocr-downloads"]["cleanup_allowed"] is False


def test_cleanup_requires_confirmation_and_never_accepts_protected_categories(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "config"
    components = tmp_path / "components"
    cache = components / "cache"
    cache.mkdir(parents=True)
    disposable = managed_cache(components)
    before = disposable.read_bytes()
    user_output = tmp_path / "translated.ar.ass"
    user_output.write_text("USER OUTPUT", encoding="utf-8")
    monkeypatch.setattr(
        data_lifecycle,
        "default_log_directory",
        lambda path: path / "logs",
    )

    with pytest.raises(ValueError, match="explicit confirmation"):
        data_lifecycle.cleanup(
            "ocr-cache",
            confirmed=False,
            config_root=root,
            components_root=components,
        )
    with pytest.raises(ValueError, match="cannot be removed"):
        data_lifecycle.cleanup(
            "projects",
            confirmed=True,
            config_root=root,
            components_root=components,
        )
    with pytest.raises(ValueError, match="OCR cleanup is unavailable"):
        data_lifecycle.cleanup(
            "ocr-cache", confirmed=True, config_root=root, components_root=components,
        )
    assert disposable.read_bytes() == before
    monkeypatch.setattr(data_lifecycle, "default_component_dir", lambda: components)
    result = data_lifecycle.cleanup(
        "ocr-cache",
        confirmed=True,
        config_root=root,
        components_root=components,
    )
    assert result["removed_files"] == 2
    assert cache.is_dir() and not disposable.exists()
    assert user_output.read_text(encoding="utf-8") == "USER OUTPUT"


def test_job_database_migrates_and_history_is_filterable_archiveable_and_paged(
    tmp_path: Path,
) -> None:
    db = tmp_path / "jobs.sqlite3"
    service = GuiJobService(core.default_config, db_path=db)
    source = _source(tmp_path)
    try:
        completed = JobRecord(
            "completed-free",
            _spec(source),
            state=JobState.COMPLETED,
            message="One Piece completed",
        )
        failed = JobRecord(
            "failed-openrouter",
            _spec(source, provider="openrouter"),
            state=JobState.FAILED,
            message="Provider failed",
        )
        active = JobRecord(
            "active-free",
            _spec(source),
            state=JobState.TRANSLATING,
            message="Translating",
        )
        for record in (completed, failed, active):
            service._jobs[record.id] = record
            service._persist(record)

        assert service.schema_version == GUI_DB_SCHEMA_VERSION == 5
        assert "archived" in {
            row[1] for row in service._db.execute("PRAGMA table_info(gui_jobs)")
        }
        page = service.history_page(page=1, page_size=2, archived=False)
        assert page["total"] == 3 and len(page["jobs"]) == 2 and page["pages"] == 2
        assert service.history_page(state="failed")["jobs"][0]["id"] == failed.id
        assert service.history_page(provider="openrouter")["jobs"][0]["id"] == (
            failed.id
        )
        assert service.history_page(query="one piece")["jobs"][0]["id"] == (
            completed.id
        )
        service.archive(completed.id)
        assert service.history_page(archived=True)["jobs"][0]["id"] == completed.id
        assert service.history_page(archived=False)["total"] == 2
        service.archive(completed.id, False)
        assert service.history_page(archived=False)["total"] == 3
        with pytest.raises(ValueError, match="only terminal"):
            service.archive(active.id)
    finally:
        service.shutdown()


def test_large_history_is_bounded_without_removing_active_jobs(tmp_path: Path) -> None:
    service = GuiJobService(core.default_config, db_path=tmp_path / "large.sqlite3")
    source = _source(tmp_path)
    try:
        active = JobRecord(
            "active",
            _spec(source),
            state=JobState.TRANSLATING,
        )
        service._jobs[active.id] = active
        service._persist(active)
        for index in range(105):
            record = JobRecord(
                f"done-{index:03}",
                _spec(source),
                state=JobState.COMPLETED,
                created_at=float(index + 1),
                updated_at=float(index + 1),
            )
            service._jobs[record.id] = record
            service._persist(record)

        assert service.enforce_history_limit(max_terminal_jobs=100) == 5
        assert service.get("active") is not None
        assert service.history_page(page_size=1000)["page_size"] == (
            MAX_HISTORY_PAGE_SIZE
        )
        terminal_count = service._db.execute(
            "SELECT COUNT(*) FROM gui_jobs WHERE state='completed'"
        ).fetchone()[0]
        assert terminal_count == 100
        assert service.get("done-000") is None
        assert service.get("done-104") is not None
    finally:
        service.shutdown()


class _ConfigStore:
    def __init__(self, root: Path) -> None:
        self.value = core.default_config()
        self.value["ocr"]["components_dir"] = str(root / "components")
        self.value["providers"]["openrouter"].update(
            enabled=True,
            api_key="GUI-GATE5-SECRET",
            credential_mode="plaintext",
        )

    def load(self) -> dict:
        return copy.deepcopy(self.value)

    def save(self, value: dict) -> None:
        self.value = copy.deepcopy(value)


def test_gui_data_center_and_settings_transfer_enforce_session_and_confirmation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "config"
    root.mkdir()
    store = _ConfigStore(root)
    monkeypatch.setattr(data_lifecycle, "default_component_dir", lambda: root / "components")
    cache = Path(store.value["ocr"]["components_dir"]) / "cache"
    cache.mkdir(parents=True)
    disposable = managed_cache(cache.parent)
    monkeypatch.setattr(core, "config_dir", lambda: root)
    monkeypatch.setattr(
        data_lifecycle,
        "default_log_directory",
        lambda path: path / "logs",
    )
    app = create_app(
        session_token="gate5-session",
        config_loader=store.load,
        config_saver=store.save,
        job_db_path=root / "jobs.sqlite3",
    )
    export_path = tmp_path / "portable.json"
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/data/inventory").status_code == 403
        client.get("/")
        inventory = client.get("/api/data/inventory")
        unconfirmed = client.post(
            "/api/data/cleanup",
            json={"category": "ocr-cache"},
        )
        protected = client.post(
            "/api/data/cleanup",
            json={"category": "projects", "confirmed": True},
        )
        cleaned = client.post(
            "/api/data/cleanup",
            json={"category": "ocr-cache", "confirmed": True},
        )
        exported = client.post(
            "/api/settings/export",
            json={"path": str(export_path)},
        )
        portable = json.loads(export_path.read_text(encoding="utf-8"))
        portable["general"]["default_target_language"] = "pt"
        export_path.write_text(json.dumps(portable), encoding="utf-8")
        import_unconfirmed = client.post(
            "/api/settings/import",
            json={"path": str(export_path)},
        )
        imported = client.post(
            "/api/settings/import",
            json={"path": str(export_path), "confirmed": True},
        )
        job_cleanup_unconfirmed = client.post(
            "/api/jobs/cleanup",
            json={"max_age_days": 90},
        )

    assert inventory.status_code == 200
    assert inventory.json()["content_inspected"] is False
    assert "GUI-GATE5-SECRET" not in inventory.text
    assert unconfirmed.status_code == protected.status_code == 400
    assert cleaned.status_code == 200 and not disposable.exists()
    assert exported.status_code == 200
    assert "GUI-GATE5-SECRET" not in export_path.read_text(encoding="utf-8")
    assert import_unconfirmed.status_code == job_cleanup_unconfirmed.status_code == 400
    assert imported.status_code == 200
    assert store.value["general"]["default_target_language"] == "pt"
    assert store.value["providers"]["openrouter"]["api_key"] == "GUI-GATE5-SECRET"


def test_gui_shell_exposes_history_and_storage_controls_with_confirmations() -> None:
    root = Path(__file__).parents[1]
    html = (
        root / "nyx_ai_translator" / "gui" / "static" / "index.html"
    ).read_text(encoding="utf-8")
    js = (
        root / "nyx_ai_translator" / "gui" / "static" / "nyx.js"
    ).read_text(encoding="utf-8")

    for identifier in (
        "jobSearch",
        "jobStateFilter",
        "jobArchiveFilter",
        "jobsPrevious",
        "jobsNext",
        "settingsExportPath",
        "settingsImportPath",
        "dataInventory",
    ):
        assert f'id="{identifier}"' in html
    assert 'jsonRequest("/api/data/cleanup"' in js
    assert 'jsonRequest("/api/settings/import"' in js
    assert 'jsonRequest("/api/jobs/' in js and "/archive" in js
    assert "window.confirm" in js
    assert 'error.status === 404 && error.code === "job-not-found"' in js
    assert 'error.message === "job not found"' not in js
    assert '$("#errorSummary").hidden = true' in js


def test_windows_uninstall_preserves_user_data_unless_explicitly_removed() -> None:
    script = (
        Path(__file__).parents[1] / "uninstall-windows-full.ps1"
    ).read_text(encoding="utf-8")
    assert "[switch]$RemoveUserData" in script
    assert "if ($RemoveUserData)" in script
    assert "Remove-Item -LiteralPath $UserData" not in script
    assert "Remove-Item -LiteralPath $ComponentData" not in script
    assert "Retained settings and GUI/agent job history" in script
