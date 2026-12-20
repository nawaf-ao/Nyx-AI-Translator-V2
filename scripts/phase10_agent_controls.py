#!/usr/bin/env python3
"""Exercise live durable pause, resume, cancel, and idempotent restart control."""

from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path

from phase10_agent_matrix import run_cli


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--executable", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    executable = args.executable.resolve()
    work = args.output.resolve()
    work.mkdir(parents=True, exist_ok=True)
    source = work / args.input.name
    shutil.copy2(args.input.resolve(), source)
    request = {
        "schema_version": 1,
        "action": "start",
        "request_id": "phase10-g6-live-controls",
        "idempotency_key": "phase10-g6-live-controls-v1",
        "payload": {
            "schema_version": 2,
            "input_mode": "video",
            "input_path": str(source),
            "source_language": "auto",
            "target_languages": ["ar"],
            "provider": "free",
            "quality": "balanced",
            "track": "0",
        },
    }
    request_path = work / "request.json"
    request_path.write_text(
        json.dumps(request, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    started = run_cli(
        executable,
        work,
        "start",
        ["--request", str(request_path)],
    )
    duplicate = run_cli(
        executable,
        work,
        "duplicate-start",
        ["--request", str(request_path)],
    )
    job_id = started["result"]["job"]["id"]
    if duplicate["result"]["job"]["id"] != job_id:
        raise RuntimeError("idempotent control start created a second job")
    pause = run_cli(
        executable,
        work,
        "pause",
        ["pause", "--job-id", job_id],
    )
    paused = pause
    for attempt in range(1, 31):
        paused = run_cli(
            executable,
            work,
            f"pause-wait-{attempt:02}",
            ["wait", "--job-id", job_id, "--timeout-seconds", "2"],
        )
        if paused["status"] == "paused":
            break
    if paused["status"] != "paused":
        raise RuntimeError(f"job did not pause: {paused['status']}")
    resumed = run_cli(
        executable,
        work,
        "continue",
        ["continue", "--job-id", job_id],
    )
    time.sleep(0.5)
    cancelled = run_cli(
        executable,
        work,
        "cancel",
        ["cancel", "--job-id", job_id],
    )
    if cancelled["status"] != "cancelled":
        for attempt in range(1, 31):
            cancelled = run_cli(
                executable,
                work,
                f"cancel-wait-{attempt:02}",
                ["wait", "--job-id", job_id, "--timeout-seconds", "2"],
            )
            if cancelled["status"] == "cancelled":
                break
    if cancelled["status"] != "cancelled":
        raise RuntimeError(f"job did not cancel: {cancelled['status']}")
    summary = {
        "schema": 1,
        "job_id": job_id,
        "idempotency_reused": duplicate["result"]["idempotency_reused"],
        "pause_status": paused["status"],
        "resume_status": resumed["status"],
        "cancel_status": cancelled["status"],
        "partial_usage": cancelled["usage"],
        "cross_process_restart_proof": (
            "Every action used a new nyx-translator process and the same persisted job ID."
        ),
    }
    (work / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
