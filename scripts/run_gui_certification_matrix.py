#!/usr/bin/env python3
"""Drive every registry-derived core case through a running Nyx Web GUI."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

from nyx_ai_translator import core
from nyx_ai_translator.gui.certification import (
    CORE_CERTIFICATION_INPUTS, expected_outcome, model_digest, sha256, source_fixture,
)
from nyx_ai_translator.gui.providers import AUTOMATIC_ROUTE, ROUTES_BY_SLUG
from nyx_ai_translator.providers.self_test import matches_route


TERMINAL_STATES = {
    "completed",
    "completed-with-warnings",
    "needs-ocr",
    "failed",
    "stopped",
    "cancelled",
}


def record_job(row: dict[str, Any], job: dict[str, Any], source: Path) -> None:
    summary = job["summary"]
    provider = summary["resolved_provider"]
    if (job["id"] != row["job_id"] or job["created_at"] < row["started_at"]
            or summary["provider"] != row["provider_value"] or summary["target_languages"] != ["ar"]
            or Path(summary["input_path"]).resolve() != source or job.get("includes_previous_usage")
            or sha256(source) != row["fixture_sha256"]
            or provider not in {r.canonical for r in ROUTES_BY_SLUG.values()}
            or not re.fullmatch("[a-f0-9]{64}", job["route_signature"])):
        raise ValueError("Job does not match this attempt")
    row.update(resolved_provider=provider, route_signature=job["route_signature"], created_at=job["created_at"])
    state = job["state"]
    if state in {"completed", "completed-with-warnings"}:
        usage = job["usage"]
        counts = usage["provider_request_counts"]
        hashes = job["target_hashes"]["ar"]
        if (hashes["source"] != row["fixture_sha256"] or job.get("error")
                or not matches_route(provider, usage["provider"], counts, usage["request_count"])):
            raise ValueError("Missing or inconsistent execution evidence")
        for kind, digest in (("report", job["report_sha256"]), ("output", hashes["output"])):
            path = Path(job[kind + "_path"]).resolve()
            if path.parent != source.parent or sha256(path) != digest:
                raise ValueError("Artifact does not match the job receipt")
            row[kind + "_sha256"] = digest
        if row["input"]["image_based"]:
            reference, = source.parent.glob("*.ocr.en.srt")
            row["reference_sha256"] = sha256(reference)
        row.update(provider_request_counts=counts, request_count=usage["request_count"],
                   model_sha256=model_digest(usage["model"]))
    elif state not in TERMINAL_STATES and state != "waiting-agent":
        raise ValueError("Unexpected state")
    row.update(status=state, finished_at=time.time())


def submit(session, base_url, row, source, timeout):
    response = session.post(f"{base_url}/api/jobs",
                            json=job_payload(source, source.parent, row["input"], row["provider_value"]), timeout=30)
    row["http_status"] = response.status_code
    started = response.json()
    if response.status_code != 200:
        readiness = row["readiness"]
        expected = {"error": f"{row['provider_label']} is not ready: {readiness}"}
        if response.status_code == 400 and expected_outcome(readiness) == "preflight-block" and started == expected:
            row.update(status="preflight-blocked", rejection=readiness)
        else:
            row["status"] = "unexpected-response"
        return
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", started["id"]):
        raise ValueError("Invalid job id")
    row["job_id"] = started["id"]
    job = wait_for_state(session, base_url, row["job_id"], timeout,
                         allow_waiting_agent=started["summary"]["resolved_provider"] == "agent_assisted")
    record_job(row, job, source)


def wait_for_state(
    session: Any,
    base_url: str,
    job_id: str,
    timeout: float,
    *,
    allow_waiting_agent: bool,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = session.get(f"{base_url}/api/jobs/{job_id}", timeout=30)
        response.raise_for_status()
        job = response.json()
        state = str(job.get("state") or "")
        waiting_message = "waiting for a connected agent" in str(
            job.get("message") or ""
        ).casefold()
        if allow_waiting_agent and waiting_message:
            # The worker records the durable exchange batch before the
            # cross-thread state transition is visible in every launcher.
            # Treat the explicit waiting message as the same handoff boundary.
            job["state"] = "waiting-agent"
            return job
        if state in TERMINAL_STATES or (allow_waiting_agent and state == "waiting-agent"):
            return job
        time.sleep(0.5)
    raise TimeoutError(f"GUI job {job_id} did not settle within {timeout:g} seconds")


def job_payload(
    source: Path,
    case_dir: Path,
    input_spec: dict[str, Any],
    provider: str,
) -> dict[str, Any]:
    image_based = bool(input_spec["image_based"])
    embedded = bool(input_spec["embedded"])
    return {
        "schema_version": 2,
        "input_mode": input_spec["mode"],
        "input_path": str(source.resolve()),
        "source_language": "auto",
        "input_encoding": "auto",
        "target_languages": ["ar"],
        "provider": provider,
        "track": "0" if embedded else "auto",
        "subtitle_languages": ["eng", "en", "und"],
        "quality": "balanced",
        "translation_style": "natural",
        "target_profile": "auto",
        "qa_mode": "normal",
        "readability_profile": "auto",
        "context_memory": "none",
        "batch_mode": "scene",
        "batch_tokens": 900,
        "scene_gap_seconds": 2.0,
        "parallel": 1,
        "request_interval": 0.0,
        "context_token_budget": 800,
        "estimate_cost": True,
        "overwrite": False,
        "overwrite_policy": "never",
        "report_json": True,
        "artifact_directory": str(case_dir.resolve()),
        "ocr": {
            "enabled": image_based,
            "language": "English" if image_based else "auto",
            "engine": "auto",
            "allow_download": True,
            "install_runtime": True,
            "keep_intermediate": image_based,
        },
    }


def write_progress(path: Path, rows: list[dict[str, Any]]) -> None:
    path.write_text(
        json.dumps({"schema": 2, "count": len(rows), "rows": rows}, ensure_ascii=False, indent=2)
        + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:18793")
    parser.add_argument("--fixtures-cases", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Continue from output/live-results.json without repeating recorded cases.",
    )
    parser.add_argument(
        "--retry-provider",
        action="append",
        default=[],
        help="When resuming, discard and rerun rows for these provider slugs.",
    )
    parser.add_argument(
        "--retry-status",
        action="append",
        default=[],
        help="When resuming, discard and rerun rows with these recorded statuses.",
    )
    parser.add_argument(
        "--only-provider",
        action="append",
        default=[],
        help="Run only these provider slugs; may be repeated.",
    )
    parser.add_argument(
        "--only-input",
        action="append",
        default=[],
        help="Run only these input slugs; may be repeated.",
    )
    args = parser.parse_args()

    base_url = args.base_url.rstrip("/")
    fixtures = args.fixtures_cases.expanduser().resolve()
    output = args.output.expanduser().resolve()
    cases_root = output / "cases"
    evidence_root = output / "evidence"
    cases_root.mkdir(parents=True, exist_ok=True)
    evidence_root.mkdir(parents=True, exist_ok=True)

    import requests
    session = requests.Session()
    session.get(f"{base_url}/", timeout=30).raise_for_status()
    provider_response = session.get(f"{base_url}/api/providers", timeout=30)
    provider_response.raise_for_status()
    server = provider_response.json()
    if server["version"] != core.VERSION or server["platform"] not in {"Windows", "Linux", "Darwin"}:
        raise ValueError("Check GUI version and platform")
    routes = list(server["routes"])
    if len({r["slug"] for r in routes}) != len(routes):
        raise ValueError("Duplicate route")
    for route in routes:
        registered = AUTOMATIC_ROUTE if route["slug"] == "automatic" else ROUTES_BY_SLUG[route["slug"]]
        if route["value"] != registered.value or route["label"] != registered.label:
            raise ValueError("Unexpected GUI provider registry")
    if args.only_provider:
        allowed = set(args.only_provider)
        routes = [route for route in routes if route["slug"] in allowed]

    inputs = [
        {
            "slug": item.slug,
            "mode": item.mode,
            "fixture": item.fixture,
            "image_based": item.image_based,
            "embedded": item.embedded,
        }
        for item in CORE_CERTIFICATION_INPUTS
    ]
    if args.only_input:
        allowed_inputs = set(args.only_input)
        inputs = [item for item in inputs if item["slug"] in allowed_inputs]

    progress_path = output / "live-results.json"
    rows: list[dict[str, Any]] = []
    if args.resume and progress_path.is_file():
        saved = json.loads(progress_path.read_text(encoding="utf-8"))
        if (saved.get("schema") != 2 or saved["count"] != len({row["case_id"] for row in saved["rows"]})
                or saved["count"] != len(saved["rows"])):
            raise ValueError("Cannot resume legacy or ambiguous attempts")
        rows = list(saved["rows"])
        retry_providers = set(args.retry_provider)
        retry_statuses = set(args.retry_status)
        rows = [
            row
            for row in rows
            if row.get("provider_slug") not in retry_providers
            and row.get("status") not in retry_statuses
        ]
    if not args.resume and progress_path.exists():
        raise ValueError("Use a new output folder or resume recorded attempts")
    if args.retry_provider or args.retry_status:
        write_progress(progress_path, rows)
    completed_case_ids = {str(row.get("case_id") or "") for row in rows}
    for input_spec in inputs:
        frozen_source = source_fixture(
            fixtures, str(input_spec["slug"]), str(input_spec["fixture"])
        )
        for route in routes:
            case_id = f"{input_spec['slug']}__{route['slug']}"
            if case_id in completed_case_ids:
                print(f"{len(rows):03}: {case_id}: already recorded", flush=True)
                continue
            case_dir = cases_root / case_id
            case_dir.mkdir(parents=True, exist_ok=True)
            source = case_dir / str(input_spec["fixture"])
            if case_dir.resolve() != case_dir or any(path != source or path.is_symlink() for path in case_dir.iterdir()):
                raise ValueError("Use a fresh case directory. Prior artifacts were left intact.")
            if not source.exists():
                shutil.copyfile(frozen_source, source)
            if sha256(source) != sha256(frozen_source):
                raise ValueError("Case source differs from frozen fixture")
            row: dict[str, Any] = {
                "case_id": case_id,
                "input": input_spec,
                "provider_slug": route["slug"],
                "provider_value": route["value"],
                "provider_label": route["label"],
                "version": server["version"], "platform": server["platform"],
                "fixture_sha256": sha256(source),
                "readiness": route["readiness"],
                "started_at": time.time(),
            }
            try:
                submit(session, base_url, row, source, args.timeout)
            except Exception:
                row["status"] = "runner-error"
            row["finished_at"] = time.time()
            rows.append(row)
            write_progress(progress_path, rows)
            print(f"{len(rows):03}: {case_id}: {row['status']}", flush=True)

    payload = {
        "schema": 2,
        "count": len(rows),
        "completed": sum(
            row["status"] in {"completed", "completed-with-warnings"} for row in rows
        ),
        "waiting_agent": sum(row["status"] == "waiting-agent" for row in rows),
        "preflight_blocked": sum(row["status"] == "preflight-blocked" for row in rows),
        "failed": sum(
            row["status"]
            not in {
                "completed",
                "completed-with-warnings",
                "waiting-agent",
                "preflight-blocked",
            }
            for row in rows
        ),
        "rows": rows,
    }
    write_progress(output / "live-results-final.json", rows)
    (evidence_root / "summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({key: payload[key] for key in (
        "count", "completed", "waiting_agent", "preflight_blocked", "failed"
    )}))
    return 0 if rows and payload["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
