"""Offline upgrade and recovery of Arabic translation progress."""
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline import batch_plan, checkpoint
from nyx_ai_translator.pipeline.memory import TranslationMemory, context_fingerprint


@pytest.mark.parametrize("provider,backup,pack,target,affected", [
    ("free", "", None, "ar", True),
    ("free:auto", "", "none", "ar-SA", True),
    ("auto", "", "none", "ar-EG", True),
    ("ai:openrouter", "free:auto", "none", "ar", True),
    ("google_free", "", "fantasy-rpg", "ar", True),
    ("openrouter", "", "fantasy-rpg", "ar-EG", True),
    ("free:google", "", "none", "ar", False),
    ("free:mymemory", "", "none", "ar", False),
    ("openrouter", "free:google", "none", "ar", True),
    ("openrouter", "", "none", "fr", True),
    ("google_free", "", "none", "fr", False),
    ("free", "", "fantasy-rpg", "ar-Latn", False),
    ("free", "", "none", "fa", False),
    ("free", "", "none", "fr", False),
])
def test_only_affected_contracts_change(provider, backup, pack, target, affected):
    cfg = core.default_config()
    cfg["general"].update(domain_pack=pack, fallback_providers=[backup] if backup else [])
    for digest in (checkpoint.translation_contract_fingerprint, checkpoint.resume_contract):
        args = cfg, provider, "en", target
        assert (digest(*args) != digest(*args, legacy=True)) == affected


@pytest.fixture
def job(tmp_path, monkeypatch):
    for key in ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    source = tmp_path / "trip.en.srt"
    source.write_text("".join(
        f"{i}\n00:00:{4*i:02},000 --> 00:00:{4*i+3:02},000\nTrain number {i} arrived.\n\n"
        for i in range(1, 11)), encoding="utf-8")
    cfg = core.default_config()
    cfg["general"].update(add_translator_note=False, default_quality="fast", character_name_style="off")
    calls = []

    def answer(units, *args, **kw):
        calls.extend(u.id for u in units)
        return {u.id: f"وصل القطار رقم {u.id}." for u in units}

    monkeypatch.setattr(core, "translate_units", answer)
    monkeypatch.setattr(core, "json_http", lambda *a, **kw: pytest.fail("unexpected request"))
    return source, cfg, calls


def run(source, cfg, provider="free", **kw):
    return core.translate_subtitle_file(source, "en", "ar", provider, cfg, resume=True,
                                        overwrite=True, **kw)


@pytest.mark.parametrize("provider,pack,backup,interrupted", [
    ("free", "none", "", False),
    ("auto", None, "", True),
    ("free:auto", "fantasy-rpg", "", False),
    ("google_free", "fantasy-rpg", "", True),
    ("mymemory", "none", "free:auto", True),
])
def test_retired_resume_stops_before_any_target(job, monkeypatch, provider, pack, backup, interrupted):
    source, cfg, calls = job
    if pack is None:
        cfg["general"].pop("domain_pack")
    else:
        cfg["general"]["domain_pack"] = pack
    cfg["general"]["fallback_providers"] = [backup] if backup else []
    slot = checkpoint.checkpoint_path_for(source, None, "ar")
    with monkeypatch.context() as previous:
        previous.setattr(checkpoint, "ARABIC_REFINEMENT_REVISION", "")
        if interrupted:
            def stop(units, *args, checkpoint_callback, **kw):
                checkpoint_callback({u.id: "ترجمة سابقة." for u in units[:3]})
                raise RuntimeError("interrupted")

            previous.setattr(core, "translate_units", stop)
            with pytest.raises(RuntimeError, match="interrupted"):
                run(source, cfg, provider)
        else:
            run(source, cfg, provider)
    calls.clear()
    before = slot.read_bytes()
    cfg["general"]["domain_pack"] = "none"
    estimate = core.estimate_file(source, cfg=cfg, provider=provider, source_language="en",
                                  targets=("fr", "ar"), resume=True)
    assert estimate["resume_blocked"] and "charges" in estimate["checkpoint_notice"]
    assert estimate["target_receipts"]["ar"]["checkpoint_hits"] == 0
    with pytest.raises(checkpoint.RetiredCheckpoint, match="charges"):
        batch_plan.preflight_resume_targets(source, cfg, provider, "en", ("fr", "ar"))
    with pytest.raises(checkpoint.RetiredCheckpoint, match="charges"):
        run(source, cfg, provider)
    assert not calls and slot.read_bytes() == before
    assert list(slot.parent.iterdir()) == [slot]


@pytest.mark.parametrize("location", ["preferred", "legacy", "numbered"])
def test_approved_memory_and_current_slot_survive_old_progress(job, monkeypatch, location):
    source, cfg, calls = job
    memory = source.with_suffix(".sqlite3")
    cfg["general"]["translation_memory"] = str(memory)
    slot = checkpoint.checkpoint_path_for(source, None, "ar")
    with monkeypatch.context() as previous:
        previous.setattr(checkpoint, "ARABIC_REFINEMENT_REVISION", "")
        run(source, cfg)
    if location == "legacy":
        slot = slot.rename(checkpoint.checkpoint_path_for(source))
    elif location == "numbered":
        slot = slot.rename(slot.with_name("4." + slot.name))
    before = slot.read_bytes()
    units = core.parse_subtitle_text(source.read_text(encoding="utf-8"), ".srt").units
    approved = "لقد وصل القطار رقم 2."
    with TranslationMemory(memory) as db:
        key = db.propose(units[1].text, approved, "en", "ar", context_fingerprint(units, 1))
        assert key is not None
        db.set_status(key, "approved")
    old_memory = memory.read_bytes()
    calls.clear()
    estimate = core.estimate_file(source, cfg=cfg, provider="free", source_language="en", resume=True)
    assert estimate["privacy_receipt"]["memory_hits"] == 1
    assert estimate["privacy_receipt"]["checkpoint_hits"] == 0
    with pytest.raises(checkpoint.RetiredCheckpoint):
        run(source, cfg)
    assert not calls and memory.read_bytes() == old_memory
    fresh = {**cfg, "_runtime": {"fresh_translation": True}}
    output = run(source, fresh)
    assert approved in output.read_text(encoding="utf-8")
    assert len(calls) == 9 and "2" not in calls
    calls.clear()
    run(source, cfg)
    assert not calls and slot.read_bytes() == before


def test_free_alone_does_not_invalidate_compatible_direct_run(job, monkeypatch):
    source, cfg, calls = job
    cfg["general"]["default_provider"] = "google_free"
    with monkeypatch.context() as previous:
        previous.setattr(checkpoint, "ARABIC_REFINEMENT_REVISION", "")
        run(source, cfg, "free:google")
    calls.clear()
    run(source, cfg, "auto")
    assert not calls
