from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import jsonschema

from nyx_ai_translator import core
from nyx_ai_translator.agent.cli import main as agent_main
from nyx_ai_translator.agent.contracts import AGENT_EVENT_SCHEMA, AGENT_RESULT_SCHEMA, load_agent_schema
from nyx_ai_translator.agent.service import AgentService, _classify_error
from nyx_ai_translator.models import ProviderError, SubtitleTrack
from nyx_ai_translator.playback.proxy import MediaProbe


FIXTURES = Path(__file__).parent / "fixtures" / "gui"


def _config() -> dict[str, Any]:
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = "gate1-secret-canary"
    return cfg


def _invoke(
    arguments: list[str],
    *,
    service: AgentService | None = None,
    stdin_text: str = "",
) -> tuple[int, dict[str, Any], str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    code = agent_main(
        arguments,
        service=service,
        stdout=stdout,
        stderr=stderr,
        stdin=io.StringIO(stdin_text),
    )
    raw = stdout.getvalue()
    assert raw.count("\n") == 1
    payload = json.loads(raw)
    jsonschema.Draft202012Validator(load_agent_schema(AGENT_RESULT_SCHEMA)).validate(payload)
    return code, payload, raw, stderr.getvalue()


def test_gate1_capabilities_is_one_secret_free_json_document():
    code, payload, raw, stderr = _invoke(
        ["capabilities"],
        service=AgentService(config_loader=_config),
    )
    assert code == 0
    assert payload["status"] == "completed"
    assert "translate" in payload["result"]["actions"]
    assert payload["usage"]["provider_requests"] == 0
    assert "gate1-secret-canary" not in raw
    assert stderr == ""


def test_gate1_conventional_help_returns_machine_readable_capabilities():
    code, payload, _raw, stderr = _invoke(
        ["--help"], service=AgentService(config_loader=_config),
    )
    assert code == 0
    assert payload["status"] == "completed"
    assert "translate" in payload["result"]["actions"]
    assert stderr == ""


def test_gate1_invalid_arguments_are_typed_json_not_argparse_text():
    code, payload, _raw, stderr = _invoke(["inspect"])
    assert code == 2
    assert payload["status"] == "failed"
    assert payload["error"]["code"] == "invalid_request"
    assert "required" in payload["error"]["message"]
    assert stderr == ""


def test_gate1_action_payloads_reject_unknown_fields():
    request = json.dumps(
        {
            "schema_version": 1,
            "action": "capabilities",
            "payload": {"typo": True},
            "request_id": "strict-payload",
            "idempotency_key": None,
        }
    )
    code, payload, _raw, _stderr = _invoke(
        ["--request", "-"],
        service=AgentService(config_loader=_config),
        stdin_text=request,
    )
    assert code == 2
    assert payload["error"]["code"] == "invalid_input"
    assert "unknown capabilities option" in payload["error"]["message"]


def test_gate1_inspect_and_estimate_do_not_call_provider(tmp_path):
    calls: list[str] = []

    def forbidden_translator(*args: Any, **kwargs: Any) -> Path:
        calls.append("provider")
        raise AssertionError("provider must not run")

    service = AgentService(config_loader=_config, translator=forbidden_translator)
    source = tmp_path / "sample.srt"
    source.write_text((FIXTURES / "tiny.en.srt").read_text(encoding="utf-8"), encoding="utf-8")
    inspect_code, inspected, _raw, _err = _invoke(
        ["inspect", "--input", str(source)],
        service=service,
    )
    estimate_code, estimated, _raw, _err = _invoke(
        ["estimate", "--input", str(source), "--to", "ar"],
        service=service,
    )
    assert inspect_code == estimate_code == 0
    assert inspected["result"]["text_unit_count"] == 3
    assert estimated["result"]["units"] == 3
    assert estimated["usage"]["provider_requests"] == 0
    assert calls == []


def test_gate1_ass_inspection_counts_dialogue_events_as_cues():
    code, payload, _raw, _stderr = _invoke(
        ["inspect", "--input", str(FIXTURES / "tiny.en.ass")],
        service=AgentService(config_loader=_config),
    )
    assert code == 0
    assert payload["result"]["format"] == "ass"
    assert payload["result"]["cue_count"] == 3
    assert payload["result"]["text_unit_count"] == 3


def test_gate1_image_inspection_reports_recoverable_ocr_requirement(tmp_path):
    source = tmp_path / "sample.sup"
    source.write_bytes(b"PG")
    code, payload, _raw, _stderr = _invoke(
        ["inspect", "--input", str(source)],
        service=AgentService(config_loader=_config),
    )
    assert code == 0
    assert payload["result"]["input_type"] == "image-subtitle"
    assert payload["result"]["requires_ocr"] is True
    assert payload["result"]["ocr_language_source"] == "user-confirmed"


def test_missing_media_probe_is_a_local_readiness_failure(monkeypatch, tmp_path):
    from nyx_ai_translator.media.probe import ffprobe_subtitle_tracks

    source = tmp_path / "sample.mkv"
    source.write_bytes(b"video")
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks",
                        lambda path: ffprobe_subtitle_tracks(path, find_executable_func=lambda _: None))
    code, payload, _raw, _stderr = _invoke(
        ["inspect", "--input", str(source)], service=AgentService(config_loader=_config),
    )
    assert code == 3
    assert payload["error"]["code"] == "media_tool_missing"
    assert payload["error"]["required_action"] == {"type": "locate_media_tool", "tool": "ffprobe"}
    assert payload["error"]["recoverable"] is True


def test_gate1_video_inspection_returns_track_identifiers(monkeypatch, tmp_path):
    source = tmp_path / "sample.mkv"
    source.write_bytes(b"video")
    monkeypatch.setattr(
        core,
        "ffprobe_subtitle_tracks",
        lambda _path: [
            SubtitleTrack(
                global_index=2,
                subtitle_ordinal=0,
                matroska_track_id=4,
                codec="ass",
                language="eng",
                title="Dialogue",
            )
        ],
    )
    monkeypatch.setattr(
        "nyx_ai_translator.agent.service.probe_media",
        lambda _path: MediaProbe("matroska", 2.0, 5, "h264", "aac", 320, 180),
    )
    code, payload, _raw, _stderr = _invoke(
        ["inspect", "--input", str(source)],
        service=AgentService(config_loader=_config),
    )
    assert code == 0
    track = payload["result"]["tracks"][0]
    assert track["global_index"] == 2
    assert track["subtitle_ordinal"] == 0
    assert track["matroska_track_id"] == 4
    assert track["kind"] == "text"
    playback = payload["result"]["playback_review"]
    assert playback["route"] == "remux"
    assert playback["discovery"]["tracks"][0]["origin"] == "embedded"
    assert playback["save_behavior"] == "separate-reviewed-copy"
    assert playback["provider_requests"] == 0


def test_gate1_translate_separates_json_progress_and_jsonl_events(tmp_path):
    source = tmp_path / "sample.ass"
    source.write_text((FIXTURES / "tiny.en.ass").read_text(encoding="utf-8"), encoding="utf-8")
    events = tmp_path / "events.jsonl"

    def fake_translator(
        input_path: Path,
        source_language: str,
        target_language: str,
        provider: str,
        cfg: dict[str, Any],
        **kwargs: Any,
    ) -> Path:
        assert source_language == "auto"
        assert target_language == "ar"
        assert provider == "openrouter"
        assert cfg["providers"]["openrouter"]["model"] == "fake/model"
        kwargs["progress"]("Translating batch 1/1 gate1-secret-canary")
        kwargs["usage"].record(
            provider,
            "fake/model",
            0.25,
            {"usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}},
        )
        kwargs["trace"].update({"input_type": "subtitle", "professional_qa": {"issues": []}})
        output = input_path.with_name(f"{input_path.stem}.{target_language}{input_path.suffix}")
        output.write_text(input_path.read_text(encoding="utf-8"), encoding="utf-8")
        return output

    service = AgentService(config_loader=_config, translator=fake_translator)
    code, payload, raw, stderr = _invoke(
        [
            "translate",
            "--input",
            str(source),
            "--to",
            "ar",
            "--provider",
            "openrouter",
            "--model",
            "fake/model",
            "--events-jsonl",
            str(events),
        ],
        service=service,
    )
    assert code == 0
    assert payload["usage"]["request_count"] == 1
    assert payload["usage"]["total_tokens"] == 30
    assert payload["artifacts"][0]["path"].endswith(".ar.ass")
    assert payload["artifacts"][0]["media_type"] == "text/x-ssa"
    assert "Translating batch 1/1" in stderr
    assert "[REDACTED]" in stderr
    assert "Translating batch" not in raw
    lines = events.read_text(encoding="utf-8").splitlines()
    assert "gate1-secret-canary" not in raw + stderr + "".join(lines)
    assert "[REDACTED]" in lines[0]
    assert len(lines) == 1
    jsonschema.Draft202012Validator(load_agent_schema(AGENT_EVENT_SCHEMA)).validate(json.loads(lines[0]))
    assert json.loads(lines[0])["request_id"] == payload["request_id"]


def test_gate1_request_json_from_stdin_uses_same_contract():
    request = json.dumps(
        {
            "schema_version": 1,
            "action": "capabilities",
            "payload": {},
            "request_id": "stdin-request",
            "idempotency_key": None,
        }
    )
    code, payload, _raw, _stderr = _invoke(
        ["--request", "-"],
        service=AgentService(config_loader=_config),
        stdin_text=request,
    )
    assert code == 0
    assert payload["request_id"] == "stdin-request"


def test_gate1_provider_listing_exposes_presence_not_credentials():
    code, payload, raw, _stderr = _invoke(
        ["providers"],
        service=AgentService(config_loader=_config),
    )
    assert code == 0
    openrouter = next(item for item in payload["result"]["providers"] if item["canonical"] == "openrouter")
    assert openrouter["has_api_key"] is True
    assert "api_key" not in openrouter
    assert "gate1-secret-canary" not in raw


def test_gate1_model_discovery_is_bounded_and_paginated():
    def fake_get(_url: str, **_kwargs: Any) -> dict[str, Any]:
        return {
            "data": [
                {"id": f"model-{index}", "name": f"Model {index}"}
                for index in range(120)
            ]
        }

    code, payload, _raw, _stderr = _invoke(
        ["models", "--provider", "openrouter", "--offset", "10", "--limit", "20"],
        service=AgentService(config_loader=_config, json_getter=fake_get),
    )
    assert code == 0
    result = payload["result"]
    assert result["count"] == 120
    assert len(result["models"]) == 20
    assert result["models"][0]["id"] == "model-10"
    assert result["has_more"] is True


def test_gate1_exception_groups_map_to_stable_process_exit_codes():
    samples = [
        (ValueError("bad input"), 2, "invalid_input"),
        (ProviderError("authentication", "bad key"), 3, "provider_not_configured"),
        (ProviderError("rate-limit", "slow down", True), 4, "rate_limited"),
        (RuntimeError("translation failed validation"), 5, "translation_failed"),
        (RuntimeError("unexpected failure"), 70, "internal_error"),
    ]
    for exc, expected_exit, expected_code in samples:
        code, exit_code, _recoverable, _action = _classify_error(exc)
        assert int(exit_code) == expected_exit
        assert code.value == expected_code


def test_gate1_subprocess_entrypoint_dispatches_without_legacy_parser_noise():
    completed = subprocess.run(
        [sys.executable, "-m", "nyx_ai_translator", "agent", "capabilities"],
        cwd=Path(__file__).parents[1],
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0
    assert completed.stderr == ""
    payload = json.loads(completed.stdout)
    assert payload["status"] == "completed"
    assert payload["result"]["transport"]["stdout"] == "one JSON result"
