"""Human video CLI safety and independent GUI database initialization."""
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import uvicorn

from nyx_ai_translator import cli, core
from nyx_ai_translator.gui import launcher
from nyx_ai_translator.models import SubtitleTrack
from phase31_support import FIXTURES, _offline_guard, estimate_guard


EN = SubtitleTrack(4, 0, None, "ass", "eng")
JA = SubtitleTrack(8, 1, None, "ass", "jpn")
ALT = SubtitleTrack(8, 1, None, "ass", "eng")
PGS = SubtitleTrack(6, 0, None, "hdmv_pgs_subtitle", "eng")


@pytest.fixture
def video(tmp_path, monkeypatch):
    path = tmp_path / "Episode.mkv"
    path.write_bytes(b"synthetic")
    probe = Mock(return_value=[EN, JA])
    extracted = []
    dispatched = Mock(return_value=tmp_path / "Episode.ar.ass")
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "profile")
    monkeypatch.setattr(core, "load_config", core.default_config)
    monkeypatch.setattr(core, "ensure_embedded_dependencies", lambda **kwargs: None)
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", probe)

    def extract(_video, track, folder):
        extracted.append(track)
        output = folder / f"track-{track.subtitle_ordinal}.ass"
        core.ownership.write_output(output, (FIXTURES / "ten.ass").read_bytes())
        return output

    monkeypatch.setattr(core, "extract_embedded_subtitle", extract)
    # Exercise the real CLI, probe routing, ranking and extraction handoff.
    # Keep every provider, process and network guard active past that boundary.
    entry, embedded = core.translate_input_file, core.translate_video_file
    with estimate_guard(), monkeypatch.context() as patch:
        patch.setattr(core, "translate_input_file", entry)
        patch.setattr(core, "translate_video_file", embedded)
        patch.setattr(core, "translate_subtitle_file", dispatched)
        yield SimpleNamespace(
            path=path, args=["--video", str(path), "--to", "ar"],
            probe=probe, extracted=extracted, dispatched=dispatched,
        )


@pytest.mark.parametrize(("options", "expected"), [
    ([], EN),
    (["--subtitle-lang", "Japanese"], JA),
    (["--from", "ja", "--subtitle-lang", "eng"], JA),
])
def test_omission_matches_estimate_without_an_extra_probe(video, options, expected, capsys):
    assert cli.main([*video.args, *options, "--estimate-only"]) == 0
    assert "estimate: " in capsys.readouterr().out
    assert video.extracted == [expected]
    video.dispatched.assert_not_called()
    video.probe.reset_mock()
    assert cli.main([*video.args, *options]) == 0
    video.probe.assert_called_once_with(video.path)
    assert video.extracted == [expected, expected]
    video.dispatched.assert_called_once()
    assert video.dispatched.call_args.kwargs["metadata_language"] == expected.language


@pytest.mark.parametrize("options", [[], ["--estimate-cost"]])
@pytest.mark.parametrize("alternative", [
    ALT,
    SubtitleTrack(8, 1, None, "ass", "eng", default=True),
    SubtitleTrack(8, 1, None, "ass", "eng", "SDH"),
])
def test_close_choices_need_explicit_consent(video, options, alternative, capsys):
    video.probe.return_value = [EN, alternative]
    assert cli.main([*video.args, *options]) == 1
    message = capsys.readouterr().err
    assert "Ambiguous" in message and "--track N" in message
    video.dispatched.assert_not_called()


def test_incomplete_samples_cannot_break_a_metadata_tie(video, monkeypatch, capsys):
    video.probe.return_value = [EN, ALT]
    extract = core.extract_embedded_subtitle

    def partial_sample(path, track, folder):
        if track == ALT and folder.name == "selection-samples":
            raise OSError("sample unavailable")
        return extract(path, track, folder)

    monkeypatch.setattr(core, "extract_embedded_subtitle", partial_sample)
    assert cli.main(video.args) == 1
    assert "--track N" in capsys.readouterr().err
    video.dispatched.assert_not_called()


def test_single_image_track_with_ocr_enabled(video, monkeypatch):
    from nyx_ai_translator.ocr import pipeline

    video.probe.return_value = [PGS]
    local_ocr = Mock(return_value=FIXTURES / "ten.srt")
    monkeypatch.setattr(pipeline, "prepare_translation_ocr", local_ocr)
    monkeypatch.setattr(core, "extract_embedded_subtitle", lambda _v, _t, folder: folder / "synthetic.sup")
    assert cli.main([*video.args, "--ocr", "--ocr-language", "English", "--ocr-no-download"]) == 0
    local_ocr.assert_called_once()
    video.dispatched.assert_called_once()
    assert video.dispatched.call_args.args[0] == FIXTURES / "ten.srt"


def test_explicit_auto_still_breaks_ties_by_ordinal(video):
    video.probe.return_value = [EN, ALT]
    assert cli.main([*video.args, "--track", "auto"]) == 0
    assert video.extracted[-1] == EN
    video.dispatched.assert_called_once()


def test_explicit_zero_overrides_source_with_existing_warning(video, capsys):
    assert cli.main([*video.args, "--from", "ja", "--track", "0"]) == 0
    assert video.extracted == [EN]
    assert "source-track-mismatch" in capsys.readouterr().err
    video.dispatched.assert_called_once()


@pytest.mark.parametrize(("tracks", "options", "status", "hint"), [
    ([], [], 1, "--subtitle"),
    ([EN, JA], ["--from", "fr"], 1, "source-track-mismatch"),
    ([EN], ["--track", "-1"], 1, "--track"),
    ([EN], ["--track", "1"], 1, "track must be between"),
    ([EN], ["--track", "invalid"], 1, "--track"),
    ([EN], ["--track", ""], 1, "--track"),
    ([PGS], [], 3, "--ocr"),
    ([PGS], ["--track", "auto"], 3, "--ocr"),
    ([SubtitleTrack(4, 0, None, "dvd_subtitle", "eng")], ["--ocr"], 1, "PGS/SUP"),
])
def test_rejected_video_never_reaches_translation(video, tracks, options, status, hint, capsys):
    video.probe.return_value = tracks
    assert cli.main([*video.args, *options]) == status
    assert hint in capsys.readouterr().err
    assert not video.extracted
    video.dispatched.assert_not_called()


@pytest.mark.parametrize("options", [[], ["--track", "auto"], ["--estimate-cost"]])
def test_missing_target_stops_before_media_work(video, options):
    with pytest.raises(SystemExit, match="--to"):
        cli.main(["--video", str(video.path), *options])
    video.probe.assert_not_called()
    video.dispatched.assert_not_called()


def test_video_flag_cannot_bypass_selection_with_a_subtitle(video):
    with pytest.raises(SystemExit, match="--subtitle"):
        cli.main(["--video", str(FIXTURES / "ten.ass"), "--to", "ar"])
    video.dispatched.assert_not_called()


@pytest.fixture
def profile(tmp_path, monkeypatch):
    for variable in ("APPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(variable, str(tmp_path / "fresh" / variable))
    monkeypatch.setenv("NYX_LOG_DIR", str(tmp_path / "separate-logs"))
    run = Mock(side_effect=lambda app, **kwargs: app.state.nyx_runtime.jobs.shutdown())
    monkeypatch.setattr(uvicorn, "run", run)
    return SimpleNamespace(directory=core.config_dir(), run=run)


@pytest.mark.parametrize(("redirect", "existing"), [(False, False), (True, False), (True, True)])
def test_launcher_initializes_job_database(profile, redirect, existing, tmp_path, monkeypatch):
    if not redirect:
        monkeypatch.delenv("NYX_LOG_DIR")
    assert not profile.directory.exists()
    config = profile.directory / "config.json"
    original = json.dumps({
        "schema_version": core.CONFIG_SCHEMA_VERSION,
        "general": {"default_quality": "fast"},
    }, indent=2).encode()
    if existing:
        profile.directory.mkdir(parents=True)
        config.write_bytes(original)
    with _offline_guard(deny_dispatch=False):
        assert launcher.main(["--port", "8000", "--no-browser"]) == 0
    profile.run.assert_called_once()
    logs = tmp_path / "separate-logs" if redirect else profile.directory / "logs"
    assert (logs / "nyx.log").is_file()
    database = profile.directory / "gui-jobs.sqlite3"
    assert database.is_file() and not (logs / database.name).exists()
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT COUNT(*) FROM gui_jobs").fetchone() == (0,)
    if existing:
        assert config.read_bytes() == original


def test_launcher_keeps_invalid_database(profile, capsys):
    profile.directory.mkdir(parents=True)
    database = profile.directory / "gui-jobs.sqlite3"
    original = b"unrecognized job archive" * 100
    database.write_bytes(original)
    with _offline_guard(deny_dispatch=False):
        assert launcher.main(["--port", "8000", "--no-browser"]) == 1
    profile.run.assert_not_called()
    result = capsys.readouterr()
    assert "gui-jobs.sqlite3" in result.err and "Traceback" not in result.err
    assert "SubNyx GUI:" not in result.out and database.read_bytes() == original


@pytest.mark.parametrize("failure", ["directory", "database"])
def test_launcher_reports_unwritable_job_storage(profile, failure, monkeypatch, capsys):
    if failure == "directory":
        original = type(profile.directory).mkdir

        def deny(path, *args, **kwargs):
            if path == profile.directory:
                raise PermissionError("private details")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(type(profile.directory), "mkdir", deny)
    else:
        # A directory at the file path reliably prevents SQLite opening it,
        # including on Windows and under a privileged CI account.
        (profile.directory / "gui-jobs.sqlite3").mkdir(parents=True)
    with _offline_guard(deny_dispatch=False):
        assert launcher.main(["--port", "8000", "--no-browser"]) == 1
    profile.run.assert_not_called()
    result = capsys.readouterr()
    assert "write access" in result.err and "gui-jobs.sqlite3" in result.err
    assert "private details" not in result.err and "Traceback" not in result.err
    assert "SubNyx GUI:" not in result.out
