"""End-to-end local OCR behavior using tiny synthetic bitmaps and TSV replies."""
from dataclasses import replace
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.settings import GuiDefaults
from nyx_ai_translator.media.folder_sources import describe_source
from nyx_ai_translator.ocr import cache, evidence, pgs, pipeline, tesseract
from nyx_ai_translator.storage import leases
from phase31_support import estimate_guard, record_provider_requests
from test_phase5_pgs_parser import composition_object, end, ods, pcs, pds
from test_phase5_tesseract import HEADER, fixture, row, runner_for
from test_phase31b_gate0_guards import playback as playback
from test_phase37_gate1 import PIXEL, START, CLEAR


def sample(*colors, clear=True):
    data = START
    for i, color in enumerate(colors, 2):
        ms = i * 100
        ref = composition_object(60000, 42, 0, 0, forced=i == 3)
        data += (pcs(ms, i, 0, [ref]) + pds(ms, 0, i, [(1, color, 128, 128, 255 if color else 0)])
                 + end(ms))
    ms = (len(colors) + 2) * 100
    return data + (pcs(ms, 50, 0, []) + end(ms) if clear else b"")


@pytest.fixture
def local(tmp_path, monkeypatch):
    for env in ("LOCALAPPDATA", "XDG_DATA_HOME"):
        monkeypatch.setenv(env, str(tmp_path))
    path = tmp_path / "clip.sup"
    path.write_bytes(sample(160, 235))
    cfg = core.default_config()
    cfg["ocr"].update(enabled=True, language="en", allow_download=False, install_confirmed=False)
    _, runtime, model, _ = fixture()
    monkeypatch.setattr(pipeline, "ensure_tesseract_runtime", lambda *a, **k: runtime)
    monkeypatch.setattr(pipeline, "resolve_language_model", lambda *a, **k: model)
    original = tesseract.run_tesseract_tsv
    calls = []

    def run(image, *a, **kw):
        def reply(command, **kwargs):
            index = len(calls)
            calls.append(command[command.index("-l")+1])
            output = state.replies[index % len(state.replies)]
            if isinstance(output, int):
                return SimpleNamespace(returncode=output, stderr=b"private")
            if output is None:
                raise subprocess.TimeoutExpired(command, 1)
            return SimpleNamespace(returncode=0, stdout=output.encode(), stderr=b"")
        if kw.get("runner") is subprocess.run:
            kw["runner"] = reply
        return original(image, *a, **kw)
    monkeypatch.setattr(tesseract, "run_tesseract_tsv", run)
    good = HEADER + row(1, 1, 97, "مرحبا 12!")
    state = SimpleNamespace(cfg=cfg, path=path, good=good, calls=calls, replies=[good])
    state.run = lambda name, **kw: pipeline.run_native_pgs_ocr(path, tmp_path / name, None, cfg["ocr"], **kw)
    return state


def test_transparent_dedupe_and_bitmap_mapping(local):
    local.path.write_bytes(sample(0, 235, 160))
    progress = []
    result = local.run("cold", progress=progress.append)
    assert len(local.calls) == 4 and len([s for s in progress if s.startswith("OCR cue")]) == 4
    assert [(c.index, c.presentation_index, c.start_ms, c.end_ms) for c in result.cues] == [
        (1, 1, 100, 200), (2, 3, 300, 400), (3, 4, 400, 500)]
    assert result.cues[1].forced and not result.cues[0].forced
    hit = local.run("warm")
    assert hit.cache_hit and hit.transparent_count == 1 and hit.cues == result.cues
    assert evidence.cue_evidence(hit, 2)["start_ms"] == 300 and len(local.calls) == 4
    assert hit.artifacts["source_srt"].read_bytes() == result.artifacts["source_srt"].read_bytes()


def test_reconstruction_upgrade_rebuilds_once_and_preserves_prior_ocr(local, monkeypatch):
    source = START + CLEAR
    local.path.write_bytes(source)
    with monkeypatch.context() as patch:
        patch.setattr(cache, "OCR_RECONSTRUCTION_VERSION", "nyx-reconstruct-5")
        local.replies = [HEADER + row(1, 1, 97, "They hate you!")]
        old = local.run("old").artifacts["cache_metadata"]
    prior = {p: p.read_bytes() for p in (old, old.with_suffix(".srt"))}
    local.calls.clear()
    local.replies = [HEADER + row(1, 1, 97, "They hate Youl!")]
    fresh = local.run("fresh")
    assert not fresh.cache_hit and local.calls
    assert fresh.artifacts["cache_metadata"] != old
    local.calls.clear()
    hit = local.run("hit")
    assert hit.cache_hit and not local.calls
    expected = b"1\n00:00:00,100 --> 00:00:00,300\nThey hate Youl!\n"
    for result in (fresh, hit):
        assert result.artifacts["source_srt"].read_bytes() == expected
    assert local.path.read_bytes() == source
    assert all(p.read_bytes() == data for p, data in prior.items())


def test_legacy_key_allows_recache(local, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(cache, "OCR_CACHE_SCHEMA", 2)
        old = local.run("old").artifacts["cache_metadata"]
        contents = old.read_bytes()
    current = local.run("new")
    assert not current.cache_hit and old != current.artifacts["cache_metadata"]
    assert local.run("hit").cache_hit and old.read_bytes() == contents


def test_zero_clear(local):
    # Put the unused object in the first display set.
    local.path.write_bytes(START[:-13] + ods(100, 8, 0, 192, b"\0\0\4\0\0\0\0") + end(100)
                           + CLEAR[:13] + bytes(4) + CLEAR[17:])
    assert local.run("clear").cues[0].end_ms == 300


def test_unresolved_cache_and_recovery(local):
    local.replies = [local.good]*2 + [HEADER]*3
    first = local.run("cold")
    assert first.cues[1].text == "" and first.unresolved_count == 1 and len(local.calls) == 5
    hit = local.run("warm")
    assert hit.cache_hit and hit.cues == first.cues and hit.unresolved_count == 1
    translate = core.translate_external_image_subtitle
    review = local.path.with_name("clip.ocr.en.review.srt")
    review.write_bytes(b"manual edit")
    with estimate_guard():
        with pytest.raises(ValueError, match="review.2.srt"):
            translate(local.path, "en", "ar", "openrouter", local.cfg)
        assert review.read_bytes() == b"manual edit"
        retained = review.with_suffix(".2.srt")
        assert retained.read_bytes() == first.artifacts["source_srt"].read_bytes()
        assert describe_source(retained).derived and describe_source(retained).episode == "clip"
        local.cfg["ocr"]["keep_intermediate"] = False
        with pytest.raises(ValueError, match="blank OCR"):
            core.estimate_file(retained, cfg=local.cfg)
        retained.write_bytes(retained.read_bytes().replace(b"00:00:00,300\n\n", b"00:00:00,300\nadded\n"))
        assert core.estimate_file(retained, cfg=local.cfg)["cues"] == 3
        # External translation has a track descriptor, unlike the raw pipeline call.
        after_translation = len(local.calls)
        retained.write_bytes(b"keep")
        with pytest.raises(ValueError, match="keep-ocr-intermediate"):
            translate(local.path, "en", "ar", "openrouter", local.cfg)
        assert not review.with_suffix(".3.srt").exists() and len(local.calls) == after_translation


def test_local_partial_estimate_no_publication(local):
    local.replies = [HEADER]*3 + [local.good]*2
    with estimate_guard(), core.prepare_estimate_input(local.path, local.cfg) as prepared:
        result = core.estimate_file(prepared.path, cfg=core._ocr_input_config(local.cfg, prepared),
                                    provider="openrouter", input_price=2, output_price=2)
        assert result["ocr_unresolved"] == 2 and result["cues"] == 1
        assert result["estimated_cost"] is None and result["estimated_cost_all_targets"] is None
        assert not list(local.path.parent.glob("*.srt"))


def test_transient_failures_never_cached(local):
    local.replies = [local.good]*2 + [None]*3
    result = local.run("slow")
    assert result.unresolved_count == 1 and "cache_metadata" not in result.artifacts
    local.cfg["ocr"]["cue_timeout_seconds"] = 60
    local.replies = [local.good]
    retry = local.run("retry")
    assert not retry.cache_hit and retry.unresolved_count == 0


def test_missing_end_is_never_synthesized(local):
    local.path.write_bytes(sample(160, clear=False))
    result = local.run("tail")
    assert result.missing_end == (2, 200) and result.unresolved_count == 1
    assert len(result.cues) == 1 and len(local.calls) == 2
    assert local.run("tail2").missing_end == (2, 200)


@pytest.mark.parametrize("output", [HEADER, "invalid", HEADER + row(1, 1, float("inf"), "bad")], ids=["empty", "malformed", "infinite"])
def test_all_unusable_is_failure(local, output):
    local.replies = [output]
    with pytest.raises(tesseract.OcrRecognitionError):
        local.run("unusable")
    assert not list(local.path.parent.rglob("*.srt"))


def test_no_invisible_guess_when_palette_missing(local):
    local.path.write_bytes(START[:-13] + ods(100, 60000, 0, 192, PIXEL[:-1] + b"\x02") + end(100) + CLEAR)
    with pytest.raises(pgs.PgsFormatError, match="palette"):
        local.run("broken")


def test_disagreement_no_extra_attempts(local):
    local.replies = [local.good, local.good + row(2, 1, 96, "هنا")]
    cold = local.run("out")
    assert "attempt-disagreement" in cold.cues[0].warnings
    assert local.run("other").cues[0].warnings == cold.cues[0].warnings
    assert len(local.calls) == 4
    for words, warn in [("One   two", False), ("One", True)]:
        runner, _ = runner_for([HEADER + row(1, 1, 96, s) for s in ("One two", words)])
        result = tesseract.recognize_rendered_cue(*fixture(), runner=runner)
        assert ("attempt-disagreement" in result.warnings) is warn


def test_cancel_on_reuse(local):
    local.path.write_bytes(sample(235, 160))
    def stop(message):
        if message.startswith("OCR cue 2"):
            raise RuntimeError("cancelled")
    with pytest.raises(RuntimeError, match="cancelled"):
        local.run("out", progress=stop)
    assert len(local.calls) == 2 and not list(local.path.parent.rglob("*.srt"))


def test_languages_and_review_names():
    assert GuiDefaults.from_config({"ocr": {"language": "ara"}}).ocr_language == "Arabic"
    for name in ("clip.ocr.ar.review.srt", "clip.ocr.ar.review.2.srt"):
        assert describe_source(Path(name)).derived
    assert not describe_source(Path("clip.ar.review.srt")).derived


def test_directory_creation_race(tmp_path, monkeypatch):
    monkeypatch.setattr(leases, "state_root", lambda **kw: tmp_path / "app")
    mkdir = Path.mkdir
    def race(path, *args, **kwargs):
        mkdir(path, *args, **kwargs)
        if path.name == "app":
            raise PermissionError
    monkeypatch.setattr(Path, "mkdir", race)
    assert leases.state_directory().is_dir()


def test_playback_language_and_edit_recovery(local, playback):
    registry, media = playback
    session = registry.create(media)
    parent = session.add_subtitle(local.path)
    def recognize(language):
        session.start_ocr(parent.id, dict(local.cfg["ocr"], language=language))
        task = session.ocr_tasks[parent.id]
        task.join()
        assert task.state == "completed", task.error
        return task.result_track_id
    en = recognize("English")
    doc = session.document(en)
    doc.patch("1", "My edit", 0)
    assert recognize("eng") == en
    ar = recognize("ar")
    assert ar != en and local.calls[-1] == "ara"
    assert session.document(en).dirty and session.ocr_evidence[en].request.language == "eng"
    assert recognize("en") == en and session.document(en) is doc
    registry.delete(session.id)


def test_playback_empty_slot_draft_and_save(local, playback):
    registry, media = playback
    local.replies = [local.good]*2 + [HEADER]*3

    def open_track(session, language):
        parent = session.add_subtitle(local.path)
        session.start_ocr(parent.id, dict(local.cfg["ocr"], language=language))
        task = session.ocr_tasks[parent.id]
        task.join()
        assert task.state == "completed", task.error
        return session.document(task.result_track_id)

    first = registry.create(media)
    doc = open_track(first, "Arabic")
    assert doc.cues()["cues"][1]["text"] == ""
    with pytest.raises(ValueError, match="blank OCR"):
        doc.save()
    doc.patch("2", "هنا 42؟", 0)
    registry.delete(first.id)
    second = registry.create(media)
    assert not open_track(second, "English").dirty
    recovered = open_track(second, "ara")
    assert recovered.draft_restored and recovered.edits == doc.edits
    output = recovered.save()
    assert "هنا 42؟" in output.read_bytes().decode("utf-8-sig")
    recovered.patch("2", "بعد الحفظ", recovered.revision)
    registry.delete(second.id)
    third = registry.create(media)
    reopened = third.document(third.add_subtitle(output).id)
    assert reopened.draft_restored and reopened.edits["2"] == "بعد الحفظ"
    registry.delete(third.id)


def test_playback_conflict_and_close(local, playback, monkeypatch):
    import threading
    registry, media = playback
    session = registry.create(media)
    parent = session.add_subtitle(local.path)
    started, resume = threading.Event(), threading.Event()
    original = tesseract.run_tesseract_tsv

    def wait(*a, **kw):
        started.set()
        assert resume.wait(5)
        return original(*a, **kw)
    monkeypatch.setattr(tesseract, "run_tesseract_tsv", wait)
    with pytest.raises(ValueError, match="unknown"):
        session.start_ocr(parent.id, dict(local.cfg["ocr"], language="auto"))
    task_id = session.start_ocr(parent.id, local.cfg["ocr"])["task_id"]
    task = session.ocr_tasks[parent.id]
    assert started.wait(5)
    assert task_id == session.start_ocr(parent.id, dict(local.cfg["ocr"], language="eng"))["task_id"]
    with pytest.raises(ValueError, match="already running"):
        session.start_ocr(parent.id, dict(local.cfg["ocr"], language="ara"))
    closer = threading.Thread(target=task.close)
    closer.start()
    try:
        for _ in range(100):
            if task.public()["state"] == "cancelled":
                break
            threading.Event().wait(.005)
    finally:
        resume.set()
        closer.join()
        task.join()
    assert task.state == "cancelled" and len(local.calls) <= 2
    assert not session.ocr_evidence and not list(local.path.parent.rglob("*.srt"))
    registry.delete(session.id)


def test_bad_runtime_never_becomes_an_empty_slot(local, monkeypatch):
    def fail(*args, **kwargs):
        return SimpleNamespace(returncode=1, stderr=b"private text")
    with pytest.raises(tesseract.OcrRecognitionError) as error:
        tesseract.recognize_rendered_cue(*fixture(), runner=fail)
    assert "private" not in str(error.value)


def test_transparent_edges_and_stale_evidence(local):
    import os
    data = sample(0, 235, 0)
    local.path.write_bytes(data.replace(pds(100, 0, 0, [(1,235,128,128,255)]),
                                        pds(100, 0, 0, [(1,235,128,128,0)])))
    result = local.run("edges")
    assert result.transparent_count == 3 and result.cues[0].presentation_index == 3
    before = local.path.stat()
    local.path.write_bytes(data)
    os.utime(local.path, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(ValueError, match="changed"):
        evidence.cue_evidence(result, 1)


def test_agent_partial_estimate_and_authorized_review(local):
    from nyx_ai_translator.agent.contracts import AgentAction, AgentRequest
    from nyx_ai_translator.agent.service import AgentService

    service = AgentService(config_loader=lambda: local.cfg, allowed_roots=[local.path.parent])
    payload = dict(provider="free", target_languages=["ar"], input_path=str(local.path), ocr=dict(enabled=True, language="English", keep_intermediate=True))
    local.replies = [local.good]*2 + [HEADER]*3
    with estimate_guard():
        estimate, code = service.execute(AgentRequest(AgentAction.ESTIMATE, payload))
        assert code == 0, estimate.error
        assert estimate.result["ocr_unresolved"] == 1 and estimate.result["estimated_cost"] is None
    with record_provider_requests(lambda request: pytest.fail("unexpected provider")) as requests:
        failed, code = service.execute(AgentRequest(AgentAction.TRANSLATE, payload))
    assert not requests
    assert code and failed.error.required_action["type"] == "correct_ocr_source", failed.error
    artifact, = failed.artifacts
    assert artifact.kind == "ocr-review" and Path(artifact.path).is_file()
    assert len(local.calls) == 5


def test_corrupt_review_status_or_mapping_is_a_miss(local):
    import json
    local.replies = [local.good]*2 + [HEADER]*3
    result = local.run("valid")
    path = result.artifacts["cache_metadata"]
    data = json.loads(path.read_bytes())
    data["unresolved_count"] = 0
    path.write_bytes(json.dumps(data).encode())
    assert not local.run("invalid").cache_hit
    data["unresolved_count"] = 1
    data["cues"][1]["presentation_index"] = 1
    path.write_bytes(json.dumps(data).encode())
    assert not local.run("invalid2").cache_hit


def test_undefined_background_with_visible_text(local):
    # Compact run of color zero, then one defined foreground pixel.
    pixels = b"\0\0\x07\0\x02\0\x01\0\x01\x01"
    local.path.write_bytes(START[:-13] + ods(100, 60000, 0, 192, pixels) + end(100) + CLEAR)
    result = local.run("palette")
    assert len(local.calls) == 2 and result.cues[0].text == "مرحبا 12!"
    assert "undefined-palette" in result.cues[0].warnings
    hit = local.run("hit")
    assert hit.cache_hit and hit.cues == result.cues


def test_clipped_and_offscreen_objects_preserve_timed_slots(local):
    pixels = b"\0\0\x06\0\x02\0\x01\x01\x01"
    data = START[:-13] + ods(100, 60000, 0, 192, pixels) + end(100)
    for i, x in enumerate((1919, 1920, 0), 2):
        ref = composition_object(60000, 42, x, 0)
        data += pcs(i*100, i, 0, [ref]) + end(i*100)
    local.path.write_bytes(data + pcs(500, 5, 0, []) + end(500))
    result = local.run("clip")
    first, clipped, outside, last = result.cues
    assert first.text == clipped.text == last.text and clipped.text
    assert "object-clipped" in clipped.warnings and not first.warnings and not last.warnings
    assert not outside.text and "outside-canvas" in outside.warnings
    assert (outside.start_ms, outside.end_ms, result.unresolved_count) == (300, 400, 1)
    assert local.run("clip-hit").cues == result.cues


@pytest.mark.parametrize("bad", [1, "invalid", HEADER + row(1, 1, -1, "bad")], ids=["exit", "tsv", "negative"])
def test_one_failed_attempt_retries_without_reusing_failure(local, bad):
    local.replies = [bad] + [local.good]*5
    result = local.run("recovered")
    assert result.unresolved_count == 0 and len(local.calls) == 6
    assert "ocr-attempt-failed" in result.cues[0].warnings
    assert "ocr-attempt-failed" not in result.cues[2].warnings
    assert "cache_metadata" not in result.artifacts


def test_isolated_engine_failure_preserves_later_cues(local):
    local.replies = [local.good]*2 + [1]*3
    result = local.run("failed")
    assert [bool(c.text) for c in result.cues] == [True, False, True]
    assert "ocr-attempt-failed" in result.cues[1].warnings
    assert "cache_metadata" not in result.artifacts
    local.replies = [1]
    with pytest.raises(tesseract.OcrRecognitionError):
        local.run("systemic")
    assert len(local.calls) == 5 + 6


def test_duplicate_attempts_are_independent(local):
    frame, runtime, model, language = fixture()
    first, again = tesseract.recognize_rendered_cues(
        [frame, replace(frame, index=2)], runtime, model, language)
    again.warnings.append("later")
    again.attempts[0].suspicious.append("later")
    again.attempts.clear()
    assert "later" not in first.warnings and "later" not in first.attempts[0].suspicious
    assert len(local.calls) == 2


def test_partial_review_protects_actual_path(local):
    local.replies = [local.good]*2 + [HEADER]*3
    normal = local.path.with_name("clip.ocr.en.srt")
    actual = normal.with_suffix(".review.srt")
    translate = core.translate_external_image_subtitle
    with estimate_guard():
        with pytest.raises(ValueError, match="Review CSV"):
            translate(local.path, "en", "ar", "openrouter", local.cfg, review_csv=actual)
        assert not actual.exists()
        with pytest.raises(pipeline.OcrReviewRequired) as err:
            translate(local.path, "en", "ar", "openrouter", local.cfg, review_csv=normal)
    assert err.value.review_path == actual and actual.is_file() and not normal.exists()
