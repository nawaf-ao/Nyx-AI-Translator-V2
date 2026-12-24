"""Checkpoint boundaries with local synthetic files and injected answers."""
import hashlib
import json
import os

import pytest

from phase31b_gate5_support import repo_work
from nyx_ai_translator import core
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline import batch_plan, checkpoint, scheduler
from nyx_ai_translator.pipeline.context import ContextState, estimate_context_tokens
from nyx_ai_translator.pipeline.memory import TranslationMemory, context_fingerprint, deduplicate_units


class Stop(Exception):
    pass


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(core, "json_http", lambda *a, **kw: pytest.fail("unexpected transport"))
    settings = core.default_config()
    settings["providers"]["openrouter"].update(api_key="test", structured_replies=False)
    settings["general"].update(request_interval=0, add_translator_note=False, context_memory="smart")
    settings["_runtime"] = {"explicit_quality_controls": ["context_memory", "batch_token_budget"]}
    return settings


def source(root, lines=("The old station.", "The new station.", "Next stop."), step=4):
    path = root / "trip.en.srt"
    path.write_text("".join(f"{i}\n00:00:{step*i:02},000 --> 00:00:{step*i+1:02},000\n{line}\n\n"
                            for i, line in enumerate(lines, 1)), encoding="utf-8")
    return path


def run(path, cfg, target="fr", **kwargs):
    return core.translate_subtitle_file(path, "en", target, "openrouter", cfg,
                                        resume=True, overwrite=True, **kwargs)


def answer(units, *args, **kwargs):
    return {u.id: f"La gare numéro {u.id}." for u in units}


@pytest.mark.parametrize("mode", ["smart", "full"])
def test_resume_same_requests_and_history(tmp_path, cfg, monkeypatch, mode):
    path = source(tmp_path)
    cfg["general"]["context_memory"] = mode
    calls = []

    def translate(units, *args, context_state, **kw):
        calls.append(([u.id for u in units], context_state.build_context_block(current_units=units)))
        if len(calls) == 5:
            raise Stop
        return answer(units)

    monkeypatch.setattr(core, "translate_chunk", translate)
    expected = run(path, cfg, checkpoint_dir=tmp_path / "control").read_bytes()
    with pytest.raises(Stop):
        run(path, cfg)
    assert run(path, cfg).read_bytes() == expected
    assert len(calls) == 7 and "La gare numéro 1." in calls[1][1]
    assert calls[5:] == calls[1:3]
    state = core.load_checkpoint(core.checkpoint_path_for(path, None, "fr"))
    assert state["context_metadata"]["history"] == {"exclude": []}


def test_missing_or_invalid_history_is_not_inferred(tmp_path, cfg, monkeypatch):
    path = source(tmp_path)
    monkeypatch.setattr(core, "translate_chunk", answer)
    run(path, cfg)
    slot = core.checkpoint_path_for(path, None, "fr")
    state = core.load_checkpoint(slot)
    del state["translations"]["3"]
    notes = []

    def inspect(units, *args, context_state, **kw):
        assert [u.id for u in units] == ["3"] and not context_state.previous_pairs
        assert sum("history" in n.lower() for n in notes) == 1
        raise Stop

    monkeypatch.setattr(core, "translate_chunk", inspect)
    for value in (None, {"exclude": ["3"]}, {"include": ["1", "1"]}, {"exclude": [True]},
                  {"include": ["1"], "exclude": []}, {"include": ["1", "99"]}):
        notes.clear()
        state["context_metadata"] = {} if value is None else {"history": value}
        slot.write_text(json.dumps(state), encoding="utf-8")
        with pytest.raises(Stop):
            run(path, cfg, progress=notes.append)


def test_repaired_answer_excluded_and_conflict_survives(tmp_path, cfg, monkeypatch):
    path = source(tmp_path)
    calls = []

    def translate(units, *a, context_state, **kw):
        calls.append(units[0].id)
        if len(calls) == 1:
            return {"1": "Sure! Here are the translations you asked for."}
        if len(calls) == 3:
            raise Stop
        return answer(units)

    monkeypatch.setattr(core, "translate_chunk", translate)
    with pytest.raises(Stop):
        run(path, cfg)
    assert calls == ["1", "1", "2"]
    state = core.load_checkpoint(core.checkpoint_path_for(path, None, "fr"))
    assert state["context_metadata"]["history"] == {"include": []}


def test_conflict_survives(tmp_path):
    units = core.parse_subtitle_text(source(tmp_path).read_text(), ".srt").units
    context = ContextState(term_proposals=True)
    for target in ("gare", "station"):
        data = json.dumps({"proposed_terms": [{"source_term": "station", "suggested_target": target}]})
        context.accept_metadata(data, units, accepted={"1": target})
    restored = ContextState(term_proposals=True)
    restored.restore_metadata(context.metadata_snapshot(), units)
    restored.accept_metadata(data, units, accepted={"2": "station"})
    assert not restored.proposed_terms


def test_duplicate_only_after_interruption(tmp_path, cfg, monkeypatch):
    path = source(tmp_path, ["Here.", "Wait.", "There."] * 2, step=1)
    save = core.save_checkpoint
    calls = []

    def interrupt(*a, **kw):
        save(*a, **kw)
        raise Stop

    def translate(units, *args, usage, **kw):
        calls.append([u.id for u in units])
        usage.unresolved_cue_ids.append("2")
        return answer(units)

    monkeypatch.setattr(core, "translate_chunk", translate)
    monkeypatch.setattr(core, "save_checkpoint", interrupt)
    with pytest.raises(Stop):
        run(path, cfg)
    monkeypatch.setattr(core, "save_checkpoint", save)
    usage = core.ProviderUsage()
    run(path, cfg, usage=usage)
    assert calls == [["1", "2", "3", "4", "6"]]
    assert usage.unresolved_cue_ids == ["2", "5"]


def test_neighbour_speaker_key():
    units = [TranslationUnit(str(i), t, t) for i, t in enumerate(["Here", "Wait", "There"] * 2)]
    units[0].tags["__speaker__"] = "Ann"
    assert not deduplicate_units(units)[1]


def test_stacked_different_scope():
    units = [TranslationUnit(str(i), "Wait", "Wait") for i in range(5)]
    for unit in units[1::3]:
        unit.tags.update(__ass_prefix__="Dialogue:", __start__="0:00:01.00", __end__="0:00:02.00")
    units[4].tags["__scene_terms__"] = "different"
    assert "4" not in deduplicate_units(units)[1]


def test_parallel_holes_preserve_plan(tmp_path, cfg, monkeypatch):
    path = source(tmp_path, [f"The station {i} " + "along the river " * 7 for i in range(6)], step=2)
    cfg["general"].update(batch_token_budget=100, batch_mode="fixed", scene_aware_batching=False,
                          parallel=3, context_memory="none")
    calls = []

    def translate(units, *a, **kw):
        calls.append([u.id for u in units])
        return answer(units)

    monkeypatch.setattr(core, "translate_chunk", translate)
    run(path, cfg)
    assert sorted(calls) == [["1", "2"], ["3", "4"], ["5", "6"]]
    slot = core.checkpoint_path_for(path, None, "fr")
    state = core.load_checkpoint(slot)
    for uid in ("2", "5"):
        del state["translations"][uid]
    slot.write_text(json.dumps(state), encoding="utf-8")
    calls.clear()
    estimate = batch_plan.estimate_paths([path], cfg, "openrouter", "en", ("fr",), resume=True)
    trace = {}
    run(path, cfg, trace=trace)
    assert sorted(calls) == [["2"], ["5"]]
    assert estimate["translation_batches_per_target"] == trace["estimate"]["estimated_requests"] == 2
    assert [r["first_id"] for r in estimate["batch_plan"]] == ["2", "5"]


def test_input_replaced_after_decode(cfg, monkeypatch):
    with repo_work() as root:
        path = source(root)
        before = path.read_bytes()
        stamp = path.stat().st_mtime_ns
        slot = core.checkpoint_path_for(path, None, "fr")
        seen = []

        def translate(units, *a, **kw):
            if not seen:
                other = root / "other.srt"
                other.write_bytes(before.replace(b"old", b"big"))
                os.utime(other, ns=(stamp, stamp))
                other.replace(path)
            seen.extend(u.id for u in units)
            return answer(units)

        monkeypatch.setattr(core, "translate_chunk", translate)
        run(path, cfg)
        assert core.load_checkpoint(slot)["input_sha256"] == hashlib.sha256(before).hexdigest()
        monkeypatch.setattr(checkpoint, "file_sha256", lambda p: pytest.fail("second read"))
        notes = []
        run(path, cfg, progress=notes.append)
        assert seen == ["1", "2", "3"] * 2
        assert any("charges" in n for n in notes)
        assert core.load_checkpoint(slot.with_name("2." + slot.name))["input_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()


def test_extracted_preview_uses_persistent_slot(tmp_path, cfg, monkeypatch):
    media = tmp_path / "video.mkv"
    media.write_bytes(b"synthetic")
    monkeypatch.setattr(core, "translate_chunk", answer)
    for name in ("first", "second"):
        folder = tmp_path / name
        folder.mkdir()
        path = source(folder)
        if name == "first":
            run(path, cfg, checkpoint_dir=tmp_path / ".nyx-progress", output_base=media)
    for directory, expected in ((None, 0), (tmp_path / "explicit", 3)):
        estimate = batch_plan.estimate_paths([path], cfg, "openrouter", "en", ("fr",), media_path=media,
                                             resume=True, checkpoint_dir=directory)
        assert estimate["translation_batches_per_target"] == expected
    assert not (tmp_path / "explicit").exists()


def test_approved_saved_and_fresh_protection(tmp_path, cfg, monkeypatch):
    path = source(tmp_path, ["Welcome home."])
    db = tmp_path / "test.sqlite"
    cfg["general"].update(translation_memory=str(db), style_profile="netflix-arabic",
                          shorten_long_dialogue=True, default_quality="refined")
    units = core.parse_subtitle_text(path.read_text(), ".srt").units
    key = context_fingerprint(units, 0)
    with TranslationMemory(db) as memory:
        entry = memory.propose(units[0].text, "أهلا بعودتك.", "en", "ar", key)
        memory.set_status(entry, "approved")
    exclusions = []
    reviews = []

    def shorten(*args, excluded, **kwargs):
        exclusions.append(excluded)
        return args[1], {"accepted": 0, "asked": 0}

    def review(units, *a, **kw):
        reviews.extend(u.id for u in units)
        return {"1": "أهلا بعودتك."}

    monkeypatch.setattr(core, "shorten_long_dialogue", shorten)
    monkeypatch.setattr(core, "selective_review_candidates", lambda doc, *a, **kw: doc.units)
    monkeypatch.setattr(core, "translate_units", review)
    for _ in range(2):
        run(path, cfg, "ar")
    assert not reviews
    assert exclusions == [{"1"}, {"1"}]
    with TranslationMemory(db) as memory:
        assert memory.entries("approved")[0].use_count == 1
        memory.set_status(entry, "rejected")
    run(path, cfg, "ar")
    assert reviews == ["1"] and exclusions[-1] == set()
    with TranslationMemory(db) as memory:
        other = memory.propose(units[0].text, "مرحبا.", "en", "ar", key)
        memory.set_status(other, "approved")
    run(path, cfg, "ar")
    # A different approval does not protect the saved draft or invalidate
    # the completed review of that same draft.
    assert reviews == ["1"] and exclusions[-2:] == [set(), set()]
    with TranslationMemory(db) as memory:
        assert memory.entries("approved")[0].use_count == 0


def test_interrupted_review_keeps_accepted_edits(tmp_path, cfg, monkeypatch):
    path = source(tmp_path, ["Welcome.", "Goodbye."])
    cfg["general"].update(default_quality="refined", review_max_cues=2)
    calls = []

    def translate(units, *a, **kw):
        calls.append(len(units))
        if len(calls) == 3:
            raise Stop
        return answer(units) if len(units) == 2 else {"1": "Bienvenue."}

    monkeypatch.setattr(core, "selective_review_candidates", lambda doc, *a, **kw: doc.units)
    monkeypatch.setattr(core, "translate_units", translate)
    with pytest.raises(Stop):
        run(path, cfg)
    assert "Bienvenue." in run(path, cfg).read_text(encoding="utf-8-sig")
    assert calls == [2, 1, 1]


def test_failed_worker_keeps_response_counts(cfg):
    state = ContextState(mode="nearby")
    units = [TranslationUnit(str(i), "Hello", "Hello") for i in range(2)]

    def translate(chunk, *a, context_state, **kw):
        context_state.response_context.update(responses=1)
        if chunk[0].id == "0":
            raise Stop
        return answer(chunk)

    with pytest.raises(Stop):
        scheduler.translate_units(units, "en", "fr", "openrouter", cfg, parallel=2, max_chars=1,
                                  context_state=state, context_mode="nearby", translate_adaptive=translate)
    assert state.response_context["responses"] == 2


def test_small_context_keeps_nearby_source():
    units = [TranslationUnit(str(i), "The silence.", "The silence.") for i in range(4)]
    state = ContextState(document_units=units, context_token_budget=100)
    state.add_pair(["source " * 10], ["traduction " * 8])
    block = state.build_context_block(current_units=units[:1])
    assert "The silence." in block and estimate_context_tokens(block) <= 100


def test_original_neighbours_no_false_alias_on_resume(tmp_path, cfg, monkeypatch):
    lines = ["Here.", "Wait.", "There.", "Here.", "Wait.", "Only now.", "There."]
    path = source(tmp_path, lines, step=1)
    monkeypatch.setattr(core, "translate_chunk", answer)
    run(path, cfg)
    slot = core.checkpoint_path_for(path, None, "fr")
    state = core.load_checkpoint(slot)
    state["translations"] = {"6": "Seulement maintenant."}
    slot.write_text(json.dumps(state), encoding="utf-8")
    trace = {}
    run(path, cfg, trace=trace)
    assert "5" not in trace["deduplication"]["aliases"]


def test_memory_local_pass_rollback(tmp_path):
    path = tmp_path / "test.sqlite"
    with TranslationMemory(path) as memory:
        memory.set_status(memory.propose("Hi", "Salut", "en", "fr", ""), "approved")
    with pytest.raises(Stop):
        with TranslationMemory(path, batch_writes=True) as memory:
            memory.lookup("Hi", "en", "fr", "")
            memory.propose("Yes", "Oui", "en", "fr", "")
            raise Stop
    with TranslationMemory(path, read_only=True) as memory:
        assert memory.entries()[0].use_count == 0 and not memory.entries("proposed")


def test_parallel_failed_wave_reuses_middle(tmp_path, cfg, monkeypatch):
    path = source(tmp_path, ["First stop.", "Waiting for news. " * 18, "Last stop."])
    cfg["general"].update(batch_token_budget=100, scene_aware_batching=False, batch_mode="fixed",
                          parallel=3, context_memory="none")
    calls = []

    def partial(units, *args, **kw):
        calls.append([u.id for u in units])
        if units[0].id != "2":
            raise Stop
        return answer(units)

    monkeypatch.setattr(core, "translate_chunk", partial)
    with pytest.raises(Stop):
        run(path, cfg)
    assert sorted(calls) == [["1"], ["2"], ["3"]]
    estimate = batch_plan.estimate_paths([path], cfg, "openrouter", "en", ("fr",), resume=True)
    assert [r["first_id"] for r in estimate["batch_plan"]] == ["1", "3"]
    monkeypatch.setattr(core, "translate_chunk", answer)
    trace = {}
    run(path, cfg, trace=trace)
    assert trace["scheduler"]["chunk_count"] == 2


def test_agent_pending_and_submitted_resume(tmp_path, cfg):
    from nyx_ai_translator.agent.exchange import AgentExchangePending, AgentTranslationExchange

    path = source(tmp_path, ["The station.", "Another train."])
    db = tmp_path / "exchange.db"
    cfg["_runtime"].update(agent_exchange={"job_id": "job", "db_path": db}, agent_exchange_park_on_pending=True)

    def resume():
        return core.translate_subtitle_file(path, "en", "fr", "agent_assisted", cfg, resume=True)

    with AgentTranslationExchange(db) as exchange:
        exchange.register_job("job")
        for i in range(1, 3):
            with pytest.raises(AgentExchangePending):
                resume()
            batch = exchange.next_batch("job")
            assert batch.sequence == i
            if i == 2:
                assert "La gare." in batch.guidance["context"]
                with pytest.raises(AgentExchangePending):
                    resume()
                assert exchange.job_summary("job")["batch_count"] == 2
            exchange.submit(job_id="job", batch_id=batch.batch_id, translations={str(i): "La gare."})
        assert resume().is_file() and exchange.job_summary("job")["consumed"] == 2


def test_unsafe_approval_still_fails_validation_without_paid_rewrite_on_resume(tmp_path, cfg, monkeypatch):
    from nyx_ai_translator.storage.publication import ValidationFailure
    path = source(tmp_path, ["Mǎ Cheng is here."])
    cfg["general"].update(qa_mode="pro", translation_memory=str(tmp_path / "tm.sqlite"))
    cfg["_runtime"]["explicit_quality_controls"].append("qa_mode")
    units = core.parse_subtitle_text(path.read_text(encoding="utf-8"), ".srt").units
    with TranslationMemory(tmp_path / "tm.sqlite") as memory:
        key = context_fingerprint(units, 0)
        memory.set_status(memory.propose(units[0].text, "مǎ تشينغ هنا.", "en", "ar", key), "approved")
    calls = []

    def repair(units, *a, retry_smaller=False, **kw):
        calls.append(retry_smaller)
        return {"1": "باتي هنا."}

    monkeypatch.setattr(core, "translate_units", repair)
    publish = core._publish_translation

    def interrupt(*a, **kw):
        raise Stop

    monkeypatch.setattr(core, "_publish_translation", interrupt)
    with pytest.raises(Stop):
        run(path, cfg, "ar")
    monkeypatch.setattr(core, "_publish_translation", publish)
    with pytest.raises(ValidationFailure, match="script leakage.*#1"):
        run(path, cfg, "ar")
    assert calls == []
    assert not (tmp_path / "trip.ar.srt").exists()
    with TranslationMemory(tmp_path / "tm.sqlite") as memory:
        assert [(e.status, e.target_text) for e in memory.entries()] == [("approved", "مǎ تشينغ هنا.")]


def test_unapproved_script_repair_reuses_repaired_checkpoint_on_resume(tmp_path, cfg, monkeypatch):
    path = source(tmp_path, ["The station is nearby."])
    cfg["general"].update(qa_mode="pro", default_quality="fast")
    cfg["_runtime"]["explicit_quality_controls"].append("qa_mode")
    calls = []

    def translate(units, *a, **kw):
        calls.append([u.id for u in units])
        return {"1": "المحطǎة قريبة." if len(calls) == 1 else "المحطة قريبة."}

    monkeypatch.setattr(core, "translate_units", translate)
    with monkeypatch.context() as m:
        def interrupt(*args, **kwargs):
            raise Stop
        m.setattr(core, "_publish_translation", interrupt)
        with pytest.raises(Stop):
            run(path, cfg, "ar")
    assert calls == [["1"], ["1"]]
    assert "المحطة قريبة." in run(path, cfg, "ar").read_text(encoding="utf-8-sig")
    assert calls == [["1"], ["1"]]


@pytest.mark.parametrize("ocr", [False, True])
def test_estimate_reextracts_into_another_workspace(tmp_path, cfg, monkeypatch, ocr):
    from types import SimpleNamespace
    from nyx_ai_translator.media.extract import media_temp_stem
    from nyx_ai_translator.ocr import pipeline

    media = tmp_path / ("film.sup" if ocr else "film.mkv")
    media.write_bytes(b"local fixture")
    cfg["ocr"].update(enabled=True, language="English", keep_intermediate=False)
    folders = []

    def extract(video, track, folder):
        folders.append(folder)
        name = "film.ocr.en.srt" if ocr else f"{media_temp_stem(video)}.track0.srt"
        core.ownership.write_output(folder / name, source(tmp_path, ["Go!", "Hi!"]).read_bytes())
        return folder / name

    def recognize(video, base, track, *a, **kw):
        return SimpleNamespace(artifacts={"source_srt": extract(video, track, base.parent)})

    monkeypatch.setattr(core, "ensure_embedded_dependencies", lambda **kw: None)
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda p: [
        core.SubtitleTrack(global_index=0, subtitle_ordinal=0, matroska_track_id=None,
                           codec="subrip", language="eng", title="Test")])
    monkeypatch.setattr(core, "extract_embedded_subtitle", extract)
    monkeypatch.setattr(pipeline, "run_native_pgs_ocr", recognize)
    monkeypatch.setattr(core, "translate_chunk", answer)
    core.translate_input_file(media, "auto", "fr", "openrouter", cfg, track_choice="0", resume=True)
    with core.prepare_estimate_input(media, cfg, track_choice="0") as prepared:
        estimate = batch_plan.estimate_paths([prepared.path], core._ocr_input_config(cfg) if ocr else cfg,
                                             "openrouter", "auto", ("fr",), resume=True, media_path=media,
                                             input_encoding=prepared.input_encoding, metadata_language=prepared.language)
        assert folders[0] != folders[1] and not folders[0].exists()
        assert estimate["translation_batches_per_target"] == 0
    assert not folders[1].exists()


def test_literal_rebind_and_history_membership(tmp_path, cfg, monkeypatch):
    path = source(tmp_path, ["Show <TAG_37>.", "Stop.", "Turn.", "Go."])
    calls = []

    def translate(units, *a, context_state, **kw):
        uid = units[0].id
        calls.append(uid)
        if uid == "1":
            return {uid: units[0].text.replace("Show", "Afficher")}
        if uid == "2" and calls.count(uid) == 1:
            return {uid: "Sure! Here are the translations you asked for."}
        if uid == "4":
            if calls.count(uid) == 1:
                raise Stop
            first = context_state.document_units[0].text
            assert context_state.previous_pairs == [
                ([first], [first.replace("Show", "Afficher")]), (["Turn."], ["Tournez."])]
        return {uid: {"2": "Arrêtez.", "3": "Tournez.", "4": "Allez."}[uid]}

    monkeypatch.setattr(core, "translate_chunk", translate)
    with pytest.raises(Stop):
        run(path, cfg)
    state = core.load_checkpoint(core.checkpoint_path_for(path, None, "fr"))
    assert state["context_metadata"]["history"] == {"exclude": ["2"]}
    assert "Afficher <TAG_37>." in run(path, cfg).read_text(encoding="utf-8-sig")
    assert calls == ["1", "2", "2", "3", "4", "4"]


def test_stacked_approved_layers_retain_independent_answers(tmp_path, cfg, monkeypatch):
    from test_phase24_gate6_hygiene import STACKED

    path = tmp_path / "layers.en.ass"
    path.write_text(STACKED, encoding="utf-8")
    units = core.parse_subtitle_text(STACKED, ".ass").units
    db = tmp_path / "layers.sqlite"
    cfg["general"]["translation_memory"] = str(db)
    approved = ["أين الدفتر؟", "أين الكراسة؟"]
    with TranslationMemory(db) as memory:
        for i, text in enumerate(approved):
            key = context_fingerprint(units, i)
            memory.set_status(memory.propose(units[i].text, "<TAG_1>" + text, "en", "ar", key), "approved")
    calls = []

    def translate(batch, *a, **kw):
        calls.extend(u.id for u in batch)
        return {u.id: ("<TAG_1>الدفتر." if "<TAG_1>" in u.text else "الجملة الأخيرة.") for u in batch}

    monkeypatch.setattr(core, "translate_chunk", translate)
    first = run(path, cfg, "ar").read_bytes()
    assert run(path, cfg, "ar").read_bytes() == first
    assert calls == [u.id for u in units[2:]]
    assert all(text in first.decode("utf-8-sig") for text in approved)
    with TranslationMemory(db, read_only=True) as memory:
        assert [e.use_count for e in memory.entries("approved")] == [1, 1]


def test_unknown_progress_preserved_before_dispatch(tmp_path, cfg, monkeypatch):
    path = source(tmp_path, ["Wait."])
    monkeypatch.setattr(core, "translate_chunk", answer)
    run(path, cfg)
    slot = core.checkpoint_path_for(path, None, "fr")
    state = core.load_checkpoint(slot)
    state["schema_version"] = 999
    slot.write_text(json.dumps(state), encoding="utf-8")
    before = slot.read_bytes()
    notes = []

    def fresh(units, *a, **kw):
        assert any("charges" in n for n in notes)
        return answer(units)

    monkeypatch.setattr(core, "translate_chunk", fresh)
    run(path, cfg, progress=notes.append)
    assert before == slot.read_bytes() and slot.with_name("2." + slot.name).is_file()


def test_combined_preview_discloses_later_target_before_requests(tmp_path, cfg, monkeypatch):
    path = source(tmp_path)
    monkeypatch.setattr(core, "translate_chunk", answer)
    run(path, cfg)
    slot = core.checkpoint_path_for(path, None, "fr")
    state = core.load_checkpoint(slot)
    del state["translations"]["3"]
    del state["context_metadata"]["history"]
    slot.write_text(json.dumps(state), encoding="utf-8")
    before = slot.read_bytes()
    for incompatible in (False, True):
        if incompatible:
            cfg["providers"]["openrouter"]["model"] = "different"
        preview = batch_plan.estimate_paths([path], cfg, "openrouter", "en", ("de", "fr"),
                                            resume=True, aggregate=True)
        assert "future replies" in preview["note"]
        assert "charges" in preview["checkpoint_notice"] if incompatible else "history" in preview["history_notice"]
        assert "station" not in json.dumps(preview["privacy_receipt"]) and slot.read_bytes() == before


def test_auto_ocr_uses_track_language_only_for_embedded_subtitles(tmp_path, cfg):
    from nyx_ai_translator.ocr.languages import OcrLanguageError

    cfg["ocr"].update(enabled=True, language="auto")
    text = source(tmp_path)

    def estimate(media):
        return batch_plan.estimate_paths([text], core._ocr_input_config(cfg), "openrouter", "auto",
                                         ("fr",), media_path=media, metadata_language="eng", resume=True)

    assert estimate(tmp_path / "film.mkv")["translation_batches_per_target"] == 3
    # Even if a caller supplies a language hint, a standalone SUP has no track metadata.
    with pytest.raises(OcrLanguageError, match="unknown"):
        estimate(tmp_path / "film.SUP")
