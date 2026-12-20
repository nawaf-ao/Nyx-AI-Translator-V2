from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.models import SubtitleTrack
from nyx_ai_translator.playback.discovery import discover_subtitles, manual_candidate
from nyx_ai_translator.playback.proxy import (
    MediaProbe,
    PlaybackPreparation,
    choose_playback_route,
    probe_media,
)
from nyx_ai_translator.playback.sessions import PlaybackRegistry
from nyx_ai_translator.playback.streaming import media_file_response, media_type_for
from nyx_ai_translator.playback.tracks import RevisionConflict, TrackDocument
from nyx_ai_translator.pipeline.qa import (
    DEFAULT_TRANSLATOR_NOTE,
    NYX_TRANSLATION_METADATA,
    add_translator_note_to_output,
    normalize_rtl_terminal_punctuation,
    stabilize_rtl_bidi_presentation,
)


SRT = """1
00:00:00,250 --> 00:00:01,500
Hello.

2
00:00:02,000 --> 00:00:03,000
Goodbye.
"""

ASS = """[Script Info]
Title: Styled test

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,32,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,2,1,2,10,10,18,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.25,0:00:01.50,Default,,0,0,0,,{\\i1}Hello{\\i0}
Dialogue: 0,0:00:02.00,0:00:03.00,Default,,0,0,0,,Goodbye
"""

VTT = """WEBVTT

NOTE metadata remains here

00:00:00.250 --> 00:00:01.500
Hello.

00:00:02.000 --> 00:00:03.000
Goodbye.
"""


@pytest.mark.parametrize(
    ("source", "translated", "target", "expected"),
    [
        ("Hi!", "!مرحبا", "ar", "مرحبا!"),
        ("Are you ready?", "؟هل أنت مستعد", "Arabic", "هل أنت مستعد؟"),
        ("Wait…", "…انتظر", "fa", "انتظر…"),
        ("...Listen", "...اسمع", "ar", "...اسمع"),
        ("Hi!", "!Bonjour", "fr", "!Bonjour"),
        ("Really?", "حقاً؟", "ar", "حقاً؟"),
    ],
)
def test_rtl_terminal_punctuation_repair_is_source_aware(
    source: str, translated: str, target: str, expected: str,
) -> None:
    assert normalize_rtl_terminal_punctuation(source, translated, target) == expected


def test_rtl_bidi_stabilization_wraps_each_visual_line_and_is_idempotent() -> None:
    source = "خافوا من وحدة Gyoku Hou!<ASS_BREAK_1>وصل 3000 جندي."
    expected = (
        "\u202bخافوا من وحدة Gyoku Hou!\u202c"
        "<ASS_BREAK_1>"
        "\u202bوصل 3000 جندي.\u202c"
    )
    assert stabilize_rtl_bidi_presentation(source, "ar") == expected
    assert stabilize_rtl_bidi_presentation(expected, "Arabic") == expected
    assert stabilize_rtl_bidi_presentation(source, "en") == source


def test_rtl_bidi_stabilization_preserves_ass_tags_inside_embedding() -> None:
    source = r"{\an8}مر شهر كامل. ولا تحرك يذكر."
    assert stabilize_rtl_bidi_presentation(source, "ar") == (
        r"{\an8}" + "\u202bمر شهر كامل. ولا تحرك يذكر.\u202c"
    )


def test_renderer_bidi_controls_do_not_mutate_translation_provider_state() -> None:
    document = core.parse_subtitle_text(SRT, ".srt")
    translations = {"1": "خافوا من وحدة Gyoku Hou!", "2": "انتهى الأمر."}
    output = core.rebuild_subtitle_for_target(document, translations, "ar")

    assert translations["1"] == "خافوا من وحدة Gyoku Hou!"
    assert "\u202bخافوا من وحدة Gyoku Hou!\u202c" in output
    assert "\u202bانتهى الأمر.\u202c" in output


@pytest.mark.parametrize("suffix", [".srt", ".ass", ".vtt"])
def test_renderer_bidi_controls_are_hidden_when_output_is_reopened(suffix: str) -> None:
    source_by_suffix = {".srt": SRT, ".ass": ASS, ".vtt": VTT}
    document = core.parse_subtitle_text(source_by_suffix[suffix], suffix)
    translations = {unit.id: f"نص {unit.id}." for unit in document.units}
    output = core.rebuild_subtitle_for_target(document, translations, "ar")

    reopened = core.parse_subtitle_text(output, suffix)
    assert all(
        not any(control in unit.text for control in ("\u200f", "\u202b", "\u202c"))
        for unit in reopened.units
    )
    assert [unit.text for unit in reopened.units] == [f"نص {unit.id}." for unit in reopened.units]


@pytest.mark.parametrize(("suffix", "text"), [(".srt", SRT), (".ass", ASS), (".vtt", VTT)])
def test_nyx_credit_remains_in_file_but_is_not_exposed_as_editable_cue(
    tmp_path: Path, suffix: str, text: str,
) -> None:
    media = tmp_path / "movie.mp4"
    media.write_bytes(b"media")
    credited = add_translator_note_to_output(text, suffix, DEFAULT_TRANSLATOR_NOTE)
    source = tmp_path / f"movie.ar{suffix}"
    source.write_text(credited, encoding="utf-8")
    candidate = manual_candidate(media, source, ["ar"])
    document = TrackDocument(candidate, source, media, tmp_path / "drafts")

    assert DEFAULT_TRANSLATOR_NOTE in document.content()["content"]
    assert (NYX_TRANSLATION_METADATA in document.content()["content"]) == (suffix != ".srt")
    assert document.index()["cue_count"] == 2
    assert all(
        DEFAULT_TRANSLATOR_NOTE not in cue["text"]
        for cue in document.cues(0, 20)["cues"]
    )


def test_playback_review_hides_and_reapplies_rtl_renderer_controls(tmp_path: Path) -> None:
    media = tmp_path / "movie.mp4"
    media.write_bytes(b"media")
    source = tmp_path / "movie.ar.srt"
    source.write_text(
        SRT.replace("Hello.", "\u200fمرحبا.\u200f").replace("Goodbye.", "\u200fوداعاً!\u200f"),
        encoding="utf-8",
    )
    candidate = manual_candidate(media, source, ["ar"])
    document = TrackDocument(candidate, source, media, tmp_path / "drafts")

    first = document.cues(0, 1)["cues"][0]
    assert first["text"] == "مرحبا."
    document.patch(first["id"], "خافوا من وحدة Gyoku Hou!", document.revision)
    rendered = document.content()["content"]
    assert "\u202bخافوا من وحدة Gyoku Hou!\u202c" in rendered


def _probe(*, video: str = "h264", audio: str = "aac") -> MediaProbe:
    return MediaProbe("matroska", 4.0, 1_000_000, video, audio, 1280, 720)


def test_playback_route_policy_is_deterministic(tmp_path: Path) -> None:
    assert choose_playback_route(tmp_path / "movie.mp4", _probe()) == "direct"
    assert choose_playback_route(tmp_path / "movie.mkv", _probe()) == "remux"
    assert choose_playback_route(tmp_path / "movie.mkv", _probe(video="mpeg2video")) == "proxy"
    assert choose_playback_route(
        tmp_path / "movie.webm", _probe(video="vp9", audio="opus"),
    ) == "direct"


def test_discovery_combines_embedded_and_only_matching_sidecars(tmp_path: Path) -> None:
    media = tmp_path / "Episode 01.mkv"
    media.write_bytes(b"media")
    (tmp_path / "Episode 01.en.srt").write_text(SRT, encoding="utf-8")
    (tmp_path / "Episode 01.ar.forced.ass").write_text(
        "[Script Info]\nTitle: test\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.25,0:00:01.50,Default,,0,0,0,,مرحبا\n",
        encoding="utf-8",
    )
    (tmp_path / "Different.en.srt").write_text(SRT, encoding="utf-8")
    tracks = [
        SubtitleTrack(2, 0, 3, "ass", "eng", "English", True, False, {}),
        SubtitleTrack(3, 1, 4, "hdmv_pgs_subtitle", "ara", "Arabic PGS", False, False, {}),
    ]

    result = discover_subtitles(media, ["ar"], probe_func=lambda _path: tracks)

    origins = [candidate.origin for candidate in result.candidates]
    assert origins.count("embedded") == 2
    assert origins.count("sidecar") == 2
    assert all(candidate.path is None or candidate.path.name != "Different.en.srt" for candidate in result.candidates)
    public_sidecars = [
        candidate.public()
        for candidate in result.candidates
        if candidate.origin == "sidecar"
    ]
    assert {item["filename"] for item in public_sidecars} == {
        "Episode 01.en.srt", "Episode 01.ar.forced.ass",
    }
    pgs = next(candidate for candidate in result.candidates if candidate.codec == "hdmv_pgs_subtitle")
    assert pgs.needs_ocr is True
    assert pgs.editable is False
    assert pgs.state == "needs-ocr"
    assert result.recommended_id is not None


def test_discovery_treats_hi_cc_and_sdh_as_accessibility_not_languages(
    tmp_path: Path,
) -> None:
    media = tmp_path / "Episode.mkv"
    media.write_bytes(b"media")
    for marker in ("hi", "cc", "sdh"):
        (tmp_path / f"Episode.{marker}.srt").write_text(SRT, encoding="utf-8")
    result = discover_subtitles(media, probe_func=lambda _path: [])
    assert len(result.candidates) == 3
    assert all(candidate.language == "auto" for candidate in result.candidates)
    assert all(candidate.hearing_impaired for candidate in result.candidates)


def test_discovery_marks_malformed_and_manual_file_is_opaque(tmp_path: Path) -> None:
    media = tmp_path / "film.mp4"
    media.write_bytes(b"media")
    malformed = tmp_path / "film.en.srt"
    malformed.write_text("not a subtitle", encoding="utf-8")
    outside = tmp_path / "custom.ar.srt"
    outside.write_text(SRT, encoding="utf-8")

    result = discover_subtitles(media, probe_func=lambda _path: [])
    assert result.candidates[0].state == "malformed"
    candidate = manual_candidate(media, outside, ["ar"])
    public = candidate.public()
    assert public["origin"] == "manual"
    assert str(outside) not in str(public)


def test_streaming_response_does_not_disclose_local_path(tmp_path: Path) -> None:
    media = tmp_path / "private movie.mp4"
    media.write_bytes(b"12345")
    response = media_file_response(media)

    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["cache-control"] == "no-store"
    assert "private movie" not in str(response.headers).casefold()
    assert media_type_for(media) == "video/mp4"


@pytest.mark.parametrize("fixture_name", ["direct-h264-aac.mp4", "remux-h264-aac-subs.mkv", "proxy-required-mpeg2.mkv"])
def test_gate_fixture_probe_and_route(fixture_name: str) -> None:
    root = Path(__file__).parents[1] / "Media test" / "test-runs" / "phase17-gate01-architecture-2026-08-10"
    path = root / fixture_name
    if not path.is_file():
        pytest.skip("phase 17 generated media fixture is unavailable")

    inspected = probe_media(path)
    route = choose_playback_route(path, inspected)
    expected = "direct" if fixture_name.startswith("direct") else "remux" if fixture_name.startswith("remux") else "proxy"
    assert route == expected


def test_preparation_remux_and_proxy_finish_with_browser_safe_media(tmp_path: Path) -> None:
    root = Path(__file__).parents[1] / "Media test" / "test-runs" / "phase17-gate01-architecture-2026-08-10"
    for name, expected_route in (
        ("remux-h264-aac-subs.mkv", "remux"),
        ("proxy-required-mpeg2.mkv", "proxy"),
    ):
        source = root / name
        if not source.is_file():
            pytest.skip("phase 17 generated media fixture is unavailable")
        preparation = PlaybackPreparation(source, probe_media(source), tmp_path / expected_route)
        assert preparation.route == expected_route
        preparation.start()
        deadline = time.monotonic() + 60
        while not preparation.snapshot().ready and preparation.snapshot().state == "running":
            assert time.monotonic() < deadline
            time.sleep(0.05)
        snapshot = preparation.snapshot()
        assert snapshot.state == "ready", snapshot.error
        assert preparation.ready_path is not None
        ready_probe = probe_media(preparation.ready_path)
        assert ready_probe.video_codec == "h264"
        assert ready_probe.audio_codec in {"aac", "none"}
        preparation.close()


def test_registry_bounds_sessions_and_closes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    media = tmp_path / "movie.mp4"
    media.write_bytes(b"media")
    monkeypatch.setattr("nyx_ai_translator.playback.sessions.probe_media", lambda _path: _probe())
    monkeypatch.setattr(
        "nyx_ai_translator.playback.sessions.discover_subtitles",
        lambda _path, _preferred: type("D", (), {
            "candidates": [], "recommended_id": None, "confidence": "low", "explanation": "none",
        })(),
    )
    registry = PlaybackRegistry(cache_root=tmp_path / "cache", maximum=1)
    first = registry.create(media)
    second = registry.create(media)

    assert registry.get(first.id) is None
    assert registry.get(second.id) is second
    registry.shutdown()
    assert registry.get(second.id) is None


def test_concurrent_playback_sessions_use_private_cache_namespaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    media = tmp_path / "movie.mp4"
    media.write_bytes(b"media")
    monkeypatch.setattr("nyx_ai_translator.playback.sessions.probe_media", lambda _path: _probe())
    monkeypatch.setattr(
        "nyx_ai_translator.playback.sessions.discover_subtitles",
        lambda _path, _preferred: type("D", (), {
            "candidates": [], "recommended_id": None, "confidence": "low", "explanation": "none",
        })(),
    )
    registry = PlaybackRegistry(cache_root=tmp_path / "cache", maximum=2)
    first = registry.create(media)
    second = registry.create(media)
    assert first.cache_root != second.cache_root
    assert first.cache_root.parent == second.cache_root.parent == (tmp_path / "cache").resolve()
    first.cache_root.mkdir(parents=True, exist_ok=True)
    second.cache_root.mkdir(parents=True, exist_ok=True)
    proxy = second.cache_root / "large-proxy.mp4"
    with second._workspace.producing(proxy):
        proxy.write_bytes(b"proxy")
    registry.shutdown()
    assert not first.cache_root.exists()
    assert not second.cache_root.exists()


def test_playback_api_discovers_selects_streams_and_closes() -> None:
    root = Path(__file__).parents[1] / "Media test" / "test-runs" / "phase17-gate01-architecture-2026-08-10"
    media = root / "direct-h264-aac.mp4"
    subtitle = root / "sample.en.srt"
    if not media.is_file() or not subtitle.is_file():
        pytest.skip("phase 17 generated media fixtures are unavailable")
    app = create_app(session_token="phase17", config_loader=core.default_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        opened = client.post(
            "/api/playback/open",
            json={"media_path": str(media), "preferred_languages": ["en"]},
        )
        assert opened.status_code == 200
        payload = opened.json()
        playback_id = payload["session_id"]
        assert payload["playback"]["route"] == "direct"
        assert str(media) not in str(payload)

        added = client.post(
            f"/api/playback/{playback_id}/subtitles/add", json={"path": str(subtitle)},
        )
        assert added.status_code == 200
        track_id = added.json()["track"]["id"]
        selected = client.post(
            f"/api/playback/{playback_id}/subtitles/select", json={"track_id": track_id},
        )
        assert selected.status_code == 200
        assert selected.json()["session"]["selected_id"] == track_id

        streamed = client.get(
            f"/api/playback/{playback_id}/media", headers={"Range": "bytes=1000-1999"},
        )
        assert streamed.status_code == 206
        assert streamed.headers["content-range"].startswith("bytes 1000-1999/")
        assert len(streamed.content) == 1000
        assert client.delete(f"/api/playback/{playback_id}").json() == {"ok": True}


def test_playback_media_requires_gui_session() -> None:
    app = create_app(session_token="phase17", config_loader=core.default_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.get("/api/playback/not-authorized/media")
        assert response.status_code == 403


def test_active_playback_blocks_cache_cleanup() -> None:
    root = Path(__file__).parents[1] / "Media test" / "test-runs" / "phase17-gate01-architecture-2026-08-10"
    media = root / "direct-h264-aac.mp4"
    if not media.is_file():
        pytest.skip("phase 17 generated media fixture is unavailable")
    app = create_app(session_token="phase17", config_loader=core.default_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        opened = client.post("/api/playback/open", json={"media_path": str(media)})
        assert opened.status_code == 200
        blocked = client.post(
            "/api/data/cleanup",
            json={"category": "playback-review-cache", "confirmed": True},
        )
        assert blocked.status_code == 400
        assert "close every playback review" in blocked.json()["error"]


@pytest.mark.parametrize(("suffix", "text"), [(".srt", SRT), (".ass", ASS), (".vtt", VTT)])
def test_track_edit_undo_redo_and_non_destructive_save(
    tmp_path: Path, suffix: str, text: str,
) -> None:
    media = tmp_path / "movie.mp4"
    media.write_bytes(b"media")
    source = tmp_path / f"movie.en{suffix}"
    source.write_text(text, encoding="utf-8")
    candidate = manual_candidate(media, source, ["en"])
    original_bytes = source.read_bytes()
    document = TrackDocument(candidate, source, media, tmp_path / "drafts")

    index = document.index()
    assert index["cue_count"] == 2
    assert index["cues"][0]["start_ms"] == 250
    first = document.cues(0, 1)["cues"][0]
    patched = document.patch(first["id"], "مرحبا", 0)
    assert patched["revision"] == 1
    assert patched["dirty"] is True
    assert "مرحبا" in document.content()["content"]
    assert document.undo(1)["cue"]["text"] == first["original_text"]
    assert document.redo(2)["cue"]["text"] == "مرحبا"

    output = document.save()
    assert source.read_bytes() == original_bytes
    assert output != source
    assert output.suffix == suffix
    rendered = output.read_text(encoding="utf-8-sig")
    assert "مرحبا" in rendered
    if suffix == ".ass":
        assert "Style: Default,Arial,32" in rendered
        assert "Dialogue: 0,0:00:00.25,0:00:01.50,Default" in rendered
    if suffix == ".vtt":
        assert "NOTE metadata remains here" in rendered


def test_review_accepts_hourless_vtt_and_preserves_inline_markup_on_edit(
    tmp_path: Path,
) -> None:
    media = tmp_path / "movie.mp4"
    media.write_bytes(b"media")
    source = tmp_path / "movie.en.vtt"
    source.write_text(
        "WEBVTT\n\n00:01.000 --> 00:03.000\n<i>Hello</i> world\n",
        encoding="utf-8",
    )
    document = TrackDocument(manual_candidate(media, source), source, media, tmp_path / "drafts")
    assert document.index()["cues"][0]["start_ms"] == 1_000
    document.patch("1", "مرحبا بالعالم", 0)
    rendered = document.content()["content"]
    assert "<i>مرحبا</i>" in rendered
    assert "بالعالم" in rendered


def test_review_preserves_midline_ass_overrides_when_styled_words_change(
    tmp_path: Path,
) -> None:
    media = tmp_path / "movie.mp4"
    media.write_bytes(b"media")
    source = tmp_path / "movie.en.ass"
    styled = ASS.replace("{\\i1}Hello{\\i0}", "Hello {\\i1}styled words{\\i0} end")
    source.write_text(styled, encoding="utf-8")
    document = TrackDocument(manual_candidate(media, source), source, media, tmp_path / "drafts")
    document.patch("1", "بداية كلمات جديدة نهاية", 0)
    rendered = document.content()["content"]
    assert "{\\i1}" in rendered and "{\\i0}" in rendered
    assert rendered.index("{\\i1}") < rendered.index("{\\i0}")


def test_track_revision_conflict_and_draft_restore(tmp_path: Path) -> None:
    media = tmp_path / "movie.mp4"
    media.write_bytes(b"media")
    source = tmp_path / "movie.en.srt"
    source.write_text(SRT, encoding="utf-8")
    candidate = manual_candidate(media, source)
    draft_root = tmp_path / "drafts"
    first = TrackDocument(candidate, source, media, draft_root)
    first.patch("1", "Draft text", 0)
    with pytest.raises(RevisionConflict):
        first.patch("2", "Obsolete browser edit", 0)

    restored = TrackDocument(candidate, source, media, draft_root)
    assert restored.dirty is True
    assert restored.revision == 1
    assert restored.cues(0, 1)["cues"][0]["text"] == "Draft text"


def test_track_api_supports_windowed_edit_history_and_save(tmp_path: Path) -> None:
    root = Path(__file__).parents[1] / "Media test" / "test-runs" / "phase17-gate01-architecture-2026-08-10"
    media = root / "direct-h264-aac.mp4"
    if not media.is_file():
        pytest.skip("phase 17 generated media fixture is unavailable")
    subtitle = tmp_path / "manual.en.srt"
    subtitle.write_text(SRT, encoding="utf-8")
    app = create_app(session_token="phase17", config_loader=core.default_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        opened = client.post("/api/playback/open", json={"media_path": str(media)}).json()
        playback_id = opened["session_id"]
        added = client.post(
            f"/api/playback/{playback_id}/subtitles/add", json={"path": str(subtitle)},
        ).json()
        track_id = added["track"]["id"]
        index = client.get(
            f"/api/playback/{playback_id}/tracks/{track_id}/index",
        ).json()
        assert index["cue_count"] == 2
        window = client.get(
            f"/api/playback/{playback_id}/tracks/{track_id}/cues?start=1&limit=1",
        ).json()
        assert [cue["id"] for cue in window["cues"]] == ["2"]
        searched = client.get(
            f"/api/playback/{playback_id}/tracks/{track_id}/search",
            params={"q": "goodbye"},
        ).json()
        assert [cue["id"] for cue in searched["matches"]] == ["2"]
        patched = client.patch(
            f"/api/playback/{playback_id}/tracks/{track_id}/cues/2",
            json={"revision": 0, "text": "Edited in browser"},
        )
        assert patched.status_code == 200
        conflict = client.patch(
            f"/api/playback/{playback_id}/tracks/{track_id}/cues/1",
            json={"revision": 0, "text": "stale"},
        )
        assert conflict.status_code == 409
        assert client.post(
            f"/api/playback/{playback_id}/tracks/{track_id}/undo", json={"revision": 1},
        ).status_code == 200
        assert client.post(
            f"/api/playback/{playback_id}/tracks/{track_id}/redo", json={"revision": 2},
        ).status_code == 200
        destination = tmp_path / "saved.en.srt"
        saved = client.post(
            f"/api/playback/{playback_id}/tracks/{track_id}/save",
            json={"output_path": str(destination)},
        )
        assert saved.status_code == 200
        assert "Edited in browser" in destination.read_text(encoding="utf-8-sig")
        removed = client.delete(
            f"/api/playback/{playback_id}/subtitles/{track_id}",
        )
        assert removed.status_code == 200
        assert track_id not in {track["id"] for track in removed.json()["session"]["tracks"]}


def test_save_all_dirty_tracks_and_overwrite_requires_confirmation(tmp_path: Path) -> None:
    root = Path(__file__).parents[1] / "Media test" / "test-runs" / "phase17-gate01-architecture-2026-08-10"
    media = root / "direct-h264-aac.mp4"
    if not media.is_file():
        pytest.skip("phase 17 generated media fixture is unavailable")
    first = tmp_path / "manual.en.srt"
    second = tmp_path / "manual.ar.srt"
    first.write_text(SRT, encoding="utf-8")
    second.write_text(SRT.replace("Hello.", "مرحبا"), encoding="utf-8")
    app = create_app(session_token="phase17", config_loader=core.default_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        playback_id = client.post(
            "/api/playback/open", json={"media_path": str(media)},
        ).json()["session_id"]
        track_ids = []
        for source in (first, second):
            added = client.post(
                f"/api/playback/{playback_id}/subtitles/add", json={"path": str(source)},
            ).json()
            track_id = added["track"]["id"]
            track_ids.append(track_id)
            patched = client.patch(
                f"/api/playback/{playback_id}/tracks/{track_id}/cues/1",
                json={"revision": 0, "text": f"Edited {source.stem}"},
            )
            assert patched.status_code == 200

        saved = client.post(f"/api/playback/{playback_id}/save", json={})
        assert saved.status_code == 200
        assert saved.json()["saved"] == 2
        assert all(Path(path).is_file() for path in saved.json()["output_paths"])

        existing = tmp_path / "existing.srt"
        existing.write_text(SRT, encoding="utf-8")
        blocked = client.post(
            f"/api/playback/{playback_id}/tracks/{track_ids[0]}/save",
            json={"output_path": str(existing)},
        )
        assert blocked.status_code == 400
        assert "overwrite confirmation" in blocked.json()["error"]


def test_playback_ocr_lifecycle_creates_editable_derived_track(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = Path(__file__).parents[1] / "Media test" / "test-runs"
    media = root / "phase17-gate01-architecture-2026-08-10" / "direct-h264-aac.mp4"
    sup = root / "phase8-gate00-baseline-parity-2026-07-15" / "fixtures" / "tiny-pgs.en.sup"
    if not media.is_file() or not sup.is_file():
        pytest.skip("phase 17 OCR fixtures are unavailable")

    def fake_ocr(_source, output_base, _track, _config, *, progress=None):
        if progress:
            progress("OCR runtime ready")
        output = Path(output_base).with_name("recognized.ocr.en.srt")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(SRT, encoding="utf-8")
        return SimpleNamespace(artifacts={"source_srt": output}, cues=[object(), object()])

    monkeypatch.setattr("nyx_ai_translator.ocr.pipeline.run_native_pgs_ocr", fake_ocr)
    registry = PlaybackRegistry(cache_root=tmp_path / "cache")
    session = registry.create(media)
    image = session.add_subtitle(sup)
    session.start_ocr(image.id, {"language": "English", "components_dir": str(tmp_path)})
    deadline = time.monotonic() + 5
    status = session.ocr_status(image.id)
    while status["state"] == "running":
        assert time.monotonic() < deadline
        time.sleep(0.02)
        status = session.ocr_status(image.id)

    assert status["state"] == "completed", status["error"]
    derived = session.candidates[status["result_track_id"]]
    assert derived.origin == "ocr"
    assert derived.editable is True
    assert derived.derived_from == image.id
    assert session.document(derived.id).index()["cue_count"] == 2
    registry.shutdown()


def test_large_track_is_exposed_in_bounded_windows(tmp_path: Path) -> None:
    media = tmp_path / "long.mp4"
    media.write_bytes(b"media")
    source = tmp_path / "long.en.srt"
    blocks = []
    for index in range(10_000):
        seconds = index * 2
        start = f"{seconds // 3600:02d}:{(seconds // 60) % 60:02d}:{seconds % 60:02d},000"
        end_seconds = seconds + 1
        end = f"{end_seconds // 3600:02d}:{(end_seconds // 60) % 60:02d}:{end_seconds % 60:02d},000"
        blocks.append(f"{index + 1}\n{start} --> {end}\nCue {index + 1}")
    source.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
    candidate = manual_candidate(media, source)
    document = TrackDocument(candidate, source, media, tmp_path / "drafts")

    assert document.index()["cue_count"] == 10_000
    window = document.cues(9_970, 200)
    assert len(window["cues"]) == 30
    assert window["cues"][0]["ordinal"] == 9_971
