"""Folder flags must never turn a cost preview into a translation."""

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from nyx_ai_translator import cli, core, diagnostics
from phase31_support import estimate_guard, inventory
from test_phase33_gate2 import fields, route as offline_route, rows
from test_phase40_cli import video as offline_video

route = offline_route
video = offline_video
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(("options", "required"), [
    (["--folder", "in", "--estimate-cost"], "--estimate-cost"),
    (["--estimate-only", "--folder=in"], "--estimate-only"),
    (["--estimate-cost", "--folder", "in", "--estimate-cost", "--resume"], "--estimate-cost"),
    (["--folder", "in", "--estimate-only", "--estimate-cost", "--overwrite"], "--estimate-only"),
    (["--estimate-cost", "--estimate-only", "--folder", "in", "--targets", "ar,fr"], "--estimate-cost"),
    (["--fold=in", "--estimate-c", "--resume-run", "prior"], "--estimate-cost"),
    (["--estimate-o", "--folder", "in", "--provider-self-test", "--yes"], "--estimate-only"),
    (["--resume-run", "prior", "--estimate-cost", "--video", "clip.mkv"], "--estimate-cost"),
    (["--subtitle", "in/a.srt", "--estimate-cost", "--folder", "in"], "--estimate-cost"),
    (["--folder=in", "--video", "clip.mkv", "--estimate-cost", "--track", "auto"], "--estimate-cost"),
    (["--folder", "in", "--subtitle", "in/a.srt"], "--subtitle"),
    (["--video", "clip.mkv", "--folder", "in"], "--video"),
    (["--folder", "in", "--checkpoint-dir=progress"], "--checkpoint-dir"),
    (["--checkpoint-dir", "progress", "--resume", "--folder", "in", "--overwrite"], "--checkpoint-dir"),
    (["--folder", "in", "--resume-run", "prior", "--checkpoint-dir", ""], "--checkpoint-dir"),
])
def test_invalid_folder_options_stop_before_setup(tmp_path, monkeypatch, capsys, options, required):
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "a.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\nOpen the door.\n", encoding="utf-8")
    (tmp_path / "clip.mkv").write_bytes(b"synthetic video")
    before = inventory(tmp_path)
    forbidden = Mock(side_effect=AssertionError("unexpected setup, input, or execution"))
    with estimate_guard(), monkeypatch.context() as patch:
        for name in ("load_config", "configure_diagnostics", "provider_setup_status", "interactive",
                     "prepare_estimate_input", "estimate_file", "ffprobe_subtitle_tracks",
                     "extract_embedded_subtitle", "BatchManifest", "translate_folder", "translate_input_file"):
            patch.setattr(core, name, forbidden)
        patch.setattr("builtins.input", forbidden)
        with pytest.raises(SystemExit) as error:
            cli.main([*options, "--to", "fr", "--run-dir", "run", "--report-json", "--review-html"])
    forbidden.assert_not_called()
    assert error.value.code == 2
    output = capsys.readouterr()
    reason = output.err.split("error: ")[-1]
    assert required in reason and "--folder" in reason and not output.out
    if required.startswith("--estimate"):
        assert "--subtitle" in reason and "--video" in reason and "Web GUI" in reason
    if required == "--checkpoint-dir":
        assert "--run-dir" in reason and "--resume" in reason
    assert inventory(tmp_path) == before


@pytest.mark.parametrize("options", [
    ["--estimate-cost", "--folder=in", "--targets", "ar,fr"],
    ["--folder", "in", "--resume", "--estimate-only", "--estimate-cost"],
    ["--folder", "in", "--estimate-only", "--estimate-only"],
    ["--resume", "--folder=in", "--checkpoint-dir=elsewhere"],
])
def test_folder_usage_error_in_fresh_process_with_saved_defaults(tmp_path, monkeypatch, options):
    for variable in ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(variable, str(tmp_path / "profile"))
    config = core.default_config()
    config["general"].update(default_provider="argos", default_target_language="fr",
                             overwrite_existing=True, default_report_json=True)
    core.config_dir().mkdir(parents=True)
    core.config_path().write_text(json.dumps(config), encoding="utf-8")
    # The subprocess sees no media even if a regression bypasses the argument guard.
    (tmp_path / "in").mkdir()
    before = inventory(tmp_path)
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONUTF8="1")
    result = subprocess.run(
        [sys.executable, "-B", "-m", "nyx_ai_translator", *options, "--to", "fr",
         "--run-dir", "run", "--log-dir", "logs", "--report-json", "--review-html"],
        cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 2 and not result.stdout
    reason = result.stderr.split("error: ")[-1]
    assert "--folder" in reason
    assert ("--checkpoint-dir" if "--checkpoint-dir=elsewhere" in options else "--estimate") in reason
    assert inventory(tmp_path) == before


def test_help_distinguishes_folder_and_single_file_controls(capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "160")
    with pytest.raises(SystemExit) as error:
        cli.main(["--help"])
    assert error.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "folder estimate" in help_text and "Web GUI" in help_text
    assert "then translate" in help_text and "may incur charges" in help_text
    assert "Folder runs use --overwrite-policy" in help_text
    assert "Folders use --run-dir" in help_text


@pytest.mark.parametrize(("options", "policy", "skip", "warn"), [
    ([], "never", True, False),
    (["--overwrite"], "never", True, True),
    (["--overwrite-policy", "never", "--overwrite"], "never", True, True),
    (["--overwrite-policy", "always"], "always", False, False),
    (["--overwrite", "--overwrite", "--overwrite-policy=always"], "always", False, True),
    (["--overwrite", "--overwrite-policy=always", "--skip-existing"], "always", True, True),
    (["--overwrite-policy", "always", "--overwrite-policy", "never"], "never", True, False),
])
def test_folder_policy_forwarding_and_single_early_warning(tmp_path, monkeypatch, capsys,
                                                           options, policy, skip, warn):
    entered = []
    monkeypatch.setattr(core, "load_config", core.default_config)
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "profile")

    def folder(path, source, target, provider, cfg, **kwargs):
        assert kwargs["overwrite_policy"] == policy and kwargs["skip_existing"] is skip
        assert path == tmp_path and kwargs["resume"] and kwargs["run_dir"] == tmp_path / "run"
        entered.append(target)
        print("entered", file=sys.stderr)
        return []

    monkeypatch.setattr(core, "translate_folder", folder)
    try:
        assert cli.main(["--folder", str(tmp_path), "--to", "fr", "--targets", "ar",
                         "--resume", "--run-dir", str(tmp_path / "run"), *options]) == 0
    finally:
        diagnostics.close_diagnostics()
    assert entered == ["fr", "ar"]
    messages = capsys.readouterr().err
    assert messages.count("--overwrite is ignored") == int(warn)
    if warn:
        assert messages.index("--overwrite is ignored") < messages.index("entered")
        assert f"--overwrite-policy {policy}" in messages and "preserved" in messages


@pytest.mark.parametrize("mode", ["folder", "estimate-only", "estimate-cost"])
def test_real_cli_output_and_request_order(tmp_path, route, monkeypatch, capsys, mode):
    cfg, install, calls = route
    cfg["general"].update(overwrite_existing=True, default_quality="fast")
    monkeypatch.setattr(core, "load_config", lambda: cfg)
    folder = tmp_path / "in"
    folder.mkdir()
    source = folder / "market.en.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:03,000\nOpen the door.\n\n"
                      "2\n00:00:03,000 --> 00:00:06,000\nClose the window.\n", encoding="utf-8")
    replies = {"Open the door.": "Ouvre la porte.", "Close the window.": "Ferme la fenêtre."}
    steps = []
    estimate = core.estimate_file

    def preview(*args, **kwargs):
        steps.append("estimate")
        return estimate(*args, **kwargs)

    def send(request, attempt):
        steps.append("translate")
        return rows([replies[t] for t in fields(request)["text"]])

    monkeypatch.setattr(core, "estimate_file", preview)
    install(send)
    output = folder / "market.fr.srt"
    if mode == "folder":
        output.write_bytes(b"unrelated existing file")
        args = ["--folder", str(folder), "--overwrite", "--overwrite-policy", "always",
                "--resume", "--run-dir", str(tmp_path / "run")]
    else:
        args = ["--subtitle", str(source), "--" + mode]
    before = inventory(folder)
    try:
        assert cli.main([*args, "--to", "fr", "--from", "en", "--provider", "deepl"]) == 0
    finally:
        diagnostics.close_diagnostics()
    output_text = capsys.readouterr()
    if mode == "estimate-only":
        assert steps == ["estimate"] and not calls and inventory(folder) == before
        assert "estimate: " in output_text.out
        return
    if mode == "folder":
        assert steps == ["translate"] and output.read_bytes() == b"unrelated existing file"
        assert "Warning: --overwrite" in output_text.err
        assert list((tmp_path / "run" / "checkpoints").rglob("*.translate_state.json"))
        output = folder / "market.fr.2.srt"
    else:
        assert steps == ["estimate", "translate"] and "estimate: " in output_text.out
    assert [fields(req)["text"] for req in calls] == [list(replies)]
    doc = core.parse_subtitle_text(output.read_text("utf-8-sig"), ".srt")
    assert doc.units[0].original_text == r"{\an8}Translated by SubNyx"
    assert [u.text for u in doc.units[1:]] == list(replies.values())


def test_single_video_estimate_only_keeps_local_extraction(video, capsys):
    assert cli.main([*video.args, "--estimate-only"]) == 0
    assert "estimate: " in capsys.readouterr().out
    assert len(video.extracted) == 1
    video.dispatched.assert_not_called()
