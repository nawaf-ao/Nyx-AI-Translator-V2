"""A presentation change may reuse verified old work but cannot authorize automatic billing."""
import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.pipeline import batch_plan, checkpoint
from test_phase33_gate2 import fields, route as offline_route, rows

route = offline_route
OLD = "Former Studio"
CURRENT = "Alex"


def _phase57(patch, label, visible):
    """Reproduce the former two fields independently at the final serialization boundary."""
    stable = checkpoint._stable_contract_value

    def old_snapshot(value):
        result = stable(value)
        if isinstance(result, dict) and "contract_version" in result:
            result["general"].update(add_translator_note=visible, translator_note_text=label)
        return result

    patch.setattr(checkpoint, "_stable_contract_value", old_snapshot)


@pytest.fixture
def archive(tmp_path, route, monkeypatch):
    cfg, install, calls = route
    source = tmp_path / "stops.en.srt"
    replies = {f"We are at stop {n}.": f"Nous sommes à l’arrêt {n}." for n in range(1, 5)}
    source.write_text("".join(
        f"{i}\n00:00:{s:02},000 --> 00:00:{s+1:02},000\n{text}\n\n"
        for i, (s, text) in enumerate(zip((1, 2, 20, 21), replies, strict=True), 1)), encoding="utf-8")
    install(lambda req, n: rows([replies[t] for t in fields(req)["text"]]))
    slot = checkpoint.checkpoint_path_for(source, None, "fr")

    def make(label=OLD, visible=True):
        with monkeypatch.context() as patch:
            _phase57(patch, label, visible)
            output = core.translate_subtitle_file(source, "en", "fr", "deepl", cfg, resume=True)
        state = checkpoint.load_checkpoint(slot)
        state.pop("credit_normalized")
        slot.write_text(json.dumps(state), encoding="utf-8")
        assert [fields(r)["text"] for r in calls] == [list(replies)[:2], list(replies)[2:]]
        calls.clear()
        return output, state

    return source, slot, replies, make


@pytest.mark.parametrize("kind", ["off", "saved", "explicit", "job"])
@pytest.mark.parametrize("partial", [False, True])
def test_known_upgrade_preserves_work_and_only_requests_missing_cues(route, archive, kind, partial):
    cfg, _, calls = route
    source, slot, replies, make = archive
    previous, state = make("Translated By Nyx Translator" if kind == "off" else OLD, kind != "off")
    original = previous.read_bytes()
    if partial:
        state["translations"] = dict(list(state["translations"].items())[:2])
        slot.write_text(json.dumps(state), encoding="utf-8")
    if kind == "saved":
        cfg["general"]["translator_note_text"] = OLD
    name = {"explicit": OLD, "job": ""}.get(kind, CURRENT)
    current = core.with_run_credit(cfg, contributor=name, previous_text=OLD if kind in {"explicit", "job"} else name)
    before = slot.read_bytes()
    estimate = core.estimate_file(source, cfg=current, provider="deepl", source_language="en",
                                  targets=("fr",), resume=True)
    assert estimate["components"]["translation_requests"] == int(partial)
    assert slot.read_bytes() == before and not calls
    output = core.translate_subtitle_file(source, "en", "fr", "deepl", current, resume=True)
    assert previous.read_bytes() == original
    assert [fields(r)["text"] for r in calls] == ([list(replies)[2:]] if partial else [])
    doc = core.parse_subtitle_text(output.read_text("utf-8-sig"), ".srt")
    assert doc.units[0].original_text == r"{\an8}Translated by SubNyx" + ("\nContributor — " + name if name else "")
    assert [u.text for u in doc.units[1:]] == list(replies.values())
    saved = checkpoint.load_checkpoint(slot)
    assert saved["credit_normalized"] is True and saved["contract_fingerprint"] != state["contract_fingerprint"]
    assert not any(text in json.dumps(saved) for text in (OLD, CURRENT))
    # A subsequent invocation need no longer know the former name.
    calls.clear()
    cfg["general"]["translator_note_text"] = "Translated by SubNyx"
    core.translate_subtitle_file(source, "en", "fr", "deepl", core.with_run_credit(cfg), resume=True)
    assert not calls and list(slot.parent.iterdir()) == [slot]


@pytest.mark.parametrize("kind", ["unknown", "changed-style", "changed-endpoint", "malformed", "conflict"])
def test_unprovable_legacy_checkpoint_stops_every_target_before_dispatch(route, archive, kind):
    cfg, _, calls = route
    source, slot, replies, make = archive
    if kind == "conflict":
        original = core.translate_subtitle_file(source, "en", "fr", "deepl", cfg, resume=True)
        assert original.is_file() and len(calls) == 2
        calls.clear()
        modern = checkpoint.load_checkpoint(slot)
        modern["translations"]["1"] = "Nous sommes ailleurs."
        other = slot.with_name("2." + slot.name)
        slot.unlink()
    _, state = make()
    if kind == "conflict":
        other.write_text(json.dumps(modern), encoding="utf-8")
    if kind == "malformed":
        slot.write_text(json.dumps({**state, "credit_normalized": 1}), encoding="utf-8")
    if kind == "changed-style":
        cfg["general"]["translation_style"] = "formal"
    if kind == "changed-endpoint":
        cfg["providers"]["deepl"]["endpoint"] = "https://api.deepl.com/v2/translate"
    current = core.with_run_credit(cfg, previous_text=None if kind == "unknown" else OLD)
    before = {p: p.read_bytes() for p in slot.parent.iterdir()}
    with pytest.raises(checkpoint.RetiredCheckpoint, match="charges"):
        batch_plan.preflight_resume_targets(source, current, "deepl", "en", ("de", "fr"))
    with pytest.raises(checkpoint.RetiredCheckpoint, match="charges"):
        core.translate_subtitle_file(source, "en", "fr", "deepl", current, resume=True)
    assert not calls and {p: p.read_bytes() for p in slot.parent.iterdir()} == before


def test_queued_job_can_prove_old_label_without_publishing_it(monkeypatch):
    cfg = core.default_config()
    spec = GuiJobSpec.from_mapping({"input_path": "old.srt", "translator_note_text": OLD, "translator_note": "off"})
    settings = GuiJobService._configured_copy(spec, cfg)
    args = settings, "openrouter", "en", "fr"
    with monkeypatch.context() as patch:
        _phase57(patch, OLD, False)
        old = checkpoint.resume_contract(*args)
    variants = set()
    assert old != checkpoint.resume_contract(*args, previous_credits=variants)
    assert old in variants and core.credits.export_credit(settings["general"]) == (True, "Translated by SubNyx")
    settings["general"]["bilingual_output"] = True
    changed = set()
    checkpoint.resume_contract(*args, previous_credits=changed)
    assert old not in changed
