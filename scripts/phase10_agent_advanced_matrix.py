#!/usr/bin/env python3
"""Certify folder and multi-target/bilingual agent workflows."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

from nyx_ai_translator.subtitles import parse_subtitle_text
from phase10_agent_matrix import run_cli, timings, wait_for_job


def structural_checks(source: Path, output: Path) -> dict[str, Any]:
    raw = output.read_bytes()
    text = raw.decode("utf-8-sig")
    source_document = parse_subtitle_text(
        source.read_text(encoding="utf-8-sig"),
        source.suffix.casefold(),
    )
    output_document = parse_subtitle_text(text, output.suffix.casefold())
    checks = {
        "utf8_bom": raw.startswith(b"\xef\xbb\xbf"),
        "replacement_characters": text.count("\ufffd"),
        "common_mojibake": any(marker in text for marker in ("Ãƒ", "Ã‚", "Ã˜", "Ã™")),
        "source_units": len(source_document.units),
        "output_units": len(output_document.units),
        "unit_count_match": len(source_document.units) == len(output_document.units),
        "timings_match": timings(source) == timings(output),
    }
    checks["passed"] = bool(
        checks["utf8_bom"]
        and checks["replacement_characters"] == 0
        and not checks["common_mojibake"]
        and checks["unit_count_match"]
        and checks["timings_match"]
    )
    return checks


def start_and_collect(
    executable: Path,
    work: Path,
    request: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    request_path = work / "request.json"
    request_path.write_text(
        json.dumps(request, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    started = run_cli(executable, work, "start", ["--request", str(request_path)])
    duplicate = run_cli(
        executable,
        work,
        "duplicate-start",
        ["--request", str(request_path)],
    )
    job_id = started["result"]["job"]["id"]
    if duplicate["result"]["job"]["id"] != job_id:
        raise RuntimeError("idempotent start created a second job")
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
    if final["status"] != "completed" or report["status"] != "completed":
        raise RuntimeError(f"job/report did not complete: {final['status']}")
    return final, artifacts, duplicate


def base_payload(
    input_path: Path,
    work: Path,
    provider: str,
    model: str | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": 2,
        "input_path": str(input_path),
        "source_language": "auto",
        "provider": provider,
        "quality": "balanced",
        "review_csv": True,
        "report_json": True,
        "artifact_directory": str(work),
    }
    if model:
        payload["model"] = model
    return payload


def request(
    name: str,
    provider: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    fingerprint = hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode("utf-8")
    ).hexdigest()[:12]
    return {
        "schema_version": 1,
        "action": "start",
        "request_id": f"phase10-g6-{provider}-{name}",
        "idempotency_key": f"phase10-g6-{provider}-{name}-{fingerprint}",
        "payload": payload,
    }


def run_folder(
    executable: Path,
    fixtures: Path,
    root: Path,
    provider: str,
    model: str | None,
) -> dict[str, Any]:
    work = root / provider / "mixed-folder"
    inputs = work / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    sources = [
        inputs / "one-piece.en.srt",
        inputs / "one-piece.en.ass",
    ]
    for source in sources:
        shutil.copy2(fixtures / source.name, source)
    payload = base_payload(inputs, work, provider, model)
    payload.update(
        {
            "input_mode": "folder",
            "target_languages": ["ar"],
            "recursive": False,
            "overwrite_policy": "never",
        }
    )
    final, artifacts, duplicate = start_and_collect(
        executable,
        work,
        request("mixed-folder", provider, payload),
    )
    outputs = [inputs / "one-piece.ar.srt", inputs / "one-piece.ar.ass"]
    checks = [
        structural_checks(source, output)
        for source, output in zip(sources, outputs)
    ]
    if not all(item["passed"] for item in checks):
        raise RuntimeError(f"folder structural validation failed: {checks}")
    return {
        "case": "mixed-folder",
        "status": final["status"],
        "idempotency_reused": duplicate["result"]["idempotency_reused"],
        "usage": final["usage"],
        "batch_results": final["result"]["job"]["batch_results"],
        "artifacts": artifacts["artifacts"],
        "checks": checks,
    }


def reconcile_folder(
    executable: Path,
    root: Path,
    provider: str,
) -> dict[str, Any]:
    work = root / provider / "mixed-folder"
    inputs = work / "inputs"
    sources = [
        inputs / "one-piece.en.srt",
        inputs / "one-piece.en.ass",
    ]
    outputs = [
        inputs / "one-piece.ar.srt",
        inputs / "one-piece.ar.ass",
    ]
    started = json.loads((work / "start.stdout.json").read_text(encoding="utf-8"))
    duplicate = json.loads(
        (work / "duplicate-start.stdout.json").read_text(encoding="utf-8")
    )
    waits = sorted(work.glob("wait-*.stdout.json"))
    final = json.loads(waits[-1].read_text(encoding="utf-8"))
    artifacts = json.loads(
        (work / "artifacts.stdout.json").read_text(encoding="utf-8")
    )
    job_id = started["result"]["job"]["id"]
    report = run_cli(
        executable,
        work,
        "report-retry",
        ["report", "--job-id", job_id],
    )
    checks = [
        structural_checks(source, output)
        for source, output in zip(sources, outputs)
    ]
    if (
        final["status"] != "completed"
        or report["status"] != "completed"
        or duplicate["result"]["job"]["id"] != job_id
        or not all(item["passed"] for item in checks)
    ):
        raise RuntimeError("preserved folder run did not reconcile cleanly")
    return {
        "case": "mixed-folder",
        "status": final["status"],
        "idempotency_reused": duplicate["result"]["idempotency_reused"],
        "usage": final["usage"],
        "batch_results": final["result"]["job"]["batch_results"],
        "artifacts": artifacts["artifacts"],
        "checks": checks,
        "reconciled_from_preserved_run": True,
    }


def run_multi_target(
    executable: Path,
    fixtures: Path,
    root: Path,
    provider: str,
    model: str | None,
) -> dict[str, Any]:
    work = root / provider / "multi-target-bilingual"
    work.mkdir(parents=True, exist_ok=True)
    source = work / "one-piece.en.srt"
    shutil.copy2(fixtures / source.name, source)
    payload = base_payload(source, work, provider, model)
    payload.update(
        {
            "input_mode": "subtitle",
            "target_languages": ["ar", "fr"],
            "bilingual": True,
        }
    )
    final, artifacts, duplicate = start_and_collect(
        executable,
        work,
        request("multi-target-bilingual", provider, payload),
    )
    outputs = [work / "one-piece.ar.srt", work / "one-piece.fr.srt"]
    checks = [structural_checks(source, output) for output in outputs]
    texts = [
        output.read_text(encoding="utf-8-sig")
        for output in outputs
    ]
    checks[0]["arabic_characters"] = sum(
        "\u0600" <= character <= "\u06ff" for character in texts[0]
    )
    checks[1]["french_target_differs_from_source"] = (
        texts[1] != source.read_text(encoding="utf-8-sig")
    )
    checks[0]["passed"] = bool(
        checks[0]["passed"] and checks[0]["arabic_characters"] > 0
    )
    checks[1]["passed"] = bool(
        checks[1]["passed"] and checks[1]["french_target_differs_from_source"]
    )
    if not all(item["passed"] for item in checks):
        raise RuntimeError(f"multi-target validation failed: {checks}")
    return {
        "case": "multi-target-bilingual",
        "status": final["status"],
        "idempotency_reused": duplicate["result"]["idempotency_reused"],
        "usage": final["usage"],
        "artifacts": artifacts["artifacts"],
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--executable", type=Path, required=True)
    parser.add_argument("--fixtures", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--provider", choices=("free", "openrouter"), required=True)
    parser.add_argument("--model")
    parser.add_argument("--case", choices=("all", "folder", "multi"), default="all")
    parser.add_argument("--reconcile-folder", action="store_true")
    args = parser.parse_args()
    executable = args.executable.resolve()
    fixtures = args.fixtures.resolve()
    output = args.output.resolve()
    results: list[dict[str, Any]] = []
    if args.case in {"all", "folder"}:
        results.append(
            reconcile_folder(executable, output, args.provider)
            if args.reconcile_folder
            else run_folder(executable, fixtures, output, args.provider, args.model)
        )
    if args.case in {"all", "multi"}:
        results.append(
            run_multi_target(executable, fixtures, output, args.provider, args.model)
        )
    summary = {
        "schema": 1,
        "provider": args.provider,
        "model": args.model,
        "count": len(results),
        "passed": sum(item["status"] == "completed" for item in results),
        "results": results,
    }
    (output / f"{args.provider}-advanced-matrix.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({key: summary[key] for key in ("provider", "count", "passed")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
