from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.projects import ConsistencyAuditor, ProjectStore, TerminologyManager
from nyx_ai_translator.subtitles import parse_subtitle_text


def srt(cues: list[str]) -> str:
    blocks = []
    for index, text in enumerate(cues, 1):
        blocks.append(
            f"{index}\n00:00:{index:02d},000 --> 00:00:{index:02d},900\n{text}\n"
        )
    return "\n".join(blocks)


def test_cross_episode_audit_finds_seeded_approved_term_violation(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "One Piece")
    terms = TerminologyManager(store)
    terms.upsert_glossary({
        "source_term": "Straw Hat",
        "target_term": "قبعة القش",
        "source_language": "en",
        "target_language": "ar",
        "status": "approved",
        "category": "title",
    })
    source_a = tmp_path / "episode-a.en.srt"
    output_a = tmp_path / "episode-a.ar.srt"
    source_b = tmp_path / "episode-b.en.srt"
    output_b = tmp_path / "episode-b.ar.srt"
    source_a.write_text(srt(["Straw Hat Luffy", "Hello Nami"]), encoding="utf-8")
    output_a.write_text(srt(["لوفي قبعة القش", "مرحباً نامي"]), encoding="utf-8-sig")
    source_b.write_text(srt(["The Straw Hat crew", "Zoro"]), encoding="utf-8")
    output_b.write_text(srt(["طاقم القبعة", "زورو"]), encoding="utf-8-sig")

    auditor = ConsistencyAuditor(store)
    findings = auditor.audit([(source_a, output_a), (source_b, output_b)])
    violations = [item for item in findings if item.rule == "approved-term-violation"]
    assert len(violations) == 1
    assert violations[0].source_path.endswith("episode-b.en.srt")
    assert violations[0].expected == "قبعة القش"
    assert auditor.resolve(violations[0].id, "approve-variant", "طاقم القبعة")["status"] == "resolved"
    assert not auditor.findings(status="open")


def test_consistency_correction_preserves_ass_shell_timing_and_tags(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "One Piece")
    ass = """[Script Info]
Title: One Piece
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:03.00,Default,Luffy,0,0,0,,{\\pos(320,700)}Old text
"""
    output = tmp_path / "episode.ass"
    output.write_text(ass, encoding="utf-8-sig")
    document = parse_subtitle_text(ass, ".ass")
    cue_id = document.units[0].id
    corrected = ConsistencyAuditor(store).apply_corrections(
        output, {cue_id: r"{\pos(320,700)}نص محمي؟"}
    )
    rebuilt = corrected.read_text(encoding="utf-8-sig")
    assert "0:00:01.00,0:00:03.00,Default,Luffy" in rebuilt
    assert r"{\pos(320,700)}" in rebuilt
    assert "نص" in rebuilt
    assert corrected.read_bytes().startswith(b"\xef\xbb\xbf")


def test_consistency_gui_api_is_local_and_records_resolution(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "One Piece")
    TerminologyManager(store).upsert_glossary({
        "source_term": "Sunny", "target_term": "ساني",
        "status": "approved", "target_language": "ar",
    })
    source = tmp_path / "source.srt"
    output = tmp_path / "output.srt"
    source.write_text(srt(["Sunny"]), encoding="utf-8")
    output.write_text(srt(["السفينة"]), encoding="utf-8-sig")
    calls: list[str] = []

    def forbidden_provider(*_args, **_kwargs):
        calls.append("provider")
        raise AssertionError("provider must not be called")

    app = create_app(
        session_token="consistency",
        config_loader=core.default_config,
        translator=forbidden_provider,
        job_db_path=tmp_path / "jobs.sqlite3",
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        response = client.post("/api/projects/consistency/audit", json={
            "project_path": str(store.path),
            "pairs": [{"source_path": str(source), "output_path": str(output)}],
        })
        assert response.status_code == 200
        finding = response.json()["findings"][0]
        resolved = client.post("/api/projects/consistency/resolve", json={
            "project_path": str(store.path),
            "finding_id": finding["id"],
            "action": "dismiss",
        })
        assert resolved.json()["finding"]["status"] == "dismissed"
    assert calls == []
