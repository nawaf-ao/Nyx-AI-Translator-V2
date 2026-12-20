from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.pipeline.context import load_glossary
from nyx_ai_translator.projects import ProjectError, ProjectStore, TerminologyManager


UNICODE_ROWS = [
    {
        "source_term": "Straw Hat, Captain",
        "target_term": "قبعة القش، القبطان",
        "source_language": "en",
        "target_language": "ar",
        "status": "approved",
        "category": "title",
        "notes": 'Quotes: "Luffy"\nMultiline note',
    },
    {
        "source_term": "ゾロ",
        "target_term": "Zoro ⚔️",
        "source_language": "ja",
        "target_language": "en",
        "status": "proposed",
        "category": "character",
        "notes": "Combining: e\u0301",
    },
]


def manager(tmp_path: Path) -> TerminologyManager:
    return TerminologyManager(ProjectStore.create(tmp_path, "One Piece"))


def test_approved_project_glossary_is_pipeline_compatible(tmp_path: Path) -> None:
    tm = manager(tmp_path)
    approved = tm.upsert_glossary(UNICODE_ROWS[0])
    proposed = tm.upsert_glossary(UNICODE_ROWS[1])
    assert approved.status == "approved"
    assert proposed.status == "proposed"
    assert load_glossary(tm.store.glossary_path) == {
        "Straw Hat, Captain": "قبعة القش، القبطان",
    }
    tm.set_glossary_status(proposed.id, "rejected")
    assert "ゾロ" not in load_glossary(tm.store.glossary_path)


@pytest.mark.parametrize("suffix", [".csv", ".json", ".tmx"])
def test_glossary_unicode_round_trip(tmp_path: Path, suffix: str) -> None:
    source = manager(tmp_path / "source")
    for row in UNICODE_ROWS:
        source.upsert_glossary(row)
    exported = source.export(tmp_path / f"glossary{suffix}", "glossary")
    target = manager(tmp_path / f"target-{suffix[1:]}")
    preview = target.preview_import(exported, "glossary")
    assert preview["ready"], preview["errors"]
    result = target.apply_import(preview)
    assert result["added"] == 2
    rows = target.glossary_entries()
    assert rows[0].target_term == "قبعة القش، القبطان"
    assert rows[1].notes == "Combining: e\u0301"


@pytest.mark.parametrize("suffix", [".csv", ".json", ".tmx"])
def test_memory_unicode_round_trip(tmp_path: Path, suffix: str) -> None:
    source = manager(tmp_path / "source")
    source.upsert_memory({
        "source_text": "I’m Luffy, captain.",
        "target_text": "أنا لوفي، القبطان.\n⚓",
        "source_language": "en", "target_language": "ar",
        "status": "approved", "notes": 'Keep "Luffy".',
    })
    exported = source.export(tmp_path / f"memory{suffix}", "memory")
    target = manager(tmp_path / f"target-{suffix[1:]}")
    preview = target.preview_import(exported, "memory")
    assert preview["ready"], preview["errors"]
    assert target.apply_import(preview)["added"] == 1
    row = target.memory_entries()[0]
    assert row["target_text"] == "أنا لوفي، القبطان.\n⚓"


def test_malformed_import_does_not_modify_project(tmp_path: Path) -> None:
    tm = manager(tmp_path)
    tm.upsert_glossary(UNICODE_ROWS[0])
    before = tm.store.glossary_path.read_bytes()
    malformed = tmp_path / "bad.json"
    malformed.write_text('{"entries":[{"source_term":""}]}', encoding="utf-8")
    preview = tm.preview_import(malformed, "glossary")
    assert not preview["ready"]
    with pytest.raises(ProjectError, match="errors"):
        tm.apply_import(preview)
    assert tm.store.glossary_path.read_bytes() == before


def test_tmx_import_rejects_xml_entities(tmp_path: Path) -> None:
    tm = manager(tmp_path)
    unsafe = tmp_path / "unsafe.tmx"
    unsafe.write_text(
        """<?xml version="1.0"?>
<!DOCTYPE tmx [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
<tmx version="1.4"><body><tu><tuv xml:lang="en"><seg>&xxe;</seg></tuv>
<tuv xml:lang="ar"><seg>safe</seg></tuv></tu></body></tmx>""",
        encoding="utf-8",
    )
    with pytest.raises(ProjectError, match="unsafe TMX"):
        tm.preview_import(unsafe, "memory")


def test_import_conflicts_are_explicit(tmp_path: Path) -> None:
    tm = manager(tmp_path)
    existing = tm.upsert_glossary(UNICODE_ROWS[0])
    replacement = tmp_path / "replacement.csv"
    with replacement.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["source_term", "target_term", "target_language", "status"])
        writer.writeheader()
        writer.writerow({
            "source_term": existing.source_term,
            "target_term": "بديل",
            "target_language": existing.target_language,
            "status": "approved",
        })
    preview = tm.preview_import(replacement, "glossary")
    assert tm.apply_import(preview, "skip")["skipped"] == 1
    assert tm.glossary_entries()[0].target_term == existing.target_term
    preview = tm.preview_import(replacement, "glossary")
    assert tm.apply_import(preview, "replace")["replaced"] == 1
    assert tm.glossary_entries()[0].target_term == "بديل"


def test_terminology_gui_api_requires_preview_before_apply(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "One Piece")
    import_file = tmp_path / "terms.json"
    import_file.write_text(json.dumps(UNICODE_ROWS, ensure_ascii=False), encoding="utf-8")
    app = create_app(
        session_token="phase12-terms",
        config_loader=core.default_config,
        job_db_path=tmp_path / "jobs.sqlite3",
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        blocked = client.post(
            "/api/projects/terminology/import-apply",
            json={"token": "missing", "conflict": "skip"},
        )
        assert blocked.status_code == 400
        preview = client.post(
            "/api/projects/terminology/import-preview",
            json={
                "project_path": str(store.path),
                "import_path": str(import_file),
                "kind": "glossary",
            },
        )
        assert preview.status_code == 200
        assert preview.json()["row_count"] == 2
        applied = client.post(
            "/api/projects/terminology/import-apply",
            json={"token": preview.json()["token"], "conflict": "skip"},
        )
        assert applied.json()["added"] == 2
        rows = client.get(
            "/api/projects/terminology",
            params={"path": str(store.path), "kind": "glossary"},
        )
        assert len(rows.json()["rows"]) == 2
