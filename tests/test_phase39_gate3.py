"""Offline GUI review metrics and catalog coverage."""
import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.playback.contracts import SubtitleCandidate
from nyx_ai_translator.playback.tracks import TrackDocument

STATIC = Path(__file__).parents[1] / "nyx_ai_translator/gui/static"


@pytest.mark.parametrize("fmt,raw,seconds,expected", [
    ("ass", r"{\i1}مرحبا\hA{\i0}\Nبَ", 2, (5, 7, 2)),
    ("srt", "<i>Hello</i>\nWorld!", 2, (6, 6, 2)),
    ("vtt", "<v Ann>OK</v>", 1, (2, 2, 1)),
    ("srt", "Hello", 0, (None, 5, 1)),
])
def test_metrics_follow_visible_text(fmt, raw, seconds, expected):
    from nyx_ai_translator.pipeline.readability import cue_reading, resolve_readability_profile
    reading = cue_reading(raw, fmt, seconds, resolve_readability_profile("ar"))
    assert (reading["cps"], reading["cpl"], reading["lines"]) == expected
    assert reading["limits"] == [20, 42, 2]


def test_gui_review_open_dismiss_edit_undo_and_save(tmp_path):
    source, output = tmp_path / "x.en.srt", tmp_path / "x.fr.srt"
    template = "1\n00:00:01,000 --> 00:00:02,000\n{}\n"
    source.write_text(template.format("Example."), encoding="utf8")
    long = "Exemple " * 5 + "ici."
    output.write_text(template.format(long), encoding="utf8")
    cfg = core.default_config()
    cfg["general"]["readability_profile"] = "compact"
    app = create_app(config_loader=lambda: cfg, job_db_path=tmp_path / "jobs.db")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        opened = client.post("/api/review/open", json=dict(source_path=str(source), output_path=str(output))).json()
        base = "/api/review/" + opened["review_id"]
        row = opened["data"]["rows"][0]
        uid = row["id"]
        assert row["reading"]["limits"] == [18, 36, 2]
        assert row["reading"]["issues"]
        dismissed = client.post(base + "/dismiss-warnings", json={"id": uid}).json()
        assert not dismissed["data"]["rows"][0]["reading"]["issues"]
        edits = {uid: long}
        preview = client.post(base + "/edit", json=dict(action="preview", cue_ids=[uid], edits=edits, find=long, replacement="Oui.")).json()
        applied = client.post(base + "/edit", json=dict(action="apply", edits=edits, preview_id=preview["preview_id"])).json()
        assert applied["readings"][uid]["cpl"] == 4
        undone = client.post(base + "/edit", json=dict(action="undo", edits=applied["edits"])).json()
        assert undone["readings"][uid]["cpl"] == len(long)
        saved = client.post(base + "/save", json={"edits": applied["edits"]}).json()
        assert saved["readings"][uid]["cps"] == 4
        assert "Oui." in Path(saved["path"]).read_text("utf-8-sig")
        assert long in output.read_text("utf8")
        custom = client.post("/api/review/open", json=dict(
            source_path=str(source), output_path=str(output), readability_profile="custom",
            readability_config={"characters_per_line": 50, "characters_per_second": 25})).json()
        assert custom["data"]["rows"][0]["reading"]["limits"] == [25, 50, 2]


def test_review_remeasures_only_changed_cues(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from nyx_ai_translator.reports import review_server

    source, output = tmp_path / "clip.en.srt", tmp_path / "clip.fr.srt"
    content = "1\n00:00:01,000 --> 00:00:02,000\n{}\n\n2\n00:00:03,000 --> 00:00:04,000\n{}\n"
    source.write_text(content.format("Hi", "Yes"), encoding="utf8")
    output.write_text(content.format("Salut", "Oui"), encoding="utf8")
    session = review_server.ReviewSession(source, output)
    session.gui_data()
    measure = Mock(wraps=review_server.cue_reading)
    monkeypatch.setattr(review_server, "cue_reading", measure)
    first, second = (row["id"] for row in session.rows)
    readings = session.gui_readings({first: "Bonjour", second: "Oui"})
    assert readings[first]["cpl"] == 7 and readings[second]["cpl"] == 3
    assert session.gui_readings({first: "Bonjour"}) == readings
    assert measure.call_count == 1
    assert session.gui_readings({})[first]["cpl"] == 5
    assert measure.call_count == 2


def test_successful_save_survives_optional_reading_failure(tmp_path, monkeypatch):
    from nyx_ai_translator.reports.review_server import ReviewSession

    source, output = tmp_path / "clip.en.srt", tmp_path / "clip.fr.srt"
    template = "1\n00:00:01,000 --> 00:00:02,000\n{}\n"
    source.write_text(template.format("Hi"), encoding="utf8")
    output.write_text(template.format("Salut"), encoding="utf8")
    app = create_app(config_loader=core.default_config, job_db_path=tmp_path / "jobs.db")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        opened = client.post("/api/review/open", json=dict(source_path=str(source), output_path=str(output))).json()
        uid = opened["data"]["rows"][0]["id"]

        def unavailable(*args):
            raise ValueError("optional measurement failed")

        monkeypatch.setattr(ReviewSession, "gui_readings", unavailable)
        url = "/api/review/" + opened["review_id"] + "/save"
        response = client.post(url, json={"edits": {uid: "Bonjour"}})
        assert response.status_code == 200
        assert response.json().get("readings") is None
        assert "Bonjour" in Path(response.json()["path"]).read_text("utf-8-sig")
        assert "Salut" in output.read_text("utf8")


def test_playback_measurements_after_patch_and_history(tmp_path):
    source = tmp_path / "x.fr.srt"
    source.write_text("1\n00:00:00,000 --> 00:00:01,000\n<i>Hello</i>\n", encoding="utf8")
    media = tmp_path / "example.mp4"
    media.write_bytes(b"synthetic")
    track = SubtitleCandidate("demo", "manual", "x", "fr", "French", "", "srt", "srt", "text", path=source)
    doc = TrackDocument(track, source, media, tmp_path / "draft")
    try:
        cue = doc.cues()["cues"][0]
        assert cue["reading"]["cps"] == 5
        patch = doc.patch(cue["id"], "Bonjour " * 7 + "ici", doc.revision)
        assert patch["cue"]["reading"]["issues"]
        assert doc.index()["cues"][0]["style_issue"]
        assert not doc.undo(doc.revision)["cue"]["reading"]["issues"]
        assert doc.redo(doc.revision)["cue"]["reading"] == patch["cue"]["reading"]
        assert doc.search("Bonjour")["matches"][0]["reading"] == patch["cue"]["reading"]
    finally:
        doc.close()


def test_project_busy_retry_keeps_agent_codes():
    from nyx_ai_translator.agent.service import AgentErrorCode, AgentExitCode, _classify_error
    from nyx_ai_translator.projects.store import ProjectError

    error = ProjectError("project is busy; try again after the current edit finishes")
    assert _classify_error(error) == (
        AgentErrorCode.INVALID_INPUT, AgentExitCode.REQUEST_OR_INPUT, True, {"type": "retry_later"})
    assert _classify_error(ProjectError("project is busy; retry after the other writer exits")) == _classify_error(error)
    assert _classify_error(ValueError(str(error)))[2:] == (False, None)
    assert _classify_error(ProjectError("invalid project"))[2:] == (False, None)


class Labels(HTMLParser):
    def __init__(self):
        super().__init__()
        self.labels = set()

    def handle_starttag(self, tag, attrs):
        self.labels.update(v for k, v in attrs if k in {"aria-label", "placeholder", "title", "alt"} and v)

    def handle_data(self, data):
        if re.search("[a-zA-Z]", data):
            self.labels.add(data.strip())


def test_static_and_literal_arabic_coverage():
    en, ar = [json.loads((STATIC / f"locales/{lang}.json").read_text("utf8"))["strings"] for lang in ("en", "ar")]
    parser = Labels()
    parser.feed((STATIC / "index.html").read_text("utf8"))
    for script in ("nyx.js", "playback-review.js"):
        parser.labels.update(re.findall(r'\b(?:t|tr|msg)\("([^"\\]+)"(?=[,)])', (STATIC / script).read_text("utf8")))
    # Product/command names, technical identifiers and literal examples.
    parser.labels -= {
        # Exact output preview. These two strings stay in English for every UI language.
        "Contributor —", "Translated by SubNyx",
        "Big5", "EUC-KR", "GBK", "Shift-JIS", "Windows-1251", "Windows-1253", "Windows-1255",
        "SubNyx — AI Subtitle Translator", "ar", "ar / en-US", "ar, fr", "en", "en, ar", "episode-01.en.srt",
        "docs/AGENT_INTEGRATION.md", "install-windows-full.ps1", "uninstall-windows-full.ps1",
        "nyx-ai-translator[gui]", "subnyx agent", "subnyx-mcp",
        r"C:\Projects\One Piece.nyx-project", r"D:\Exports\one-piece-glossary.csv",
        r"D:\Shows\Detective\Season 1", "Luffy Zoro Nami", "Maya, Luffy",
        '[{"name":"Nami","gender":"female","aliases":[]}]',
    }
    missing = sorted(k for k in parser.labels if k not in ar or k not in en)
    assert not missing, json.dumps(missing, ensure_ascii=False)
    for key, value in en.items():
        assert sorted(re.findall(r"\{\w+\}", value)) == sorted(re.findall(r"\{\w+\}", ar[key])), key
