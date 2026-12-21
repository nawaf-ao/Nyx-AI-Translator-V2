"""Offline startup and interrupted menu paths."""

import io
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from nyx_ai_translator import cli, core
from nyx_ai_translator.subtitle_encoding import SubtitleEncodingUncertain


@pytest.mark.parametrize("missing", ["mcp", "mcp.server", "unrelated_dependency"])
def test_mcp_launcher_only_diagnoses_missing_optional_package(tmp_path, missing):
    # Simulate a missing package or an import failure inside an installed SDK.
    (tmp_path / "mcp.py").write_text(
        f"raise ModuleNotFoundError('missing {missing}', name={missing!r})\n", encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-m", "nyx_ai_translator.agent.mcp_server"],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        input="", capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 1
    assert not result.stdout
    if missing == "mcp":
        assert "Traceback" not in result.stderr
        assert "SubNyx MCP requires the optional mcp package" in result.stderr
        assert 'python -m pip install "nyx-ai-translator[agent]"' in result.stderr
        assert 'python -m pip install ".[agent]"' in result.stderr
    else:
        assert f"ModuleNotFoundError: missing {missing}" in result.stderr
        assert "[agent]" not in result.stderr


@pytest.fixture
def menu(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg = core.default_config()
    monkeypatch.setattr(core, "load_config", lambda: cfg)
    monkeypatch.setattr(core, "configure_diagnostics", lambda *a, **kw: None)
    unexpected = Mock(side_effect=lambda *a, **kw: pytest.fail("Unexpected menu action"))
    for action in ("translate_input_file", "save_config", "install_system_dependencies", "export_support_bundle"):
        monkeypatch.setattr(core, action, unexpected)
    monkeypatch.setattr(core.provider_discovery, "discover_models", unexpected)
    yield cfg
    unexpected.assert_not_called()


@pytest.mark.parametrize(("answers", "last_prompt"), [
    ("", "Choice"),
    ("\ninvalid\n7\n", "[7] Exit"),
    ("4\n", "[7] Back"),
    ("4\n6\n4\n", "OpenRouter reviewer model"),
    ("4\n2\n2\n1\n", "Change model?"),
    ("6\n", "Optional .zip path"),
    ("1\nclip.mkv\n", "Install ffprobe/ffmpeg"),
    ("2\nclip.srt\nen\nfr\n1\n", "Free online translation:"),
    ("3\nclip.sup\ny\nEnglish\n", "OCR engine"),
])
def test_menu_pipe_exits_without_accepting_unanswered_defaults(menu, monkeypatch, capsys, answers, last_prompt):
    for name in ("clip.mkv", "clip.srt", "clip.sup"):
        Path(name).touch()
    monkeypatch.setattr(core, "ensure_embedded_dependencies", Mock(side_effect=RuntimeError("missing ffmpeg")))
    monkeypatch.setattr(sys, "stdin", io.StringIO(answers))
    assert cli.main([]) == 0
    captured = capsys.readouterr()
    assert last_prompt in captured.out
    assert not captured.err
    assert "Invalid OCR settings" not in captured.out
    assert "EOF" not in captured.out


@pytest.mark.parametrize(("error", "code"), [(EOFError, 0), (KeyboardInterrupt, 130)])
@pytest.mark.parametrize("at_confirmation", [False, True])
def test_partial_provider_edit_keeps_credentials_and_endpoint(menu, monkeypatch, capsys, error, code, at_confirmation):
    provider = menu["providers"]["libretranslate"]
    provider["api_key"] = "synthetic"
    original = provider.copy()
    answers = ["4", "1", "1", "https://new.invalid", error]
    monkeypatch.setattr("builtins.input", Mock(side_effect=answers))
    secret = Mock(return_value="", side_effect=None if at_confirmation else error)
    monkeypatch.setattr(core.getpass, "getpass", secret)
    assert cli.main([]) == code
    secret.assert_called_once()
    assert menu["providers"]["libretranslate"] == original
    captured = capsys.readouterr()
    assert "synthetic" not in captured.out + captured.err


def test_eof_during_encoding_choice_does_not_retry_or_report_translation_failure(menu, monkeypatch, capsys):
    Path("clip.srt").touch()
    translate = Mock(side_effect=SubtitleEncodingUncertain("uncertain"))
    monkeypatch.setattr(core, "translate_input_file", translate)
    monkeypatch.setattr(sys, "stdin", io.StringIO("2\nclip.srt\nen\nfr\n4\n"))
    assert cli.main([]) == 0
    translate.assert_called_once()
    out = capsys.readouterr().out
    assert "Source encoding" in out
    assert "translation failed" not in out


def test_translation_eof_is_still_a_failure_and_returns_to_menu(menu, monkeypatch, capsys):
    Path("clip.srt").touch()
    translate = Mock(side_effect=EOFError("truncated data"))
    monkeypatch.setattr(core, "translate_input_file", translate)
    prompts = Mock(side_effect=["2", "clip.srt", "en", "fr", "4", "7"])
    monkeypatch.setattr(core, "prompt", prompts)
    assert cli.main([]) == 0
    translate.assert_called_once()
    assert prompts.call_count == 6
    out = capsys.readouterr().out
    assert "translation failed" in out and "truncated data" in out
