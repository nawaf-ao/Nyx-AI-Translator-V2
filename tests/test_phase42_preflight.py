"""A later target or a saved folder run can invalidate the whole resume."""
from contextlib import closing
import sqlite3
from unittest.mock import Mock

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent.contracts import AgentRequest
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.ocr import pipeline as ocr
from nyx_ai_translator.pipeline import checkpoint


@pytest.fixture
def source(tmp_path, monkeypatch):
    for key in ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setattr(core, "json_http", lambda *args, **kwargs: pytest.fail("unexpected request"))
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "settings")
    monkeypatch.setattr(core, "load_config", core.default_config)
    source = tmp_path / "sample.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:02,000\nWhere is it?\n\n"
                      "2\n00:00:03,000 --> 00:00:04,000\nLook over there.\n", encoding="utf-8")
    return source


@pytest.mark.parametrize("entry", ["cli", "cli-estimate", "cli-sup", "gui", "agent"])
def test_stale_later_target_stops_before_first_request(source, tmp_path, monkeypatch, capsys, entry):
    directory = tmp_path / "progress"
    path = source
    if entry == "cli-sup":
        path = source.with_suffix(".sup")
        path.touch()
        prepare = Mock(return_value=source)
        monkeypatch.setattr(ocr, "prepare_translation_ocr", prepare)
        monkeypatch.setattr(ocr, "run_native_pgs_ocr", Mock(side_effect=AssertionError("repeat OCR")))

    def run(targets):
        if entry.startswith("cli"):
            args = ["--subtitle", str(path), "--from", "en", "--targets", ",".join(targets),
                    "--provider", "free", "--resume", "--checkpoint-dir", str(directory)]
            if entry == "cli-estimate":
                args.append("--estimate-cost")
            if entry == "cli-sup":
                args.extend(["--ocr", "--ocr-language", "en", "--ocr-no-download"])
            assert core.main(args) == 1
            return capsys.readouterr().err
        payload = dict(input_path=str(path), provider="free", source_language="en",
                       target_languages=targets, resume=True, checkpoint_dir=str(directory))
        if entry == "gui":
            jobs = GuiJobService(core.default_config, db_path=tmp_path / "jobs.db")
            try:
                job = jobs.run_pending(jobs.submit(GuiJobSpec.from_mapping(payload), enqueue=False).id)
                assert job.state == JobState.FAILED
                return job.error
            finally:
                jobs.shutdown()
        agent = AgentService(config_loader=core.default_config, allowed_roots=[tmp_path])
        result, code = agent.execute(AgentRequest("translate", payload))
        assert code != 0
        return result.error.message

    def interrupted(units, *args, checkpoint_callback, **kwargs):
        checkpoint_callback({units[0].id: "نص سابق"})
        raise RuntimeError("interrupted")

    with monkeypatch.context() as old:
        old.setattr(checkpoint, "ARABIC_REFINEMENT_REVISION", "")
        old.setattr(core, "translate_units", interrupted)
        assert "interrupted" in run(["ar"])
    saved, = directory.glob("*.translate_state.json")
    before = saved.read_bytes()
    dispatch = Mock(side_effect=AssertionError("unexpected dispatch"))
    monkeypatch.setattr(core, "translate_units", dispatch)
    assert checkpoint.RETIRED_NOTICE in run(["fr", "ar"])
    dispatch.assert_not_called()
    assert saved.read_bytes() == before and list(directory.glob("*.translate_state.json")) == [saved]
    if entry == "cli-sup":
        assert prepare.call_count == 2


@pytest.mark.parametrize("retired", [True, False])
def test_gui_retry_checks_completed_target_before_continuing(source, tmp_path, monkeypatch, retired):
    output = tmp_path / "saved.ar.srt"
    output.write_bytes(source.read_bytes())
    dispatch = Mock(side_effect=[output, RuntimeError("interrupted"), RuntimeError("continued")])
    jobs = GuiJobService(core.default_config, translator=dispatch, db_path=tmp_path / "jobs.db")
    spec = GuiJobSpec(input_path=str(source), provider="free", source_language="en",
                      target_languages=("ar", "fr"), resume=True)
    try:
        with monkeypatch.context() as old:
            if retired:
                old.setattr(checkpoint, "ARABIC_REFINEMENT_REVISION", "")
            original = jobs.run_pending(jobs.submit(spec, enqueue=False).id)
            assert original.error == "interrupted"
        retry = jobs.run_pending(jobs.submit(spec, enqueue=False, retry_of=original).id)
        assert retry.error == (checkpoint.RETIRED_NOTICE if retired else "continued")
        calls = [call.args[2] for call in dispatch.call_args_list]
        assert calls == (["ar", "fr"] if retired else ["ar", "fr", "fr"])
    finally:
        jobs.shutdown()


@pytest.mark.parametrize("selected", [True, False])
def test_folder_resume_keeps_prior_rows_and_stops_before_workers(source, tmp_path, monkeypatch, capsys, selected):
    run_dir = tmp_path / "run"
    dispatch = Mock(side_effect=RuntimeError("interrupted"))
    monkeypatch.setattr(core, "translate_input_file", dispatch)

    def run(resume_run=None):
        return core.translate_folder(tmp_path, "en", "ar", "free", core.default_config(),
                                     resume=True, run_dir=run_dir, resume_run=resume_run,
                                     include_paths=[source] if selected else None)

    def snapshot():
        with closing(sqlite3.connect(run_dir / "manifest.sqlite3")) as db:
            return db.execute("SELECT * FROM runs").fetchall(), db.execute("SELECT * FROM jobs").fetchall()

    with monkeypatch.context() as old:
        old.setattr(checkpoint, "ARABIC_REFINEMENT_REVISION", "")
        assert run()[0].status == "failed"
    before = snapshot()
    dispatch.reset_mock()
    (run_id, *_), = before[0]
    assert core.main(["--folder", str(tmp_path), "--run-dir", str(run_dir), "--resume-run", run_id,
                      "--provider", "free", "--from", "en", "--targets", "ar,fr"]) == 1
    assert "only its original target" in capsys.readouterr().err
    with pytest.raises(checkpoint.RetiredCheckpoint, match="charges"):
        run(run_id)
    dispatch.assert_not_called()
    assert snapshot() == before
