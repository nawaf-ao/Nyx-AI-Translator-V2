from __future__ import annotations

import hashlib
import time
from pathlib import Path

from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.models import SubtitleTrack


def cfg() -> dict:
    return core.default_config()


def wait(client: TestClient, job_id: str) -> dict:
    for _ in range(200):
        result = client.get(f"/api/jobs/{job_id}").json()
        if result["state"] in {"completed", "failed", "needs-ocr"}:
            return result
        time.sleep(0.01)
    raise AssertionError("job timeout")


def payload(path: Path, **changes) -> dict:
    value = {
        "input_mode": "video",
        "input_path": str(path),
        "source_language": "auto",
        "target_languages": ["ar"],
        "provider": "free",
        "track": "auto",
        "report_json": True,
    }
    value.update(changes)
    return value


def test_gate3_shell_exposes_track_and_standard_ocr_controls(tmp_path):
    with TestClient(create_app(session_token="gate3", config_loader=cfg), base_url="http://127.0.0.1") as client:
        text = client.get("/").text
        assert "Subtitle track" in text
        assert "Picture subtitles" in text
        assert "Language shown in the pictures" in text
        assert 'type="file"' not in text


def test_media_scan_returns_stable_identifiers_and_explainable_auto(tmp_path, monkeypatch):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"unchanged media")
    tracks = [
        SubtitleTrack(2, 0, 4, "subrip", "eng", "Full Dialogue", default=True),
        SubtitleTrack(3, 1, 5, "hdmv_pgs_subtitle", "eng", "Forced", forced=True),
    ]
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _path: tracks)
    with TestClient(create_app(session_token="gate3", config_loader=cfg), base_url="http://127.0.0.1") as client:
        client.get("/")
        response = client.post("/api/media/scan", json={"path": str(media), "languages": ["eng"]})
        assert response.status_code == 200
        data = response.json()
        assert data["recommended"] == 0
        assert data["confidence"] in {"medium", "high"}
        assert "preferred language" in data["explanation"]
        assert data["tracks"][0]["stable_id"] == "subtitle:0:global:2"
        assert data["tracks"][0]["identifiers"] == "global=2, subtitle=0, matroska=4"
        assert data["tracks"][1]["kind"] == "image" and data["tracks"][1]["forced"] is True


def test_media_scan_rejects_missing_session_wrong_path_and_no_tracks(tmp_path, monkeypatch):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"media")
    app = create_app(session_token="gate3", config_loader=cfg)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post("/api/media/scan", json={"path": str(media)}).status_code == 403
        client.get("/")
        assert client.post("/api/media/scan", json={"path": str(tmp_path / 'missing.mkv')}).status_code == 400
        monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _path: [])
        assert client.post("/api/media/scan", json={"path": str(media)}).status_code == 404


def test_embedded_job_passes_manual_track_and_keeps_media_unchanged(tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"video-and-audio-streams")
    original_hash = hashlib.sha256(media.read_bytes()).hexdigest()
    observed = {}

    def fake(path, _source, _target, _provider, run_cfg, **kwargs):
        observed.update(path=path, track=kwargs["track_choice"], languages=kwargs["preferred_languages"], ocr=run_cfg["ocr"])
        kwargs["progress"]("Extracting embedded subtitle track 1")
        output = path.with_name("movie.ar.srt")
        output.write_text("\ufeff1\n00:00:01,000 --> 00:00:02,000\nمرحبًا\n", encoding="utf-8")
        kwargs["trace"]["selected_track"] = {"subtitle_ordinal": 1, "kind": "text"}
        return output

    app = create_app(session_token="gate3", config_loader=cfg, translator=fake)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        created = client.post("/api/jobs", json=payload(media, track="1", subtitle_languages=["eng"])).json()
        result = wait(client, created["id"])
        assert result["state"] == "completed"
    assert observed["path"] == media.resolve()
    assert observed["track"] == "1" and observed["languages"] == ["eng"]
    assert observed["ocr"]["enabled"] is False
    assert hashlib.sha256(media.read_bytes()).hexdigest() == original_hash


def test_ocr_requires_explicit_visible_language_and_maps_consent(tmp_path):
    sup = tmp_path / "image.sup"
    sup.write_bytes(b"pgs")
    seen = {}

    def fake(path, _source, _target, _provider, run_cfg, **kwargs):
        seen["run_cfg"] = run_cfg
        seen.update(kwargs)
        output = path.with_name("image.ar.srt")
        output.write_text("\ufeffrecognized", encoding="utf-8")
        return output

    app = create_app(session_token="gate3", config_loader=cfg, translator=fake)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        bad = client.post("/api/jobs", json=payload(sup, input_mode="subtitle", ocr={"enabled": True, "language": "auto"}))
        assert bad.status_code == 400 and "visible image subtitle language" in bad.json()["error"]
        good = client.post("/api/jobs", json=payload(sup, input_mode="subtitle", ocr={
            "enabled": True, "language": "English", "allow_download": True,
            "install_runtime": True, "keep_intermediate": True,
        })).json()
        assert wait(client, good["id"])["state"] == "completed"
        run_cfg = seen["trace"]  # proves the typed call path was used
        assert isinstance(run_cfg, dict)
    runtime_cfg = app.state.nyx_runtime.jobs.get(good["id"]).spec.ocr
    assert runtime_cfg.language == "English" and runtime_cfg.install_runtime is True
    assert seen["run_cfg"]["ocr"]["components_dir"]


def test_embedded_ocr_allows_auto_language_for_track_metadata(tmp_path):
    media = tmp_path / "french-pgs.mkv"
    media.write_bytes(b"media")
    observed = {}

    def fake(path, _source, _target, _provider, run_cfg, **_kwargs):
        observed["language"] = run_cfg["ocr"]["language"]
        output = path.with_name("french-pgs.ar.srt")
        output.write_text("\ufeff1\n00:00:01,000 --> 00:00:02,000\nمرحبا\n", encoding="utf-8")
        return output

    app = create_app(session_token="gate3", config_loader=cfg, translator=fake)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        created = client.post("/api/jobs", json=payload(media, ocr={
            "enabled": True, "language": "auto", "allow_download": True,
        }))
        assert created.status_code == 200
        assert wait(client, created.json()["id"])["state"] == "completed"
    assert observed["language"] == "auto"


def test_needs_ocr_has_dedicated_terminal_state(tmp_path):
    sup = tmp_path / "image.sup"
    sup.write_bytes(b"pgs")

    def needs(*_args, **_kwargs):
        raise RuntimeError("needs-ocr: enable Standard Nyx OCR and confirm the source image language")

    app = create_app(session_token="gate3", config_loader=cfg, translator=needs)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        created = client.post("/api/jobs", json=payload(sup, input_mode="subtitle")).json()
        result = wait(client, created["id"])
        assert result["state"] == "needs-ocr"
        assert "Enable Standard SubNyx OCR above" in result["error"]
        assert "visible image language" in result["error"]
        assert "--ocr" not in result["error"]


def test_ocr_source_preview_is_a_session_protected_known_artifact(tmp_path):
    media = tmp_path / "pgs.mkv"
    media.write_bytes(b"media")
    source_srt = tmp_path / "recognized.en.srt"
    source_srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")

    def fake(path, *_args, **kwargs):
        output = path.with_name("pgs.ar.srt")
        output.write_text("\ufefftranslated", encoding="utf-8")
        kwargs["trace"]["ocr"] = {"artifacts": {"source_srt": str(source_srt)}}
        return output

    app = create_app(session_token="gate3", config_loader=cfg, translator=fake)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        created = client.post("/api/jobs", json=payload(media, ocr={"enabled": True, "language": "English"})).json()
        result = wait(client, created["id"])
        assert result["artifacts"]["source-srt"] == str(source_srt)
        artifact = client.get(f"/api/jobs/{created['id']}/artifacts/source-srt")
        assert artifact.status_code == 200 and b"Hello" in artifact.content
        assert client.get(f"/api/jobs/{created['id']}/artifacts/arbitrary").status_code == 404
