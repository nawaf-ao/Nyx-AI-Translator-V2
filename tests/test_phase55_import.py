"""Synthetic terminology transfers through the local GUI endpoints and exact memory lookup."""
from contextlib import closing
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.pipeline.memory import TranslationMemory
from nyx_ai_translator.projects import ProjectDefaults, ProjectStore, TerminologyManager


API = "/api/projects/terminology"


@pytest.fixture
def client(tmp_path):
    def unexpected(*args, **kwargs):
        pytest.fail("Import must not dispatch translation")

    app = create_app(session_token="local", config_loader=core.default_config,
                     translator=unexpected, folder_translator=unexpected,
                     job_db_path=tmp_path / "jobs.db", series_root=tmp_path / "series")
    with TestClient(app, base_url="http://127.0.0.1") as session:
        session.get("/").raise_for_status()
        yield session


def project(root, targets=("fr",), source="en"):
    return ProjectStore.create(root, "Harbour", defaults=ProjectDefaults(
        source_language=source, target_languages=targets))


def snapshot(store):
    return {p.relative_to(store.path): p.read_bytes() for p in store.path.rglob("*") if p.is_file()}


def preview(client, store, path, kind="memory"):
    before = snapshot(store)
    response = client.post(API + "/import-preview", json={
        "project_path": str(store.path), "import_path": str(path), "kind": kind})
    assert snapshot(store) == before
    return response.raise_for_status().json()


def apply(client, result, conflict="skip"):
    return client.post(API + "/import-apply", json={"token": result["token"], "conflict": conflict})


def reopen(store):
    return TerminologyManager(ProjectStore.open(store.path, preview=True))


@pytest.mark.parametrize(("suffix", "data"), [
    ("csv", "source_text,target_text,source_language,target_language\nBridge,Pont\n"),
    ("json", '[{"source_text":"Bridge","target_text":"Pont","target_language":null}]'),
])
def test_missing_language_cells_use_confirmed_project_pair(client, tmp_path, suffix, data):
    store = project(tmp_path)
    file = tmp_path / f"terms.{suffix}"
    file.write_text(data, encoding="utf-8")
    result = preview(client, store, file)
    assert result["ready"] and result["language_pairs"] == [["en", "fr"]]
    assert apply(client, result).is_success


def test_two_column_csv_snapshot_and_explicit_approval(client, tmp_path):
    store = project(tmp_path)
    file = tmp_path / "terms.csv"
    file.write_text('source_text,target_text\n"Look, there","Regarde,\nlà-bas"\n', encoding="utf-8-sig")
    result = preview(client, store, file)
    assert result["ready"] and result["project_name"] == "Harbour"
    assert result["language_pairs"] == [["en", "fr"]] and not result["other_pairs"]
    assert result["sample"][0]["status"] == "proposed"
    file.write_text("source_text,target_text,status\nUnseen,Invisible,approved\n", encoding="utf-8")
    assert apply(client, result).json()["added"] == 1
    assert apply(client, result).status_code == 400
    row, = reopen(store).memory_entries()
    assert (row["source_text"], row["target_text"], row["status"]) == ("Look, there", "Regarde,\nlà-bas", "proposed")
    with TranslationMemory(store.memory_path, read_only=True) as memory:
        assert memory.lookup("Look, there", "en", "fr", "") is None
    client.post(API, json=dict(path=str(store.path), kind="memory", action="status",
                               id=row["id"], status="approved")).raise_for_status()
    with TranslationMemory(store.memory_path, read_only=True) as memory:
        assert memory.lookup("Look, there", "en", "fr", "").target_text == "Regarde,\nlà-bas"
        for pair in [("auto", "ar"), ("en", "ar"), ("auto", "fr")]:
            assert memory.lookup("Look, there", *pair, "") is None
        assert memory.lookup("Look, there", "en", "fr", "different") is None


def test_all_pairs_include_rows_after_sample(client, tmp_path):
    store = project(tmp_path, ("French",), source="English")
    fields = [{"target_language": name} for name in ("fra", "French", "fr")] + [
        {"source_language": " ", "target_language": "\t"}] * 17 + [
        {"source_language": "Auto"}, {"source_language": "de", "target_language": "pt-br"}]
    rows = [dict(source_text=f"Road {i}", target_text=f"Rue {i}", status="approved",
                 context_hash="scene", **values) for i, values in enumerate(fields)]
    file = tmp_path / "rows.json"
    file.write_text(json.dumps({"entries": rows}), encoding="utf-8")
    result = preview(client, store, file)
    assert len(result["sample"]) == 20
    assert result["language_pairs"] == [["en", "fr"], ["auto", "fr"], ["de", "pt-BR"]]
    assert apply(client, result).json()["added"] == 22
    with TranslationMemory(store.memory_path, read_only=True) as memory:
        for i, pair in enumerate([("en", "fr")] * 20 + [("auto", "fr"), ("de", "pt-BR")]):
            assert memory.lookup(f"Road {i}", *pair, "scene").target_text == f"Rue {i}"
        assert memory.lookup("Road 20", "en", "fr", "scene") is None
        assert memory.lookup("Road 21", "de", "pt", "scene") is None


@pytest.mark.parametrize("invalid", [
    {}, {"target_language": " "}, {"target_language": "und"}, {"target_language": "auto"},
    {"target_language": "bad value"}, {"target_language": ["fr"]},
    {"source_language": "!", "target_language": "ar"}, {"target_text": "", "target_language": "ar"},
])
def test_invalid_row_blocks_entire_mixed_import(client, tmp_path, invalid):
    store = project(tmp_path, ("fr", "ar"))
    before = snapshot(store)
    file = tmp_path / "mixed.json"
    bad = {"source_text": "Hill", "target_text": "Colline", **invalid}
    file.write_text(json.dumps([dict(source_text="Island", target_text="Île", target_language="fr"), bad]),
                    encoding="utf-8")
    result = preview(client, store, file)
    assert not result["ready"] and not result["token"] and result["errors"][0]["row"] == 2
    if not invalid:
        assert "target_language" in result["errors"][0]["error"]
    assert apply(client, result).status_code == 400
    assert snapshot(store) == before


def test_tmx_project_auto_and_unrelated_defaults(client, tmp_path):
    store = project(tmp_path, ("fr", "ar"), "auto")
    file = tmp_path / "transfer.tmx"
    file.write_text('<tmx><body><tu><tuv><seg>Cove</seg></tuv><tuv xml:lang="fra"><seg>Anse</seg></tuv>'
                    '</tu></body></tmx>', encoding="utf-8")
    result = preview(client, store, file)
    assert result["language_pairs"] == [["auto", "fr"]]
    assert apply(client, result).json()["added"] == 1
    glossary = tmp_path / "terms.csv"
    glossary.write_text("source_term,target_term\nPort,Port\n", encoding="utf-8")
    result = preview(client, store, glossary, "glossary")
    assert result["sample"][0]["target_language"] == "fr"
    assert apply(client, result).json()["added"] == 1
    row = TerminologyManager(store).upsert_memory(dict(source_text="Rain", target_text="مطر"))
    assert (row["source_language"], row["target_language"]) == ("auto", "ar")


@pytest.mark.parametrize("conflict", ["skip", "replace"])
@pytest.mark.parametrize("old_pair", [("auto", "ar"), ("eng", "ara")])
def test_old_pair_warning_and_separate_addition(tmp_path, client, old_pair, conflict):
    store = project(tmp_path, ("ar",))
    old = TerminologyManager(store).upsert_memory(dict(
        source_text="The sun", target_text="الشمس", status="approved",
        source_language=old_pair[0], target_language=old_pair[1]))
    file = tmp_path / "legacy.csv"
    file.write_text("source_text,target_text\nThe sun,الشمس\n", encoding="utf-8")
    result = preview(client, store, file)
    assert result["other_pairs"] and result["language_pairs"] == [["en", "ar"]]
    assert apply(client, result, conflict).json() == {"added": 1, "skipped": 0, "replaced": 0}
    preserved, added = reopen(store).memory_entries()
    assert preserved == old
    assert (added["source_language"], added["target_language"], added["status"]) == ("en", "ar", "proposed")
    assert apply(client, preview(client, store, file), conflict).json()["skipped"] == 1
    assert reopen(store).memory_entries() == [preserved, added]


@pytest.mark.parametrize("change", ["defaults", "replacement"])
def test_stale_destination_consumes_token_without_import(client, tmp_path, change):
    store = project(tmp_path)
    file = tmp_path / "rows.csv"
    file.write_text("source_text,target_text\nFog,Brume\n", encoding="utf-8")
    result = preview(client, store, file)
    if change == "defaults":
        store.update({"defaults": {"source_language": "en", "target_languages": ["ar"]}})
    else:
        store.path.rename(tmp_path / "Old.nyx-project")
        store = project(tmp_path)
    before = snapshot(store)
    assert apply(client, result).status_code == 400
    assert apply(client, result).status_code == 400
    assert snapshot(store) == before
    assert apply(client, preview(client, store, file)).json()["added"] == 1


def test_transaction_failure_rolls_back_and_consumes_token(client, tmp_path):
    store = project(tmp_path)
    file = tmp_path / "rows.csv"
    file.write_text("source_text,target_text\nStone,Pierre\nMist,Brume\n", encoding="utf-8")
    with closing(sqlite3.connect(store.memory_path)) as db:
        db.execute("""CREATE TRIGGER stop BEFORE INSERT ON translations WHEN NEW.source_text='Mist'
                      BEGIN SELECT RAISE(ABORT, 'injected'); END""")
    result = preview(client, store, file)
    assert apply(client, result).status_code == 400
    assert reopen(store).memory_entries() == []
    with closing(sqlite3.connect(store.memory_path)) as db:
        db.execute("DROP TRIGGER stop")
    assert apply(client, result).status_code == 400
    assert apply(client, preview(client, store, file)).json()["added"] == 2
