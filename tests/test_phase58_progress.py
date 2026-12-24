"""Offline work accounting at merge boundaries, independent of logs and draft display."""
from http.client import RemoteDisconnected
import json
import threading

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService, JobRecord
from nyx_ai_translator.pipeline import checkpoint, control, memory
from nyx_ai_translator.pipeline.work_progress import WorkProgress
from test_phase33_gate2 import route as offline_route
from test_phase54_storage import _answer, _items, _source


route = offline_route
STARTS = (1, 2, 20, 21, 40)
WAVES = [["1", "2"], ["3", "4"], ["5"]]


def _setup(route, tmp_path, starts=STARTS):
    cfg, install, calls = route
    source, slot = _source(tmp_path, starts)
    cfg["general"].update(default_quality="fast", context_memory="none", batch_mode="scene",
                          scene_aware_batching=True, scene_hard_gap_seconds=2, fallback_providers=[],
                          character_name_style="off")
    observed = []
    cfg["_runtime"] = {"explicit_quality_controls": ["context_memory"], "work_progress": observed.append}
    return source, slot, cfg, install, calls, observed


def _ids(request):
    return [row["id"] for row in _items(request)]


def _respond(request, _attempt):
    assert b"work_progress" not in request.data
    return _answer({uid: f"Train numéro {uid}." for uid in _ids(request)})


def _run(source, cfg, **kwargs):
    return core.translate_subtitle_file(source, "en", "fr", "openrouter", cfg, **kwargs)


@pytest.mark.parametrize("resume", [False, True])
def test_held_dispatch_and_complete_resume_without_preview(route, tmp_path, resume):
    source, slot, cfg, install, calls, seen = _setup(route, tmp_path)
    waiting = []

    def answer(req, attempt):
        waiting.append(seen[-1])
        return _respond(req, attempt)

    install(answer)
    output = _run(source, cfg, resume=resume)
    assert waiting == [WorkProgress(5, n, 0, "translating") for n in (0, 2, 4)]
    assert seen == [*waiting, WorkProgress(5, 5, 0, "translating"),
                    WorkProgress(5, 5, 0, "qa"), WorkProgress(5, 5, 0, "saving")]
    assert [_ids(req) for req in calls] == WAVES
    assert slot.exists() == resume
    assert [unit.text for unit in core.parse_subtitle_text(output.read_text("utf-8-sig"), ".srt").units] == [
        f"Train numéro {i}." for i in range(1, 6)
    ]
    if resume:
        assert b"work_progress" not in slot.read_bytes()
        seen.clear()
        _run(source, cfg, resume=True)
        assert seen == [WorkProgress(5, 5, 0, stage) for stage in ("translating", "qa", "saving")]
        assert len(calls) == 3


def test_parallel_lost_sibling_retains_merged_ids_without_preview(route, tmp_path):
    source, slot, cfg, install, calls, seen = _setup(route, tmp_path)
    cfg["general"]["parallel"] = 2
    both_active = threading.Barrier(2)
    second_returning = threading.Event()
    trace = {}

    def answer(req, attempt):
        both_active.wait(timeout=10)
        if _ids(req) == WAVES[0]:
            assert second_returning.wait(timeout=10)
            assert seen == [WorkProgress(5, 0, 0, "translating")]
            raise RemoteDisconnected()
        second_returning.set()
        return _respond(req, attempt)

    install(answer)
    with pytest.raises(core.ProviderError) as caught:
        _run(source, cfg, trace=trace)
    assert caught.value.category == "delivery-uncertain"
    assert trace["scheduler"]["effective_parallel"] == 2
    assert sorted(_ids(req) for req in calls) == WAVES[:2]
    assert seen == [WorkProgress(5, n, 0, "translating") for n in (0, 2)]
    assert not slot.exists() and not list(tmp_path.glob("*.fr.srt"))


def test_stop_after_checkpoint_restores_only_accepted_units(route, tmp_path):
    source, slot, cfg, install, calls, seen = _setup(route, tmp_path)

    def stop(snapshot):
        seen.append(snapshot)
        if snapshot.accepted:
            raise control.JobStopped()

    install(_respond)
    cfg["_runtime"]["work_progress"] = stop
    with pytest.raises(control.JobStopped):
        _run(source, cfg, resume=True)
    assert set(checkpoint.load_checkpoint(slot)["translations"]) == {"1", "2"}
    assert len(calls) == 1
    seen.clear()
    cfg["_runtime"]["work_progress"] = seen.append
    _run(source, cfg, resume=True)
    assert [_ids(req) for req in calls] == WAVES
    assert [event.accepted for event in seen] == [2, 4, 5, 5, 5]


@pytest.mark.parametrize("mode,requested", [
    ("missing", [["1", "2"], ["2"]]),
    ("malformed", [["1", "2"], ["1", "2"], ["1"], ["2"]]),
    ("oversize", [["1", "2"], ["1"], ["2"]]),
    ("fallback", [["1", "2"], ["1", "2"]]),
])
def test_retries_repair_splits_and_fallback_emit_only_merged_work(route, tmp_path, mode, requested):
    source, _, cfg, install, calls, seen = _setup(route, tmp_path, (1, 2))
    if mode == "fallback":
        cfg["general"]["fallback_providers"] = ["openai"]
    waiting = []

    def answer(request, attempt):
        waiting.append(seen[-1])
        if mode == "missing" and attempt == 1:
            return _answer({"1": "Train numéro 1."})
        if mode == "malformed" and attempt <= 2:
            return _answer({"surprise": "Unrelated line."})
        if mode == "oversize" and attempt == 1:
            raise core.ProviderError("request-size", "Reduce request size")
        if mode == "fallback" and attempt == 1:
            raise core.ProviderError("quota", "Fixture quota exhausted")
        return _respond(request, attempt)

    install(answer)
    result = _run(source, cfg)
    assert [_ids(req) for req in calls] == requested
    assert waiting == [WorkProgress(2, 0, 0, "translating")] * len(calls)
    assert [event.accepted for event in seen] == [0, 2, 2, 2]
    assert [unit.text for unit in core.parse_subtitle_text(result.read_text("utf-8-sig"), ".srt").units] == [
        "Train numéro 1.", "Train numéro 2.",
    ]


def test_failed_checkpoint_cannot_replay_or_erase_previous_batch(route, tmp_path, monkeypatch):
    source, slot, cfg, install, calls, seen = _setup(route, tmp_path)
    install(_respond)
    save = core.save_checkpoint

    def fail_second(*args, **kwargs):
        if len(args[6]) > 2:
            raise OSError("synthetic save failure")
        return save(*args, **kwargs)

    monkeypatch.setattr(core, "save_checkpoint", fail_second)
    with pytest.raises(OSError, match="synthetic save failure"):
        _run(source, cfg, resume=True)
    assert set(checkpoint.load_checkpoint(slot)["translations"]) == {"1", "2"}
    assert [_ids(req) for req in calls] == WAVES[:2]
    assert seen == [WorkProgress(5, n, 0, "translating") for n in (0, 2, 4)]
    assert not list(tmp_path.glob("*.fr.srt"))


@pytest.mark.parametrize("fail_save", [False, True])
def test_disconnected_sinks_cannot_resend_or_hide_checkpoint_failure(route, tmp_path, monkeypatch, fail_save):
    source, _, cfg, install, calls, _ = _setup(route, tmp_path)
    install(_respond)

    def disconnect(*args, **kwargs):
        raise RuntimeError("no listeners")

    def disk_full(*args, **kwargs):
        raise OSError("disk full")

    cfg["_runtime"].update(work_progress=disconnect, draft_preview=disconnect)
    if fail_save:
        monkeypatch.setattr(core, "save_checkpoint", disk_full)
        with pytest.raises(OSError, match="disk full"):
            _run(source, cfg, resume=True)
        assert [_ids(req) for req in calls] == WAVES[:1]
    else:
        assert _run(source, cfg, resume=True).is_file()
        assert [_ids(req) for req in calls] == WAVES


def test_memory_aliases_and_duplicates_are_counted_per_eligible_id(route, tmp_path):
    source, _, cfg, install, calls, seen = _setup(route, tmp_path, (1, 2, 3, 4))
    source.write_text("\n".join(f"{i}\n00:00:0{i},000 --> 00:00:0{i+1},000\nKeep walking.\n"
                                for i in range(1, 5)), encoding="utf-8")
    units = core.parse_subtitle_text(source.read_text(encoding="utf-8"), ".srt").units
    database = tmp_path / "memory.db"
    cfg["general"]["translation_memory"] = str(database)
    with memory.TranslationMemory(database) as store:
        key = memory.context_fingerprint(units, 0) + ":next"
        store.set_status(store.propose("Keep walking.", "Continuez.", "en", "fr", key), "approved")
    install(lambda *_: _answer({"2": "Continue à marcher.", "4": "Poursuis ta route."}))
    result = _run(source, cfg)
    assert [_ids(req) for req in calls] == [["2", "4"]]
    assert [event.accepted for event in seen] == [1, 3, 4, 4]
    assert [u.text for u in core.parse_subtitle_text(result.read_text("utf-8-sig"), ".srt").units] == [
        "Continuez.", "Continue à marcher.", "Continue à marcher.", "Poursuis ta route.",
    ]


def test_verbatim_and_generated_credit_are_not_planned_work(route, tmp_path):
    source, _, cfg, _, calls, seen = _setup(route, tmp_path)
    data = '1\n00:00:01,000 --> 00:00:03,000\n{"mode":"demo"}\n'
    source.write_bytes(core.add_translator_note_to_output(data, "srt").encode())
    assert _run(source, cfg).read_text("utf-8-sig") == data
    assert not calls and seen == [WorkProgress(0, 0, 0, stage) for stage in ("translating", "qa", "saving")]


def test_blocked_cue_does_not_become_accepted_on_resume(route, tmp_path):
    source, _, cfg, install, calls, seen = _setup(route, tmp_path, (1, 2, 20))

    def answer(req, attempt):
        if _ids(req) == ["3"]:
            raise core.ProviderError("blocked", "Blocked synthetic cue")
        return _respond(req, attempt)

    install(answer)
    for _ in range(2):
        seen.clear()
        output = _run(source, cfg, resume=True)
        assert "Train number 3." in output.read_text("utf-8-sig")
        assert seen[-1] == WorkProgress(3, 2, 1, "saving")
        assert max(s.accepted for s in seen) == 2
    assert [_ids(req) for req in calls] == [["1", "2"], ["3"]]


def test_multitarget_durable_counts_ignore_log_and_target_totals(route, tmp_path, monkeypatch):
    source, _, cfg, install, calls, _ = _setup(route, tmp_path)
    database = tmp_path / "jobs.db"
    spec = GuiJobSpec(input_path=str(source), source_language="en", target_languages=("fr", "es"),
                      provider="openrouter", quality="fast", context_memory="none", resume=False,
                      character_name_style="off", report_json=False)
    waiting, saving = [], []
    publish = core._publish_translation

    def capture():
        row = jobs.refresh(job.id).public()
        return (row["progress_current"], row["progress_total"], row["progress_stage"])

    def answer(req, attempt):
        waiting.append(capture())
        if attempt <= 3:
            return _respond(req, attempt)
        return _answer({uid: f"Tren número {uid}." for uid in _ids(req)})

    def publishing(*args, **kwargs):
        saving.append(capture())
        return publish(*args, **kwargs)

    def translator(*args, **kwargs):
        progress = kwargs["progress"]
        kwargs["progress"] = lambda message: progress("chunk 999/999 " + message)
        return core.translate_input_file(*args, **kwargs)

    monkeypatch.setattr(core, "_publish_translation", publishing)
    install(answer)
    jobs = GuiJobService(lambda: cfg, translator=translator, db_path=database)
    try:
        job = jobs.submit(spec, enqueue=False)
        final = jobs.run_pending(job.id)
        assert final.public()["state"] in ("completed", "completed-with-warnings"), final.error
        assert waiting == [(n, 10, "translating") for n in (0, 2, 4, 5, 7, 9)]
        assert saving == [(5, 10, "saving"), (10, 10, "saving")]
        assert [_ids(req) for req in calls] == WAVES * 2
        assert "Train number" not in json.dumps(final._resume)
    finally:
        jobs.shutdown()
    app = create_app(session_token="progress", config_loader=lambda: cfg, job_db_path=database)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        detail = client.get("/api/jobs/" + job.id).json()
        history = client.get("/api/jobs").json()["jobs"][0]
        for current in (detail, history):
            assert current["progress_unit"] == "cues" and current["progress_kept"] == 0
            assert current["progress_current"] == current["progress_total"] == 10
            assert current["progress_stage"] == "saving"
            assert current["progress_saved"] is True


def test_old_counts_and_unverified_receipts_never_become_a_cue_percentage():
    spec = GuiJobSpec(input_path="example.srt", target_languages=("fr", "es"))
    record = JobRecord("id", spec, progress_current=2, progress_total=3)
    assert record.public()["progress_unit"] is None
    record._resume["targets"] = {"fr": {}}
    record.cue_progress(WorkProgress(7, 2, 0, "translating"))
    assert record.public()["progress_total"] is None
    record._resume["targets"]["fr"]["work"] = {"planned": 7, "accepted": 6, "kept": 1}
    record.cue_progress(WorkProgress(7, 2, 0, "translating"))
    assert (record.progress_current, record.progress_total, record.public()["progress_kept"]) == (8, 14, 1)
    record.cue_progress(WorkProgress(9, 2, 0, "translating"))
    assert record.progress_total is None


def test_verified_completion_and_folder_counts(tmp_path):
    from nyx_ai_translator.gui.contracts import JobState

    spec = GuiJobSpec(input_path="clip.srt", target_languages=("fr", "it"))
    job = JobRecord("id", spec, progress_current=10, progress_total=10, output_path=tmp_path / "out.srt")
    job._resume["cue_progress"] = {"stage": "saving", "kept": 0}
    outputs = job._resume["targets"] = {}
    for lang in spec.target_languages:
        assert job.public()["progress_saved"] is False
        outputs[lang] = {"output": f"clip.{lang}.srt", "sha256": "f" * 64}
    for state in (JobState.FAILED, JobState.STOPPED, JobState.PAUSED, JobState.CANCELLED, JobState.VALIDATING):
        job.state = state
        assert job.public()["progress_saved"] is False
    job.state = JobState.COMPLETED_WITH_WARNINGS
    assert job.public()["progress_saved"] is True
    job._resume["publication_failure"] = {"kind": "failure"}
    assert job.public()["progress_saved"] is False
    folder = JobRecord("batch", GuiJobSpec(input_path="media", input_mode="folder", target_languages=("fr",)))
    assert folder.public()["progress_files_total"] is None
    folder.batch_results = [{"output_path": "one", "status": "completed-with-warnings"},
                            {"status": "failed", "output_path": "two"}, {"status": "skipped-existing"}]
    folder.state = JobState.STOPPED
    assert folder.public()["progress_files_total"] is None
    folder.state = JobState.COMPLETED_WITH_WARNINGS
    row = folder.public()
    assert not row["progress_saved"] and row["progress_unit"] is None
    assert (row["progress_files_saved"], row["progress_files_skipped"], row["progress_files_total"]) == (1, 1, 3)
