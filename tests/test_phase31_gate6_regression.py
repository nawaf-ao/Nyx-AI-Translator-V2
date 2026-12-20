"""Final cross-surface checks. See the Phase 31 ledger for the full-suite matrix."""
import asyncio
from datetime import datetime
import io
import json
import platform
import shutil
import socket
import time
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent.cli import main as agent_main
from nyx_ai_translator.agent.mcp_server import build_server
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.app import create_app
from phase31_support import FIXTURES, ForbiddenAttempt, cue_signature, estimate_guard, inventory
from scripts import verify_phase31_estimates as verify
from scripts.build_publish_staging import GENERATED_FILES, ROOT_DIRECTORIES, ROOT_FILES


def test_qualification_through_all_entry_points(tmp_path, capsys):
    summary = verify.qualify(FIXTURES / "ten.srt", tmp_path)
    assert summary["before"] == summary["after"] and summary["before"]["cues"] == 10
    assert "enforced by guard" in summary["attempts_basis"]
    assert not any(summary["attempts"].values())
    assert summary["durable_jobs"] == 2 and summary["retry_reused"]
    assert summary["gui"]["folder"] == summary["gui"]["subtitle"]
    run = tmp_path / summary["run"]
    assert len(list(run.glob("estimates/*.json"))) == 2
    assert len(list(run.glob("evidence/*.jsonl"))) == 3
    assert not list(run.rglob("*.srt"))
    captured = capsys.readouterr()
    for item in [captured.out, captured.err, *(p.read_text(encoding="utf-8") for p in run.rglob("*") if p.is_file())]:
        assert "Beacon-SRT" not in item


def test_flag_required_and_run_collision_is_non_destructive(tmp_path, monkeypatch):
    with pytest.raises(SystemExit) as exc:
        verify.main(["--input", str(FIXTURES / "ten.srt")])
    assert exc.value.code == 2
    fixed = datetime(2026, 1, 1)
    monkeypatch.setattr(verify, "datetime", Mock(now=lambda: fixed))
    occupied = tmp_path / fixed.strftime("%Y-%m-%d_%H%M%S")
    occupied.mkdir()
    (occupied / "TEST_REPORT.md").write_bytes(b"prior")
    before = inventory(tmp_path)
    with pytest.raises(FileExistsError):
        verify.qualify(FIXTURES / "ten.srt", tmp_path)
    assert inventory(tmp_path) == before


@pytest.mark.parametrize("kind", ["dispatch", "transport"])
def test_qualification_detects_swallowed_attempts(tmp_path, monkeypatch, kind):
    def swallowed(*args):
        try:
            if kind == "transport":
                socket.getaddrinfo("offline.invalid", 443)
            else:
                core.translate_input_file()
        except ForbiddenAttempt:
            pass
        return {}

    monkeypatch.setattr(verify, "_exercise", swallowed)
    with pytest.raises(ForbiddenAttempt):
        verify.qualify(FIXTURES / "ten.srt", tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("ext", ["srt", "ass", "ssa", "vtt"])
def test_mcp_and_agent_cli_keep_signatures_and_identity(tmp_path, monkeypatch, ext):
    platform.system()
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "profile")
    source = tmp_path / f"ten.{ext}"
    shutil.copyfile(FIXTURES / source.name, source)
    original = source.read_bytes(), cue_signature(source)
    deny = Mock(side_effect=AssertionError("unexpected dispatch"))
    service = AgentService(config_loader=core.default_config, translator=deny, allowed_roots=[tmp_path])
    with estimate_guard():
        output = io.StringIO()
        assert agent_main(["--request-id", "match", "estimate", "--input", str(source), "--to", "ar",
                           "--events-jsonl", str(tmp_path / "progress.jsonl")],
                          service=service, stdout=output, stderr=io.StringIO()) == 0
        response = json.loads(output.getvalue())
        _, result = asyncio.run(build_server(lambda: service).call_tool("nyx_estimate_translation", {
            "request_id": "match", "job": {"input_path": str(source), "target_languages": ["ar"]},
        }))
        assert result["request_id"] == response["request_id"] == "match"
        assert result["result"] == response["result"] and result["result"]["units"] == 10
        assert result["usage"]["provider_requests"] == 0 and "preview" not in result["result"]["input_encoding"]
    deny.assert_not_called()
    assert original == (source.read_bytes(), cue_signature(source))


def test_privacy_check_rejects_persisted_dialogue(tmp_path):
    path = tmp_path / "events.jsonl"
    source = FIXTURES / "ten.srt"
    path.write_bytes(source.read_bytes())
    with pytest.raises(verify.VerificationError, match="dialogue"):
        verify._privacy(source, [path])


@pytest.mark.parametrize("kind", ["folder", "mkv", "sup"])
def test_mcp_rejects_unsupported_saved_estimates_before_launch(tmp_path, monkeypatch, kind):
    platform.system()
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "profile")
    source = tmp_path / ("folder" if kind == "folder" else "input." + kind)
    if kind == "folder":
        source.mkdir()
        shutil.copyfile(FIXTURES / "ten.srt", source / "ten.srt")
    else:
        source.write_bytes(b"synthetic")
    deny = Mock(side_effect=AssertionError("unexpected execution"))
    service = AgentService(
        config_loader=core.default_config, translator=deny, allowed_roots=[tmp_path],
        job_manager_factory=lambda: verify.AgentJobManager(
            config_loader=core.default_config, translator=deny, folder_translator=deny,
            db_path=tmp_path / "jobs.sqlite3", worker_launcher=deny,
        ),
    )
    with estimate_guard():
        _, result = asyncio.run(build_server(lambda: service).call_tool("nyx_start_translation", {
            "job": {"input_path": str(source), "estimate_only": True,
                    "artifact_directory": str(tmp_path / "reports")},
            "idempotency_key": "unused",
        }))
        assert result["error"]["code"] == "invalid_input" and not (tmp_path / "reports").exists()
    deny.assert_not_called()


def test_jobs_estimate_again_preserves_saved_intent(tmp_path, monkeypatch):
    platform.system()
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "profile")
    path = tmp_path / "ten.srt"
    shutil.copyfile(FIXTURES / path.name, path)
    deny = Mock(side_effect=AssertionError("unexpected translation"))
    with estimate_guard():
        app = create_app(config_loader=core.default_config, job_db_path=tmp_path / "jobs.db",
                         translator=deny, folder_translator=deny)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            client.get("/").raise_for_status()

            def complete(response):
                response.raise_for_status()
                url = "/api/jobs/" + response.json()["id"]
                deadline = time.monotonic() + 5
                while True:
                    job = client.get(url).json()
                    if job["state"] == "completed":
                        break
                    assert job["state"] in {"created", "queued", "scanning", "validating"}
                    assert time.monotonic() < deadline
                    time.sleep(0.01)
                assert job["summary"]["estimate_only"] is True and job["output_path"] is None
                assert job["usage"]["estimate"]["units"] == 10
                assert [e["state"] for e in job["events"]] == [
                    "created", "queued", "scanning", "validating", "completed",
                ]
                return job

            first = complete(client.post("/api/jobs", json={"input_path": str(path), "estimate_only": True}))
            original = (tmp_path / "ten.nyx-estimate.json").read_bytes()
            again = complete(client.post("/api/jobs/" + first["id"] + "/retry", json={}))
            assert first["id"] != again["id"]
            assert again["report_path"] == str(tmp_path / "ten.nyx-estimate.2.json")
            assert (tmp_path / "ten.nyx-estimate.json").read_bytes() == original
    deny.assert_not_called()
    assert list(tmp_path.glob("*.srt")) == [path]


def test_phase31_docs_and_qualification_checks():
    root = verify.ROOT
    guides = ["AGENT_INTEGRATION", "DIAGNOSTICS_AND_SUPPORT", "WEB_GUI_GUIDE", "PROVIDER_STATUS"]
    files = [root / "README.md", root / "CHANGELOG.md",
             *(root / "docs" / f"{guide}.md" for guide in guides)]
    guide_folders = [root / "docs"]
    marker = root / "PUBLISH_ALLOWLIST.json"
    if marker.is_file():
        # The public stage deliberately excludes the private agent kit.
        allowlist = json.loads(marker.read_text(encoding="utf-8"))
        assert allowlist == {
            "schema_version": 1,
            "root_files": list(ROOT_FILES),
            "root_directories": list(ROOT_DIRECTORIES),
            "generated_files": list(GENERATED_FILES),
        }
        assert "agent-kits" not in allowlist["root_directories"]
        manifest = (root / "PUBLISH_MANIFEST.sha256").read_text(encoding="utf-8")
        paths = {line.split("  ", 1)[1] for line in manifest.splitlines()}
        assert marker.name in paths
        assert not any(path.startswith("agent-kits/") for path in paths)
        assert not (root / "agent-kits").exists()
    else:
        kit = root / "agent-kits" / "openclaw-v0.14.1"
        files.extend(kit.rglob("*.md"))
        guide_folders.append(kit / "reference")
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert not any(marker in text for marker in ("\ufffd", "\u00e2\u20ac", "\u00c3", "\u00c2")), path
        assert text.count("```") % 2 == 0, path
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    heading = "## 0.20.0 — 2026-12-17"
    assert changelog.count(heading) == 1
    release = changelog.split(heading, 1)[1].split("\n## ", 1)[0]
    for phase in range(31, 40):
        assert f"### Phase {phase}" in release
    for folder in guide_folders:
        guide = (folder / "AGENT_INTEGRATION.md").read_text(encoding="utf-8")
        for term in ("prepared_input_temporary", "choose_new_events_path", "--timeout-seconds 0",
                     "output_exists", "runnable", "estimate_only", "artifact_directory"):
            assert term in guide
    ci = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "node --test tests/phase31_ocr_consent.test.cjs" in ci
