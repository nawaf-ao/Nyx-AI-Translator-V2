from concurrent.futures import ThreadPoolExecutor
import threading
import pytest
from nyx_ai_translator import core
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
from nyx_ai_translator.gui.jobs import GuiJobService


@pytest.mark.parametrize("cancel", [False, True])
def test_detached_worker_honors_pause_and_cancel_before_start(tmp_path, cancel):
    src = tmp_path / "tiny.en.srt"
    src.write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n")
    calls = []
    checked = threading.Event()
    release = threading.Event()

    def translate(path, *a, **k):
        calls.append(path)
        out = tmp_path / "tiny.ar.srt"
        out.write_text("1\n00:00:01,000 --> 00:00:02,000\nأهلا\n", encoding="utf8")
        return out

    db = tmp_path / "jobs.sqlite"
    owner = GuiJobService(
        core.default_config, translate, db_path=db, recover_interrupted=False
    )
    worker = GuiJobService(
        core.default_config, translate, db_path=db, recover_interrupted=False
    )
    refresh = worker.refresh

    def watched(jid):
        row = refresh(jid)
        if row and row.state == JobState.PAUSED:
            checked.set()
            assert release.wait(10)
        return row

    worker.refresh = watched
    try:
        row = owner.submit(
            GuiJobSpec(input_path=str(src), provider="free"), enqueue=False
        )
        assert owner.pause(row.id).state == JobState.PAUSED
        assert owner.pause(row.id).state == JobState.PAUSED
        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(worker.run_pending, row.id)
            try:
                assert checked.wait(5)
                assert not calls
                assert owner.continue_job(row.id).state == JobState.QUEUED
                if cancel:
                    owner.stop(row.id)
            finally:
                release.set()
                if not checked.is_set():
                    owner.stop(row.id)
            finished = fut.result(timeout=10)
        if cancel:
            assert finished.state == JobState.STOPPED and not calls
        else:
            assert finished.state in (
                JobState.COMPLETED,
                JobState.COMPLETED_WITH_WARNINGS,
            )
            assert calls == [src]
    finally:
        owner.shutdown()
        worker.shutdown()
