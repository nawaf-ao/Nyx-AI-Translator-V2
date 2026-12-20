"""Phase 26: web endpoints for series memory, season terms and the cast draft (no provider calls)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app

SRT = """1
00:00:01,000 --> 00:00:02,000
Mara, wait for me.

2
00:00:03,000 --> 00:00:04,000
She said Mara would come to Ravenhold.

3
00:00:05,000 --> 00:00:06,000
Tom took his car to Ravenhold.

4
00:00:07,000 --> 00:00:08,000
Tom and Mara are late.
"""


def client(tmp_path: Path, ask_factory=None, token: str = "series") -> TestClient:
    app = create_app(session_token=token, job_db_path=tmp_path / "jobs.sqlite3", config_loader=core.default_config,
                     series_root=tmp_path / "series", cast_ask_factory=ask_factory)
    test_client = TestClient(app, base_url="http://127.0.0.1")
    test_client.get("/")  # sets the session cookie
    return test_client


def episode(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name
    path.write_text(SRT, encoding="utf-8")
    return path


def test_series_endpoints_require_the_session(tmp_path: Path) -> None:
    app = create_app(session_token="locked", job_db_path=tmp_path / "jobs.sqlite3", series_root=tmp_path / "series")
    with TestClient(app, base_url="http://127.0.0.1") as anonymous:
        assert anonymous.get("/api/series").status_code == 403
        assert anonymous.post("/api/cast-draft", json={"input": "x.srt"}).status_code == 403
        assert anonymous.post("/api/series/glossary", json={}).status_code == 403


def test_series_cast_import_preview_save_show_and_export_without_overwrite(tmp_path: Path) -> None:
    c = client(tmp_path)
    cast_file = tmp_path / "cast.csv"
    cast_file.write_text("name,gender,aliases,note\nMara Quinn,female,Mara,\nTom Reyes,male,,\n", encoding="utf-8")
    preview = c.post("/api/series/cast", json={"show": "Detective", "import_path": str(cast_file), "preview": True}).json()
    assert preview == {"before": 0, "incoming": 2, "new": 2, "replaced": 0}
    assert c.get("/api/series").json()["series"] == []  # preview wrote nothing
    saved = c.post("/api/series/cast", json={"show": "Detective", "import_path": str(cast_file)}).json()
    assert saved["saved"] and [row["name"] for row in saved["cast"]] == ["Mara Quinn", "Tom Reyes"]
    shown = c.get("/api/series/show", params={"show": "Detective", "source": "en", "target": "ar"}).json()
    assert shown["exists"] and len(shown["cast"]) == 2 and shown["glossary"] == {} and shown["pair"] == "en--ar"
    out = tmp_path / "export.json"
    first = c.post("/api/series/cast/export", json={"show": "Detective", "path": str(out)})
    assert first.status_code == 200 and json.loads(out.read_text(encoding="utf-8"))["cast"][0]["name"] == "Mara Quinn"
    again = c.post("/api/series/cast/export", json={"show": "Detective", "path": str(out)})
    assert again.status_code == 400 and "never overwrites" in again.json()["error"]


def test_series_glossary_terms_preview_save_export_and_legacy_assignment(tmp_path: Path) -> None:
    c = client(tmp_path)
    base = {"show": "Detective", "source": "en", "target": "ar"}
    missing_pair = c.post("/api/series/glossary", json={"show": "Detective", "terms": {"Ravenhold": "رافنهولد"}})
    assert missing_pair.status_code == 400
    preview = c.post("/api/series/glossary", json={**base, "terms": {"Ravenhold": "رافنهولد"}, "preview": True}).json()
    assert preview == {"before": 0, "after": 1, "added": 1, "changed": 0}
    assert c.post("/api/series/glossary", json={**base, "terms": {"Ravenhold": "رافنهولد"}}).json() == {"saved": True, "terms": 1}
    # Older unassigned terms are copied in without replacing a pair-specific approval.
    from nyx_ai_translator.projects import series
    folder = series.series_dir("Detective", tmp_path / "series")
    (folder / "glossary.json").write_text(json.dumps({"Ravenhold": "OLD", "Chief": "الرئيس"}, ensure_ascii=False), encoding="utf-8")
    preview = c.post("/api/series/glossary", json={**base, "assign_legacy": True, "preview": True}).json()
    assert preview["after"] == 2 and preview["changed"] == 0
    c.post("/api/series/glossary", json={**base, "assign_legacy": True})
    shown = c.get("/api/series/show", params=base).json()
    assert shown["glossary"] == {"Chief": "الرئيس", "Ravenhold": "رافنهولد"}
    out = tmp_path / "terms.json"
    assert c.post("/api/series/glossary/export", json={**base, "path": str(out)}).json()["terms"] == 2
    assert c.post("/api/series/glossary/export", json={**base, "path": str(out)}).status_code == 400


def test_series_import_and_assignment_use_same_pair(tmp_path):
    from nyx_ai_translator.projects import series
    c = client(tmp_path)
    folder = series.series_dir("Example", tmp_path / "series")
    folder.mkdir(parents=True)
    path = folder / "glossary.json"
    path.write_text(json.dumps([
        dict(source_term="Silo", target_term=term, status="approved", target_language=target)
        for term, target in [("Tour", "fr"), ("Other", "ar")]
    ]), encoding="utf-8")
    base = dict(show="Example", source="en", target="fr")
    for option in ({"assign_legacy": True}, {"import_path": str(path)}):
        assert c.post("/api/series/glossary", json={**base, **option}).status_code == 200
        assert c.get("/api/series/show", params=base).json()["glossary"] == {"Silo": "Tour"}


def test_season_terms_collects_recurring_names_locally(tmp_path: Path) -> None:
    c = client(tmp_path)
    season = tmp_path / "season"
    season.mkdir()
    episode(season, "e01.en.srt")
    episode(season, "e02.en.srt")
    result = c.post("/api/season-terms", json={"inputs": [str(season)], "min_episodes": 2}).json()
    terms = {row["source_term"]: row for row in result["terms"]}
    assert result["episodes"] == 2 and "Ravenhold" in terms and terms["Ravenhold"]["status"] == "proposed"
    assert all(row["target_term"] == "" for row in result["terms"])
    out = tmp_path / "draft.json"
    with_file = c.post("/api/season-terms", json={"inputs": [str(season)], "out": str(out)}).json()
    assert with_file["out"] == str(out) and json.loads(out.read_text(encoding="utf-8"))["entries"]
    assert c.post("/api/season-terms", json={"inputs": [str(tmp_path / "none")]}).status_code == 400


def test_cast_draft_is_local_unless_the_request_is_confirmed(tmp_path: Path) -> None:
    calls: list[tuple[str, float]] = []

    def factory(cfg, model, max_usd):
        calls.append((model, max_usd))

        def ask(messages):
            assert "Mara" in messages[1]["content"]
            return [["Mara", "yes", "female", 2], ["Tom", "yes", "male", 3], ["Ravenhold", "no", "unknown", 0]], {"cost": 0.001}
        return ask

    c = client(tmp_path, factory)
    subtitle = episode(tmp_path, "e01.en.srt")
    local = c.post("/api/cast-draft", json={"input": str(subtitle)}).json()
    assert local["local_only"] and calls == [] and local["with_gender"] == 0
    assert {row["name"] for row in local["sheet"]["cast"]} >= {"Mara", "Tom"}
    refused = c.post("/api/cast-draft", json={"input": str(subtitle), "local_only": False})
    assert refused.status_code == 400 and "Confirm" in refused.json()["error"] and calls == []
    too_much = c.post("/api/cast-draft", json={"input": str(subtitle), "local_only": False, "confirm_request": True, "max_usd": 5})
    assert too_much.status_code == 400 and calls == []
    ai = c.post("/api/cast-draft", json={"input": str(subtitle), "local_only": False, "confirm_request": True,
                                         "max_usd": 0.02, "model": "openai/gpt-6-luna"}).json()
    assert calls == [("openai/gpt-6-luna", 0.02)] and ai["cost"] == 0.001
    genders = {row["name"]: row["gender"] for row in ai["sheet"]["cast"]}
    assert genders == {"Mara": "female", "Tom": "male"}  # evidence lines 2 and 3 contain she/his


def test_cast_draft_over_the_limit_is_not_used(tmp_path: Path) -> None:
    from nyx_ai_translator.gui import series_api

    def judge_factory(cfg, model, *, cast_budget):
        assert cast_budget == 0.05
        return lambda messages: ([["Mara", "yes", "female", 2]], {"cost": 0.5})

    original = series_api._openrouter_ask
    try:
        import nyx_ai_translator.benchmark.scoring as scoring
        saved = scoring.openrouter_judge
        scoring.openrouter_judge = judge_factory
        c = client(tmp_path)
        result = c.post("/api/cast-draft", json={"input": str(episode(tmp_path, "e.srt")), "local_only": False,
                                                 "confirm_request": True, "max_usd": 0.05})
        assert result.status_code == 400 and "above your limit" in result.json()["error"]
    finally:
        scoring.openrouter_judge = saved
        series_api._openrouter_ask = original
