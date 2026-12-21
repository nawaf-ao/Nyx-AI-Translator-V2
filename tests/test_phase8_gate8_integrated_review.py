from __future__ import annotations

import csv
import json
from pathlib import Path

from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.pipeline.memory import TranslationMemory


SRT_SOURCE = "1\n00:00:01,000 --> 00:00:02,000\nHello\n\n2\n00:00:03,000 --> 00:00:04,000\nNyx\n"
SRT_TARGET = "\ufeff1\n00:00:01,000 --> 00:00:02,000\nمرحبا\n\n2\n00:00:03,000 --> 00:00:04,000\nنيكس\n"
ASS_SOURCE = """[Script Info]\nTitle: Gate 8\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\nStyle: Sign,Arial,30,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,8,10,10,30,1\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 2,0:00:01.00,0:00:03.50,Sign,Speaker,10,20,30,fx,{\\pos(640,80)}Hello\n"""
ASS_TARGET = ASS_SOURCE.replace("Hello", "مرحبا")


def config() -> dict:
    return core.default_config()


def open_client() -> TestClient:
    return TestClient(create_app(session_token="gate8", config_loader=config), base_url="http://127.0.0.1")


def test_integrated_srt_review_filters_approvals_and_separate_bom_copy(tmp_path: Path) -> None:
    source = tmp_path / "sample.en.srt"
    output = tmp_path / "sample.ar.srt"
    review_csv = tmp_path / "sample.review.csv"
    memory_path = tmp_path / "sample.tm.sqlite3"
    source.write_text(SRT_SOURCE, encoding="utf-8")
    output.write_text(SRT_TARGET, encoding="utf-8")
    original_bytes = output.read_bytes()
    with review_csv.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["id", "severity", "warnings", "start", "end"])
        writer.writeheader()
        writer.writerow({"id": "1", "severity": "warning", "warnings": "Manual wording review", "start": "00:00:01,000", "end": "00:00:02,000"})
    memory = TranslationMemory(memory_path)
    entry_id = memory.propose("Hello", "مرحبا", "en", "ar", "")
    memory.close()
    output.with_suffix(".glossary.json").write_text(json.dumps([
        {"source_term": "Nyx", "suggested_translation": "نيكس", "occurrences": 1, "status": "proposed"}
    ], ensure_ascii=False), encoding="utf-8")

    with open_client() as client:
        client.get("/")
        opened = client.post("/api/review/open", json={
            "source_path": str(source), "output_path": str(output),
            "review_csv": str(review_csv), "memory_path": str(memory_path),
        })
        assert opened.status_code == 200
        body = opened.json()
        assert body["data"]["rows"][0]["severity"] == "warning"
        review_id = body["review_id"]
        assert client.post(f"/api/review/{review_id}/tm", json={"id": entry_id, "status": "approved"}).status_code == 200
        assert client.post(f"/api/review/{review_id}/glossary", json={"source_term": "Nyx", "status": "rejected"}).status_code == 200
        edits = {row["id"]: row["translated"] for row in body["data"]["rows"]}
        edits[body["data"]["rows"][0]["id"]] = "أهلاً بك"
        saved = client.post(f"/api/review/{review_id}/save", json={"edits": edits})
        assert saved.status_code == 200

    reviewed = Path(saved.json()["path"])
    assert reviewed != output and reviewed.name == "sample.ar.reviewed.srt"
    assert output.read_bytes() == original_bytes
    assert reviewed.read_bytes().startswith(b"\xef\xbb\xbf")
    text = reviewed.read_text(encoding="utf-8-sig")
    assert "00:00:01,000 --> 00:00:02,000" in text and "أهلاً بك" in text
    memory = TranslationMemory(memory_path)
    assert memory.entries()[0].status == "approved"
    memory.close()
    glossary = json.loads(output.with_suffix(".glossary.json").read_text(encoding="utf-8"))
    assert glossary[0]["status"] == "rejected"


def test_integrated_ass_review_preserves_event_shell_timing_and_style(tmp_path: Path) -> None:
    source = tmp_path / "styled.en.ass"
    output = tmp_path / "styled.ar.ass"
    source.write_text(ASS_SOURCE, encoding="utf-8")
    output.write_text(ASS_TARGET, encoding="utf-8-sig")
    with open_client() as client:
        client.get("/")
        opened = client.post("/api/review/open", json={"source_path": str(source), "output_path": str(output)}).json()
        row = opened["data"]["rows"][0]
        saved = client.post(f"/api/review/{opened['review_id']}/save", json={"edits": {row["id"]: "أهلاً"}})
        assert saved.status_code == 200
    reviewed = Path(saved.json()["path"])
    text = reviewed.read_text(encoding="utf-8-sig")
    assert "Style: Sign,Arial,30" in text
    assert "Dialogue: 2,0:00:01.00,0:00:03.50,Sign,Speaker,10,20,30,fx,{\\pos(640,80)}أهلاً" in text
    assert reviewed.read_bytes().startswith(b"\xef\xbb\xbf")


def test_review_rejects_unknown_session_and_shell_exposes_certification_warning() -> None:
    with open_client() as client:
        page = client.get("/").text
        missing = client.get("/api/review/does-not-exist")
        benchmark = client.get("/api/benchmarks")
    assert missing.status_code == 404
    assert benchmark.status_code == 200 and "rows" in benchmark.json()
    assert 'id="reviewView"' in page and "Save reviewed copy" in page
    assert "Not tested by SubNyx — may fail" in page
    script = (Path(__file__).parents[1] / "nyx_ai_translator/gui/static/nyx.js").read_text(encoding="utf-8")
    assert 'route.certification === "not-tested"' in script
    assert "Not tested by SubNyx — may fail" in script
    assert 'job.state.startsWith("completed")' in script


def test_review_rejects_mismatched_source_and_translation_before_editing(tmp_path: Path) -> None:
    source = tmp_path / "source.srt"
    output = tmp_path / "wrong-output.srt"
    source.write_text(SRT_SOURCE, encoding="utf-8")
    output.write_text(
        "\ufeff1\n00:00:09,000 --> 00:00:10,000\nWrong file\n",
        encoding="utf-8",
    )
    with open_client() as client:
        client.get("/")
        response = client.post("/api/review/open", json={
            "source_path": str(source), "output_path": str(output),
        })
    assert response.status_code == 400
    assert "different cue counts" in response.json()["error"]
