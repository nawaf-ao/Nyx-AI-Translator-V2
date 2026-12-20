from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.subtitles import parse_subtitle_text
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.providers.protocol import translation_prompt
from nyx_ai_translator.pipeline.qa import align_protected_style_translation, refine_arabic_media_translation


def gate2_config() -> dict:
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(
        enabled=True, api_key="gate2-super-secret", model="openai/gpt-4o-mini",
    )
    return cfg


def subtitle(tmp_path: Path, suffix: str = ".srt") -> Path:
    path = tmp_path / f"tiny.en{suffix}"
    if suffix == ".srt":
        path.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    else:
        path.write_text("subtitle fixture", encoding="utf-8")
    return path


def wait_for_job(client: TestClient, job_id: str, timeout: float = 2.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = client.get(f"/api/jobs/{job_id}").json()
        if payload["state"] in {"completed", "failed"}:
            return payload
        time.sleep(0.01)
    raise AssertionError("GUI job did not finish")


def job_payload(path: Path, **changes) -> dict:
    payload = {
        "input_mode": "subtitle",
        "input_path": str(path),
        "source_language": "auto",
        "target_languages": ["ar"],
        "provider": "openrouter",
        "model": "openai/gpt-4o",
        "quality": "refined",
        "overwrite": False,
        "report_json": True,
    }
    payload.update(changes)
    return payload


def test_gate2_shell_exposes_regular_user_translation_controls(tmp_path):
    app = create_app(session_token="gate2", config_loader=gate2_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.get("/")
        assert response.status_code == 200
        for text in ("Languages and translator", "From", "To", "Translator", "Quality", "Start translation"):
            assert text in response.text
        assert 'type="file"' not in response.text


def test_external_job_runs_in_background_uses_config_copy_and_serves_artifacts(tmp_path):
    source = subtitle(tmp_path)
    observed = {}

    def fake_translate(path, source_language, target_language, provider, cfg, **kwargs):
        observed.update(path=path, source=source_language, target=target_language, provider=provider, cfg=cfg, kwargs=kwargs)
        kwargs["progress"]("Translating chunk 1/1 (1 subtitle text units)")
        kwargs["usage"].record(provider, cfg["providers"][provider]["model"], 0.01, {"usage": {"total_tokens": 12}})
        output = path.with_name("tiny.ar.srt")
        output.write_text("\ufeff1\n00:00:01,000 --> 00:00:02,000\nمرحبًا\n", encoding="utf-8")
        kwargs["trace"]["test"] = "passed"
        return output

    app = create_app(session_token="gate2", config_loader=gate2_config, translator=fake_translate)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        created = client.post("/api/jobs", json=job_payload(source))
        assert created.status_code == 200
        job = wait_for_job(client, created.json()["id"])
        assert job["state"] == "completed"
        assert job["progress_current"] == job["progress_total"] == 1
        assert job["usage"]["total_tokens"] == 12
        assert Path(job["output_path"]).read_bytes().startswith(b"\xef\xbb\xbf")
        assert Path(job["report_path"]).is_file()
        report = json.loads(Path(job["report_path"]).read_text(encoding="utf-8"))
        assert report["trace"] == {"test": "passed"}
        assert "gate2-super-secret" not in json.dumps(report)
        assert client.get(f"/api/jobs/{job['id']}/artifacts/output").status_code == 200
        assert client.get(f"/api/jobs/{job['id']}/artifacts/report").status_code == 200

    assert observed["path"] == source.resolve()
    assert observed["source"] == "auto" and observed["target"] == "ar"
    assert observed["provider"] == "openrouter"
    assert observed["cfg"]["providers"]["openrouter"]["model"] == "openai/gpt-4o"
    assert observed["cfg"]["general"]["default_quality"] == "refined"
    assert gate2_config()["providers"]["openrouter"]["model"] == "openai/gpt-4o-mini"


def test_reload_reconnects_while_server_side_job_continues(tmp_path):
    source = subtitle(tmp_path)
    release = threading.Event()

    def delayed(path, _source, _target, _provider, _cfg, **kwargs):
        kwargs["progress"]("Translating chunk 1/2 (1 subtitle text units)")
        assert release.wait(1.0)
        output = path.with_name("tiny.ar.srt")
        output.write_text("\ufefftranslated", encoding="utf-8")
        return output

    app = create_app(session_token="gate2", config_loader=gate2_config, translator=delayed)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        created = client.post("/api/jobs", json=job_payload(source, report_json=False)).json()
        time.sleep(0.03)
        assert client.get("/").status_code == 200
        running = client.get(f"/api/jobs/{created['id']}").json()
        assert running["state"] == "translating"
        release.set()
        assert wait_for_job(client, created["id"])["state"] == "completed"


def test_job_validation_rejects_wrong_modes_formats_targets_and_unknown_options(tmp_path):
    source = subtitle(tmp_path)
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"media")
    image = tmp_path / "image.sup"
    image.write_bytes(b"pgs")
    app = create_app(session_token="gate2", config_loader=gate2_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        assert client.post("/api/jobs", json=job_payload(media, input_mode="folder")).status_code == 400
        assert client.post("/api/jobs", json=job_payload(image)).status_code == 200
        assert client.post("/api/jobs", json=job_payload(source, target_languages=["ar", "AR"])).status_code == 400
        assert client.post("/api/jobs", json={**job_payload(source), "api_key": "forbidden"}).status_code == 400


def test_job_reads_require_session_cookie_and_unknown_artifacts_are_closed(tmp_path):
    app = create_app(session_token="gate2", config_loader=gate2_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/jobs/missing").status_code == 403
        client.get("/")
        assert client.get("/api/jobs/missing").status_code == 404
        assert client.get("/api/jobs/missing/artifacts/output").status_code == 404
        assert client.get("/api/jobs/missing/artifacts/arbitrary").status_code == 404


def test_provider_failure_is_terminal_and_redacts_configured_secret(tmp_path):
    source = subtitle(tmp_path)

    def failed(*_args, **_kwargs):
        raise RuntimeError("upstream rejected gate2-super-secret")

    app = create_app(session_token="gate2", config_loader=gate2_config, translator=failed)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        created = client.post("/api/jobs", json=job_payload(source)).json()
        job = wait_for_job(client, created["id"])
        assert job["state"] == "failed"
        assert "[redacted]" in job["error"]
        assert "gate2-super-secret" not in json.dumps(job)


def test_all_gate2_text_extensions_are_accepted_before_provider_work(tmp_path):
    calls = []

    def fake(path, *_args, **_kwargs):
        calls.append(path.suffix)
        output = path.with_name(path.stem + ".ar" + path.suffix)
        output.write_text("\ufeffok", encoding="utf-8")
        return output

    app = create_app(session_token="gate2", config_loader=gate2_config, translator=fake)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        ids = [client.post("/api/jobs", json=job_payload(subtitle(tmp_path, ext), report_json=False)).json()["id"] for ext in (".srt", ".ass", ".ssa", ".vtt", ".webvtt")]
        assert all(wait_for_job(client, job_id)["state"] == "completed" for job_id in ids)
    assert sorted(calls) == [".ass", ".srt", ".ssa", ".vtt", ".webvtt"]


def test_ssa_parser_preserves_ssa_output_extension():
    document = parse_subtitle_text(
        "[Events]\nFormat: Marked, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: Marked=0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Hello\n",
        ".ssa",
    )
    assert document.format == "ass"
    assert document.output_ext == ".ssa"


def test_multilingual_prompt_keeps_styling_attached_to_the_same_words():
    messages = translation_prompt(
        [TranslationUnit("1", "The <TAG_1>storm<TAG_2> is near.", "")],
        "auto",
        "Arabic",
    )
    # The span belongs to the translated words, not to their source offsets.
    assert "keep the translation of styled words inside their matching tags" in messages[0]["content"]
    assert "verbatim and in order" in messages[0]["content"]


def test_arabic_refinement_preserves_model_words_around_style_span():
    translated = "عاصفة <TAG_2>العاصفة<TAG_3> تقترب."
    assert refine_arabic_media_translation("The storm is getting closer.", translated, "ar") == translated
    intentional = "لا <TAG_2>لا<TAG_3> تفعل ذلك."
    assert refine_arabic_media_translation("No, do not do that.", intentional, "ar") == intentional


def test_refined_style_alignment_moves_pair_to_independently_translated_phrase():
    wrong = "العاصفة <TAG_2>تقترب<TAG_3>."
    assert align_protected_style_translation(wrong, "<TAG_2>", "<TAG_3>", "العاصفة") == "<TAG_2>العاصفة<TAG_3> تقترب."
    assert align_protected_style_translation(wrong, "<TAG_2>", "<TAG_3>", "عاصفة") == "<TAG_2>العاصفة<TAG_3> تقترب."
