"""Project previews and terminology reads must leave project files alone."""
import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.agent.contracts import AgentAction, AgentRequest
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.pipeline.context import load_glossary
from nyx_ai_translator.pipeline.memory import TranslationMemory
from nyx_ai_translator.projects import ProjectStore, TerminologyManager


def snapshot(store):
    return {p.relative_to(store.path): p.read_bytes() for p in store.path.rglob("*") if p.is_file()}


def transfer(tmp_path):
    pairs = [("Station", "Gare", None), ("Train", "Train", "approved"),
             ("Platform", "Quai", "rejected"), ("Ticket", "Billet", "proposed")]
    units = []
    for source, target, status in pairs:
        prop = f'<prop type="x-nyx-status">{status}</prop>' if status else ""
        units.append(f'<tu>{prop}<tuv xml:lang="en"><seg>{source}</seg></tuv>'
                     f'<tuv xml:lang="fr"><seg>{target}</seg></tuv></tu>')
    path = tmp_path / "terms.tmx"
    path.write_text('<tmx version="1.4"><body>' + "".join(units) + "</body></tmx>", encoding="utf-8")
    return path


@pytest.mark.parametrize("kind", ["memory", "glossary"])
def test_gui_preview_apply_and_user_approval(tmp_path, kind):
    store = ProjectStore.create(tmp_path / "space", "Transit")
    path = transfer(tmp_path)
    (store.path / ".nyx.lock").write_text('{"time":0}', encoding="utf-8")
    before = snapshot(store)
    app = create_app(session_token="offline", config_loader=core.default_config,
                     job_db_path=tmp_path / "jobs.db", series_root=tmp_path / "series")
    endpoint = "/api/projects/terminology"
    params = {"path": str(store.path), "kind": kind}
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        assert client.get(endpoint, params=params).json()["rows"] == []
        assert snapshot(store) == before
        preview = client.post(endpoint + "/import-preview", json={
            "project_path": str(store.path), "import_path": str(path), "kind": kind,
        }).json()
        assert snapshot(store) == before
        assert preview["ready"]
        statuses = ["proposed", "approved", "rejected", "proposed"]
        assert [row["status"] for row in preview["sample"]] == statuses
        applied = client.post(endpoint + "/import-apply", json={"token": preview["token"]})
        assert applied.json()["added"] == 4
        rows = client.get(endpoint, params=params).json()["rows"]
        assert [row["status"] for row in rows] == statuses

        def usable(source):
            if kind == "glossary":
                return source in load_glossary(store.glossary_path, source_language="en", target_language="fr")
            with TranslationMemory(store.memory_path, read_only=True) as memory:
                return memory.lookup(source, "en", "fr", "") is not None

        assert usable("Train") and not usable("Platform") and not usable("Station")
        for status in ("approved", "rejected"):
            change = dict(params, action="status", id=rows[0]["id"], status=status)
            assert client.post(endpoint, json=change).json()["result"]["status"] == status
            assert usable("Station") == (status == "approved")


@pytest.mark.parametrize("kind", ["memory", "glossary"])
def test_agent_terminology_keeps_engine_schema_and_project_files(tmp_path, kind):
    store = ProjectStore.create(tmp_path, "Transit")
    with TranslationMemory(store.memory_path) as memory:
        memory.propose("Station", "Gare", "en", "fr", "context")
    (store.path / ".nyx.lock").write_text('{"time":0}', encoding="utf-8")
    before = snapshot(store)
    service = AgentService(allowed_roots=[tmp_path], config_loader=core.default_config)
    response, code = service.execute(AgentRequest(
        action=AgentAction.PROJECT_TERMINOLOGY,
        payload={"project_path": str(store.path), "kind": kind, "query": "Station", "status": "proposed"},
    ))
    assert code == 0 and response.result["read_only"] and response.result["approval_requires_user"]
    assert snapshot(store) == before
    if kind == "memory":
        row, = response.result["rows"]
        assert row["source"] == "translation" and row["notes"] == "" and row["target_text"] == "Gare"
    else:
        assert response.result["rows"] == []


def test_direct_preview_and_skipped_import_do_not_migrate_engine_rows(tmp_path):
    store = ProjectStore.create(tmp_path / "space", "Transit")
    with TranslationMemory(store.memory_path) as memory:
        key = memory.propose("Station", "Gare", "en", "fr", "")
    before = snapshot(store)
    manager = TerminologyManager(store)
    preview = manager.preview_import(transfer(tmp_path), "memory")
    assert preview["ready"] and snapshot(store) == before
    assert manager.apply_import({**preview, "rows": preview["rows"][:1]})["skipped"] == 1
    assert snapshot(store) == before
    old = manager.set_memory_status(key, "approved")
    edited = manager.upsert_memory(dict(old, notes="Local transport"))
    assert manager.memory_entries(query="transport", status="approved") == [edited]
