#!/usr/bin/env python3
"""Run and validate one representative full subtitle through durable agent mode."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

from phase10_agent_matrix import run_cli, validate_output, wait_for_job


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--executable", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--provider", choices=("free", "openrouter"), required=True)
    parser.add_argument("--model")
    args = parser.parse_args()
    executable = args.executable.resolve()
    work = args.output.resolve()
    work.mkdir(parents=True, exist_ok=True)
    source = work / args.input.name
    shutil.copy2(args.input.resolve(), source)
    key_hash = hashlib.sha256(str(source).encode("utf-8")).hexdigest()[:12]
    payload = {
        "schema_version": 1,
        "action": "start",
        "request_id": f"phase10-g6-full-{args.provider}",
        "idempotency_key": f"phase10-g6-full-{args.provider}-{key_hash}",
        "payload": {
            "schema_version": 2,
            "input_mode": "video",
            "input_path": str(source),
            "source_language": "auto",
            "target_languages": ["ar"],
            "provider": args.provider,
            "quality": "balanced",
            "track": "0",
            "review_csv": True,
            "report_json": True,
            "artifact_directory": str(work),
            **({"model": args.model} if args.model else {}),
        },
    }
    request_path = work / "request.json"
    request_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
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
        raise RuntimeError("idempotent full start created a second job")
    final = wait_for_job(executable, work, job_id)
    artifacts = run_cli(
        executable,
        work,
        "artifacts",
        ["artifacts", "--job-id", job_id],
    )
    report = run_cli(
        executable,
        work,
        "report",
        ["report", "--job-id", job_id],
    )
    outputs = [
        Path(item["path"])
        for item in artifacts["artifacts"]
        if item["kind"] == "output"
    ]
    references = [
        Path(item["path"])
        for item in artifacts["artifacts"]
        if item["kind"] == "extracted-source"
        and Path(item["path"]).suffix.casefold() == ".ass"
    ]
    if final["status"] != "completed" or len(outputs) != 1 or len(references) != 1:
        raise RuntimeError(
            f"full job failed: status={final['status']}, "
            f"outputs={len(outputs)}, references={len(references)}"
        )
    checks = validate_output(outputs[0], references[0])
    if not checks["passed"]:
        raise RuntimeError(f"full structural validation failed: {checks}")
    summary = {
        "schema": 1,
        "provider": args.provider,
        "model": args.model,
        "job_id": job_id,
        "status": final["status"],
        "idempotency_reused": duplicate["result"]["idempotency_reused"],
        "usage": final["usage"],
        "artifacts": artifacts["artifacts"],
        "report_status": report["status"],
        "checks": checks,
    }
    (work / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "provider": args.provider,
                "status": final["status"],
                "units": checks["output_units"],
                "usage": final["usage"],
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
