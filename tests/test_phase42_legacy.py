"""Legacy job settings are accepted without offering a new terminology choice."""
from dataclasses import replace
import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent.contracts import AgentRequest
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.gui.settings import GuiDefaults

NOTICE = core.LEGACY_PACK_NOTICE


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(core, "json_http", lambda *a, **kw: pytest.fail("unexpected request"))
    path = tmp_path / "input.en.srt"
    path.write_text("1\n00:00:01,000 --> 00:00:03,000\nIs it ready?\n", encoding="utf-8")
    return path


def legacy():
    cfg = core.default_config()
    cfg["general"]["domain_pack"] = "fantasy-rpg"
    return cfg


@pytest.mark.parametrize("mode", ["saved", "explicit", "override", "folder", "menu"])
def test_warning_precedes_dispatch_once_per_job(source, mode, monkeypatch, capsys):
    cfg = core.default_config() if mode == "explicit" else legacy()
    monkeypatch.setattr(core, "load_config", lambda: cfg)
    calls = []

    def dispatch(units, language, target, *args, **kwargs):
        calls.append(capsys.readouterr().err.count(NOTICE))
        return {u.id: "هل هو جاهز؟" if target == "ar" else "Est-ce prêt ?" for u in units}

    monkeypatch.setattr(core.pipeline_scheduler, "translate_units", dispatch)
    if mode == "menu":
        answers = iter(["2", str(source), "en", "ar"] * 2 + ["7"])
        monkeypatch.setattr(core, "prompt", lambda *args: next(answers))
        monkeypatch.setattr(core, "choose_provider", lambda cfg: "free")
        core.interactive(cfg)
        assert calls == [1, 1]
    else:
        args = ["--provider", "free", "--from", "en", "--targets", "ar,fr"]
        if mode == "folder":
            args.extend(["--folder", str(source.parent)])
        else:
            args.extend(["--subtitle", str(source)])
        if mode in {"explicit", "override"}:
            args.extend(["--domain-pack", "fantasy-rpg" if mode == "explicit" else "none"])
        assert core.main(args) == 0
        assert calls == [int(mode != "override"), 0]
    assert NOTICE not in capsys.readouterr().err
    assert "pack_notified" not in cfg.get("_runtime", {})


@pytest.mark.parametrize("entry", ["gui", "agent", "agent-progress"])
def test_legacy_machine_job_reports_one_notice(source, tmp_path, entry):
    payload = dict(input_path=str(source), source_language="en", target_languages=["ar", "fr"],
                   provider="free", domain_pack="fantasy-rpg")
    notices = []
    calls = []

    def translate(path, language, target, provider, cfg, **kwargs):
        calls.append(target)
        if entry != "agent":
            assert notices.count(NOTICE) == 1
        output = path.with_suffix(f".{target}.srt")
        output.write_bytes(path.read_bytes())
        return output

    if entry == "gui":
        jobs = GuiJobService(core.default_config, translator=translate, db_path=tmp_path / "jobs.db")
        try:
            job = jobs.submit(GuiJobSpec.from_request(payload), enqueue=False)
            notices.extend(e["message"] for e in job.events)
            done = jobs.run_pending(job.id)
            assert done.state in (JobState.COMPLETED, JobState.COMPLETED_WITH_WARNINGS)
            assert done.public()["domain_pack_warning"] == NOTICE
            assert sum(e["message"] == NOTICE for e in done.events) == 1
        finally:
            jobs.shutdown()
    else:
        agent = AgentService(config_loader=core.default_config, translator=translate, allowed_roots=[tmp_path])
        result, code = agent.execute(AgentRequest("translate", payload),
                                     progress=notices.append if entry == "agent-progress" else None)
        assert code == 0, result.error
        notices.extend(json.loads(result.json_text())["warnings"])
    assert calls == ["ar", "fr"] and notices.count(NOTICE) == 1


def test_saved_preference_survives_unrelated_save_without_becoming_new_job_default(source, capsys):
    cfg = legacy()
    replace(GuiDefaults.from_config(cfg), quality="fast").apply(cfg)
    core.save_config(cfg)
    general = json.loads(core.config_path().read_text(encoding="utf-8"))["general"]
    assert general["default_quality"] == "fast" and general["domain_pack"] == "fantasy-rpg"
    spec = GuiJobSpec(input_path=str(source))
    assert GuiJobService._configured_copy(spec, cfg)["general"]["domain_pack"] == "none"
    with pytest.raises(SystemExit) as exit_info:
        core.main(["--help"])
    assert exit_info.value.code == 0
    help_text = capsys.readouterr().out
    assert "--domain-pack" not in help_text and "fantasy-rpg" not in help_text
