from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

from nyx_ai_translator import core
from nyx_ai_translator.agent.contracts import (
    AgentAction,
    AgentRequest,
    AgentStatus,
)
from nyx_ai_translator.agent.jobs import AgentJobManager
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService


def _config() -> dict[str, Any]:
    return core.default_config()


def _source(tmp_path: Path, name: str = "durable.en.srt") -> Path:
    path = tmp_path / name
    path.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nHello\n",
        encoding="utf-8",
    )
    return path


def _payload(path: Path, **changes: Any) -> dict[str, Any]:
    values = GuiJobSpec(
        input_path=str(path),
        provider="free",
        target_languages=("ar",),
        overwrite=True,
        report_json=True,
    ).as_dict()
    values.update(changes)
    return values


class WorkerHarness:
    def __init__(
        self,
        translator: Callable[..., Path],
        db: Path,
    ) -> None:
        self.translator = translator
        self.db = db
        self.threads: list[threading.Thread] = []

    def launch(self, db_path: Path, job_id: str) -> int:
        def run() -> None:
            jobs = GuiJobService(
                _config,
                self.translator,
                db_path=db_path,
                recover_interrupted=False,
            )
            try:
                jobs.run_pending(job_id)
            finally:
                jobs.shutdown()

        thread = threading.Thread(target=run, daemon=True)
        self.threads.append(thread)
        thread.start()
        return -1

    def manager(self) -> AgentJobManager:
        return AgentJobManager(
            db_path=self.db,
            config_loader=_config,
            translator=self.translator,
            worker_launcher=self.launch,
        )

    def join(self) -> None:
        for thread in self.threads:
            thread.join(timeout=3)
            assert not thread.is_alive()


def _execute(
    harness: WorkerHarness,
    action: AgentAction,
    payload: dict[str, Any],
    *,
    idempotency_key: str | None = None,
):
    service = AgentService(
        config_loader=_config,
        job_manager_factory=harness.manager,
    )
    return service.execute(
        AgentRequest(
            action=action,
            payload=payload,
            idempotency_key=idempotency_key,
        )
    )


def test_generated_job_id_cannot_begin_with_cli_option_prefix(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "nyx_ai_translator.agent.jobs.secrets.token_urlsafe",
        lambda _size: "-unsafe-leading-hyphen",
    )
    manager = AgentJobManager(
        db_path=tmp_path / "safe-id.sqlite3",
        config_loader=_config,
        worker_launcher=lambda _db, _job_id: -1,
    )
    try:
        job_id, reused = manager._reserve(  # noqa: SLF001 - targeted ID contract
            GuiJobSpec(
                input_path=str(_source(tmp_path)),
                provider="free",
                target_languages=("ar",),
            ),
            None,
        )
    finally:
        manager.close()
    assert reused is False
    assert job_id == "job--unsafe-leading-hyphen"
    assert not job_id.startswith("-")


def test_gate2_start_wait_artifacts_and_idempotency_prevent_duplicate_spend(tmp_path):
    calls: list[str] = []

    def translator(path: Path, _source: str, target: str, provider: str, _cfg: dict[str, Any], **kwargs: Any) -> Path:
        calls.append(target)
        kwargs["progress"]("provider request completed")
        kwargs["usage"].record(
            provider,
            None,
            0.01,
            {"usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}},
        )
        output = path.with_name(f"{path.stem.rsplit('.', 1)[0]}.{target}.srt")
        output.write_text(
            "1\n00:00:01,000 --> 00:00:02,000\nمرحبا\n",
            encoding="utf-8",
        )
        return output

    harness = WorkerHarness(translator, tmp_path / "agent.sqlite3")
    request_payload = _payload(_source(tmp_path))
    started, start_exit = _execute(
        harness,
        AgentAction.START,
        request_payload,
        idempotency_key="same-request",
    )
    assert start_exit == 0
    job_id = started.result["job"]["id"]
    completed, wait_exit = _execute(
        harness,
        AgentAction.WAIT,
        {"job_id": job_id, "timeout_seconds": 3},
    )
    assert wait_exit == 0
    assert completed.status == AgentStatus.COMPLETED
    assert completed.usage["total_tokens"] == 8

    duplicate, duplicate_exit = _execute(
        harness,
        AgentAction.START,
        request_payload,
        idempotency_key="same-request",
    )
    assert duplicate_exit == 0
    assert duplicate.result["idempotency_reused"] is True
    assert duplicate.result["job"]["id"] == job_id
    assert calls == ["ar"]

    artifacts, artifact_exit = _execute(
        harness,
        AgentAction.ARTIFACTS,
        {"job_id": job_id},
    )
    assert artifact_exit == 0
    assert any(item.kind == "output" for item in artifacts.artifacts)
    assert any(item.kind == "report" for item in artifacts.artifacts)
    assert len({item.path for item in artifacts.artifacts}) == len(artifacts.artifacts)

    conflict, conflict_exit = _execute(
        harness,
        AgentAction.START,
        _payload(Path(request_payload["input_path"]), target_languages=["fr"]),
        idempotency_key="same-request",
    )
    assert conflict_exit == 2
    assert conflict.error and conflict.error.code.value == "invalid_input"
    assert calls == ["ar"]
    harness.join()


def test_gate2_cross_process_pause_continue_and_partial_cancel_usage(tmp_path):
    reached = threading.Event()
    release = threading.Event()

    def translator(path: Path, _source: str, target: str, provider: str, _cfg: dict[str, Any], **kwargs: Any) -> Path:
        reached.set()
        assert release.wait(2)
        kwargs["usage"].record(provider, None, 0.01, {"usage": {"total_tokens": 7}})
        kwargs["progress"]("safe provider boundary")
        output = path.with_name(f"controlled.{target}.srt")
        output.write_text(
            "1\n00:00:01,000 --> 00:00:02,000\nمرحبا\n",
            encoding="utf-8",
        )
        return output

    harness = WorkerHarness(translator, tmp_path / "controls.sqlite3")
    started, _exit = _execute(harness, AgentAction.START, _payload(_source(tmp_path)))
    job_id = started.result["job"]["id"]
    assert reached.wait(1)
    paused, pause_exit = _execute(harness, AgentAction.PAUSE, {"job_id": job_id})
    assert pause_exit == 0 and paused.status == AgentStatus.PAUSED
    release.set()
    time.sleep(0.1)
    status, _exit = _execute(harness, AgentAction.STATUS, {"job_id": job_id})
    assert status.status == AgentStatus.PAUSED
    continued, continue_exit = _execute(harness, AgentAction.CONTINUE, {"job_id": job_id})
    assert continue_exit == 0
    assert continued.status == AgentStatus.ACCEPTED
    completed, _exit = _execute(
        harness,
        AgentAction.WAIT,
        {"job_id": job_id, "timeout_seconds": 3},
    )
    assert completed.status == AgentStatus.COMPLETED
    assert completed.usage["total_tokens"] == 7
    harness.join()

    reached_cancel = threading.Event()
    release_cancel = threading.Event()

    def cancellable(path: Path, _source: str, target: str, provider: str, _cfg: dict[str, Any], **kwargs: Any) -> Path:
        reached_cancel.set()
        assert release_cancel.wait(2)
        kwargs["usage"].record(provider, None, 0.01, {"usage": {"total_tokens": 9}})
        kwargs["progress"]("safe provider boundary")
        raise AssertionError("cancel must stop before output promotion")

    cancel_harness = WorkerHarness(cancellable, tmp_path / "cancel.sqlite3")
    cancel_started, _exit = _execute(
        cancel_harness,
        AgentAction.START,
        _payload(_source(tmp_path, "cancel.en.srt")),
    )
    cancel_id = cancel_started.result["job"]["id"]
    assert reached_cancel.wait(1)
    accepted, cancel_exit = _execute(
        cancel_harness,
        AgentAction.CANCEL,
        {"job_id": cancel_id},
    )
    assert cancel_exit == 0 and accepted.status == AgentStatus.ACCEPTED
    release_cancel.set()
    cancelled, cancelled_exit = _execute(
        cancel_harness,
        AgentAction.WAIT,
        {"job_id": cancel_id, "timeout_seconds": 3},
    )
    assert cancelled_exit == 6
    assert cancelled.status == AgentStatus.CANCELLED
    assert cancelled.usage["total_tokens"] == 9
    cancel_harness.join()


def test_gate2_orphan_recovery_and_retry_survive_new_manager_instance(tmp_path):
    calls: list[str] = []

    def translator(path: Path, _source: str, target: str, provider: str, _cfg: dict[str, Any], **kwargs: Any) -> Path:
        calls.append(target)
        kwargs["usage"].record(provider, None, 0.01, {"usage": {"total_tokens": 4}})
        output = path.with_name(f"recovered.{target}.srt")
        output.write_text(
            "1\n00:00:01,000 --> 00:00:02,000\nمرحبا\n",
            encoding="utf-8",
        )
        return output

    db = tmp_path / "recovery.sqlite3"
    source = _source(tmp_path)
    first = AgentJobManager(
        db_path=db,
        config_loader=_config,
        translator=translator,
        worker_launcher=lambda _db, _job: None,
    )
    try:
        queued, _reused = first.start(_payload(source), idempotency_key="orphan")
    finally:
        first.close()
    with sqlite3.connect(db) as connection:
        connection.execute(
            "UPDATE gui_jobs SET created_at=?,updated_at=? WHERE id=?",
            (time.time() - 60, time.time() - 60, queued.id),
        )
        connection.execute("DELETE FROM agent_workers WHERE job_id=?", (queued.id,))

    harness = WorkerHarness(translator, db)
    recovered, recovered_exit = _execute(
        harness,
        AgentAction.STATUS,
        {"job_id": queued.id},
    )
    assert recovered_exit == 6
    assert recovered.status == AgentStatus.CANCELLED
    assert "worker interruption" in recovered.result["job"]["message"]

    retried, retry_exit = _execute(
        harness,
        AgentAction.RETRY,
        {"job_id": queued.id},
        idempotency_key="orphan-retry",
    )
    assert retry_exit == 0
    retry_id = retried.result["job"]["id"]
    completed, _exit = _execute(
        harness,
        AgentAction.WAIT,
        {"job_id": retry_id, "timeout_seconds": 3},
    )
    assert completed.status == AgentStatus.COMPLETED
    assert completed.usage["total_tokens"] == 4
    assert calls == ["ar"]
    harness.join()


def test_gate2_pid_probe_handles_worker_sentinel_and_missing_process():
    assert AgentJobManager._pid_alive(-1) is True
    assert AgentJobManager._pid_alive(2_147_483_000) is False
