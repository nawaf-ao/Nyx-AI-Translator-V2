"""Persistent target isolation through the real job runner and translator."""
import json
from pathlib import Path

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
from nyx_ai_translator.gui.jobs import GuiJobService
from phase31_support import estimate_guard
from test_phase31b_gate0_guards import derived as derived, translated


@pytest.mark.parametrize("kind", ["sup", "pgs", "text", "srt", "gui"])
@pytest.mark.parametrize("order", [("ar", "fr"), ("fr", "ar")])
@pytest.mark.parametrize("explicit", [True, False])
def test_targets_restart_independently(tmp_path, derived, kind, order, explicit):
    source = tmp_path / "episode.srt"
    source.write_bytes(derived.content)
    directory = tmp_path / ("custom" if explicit else ".nyx-progress")
    options = dict(resume=True, checkpoint_dir=directory if explicit else None)
    calls = []
    first, second = order
    interrupted = False

    def dispatch(units, language, target, *args, checkpoint_callback, **kwargs):
        nonlocal interrupted
        if target == second and not interrupted:
            interrupted = True
            calls.append((target, [u.id for u in units[:3]]))
            checkpoint_callback(translated(units[:3], language, target))
            raise RuntimeError("interrupted after three")
        calls.append((target, [u.id for u in units]))
        return translated(units, language, target)

    def run():
        translate = core.translate_subtitle_file
        if kind in ("sup", "pgs", "text"):
            for target in order:
                derived.run(kind, dispatch, target, **options)
            return
        with estimate_guard() as guard, pytest.MonkeyPatch.context() as patch:
            patch.setattr(core, "translate_units", dispatch)
            patch.setattr(core, "translate_subtitle_file", translate)
            patch.setattr(core, "config_dir", lambda: tmp_path / "config")
            if kind == "srt":
                for target in order:
                    translate(source, "en", target, "free", derived.cfg, **options)
            else:
                jobs = guard.manage_jobs(GuiJobService(lambda: derived.cfg, db_path=tmp_path / "jobs.db"))
                job = jobs.submit(GuiJobSpec(
                    input_path=str(source), target_languages=order, source_language="en",
                    provider="free", quality="fast", resume=True,
                    checkpoint_dir=str(directory) if explicit else None,
                ), enqueue=False)
                done = jobs.run_pending(job.id)
                if done.state == JobState.FAILED:
                    raise RuntimeError(done.error)
                assert done.state in (JobState.COMPLETED, JobState.COMPLETED_WITH_WARNINGS)

    with pytest.raises(RuntimeError, match="interrupted after three"):
        run()
    ids = [str(i) for i in range(1, 11)]
    assert calls == [(first, ids), (second, ids[:3])]
    states = {s["target_language"]: s for p in directory.glob("*.translate_state.json")
              if (s := core.load_checkpoint(p))}
    assert [len(states[t]["translations"]) for t in order] == [10, 3]
    calls.clear()
    run()
    assert calls == [(second, ids[3:])]
    assert len(list(directory.glob("*.translate_state.json"))) == 2


@pytest.mark.parametrize("kind", ["valid", "incompatible", "broken", "precedence", "broken_primary"])
def test_read_only_legacy_and_unrelated_state(tmp_path, derived, kind):
    derived.run("sup", translated, resume=True)
    current, = (tmp_path / ".nyx-progress").glob("*.json")
    legacy = core.checkpoint_path_for(tmp_path / "episode.ocr.en.srt")
    assert current == core.checkpoint_path_for(tmp_path / "episode.ocr.en.srt", None, "ar")
    current.rename(legacy)
    payload = core.load_checkpoint(legacy)
    if kind == "broken":
        legacy.write_bytes(b"{")
    if kind == "incompatible":
        legacy.write_text(json.dumps({**payload, "target_language": "fr"}), encoding="utf-8")
    if kind == "precedence":
        payload["translations"] = dict(list(payload["translations"].items())[:3])
        current.write_text(json.dumps(payload), encoding="utf-8")
    if kind == "broken_primary":
        current.write_bytes(b"unrelated")
    before = legacy.read_bytes()
    pending = []

    def dispatch(units, *args, **kwargs):
        pending.extend(u.id for u in units)
        return translated(units, *args)

    derived.run("sup", dispatch, resume=True)
    assert len(pending) == {"valid": 0, "precedence": 7}.get(kind, 10)
    assert legacy.read_bytes() == before
    if kind == "broken_primary":
        assert current.read_bytes() == b"unrelated"
        current = current.with_name("2." + current.name)
    assert len(core.load_checkpoint(current)["translations"]) == 10


def test_unsafe_target_never_becomes_a_path():
    names = [core.checkpoint_path_for(Path("episode.srt"), None, target)
             for target in ["../ar", "ar", "ar/", "AR", "a" * 2048]]
    assert len(set(names)) == len(names)
    assert all(name.parent == Path(".nyx-progress") for name in names)
