"""Selected folder retries use the durable run, even after the GUI reopens."""
from contextlib import closing, contextmanager
import sqlite3
from unittest.mock import Mock

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.contracts import JobState
from nyx_ai_translator.gui.jobs import JobStopped
from nyx_ai_translator.pipeline import execution
from nyx_ai_translator.storage import publication
from phase31b_gate5_support import root as root
from test_phase31d_gate1 import gui, isolated as isolated, manager, spec


@contextmanager
def closing_gui(directory):
    jobs = gui(directory)
    jobs._enqueue = Mock()  # Explicit run_pending calls keep worker counts deterministic.
    try:
        yield jobs
    finally:
        jobs.shutdown()


def batch(directory, monkeypatch):
    folder = directory / "sources"
    folder.mkdir()
    paths = [folder / f"{name}.en.srt" for name in ("alpha", "beta", "gamma")]
    header = "1\n00:00:01,000 --> 00:00:03,000\n"
    for path in paths:
        path.write_text(header + f"Read {path.stem}.\n", encoding="utf-8")
    failures = {paths[1]: "offline failure", paths[2]: "needs-ocr: offline image"}
    calls = []

    def dispatch(path, source, target, *args, usage, **kwargs):
        calls.append(path)
        usage.record("free", None, 0)
        if path in failures:
            raise ValueError(failures[path])
        data = (header + f"Réponse pour {path.stem}.\n").encode()
        return publication.artifact("translated-output", path.with_suffix(f".{target}.srt"), data)

    monkeypatch.setattr(core, "translate_input_file", dispatch)
    request = spec(folder, input_mode="folder", episode_workers=1, source_language="en", target_languages=["fr"],
                   selected_inputs=list(map(str, paths)), run_dir=str(directory / "runs"))
    return request, paths, failures, calls


def test_gui_empty_retry_after_restart_and_explicit_remaining_file(root, monkeypatch):
    request, paths, failures, calls = batch(root, monkeypatch)
    first, second, third = paths
    with closing_gui(root) as jobs:
        parent = jobs.run_pending(jobs.submit(request, enqueue=False).id)
        assert [row["status"] for row in parent.batch_results] == ["completed", "failed", "needs-ocr"]
        assert not parent._resume.get("selected")
        del failures[second]
        child = jobs.run_pending(jobs.retry_selected(parent.id, [str(second)]).id)
        assert child.state == JobState.COMPLETED_WITH_WARNINGS
        assert calls == [*paths, second]

    with closing_gui(root) as jobs:
        saved = {path: path.read_bytes() for path in root.rglob("*.srt")}
        before = jobs._db.execute("SELECT * FROM gui_jobs ORDER BY id").fetchall()
        for _ in range(2):
            with pytest.raises(ValueError, match="Details → Per-file results.*Retry selected failures"):
                jobs.retry(child.id)
        jobs._enqueue.assert_not_called()
        assert before == jobs._db.execute("SELECT * FROM gui_jobs ORDER BY id").fetchall()
        assert jobs.refresh(child.id).usage["request_count"] == 4
        assert calls == [first, second, third, second]
        del failures[third]
        last = jobs.run_pending(jobs.retry_selected(child.id, [str(third)]).id)
        assert last.state == JobState.COMPLETED
        assert last.spec.selected_inputs == (str(third),)
        assert last.usage["request_count"] == 5
        assert calls == [*paths, second, third]
        assert all(path.read_bytes() == data for path, data in saved.items())
        for job in (child, last):
            with pytest.raises(ValueError, match="No files remain"):
                jobs.retry(job.id)
        with pytest.raises(ValueError, match="verify the original folder"):
            jobs.retry_selected(child.id, [str(third)])
        jobs._enqueue.assert_called_once()


def test_selected_retry_leaves_interrupted_files_for_the_stopped_job(tmp_path, monkeypatch):
    request, paths, failures, calls = batch(tmp_path, monkeypatch)
    first, second, third = paths
    dispatch = core.translate_input_file

    def stop_third(path, *args, **kwargs):
        if path == third:
            raise JobStopped("interrupted before dispatch")
        return dispatch(path, *args, **kwargs)

    with closing_gui(tmp_path) as jobs:
        with monkeypatch.context() as scoped:
            scoped.setattr(core, "translate_input_file", stop_third)
            parent = jobs.run_pending(jobs.submit(request, enqueue=False).id)
        assert parent.state == JobState.STOPPED
        failures.clear()
        child = jobs.run_pending(jobs.retry_selected(parent.id, [str(second)]).id)
        assert [row["status"] for row in child.batch_results] == ["completed", "completed", "translating"]
        with pytest.raises(ValueError, match="original stopped job.*Retry.*resume unfinished files"):
            jobs.retry(child.id)
        jobs._enqueue.assert_called_once()
        assert len(jobs.list()) == 2 and calls == [first, second, second]
        original = third.read_bytes()
        third.write_bytes(b"changed after interruption")
        with pytest.raises(ValueError, match="Cannot verify the original folder run"):
            jobs.retry(child.id)
        third.write_bytes(original)
        resumed = jobs.run_pending(jobs.retry(parent.id).id)
        assert resumed.state == JobState.COMPLETED
        assert calls == [first, second, second, third]


def test_agent_narrows_to_unresolved_selection_without_reserving_empty_retry(tmp_path, monkeypatch):
    request, paths, failures, calls = batch(tmp_path, monkeypatch)
    _, second, third = paths
    launch = Mock(return_value=-1)
    with manager(tmp_path, launch) as client:
        parent, _ = client.start(request.as_dict(), idempotency_key="parent")
        client._jobs.run_pending(parent.id)
        del failures[second]
        child, _ = client.retry(parent.id, idempotency_key="both", selected_inputs=[str(second), str(third)])
        client._jobs.run_pending(child.id)
        del failures[third]
        retry, _ = client.retry(child.id, idempotency_key="last")
        assert retry.spec.selected_inputs == (str(third),)
        assert client._jobs.run_pending(retry.id).state == JobState.COMPLETED
        replay, reused = client.retry(child.id, idempotency_key="last")
        assert reused and replay.id == retry.id
        with pytest.raises(ValueError, match="No files remain"):
            client.retry(child.id, idempotency_key="empty")
        assert not client._db.execute("SELECT 1 FROM agent_idempotency WHERE idempotency_key='empty'").fetchone()
        assert launch.call_count == 3 and calls == [*paths, second, third, third]


@pytest.mark.parametrize("change", [
    "missing", "bad-db", "empty-options", "wrong-folder", "missing-row", "altered", "active", "rolled-back", "unknown-status",
])
def test_refuse_unverified_selector_and_explicit_retry(tmp_path, monkeypatch, change):
    request, paths, failures, calls = batch(tmp_path, monkeypatch)
    _, second, third = paths
    with closing_gui(tmp_path) as jobs:
        parent = jobs.run_pending(jobs.submit(request, enqueue=False).id)
        del failures[second]
        child = jobs.run_pending(jobs.retry_selected(parent.id, [str(second)]).id)
        jobs._enqueue.reset_mock()
        database = tmp_path / "runs" / "manifest.sqlite3"
        if change == "missing":
            database.unlink()
        elif change == "bad-db":
            database.write_bytes(b"damaged")
        elif change == "altered":
            third.write_bytes(b"changed after retry")
        else:
            with closing(sqlite3.connect(database)) as db, db:
                if change in {"empty-options", "wrong-folder"}:
                    options = "{}" if change == "empty-options" else '{"folder":"other"}'
                    db.execute("UPDATE runs SET options_json=?", (options,))
                elif change == "active":
                    db.execute("UPDATE runs SET execution_owner=?", (execution.identity(),))
                elif change in {"rolled-back", "unknown-status"}:
                    status = "failed" if change == "rolled-back" else "invalid"
                    db.execute("UPDATE jobs SET status=? WHERE input_path=?", (status, str(second)))
                else:
                    db.execute("DELETE FROM jobs WHERE input_path=?", (str(third),))
        for retry in (lambda: jobs.retry(child.id), lambda: jobs.retry_selected(child.id, [str(third)])):
            with pytest.raises(ValueError, match="Cannot verify the original"):
                retry()
        jobs._enqueue.assert_not_called()
        assert calls == [*paths, second] and len(jobs.list()) == 2
        assert database.exists() == (change != "missing")
