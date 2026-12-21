"""The public name can change without creating another profile or protocol."""

import io
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

import nyx_ai_translator as package
from nyx_ai_translator import cli, core
from nyx_ai_translator.agent.cli import main as agent_main
from nyx_ai_translator.agent.mcp_server import build_server
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.credentials import SystemCredentialStore
from nyx_ai_translator.diagnostics import close_diagnostics, default_log_directory
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.ocr.config import default_component_dir
from nyx_ai_translator.playback import sessions
from nyx_ai_translator.storage import leases
from nyx_ai_translator.subtitles.credits import METADATA, receipt_path


def test_public_metadata_and_human_terminal_headings(monkeypatch, capsys):
    assert package.DISPLAY_NAME == core.DISPLAY_NAME == "SubNyx — AI Subtitle Translator"
    assert package.APP_NAME == core.APP_NAME == "Nyx-AI-Translator"
    assert package.__version__ == package.VERSION == core.VERSION
    assert core.default_config()["schema_version"] == 2
    assert METADATA == "NYX-TRANSLATION: generated-by=Nyx AI Translator; schema=1"

    monkeypatch.setattr(core, "prompt", lambda _: "7")
    core._interactive_menu(core.default_config())
    assert capsys.readouterr().out.strip().splitlines()[0] == f"{package.DISPLAY_NAME} v{package.VERSION}"
    monkeypatch.setattr(core, "check_requirements", lambda: {
        "python": "3.12", "python_ok": True, "packages": {}, "tools": {},
    })
    core.print_requirement_report()
    report = capsys.readouterr().out
    assert report.startswith(f"{package.DISPLAY_NAME} requirement check\n")
    assert "embedded subtitle: unavailable" in report


def test_version_survives_legacy_redirected_output(monkeypatch):
    stream = io.TextIOWrapper(io.BytesIO(), encoding="ascii", write_through=True)
    monkeypatch.setattr(sys, "stdout", stream)
    with pytest.raises(SystemExit) as result:
        cli.main(["--version"])
    assert result.value.code == 0
    assert stream.buffer.getvalue().decode().strip() == f"SubNyx - AI Subtitle Translator {core.VERSION}"


@pytest.mark.parametrize("windows", [True, False], ids=["windows", "xdg"])
def test_profile_and_local_state_paths(monkeypatch, tmp_path, windows):
    for name in ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setattr(core.platform, "system", lambda: "Windows" if windows else "Linux")
    # Simulate the lookup without changing the host's pathlib implementation.
    monkeypatch.setattr(leases, "sys", SimpleNamespace(platform="win32" if windows else "linux"))
    monkeypatch.setattr(sessions, "os", SimpleNamespace(name="nt" if windows else "posix", environ=os.environ))
    if windows:
        profile = tmp_path / "APPDATA" / "Nyx-AI-Translator"
        local = data = cache = tmp_path / "LOCALAPPDATA" / "Nyx-AI-Translator"
    else:
        profile = local = tmp_path / "XDG_CONFIG_HOME" / "nyx-ai-translator"
        data = tmp_path / "XDG_DATA_HOME" / "nyx-ai-translator"
        cache = tmp_path / "XDG_CACHE_HOME" / "nyx-ai-translator"
    assert core.config_path() == profile / "config.json"
    assert default_log_directory(core.config_dir()) == profile / "logs"
    assert leases.state_root(legacy=True) == profile
    assert leases.state_root() == local
    assert receipt_path() == local / "srt-receipts.json"
    assert default_component_dir() == data / "components" / "ocr"
    assert sessions.default_playback_cache_root() == cache / "playback"


def test_previous_keyring_accounts_are_read_without_writes(monkeypatch):
    entries = {
        ("Nyx-AI-Translator", "provider:openrouter:api-key"): "first",
        ("Nyx-AI-Translator", "provider:gemini:api-key"): "second",
    }
    vault = Mock(spec=["get_password"])
    vault.get_password.side_effect = lambda service, account: entries.get((service, account))
    store = SystemCredentialStore()
    monkeypatch.setattr(store, "_keyring", lambda: vault)
    assert store.get("openrouter") == "first"
    assert store.get("gemini") == "second"
    assert store.get("openai") == ""


def test_cli_and_gui_machine_identities(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(core, "load_config", core.default_config)
    monkeypatch.setattr(core, "check_requirements", lambda: {"python_ok": True, "tools": {}})
    try:
        assert cli.main(["--diagnostics", "--log-dir", str(tmp_path / "logs")]) == 0
        diagnostic = json.loads(capsys.readouterr().out)
        app = create_app(config_loader=core.default_config, job_db_path=tmp_path / "jobs.sqlite3")
        with TestClient(app, base_url="http://127.0.0.1") as client:
            assert client.get("/").status_code == 200
            assert "nyx_gui_session" in client.cookies
            bootstrap = client.get("/api/bootstrap").json()
            gui = client.get("/api/diagnostics").json()
    finally:
        close_diagnostics()
    for payload in (diagnostic, bootstrap, gui):
        assert payload["app"] == "Nyx-AI-Translator"
        assert payload["version"] == core.VERSION
    assert gui["gui_schema_version"] == bootstrap["schema_version"] == 2
    assert gui["database_schema_version"] == 5


@pytest.mark.parametrize("action,code,status", [("capabilities", 0, "completed"), ("inspect", 2, "failed")])
def test_agent_success_and_error_contracts(action, code, status):
    output = io.StringIO()
    service = AgentService(config_loader=core.default_config)
    assert agent_main([action], service=service, stdout=output, stderr=io.StringIO()) == code
    payload = json.loads(output.getvalue())
    assert payload["status"] == status
    assert payload["nyx_version"] == core.VERSION
    assert payload["schema_version"] == 1
    assert "subnyx_version" not in payload


def test_mcp_server_identity():
    assert build_server().name == "Nyx AI Translator"
