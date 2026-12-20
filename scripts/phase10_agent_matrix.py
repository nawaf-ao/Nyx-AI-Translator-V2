#!/usr/bin/env python3
"""Drive the installed Nyx machine CLI through the Phase 10 release matrix."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nyx_ai_translator.subtitles import (
    parse_ass_dialogue_parts,
    parse_subtitle_text,
)


TERMINAL = {"completed", "failed", "blocked", "cancelled"}


@dataclass(frozen=True)
class Case:
    name: str
    fixture: str
    input_mode: str
    image_based: bool = False
    embedded: bool = False


CASES = (
    Case("external-srt", "one-piece.en.srt", "subtitle"),
    Case("external-ass", "one-piece.en.ass", "subtitle"),
    Case("embedded-srt", "embedded-srt-audio.mkv", "video", embedded=True),
    Case("embedded-ass", "embedded-ass-audio.mkv", "video", embedded=True),
    Case("external-pgs", "external-pgs.sup", "subtitle", image_based=True),
    Case(
        "embedded-pgs",
        "embedded-pgs-audio.mkv",
        "video",
        image_based=True,
        embedded=True,
    ),
)


def run_cli(
    executable: Path,
    work: Path,
    label: str,
    arguments: list[str],
    *,
    accepted_codes: set[int] = {0, 3, 4, 5, 6},
) -> dict[str, Any]:
    completed = subprocess.run(
        [str(executable), "agent", *arguments],
        cwd=work,
        capture_output=True,
        check=False,
        text=True,
        encoding="utf-8",
    )
    (work / f"{label}.stdout.json").write_text(completed.stdout, encoding="utf-8")
    (work / f"{label}.stderr.log").write_text(completed.stderr, encoding="utf-8")
    payload = json.loads(completed.stdout)
    if completed.returncode not in accepted_codes:
        raise RuntimeError(
            f"{label} returned {completed.returncode}: {payload.get('error')}"
        )
    return payload


def wait_for_job(
    executable: Path,
    work: Path,
    job_id: str,
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for attempt in range(1, 61):
        result = run_cli(
            executable,
            work,
            f"wait-{attempt:02}",
            ["wait", "--job-id", job_id, "--timeout-seconds", "15"],
        )
        if result["status"] in TERMINAL:
            return result
    raise TimeoutError(f"job {job_id} did not reach a terminal state")


def timings(path: Path) -> list[tuple[str, str]]:
    document = parse_subtitle_text(
        path.read_text(encoding="utf-8-sig"),
        path.suffix.casefold(),
    )
    return [
        (str(unit.tags.get("__start__", "")), str(unit.tags.get("__end__", "")))
        for unit in document.units
    ]


def ass_shells(path: Path) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        parsed = parse_ass_dialogue_parts(line)
        if parsed:
            result.append((parsed[0], parsed[2]))
    return result


def validate_output(output: Path, reference: Path | None) -> dict[str, Any]:
    raw = output.read_bytes()
    text = raw.decode("utf-8-sig")
    document = parse_subtitle_text(text, output.suffix.casefold())
    checks: dict[str, Any] = {
        "utf8_bom": raw.startswith(b"\xef\xbb\xbf"),
        "replacement_characters": text.count("\ufffd"),
        "common_mojibake": any(marker in text for marker in ("Ãƒ", "Ã‚", "Ã˜", "Ã™")),
        "target_script_characters": sum(
            "\u0600" <= character <= "\u06ff" for character in text
        ),
        "output_units": len(document.units),
    }
    if reference is not None:
        checks["source_units"] = len(
            parse_subtitle_text(
                reference.read_text(encoding="utf-8-sig"),
                reference.suffix.casefold(),
            ).units
        )
        checks["unit_count_match"] = checks["source_units"] == checks["output_units"]
        checks["timings_match"] = timings(reference) == timings(output)
        if output.suffix.casefold() in {".ass", ".ssa"}:
            checks["ass_shells_match"] = ass_shells(reference) == ass_shells(output)
    checks["passed"] = bool(
        checks["utf8_bom"]
        and checks["replacement_characters"] == 0
        and not checks["common_mojibake"]
        and checks["target_script_characters"] > 0
        and checks.get("unit_count_match", True)
        and checks.get("timings_match", True)
        and checks.get("ass_shells_match", True)
    )
    return checks


def request_payload(
    source: Path,
    work: Path,
    case: Case,
    provider: str,
    model: str | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": 2,
        "input_mode": case.input_mode,
        "input_path": str(source),
        "source_language": "auto",
        "target_languages": ["ar"],
        "provider": provider,
        "quality": "balanced",
        "track": "0" if case.embedded else "auto",
        "review_csv": True,
        "report_json": True,
        "artifact_directory": str(work),
        "ocr": {
            "enabled": case.image_based,
            "language": "English" if case.image_based else "auto",
            "allow_download": True,
            "keep_intermediate": case.image_based,
        },
    }
    if model:
        payload["model"] = model
    return payload


def validate_case_artifacts(
    work: Path,
    case: Case,
    artifacts: dict[str, Any],
) -> tuple[Path, dict[str, Any]]:
    output_artifacts = [
        Path(item["path"])
        for item in artifacts["artifacts"]
        if (
            item["kind"] == "output"
            or item["kind"].startswith("subtitle")
        )
        and Path(item["path"]).is_file()
    ]
    if len(output_artifacts) != 1:
        raise RuntimeError(
            f"{case.name}: expected one subtitle artifact, found {len(output_artifacts)}"
        )
    reference: Path | None = None
    extracted = [
        Path(item["path"])
        for item in artifacts["artifacts"]
        if item["kind"] in {"source-srt", "ocr-source", "extracted-source"}
        and Path(item["path"]).is_file()
        and Path(item["path"]).suffix.casefold() in {".srt", ".ass", ".ssa", ".vtt"}
    ]
    if not extracted:
        extracted = sorted(work.glob("*.extracted.*")) + sorted(
            work.glob("*.ocr.*.srt")
        )
    if extracted:
        reference = extracted[0]
    elif not case.image_based and not case.embedded:
        reference = work / case.fixture
    checks = validate_output(output_artifacts[0], reference)
    if not checks["passed"]:
        raise RuntimeError(f"{case.name}: structural validation failed: {checks}")
    return output_artifacts[0], checks


def run_case(
    executable: Path,
    fixtures: Path,
    root: Path,
    provider: str,
    model: str | None,
    case: Case,
) -> dict[str, Any]:
    work = root / provider / case.name
    work.mkdir(parents=True, exist_ok=True)
    source = work / case.fixture
    shutil.copy2(fixtures / case.fixture, source)
    request = {
        "schema_version": 1,
        "action": "start",
        "request_id": f"phase10-g6-{provider}-{case.name}",
        "idempotency_key": (
            f"phase10-g6-{provider}-{case.name}-"
            f"{hashlib.sha256(str(source).encode('utf-8')).hexdigest()[:12]}"
        ),
        "payload": request_payload(source, work, case, provider, model),
    }
    request_path = work / "request.json"
    request_path.write_text(
        json.dumps(request, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    started_at = time.monotonic()
    started = run_cli(executable, work, "start", ["--request", str(request_path)])
    duplicate = run_cli(
        executable,
        work,
        "duplicate-start",
        ["--request", str(request_path)],
    )
    job_id = started["result"]["job"]["id"]
    if duplicate["result"]["job"]["id"] != job_id:
        raise RuntimeError(f"{case.name}: idempotent start created a second job")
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
    if final["status"] != "completed":
        raise RuntimeError(f"{case.name}: terminal status was {final['status']}")
    _output, checks = validate_case_artifacts(work, case, artifacts)
    return {
        "case": case.name,
        "provider": provider,
        "model": model,
        "job_id": job_id,
        "status": final["status"],
        "idempotency_reused": duplicate["result"]["idempotency_reused"],
        "seconds": round(time.monotonic() - started_at, 3),
        "usage": final["usage"],
        "artifacts": artifacts["artifacts"],
        "report_status": report["status"],
        "checks": checks,
    }


def reconcile_case(
    root: Path,
    provider: str,
    model: str | None,
    case: Case,
) -> dict[str, Any]:
    work = root / provider / case.name
    started = json.loads((work / "start.stdout.json").read_text(encoding="utf-8"))
    duplicate = json.loads(
        (work / "duplicate-start.stdout.json").read_text(encoding="utf-8")
    )
    waits = sorted(work.glob("wait-*.stdout.json"))
    if not waits:
        raise RuntimeError(f"{case.name}: no preserved wait result")
    final = json.loads(waits[-1].read_text(encoding="utf-8"))
    artifacts = json.loads(
        (work / "artifacts.stdout.json").read_text(encoding="utf-8")
    )
    report = json.loads((work / "report.stdout.json").read_text(encoding="utf-8"))
    job_id = started["result"]["job"]["id"]
    if final["status"] != "completed":
        raise RuntimeError(f"{case.name}: terminal status was {final['status']}")
    if duplicate["result"]["job"]["id"] != job_id:
        raise RuntimeError(f"{case.name}: idempotent start created a second job")
    _output, checks = validate_case_artifacts(work, case, artifacts)
    return {
        "case": case.name,
        "provider": provider,
        "model": model,
        "job_id": job_id,
        "status": final["status"],
        "idempotency_reused": duplicate["result"]["idempotency_reused"],
        "seconds": None,
        "usage": final["usage"],
        "artifacts": artifacts["artifacts"],
        "report_status": report["status"],
        "checks": checks,
        "reconciled_from_preserved_run": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--executable", type=Path, required=True)
    parser.add_argument("--fixtures", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--provider", choices=("free", "openrouter"), required=True)
    parser.add_argument("--model")
    parser.add_argument("--reconcile-existing", action="store_true")
    args = parser.parse_args()
    if args.reconcile_existing:
        results = [
            reconcile_case(
                args.output.resolve(),
                args.provider,
                args.model,
                case,
            )
            for case in CASES
        ]
    else:
        results = [
            run_case(
                args.executable.resolve(),
                args.fixtures.resolve(),
                args.output.resolve(),
                args.provider,
                args.model,
                case,
            )
            for case in CASES
        ]
    summary = {
        "schema": 1,
        "provider": args.provider,
        "model": args.model,
        "count": len(results),
        "passed": sum(item["status"] == "completed" for item in results),
        "results": results,
    }
    destination = args.output / f"{args.provider}-matrix.json"
    destination.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({key: summary[key] for key in ("provider", "count", "passed")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
