#!/usr/bin/env python3
"""Reconcile a Gate 11 GUI matrix with its produced subtitle artifacts."""

from __future__ import annotations

import argparse
import csv
from dataclasses import asdict
import re
import time
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.menu_certification import validate_output  # noqa: E402
from nyx_ai_translator import core  # noqa: E402
from nyx_ai_translator.gui.certification import (  # noqa: E402
    CORE_CERTIFICATION_INPUTS, expected_outcome, model_digest, sha256,
)
from nyx_ai_translator.gui.providers import AUTOMATIC_ROUTE, PROVIDER_ROUTES  # noqa: E402
from nyx_ai_translator.pipeline.qa import SCRIPT_SPECS, add_translator_note_to_output  # noqa: E402
from nyx_ai_translator.providers.self_test import matches_route  # noqa: E402
from nyx_ai_translator.subtitles import parse_subtitle_text  # noqa: E402
from nyx_ai_translator.subtitles.ass import set_ass_auto_base_direction  # noqa: E402
from nyx_ai_translator.subtitles.credits import METADATA, authored_credit_id, has_authored_marker  # noqa: E402
from nyx_ai_translator.subtitles.integrity import structure_errors, subtitle_preflight  # noqa: E402


def valid_subtitle(output: Path, reference: Path) -> bool:
    if output.suffix != reference.suffix or not validate_output(output, reference)["passed"]:
        return False
    text = reference.read_text(encoding="utf-8-sig")
    original = parse_subtitle_text(text, reference.suffix)
    if not original.units or not subtitle_preflight(text, original).ok:
        return False
    translated = output.read_text(encoding="utf-8-sig")
    actual = parse_subtitle_text(translated, output.suffix)
    credit = authored_credit_id(actual)
    # Build the expected decorated shell, just as finalize_output does. An extra
    # line mentioning Nyx never overrides an ID, markup, metadata or timing error.
    marker = has_authored_marker(translated, output.suffix)
    if marker or credit:
        text = add_translator_note_to_output(text, output.suffix, visible=bool(credit))
        if marker and original.format == "srt":
            text = f"NOTE {METADATA}\n\n{text}"
    if original.format == "ass":
        text, _ = set_ass_auto_base_direction(text)
    expected = parse_subtitle_text(text, reference.suffix)
    return (not structure_errors(expected, actual, preserve_markup=True)
            and any(c.isalpha() and SCRIPT_SPECS["ar"][1].fullmatch(c)
                    for u in actual.units if u.id != credit for c in u.text))


def completed(row, attempt, case, source, fixtures):
    if (attempt["status"] not in {"completed", "completed-with-warnings"} or attempt["http_status"] != 200
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", attempt["job_id"])
            or not attempt["started_at"] <= attempt["created_at"] <= attempt["finished_at"]
            or attempt["route_signature"] != row["route_signature"]
            or attempt["resolved_provider"] != row["resolved_provider"]
            or (row["model_sha256"] and row["model_sha256"] != attempt["model_sha256"])
            or "rejection" in attempt):
        return False
    report_path, = case.glob("*.nyx-report.json")
    output, = (p for p in case.glob("*.ar.*") if not p.name.endswith(".nyx-report.json"))
    if (any(p.resolve().parent != case or p.is_symlink() for p in (report_path, output))
            or sha256(report_path) != attempt["report_sha256"] or sha256(output) != attempt["output_sha256"]):
        return False
    report = json.loads(report_path.read_text(encoding="utf-8-sig"))
    usage = report["usage"]
    counts = usage["provider_request_counts"]
    if (report["schema_version"] != 2 or report["job_id"] != attempt["job_id"]
            or report["provider"] != row["provider_value"] or report["target_languages"] != ["ar"]
            or Path(report["input_path"]).resolve() != source or Path(report["output_path"]).resolve() != output
            or usage["request_count"] != attempt["request_count"] or counts != attempt["provider_request_counts"]
            or not matches_route(row["resolved_provider"], usage["provider"], counts, usage["request_count"])
            or model_digest(usage["model"]) != attempt["model_sha256"]):
        return False
    reference = source
    spec = row["input"]
    if spec["image_based"]:
        reference, = case.glob("*.ocr.en.srt")
        recorded = report["trace"]["ocr"]["artifacts"]["source_srt"]
        if Path(recorded).resolve() != reference or sha256(reference) != attempt["reference_sha256"]:
            return False
    elif spec["embedded"]:
        reference = fixtures / ("tiny.en.ass" if spec["slug"] == "embedded-ass" else "tiny.en.srt")
        if sha256(reference) != row["reference_sha256"]:
            return False
    return not reference.is_symlink() and valid_subtitle(output, reference)


def reconcile(row, cases, fixtures, attempt=None):
    result = dict(row, status="failed", detail="missing or inconsistent evidence")
    case = cases / row["case_id"]
    source = case / row["input"]["fixture"]
    try:
        if (not attempt or case.resolve() != case or source.is_symlink()
                or any(row[k] != attempt[k] for k in ("case_id", "input", "provider_slug", "provider_value",
                                                       "provider_label", "readiness", "fixture_sha256"))
                or sha256(source) != row["fixture_sha256"] or row["expected"] != expected_outcome(row["readiness"])
                or not row["planned_at"] <= attempt["started_at"] <= attempt["finished_at"] <= time.time()
                or attempt["version"] != core.VERSION or attempt["platform"] not in {"Windows", "Linux", "Darwin"}
                or any(k in attempt for k in ("error", "message", "detail"))):
            return result
        if row["expected"] == "preflight-block":
            valid = (attempt["status"] == "preflight-blocked" and attempt["http_status"] == 400
                     and attempt["rejection"] == row["readiness"] and list(case.iterdir()) == [source]
                     and set(attempt) == {"case_id", "input", "provider_slug", "provider_value", "provider_label",
                                          "fixture_sha256", "readiness", "version", "platform", "started_at",
                                          "finished_at", "http_status", "status", "rejection"})
        else:
            valid = completed(row, attempt, case, source, fixtures)
    except (KeyError, TypeError, ValueError, OSError, AttributeError):
        return result
    if valid:
        result.update(status="passed", detail=row["expected"], platform=attempt["platform"],
                      version=attempt["version"], finished_at=attempt["finished_at"])
        if attempt.get("agent_source") == "supplied-mapping":
            result["detail"] = "agent exchange with supplied mapping"
    return result


def reconcile_matrix(plan, results, cases, fixtures):
    registry = {f"{i.slug}__{r.slug}": (i, r) for i in CORE_CERTIFICATION_INPUTS
                for r in (AUTOMATIC_ROUTE, *PROVIDER_ROUTES)}
    if len(plan["rows"]) != len(registry):
        raise ValueError("Incomplete plan")
    for doc in (plan, results):
        ids = {r["case_id"] for r in doc["rows"]}
        if (doc["schema"] != 2 or doc["count"] != len(doc["rows"]) or len(ids) != len(doc["rows"])
                or not ids <= registry.keys()):
            raise ValueError("Incomplete or ambiguous matrix")
    attempts = {r["case_id"]: r for r in results["rows"]}
    jobs = [a["job_id"] for a in results["rows"] if "job_id" in a]
    if (len(set(jobs)) != len(jobs) or plan["version"] != core.VERSION or plan["created_at"] <= 0
            or len({r["platform"] for r in results["rows"]}) > 1):
        raise ValueError("Inconsistent run")
    rows = []
    for planned in plan["rows"]:
        spec, route = registry[planned["case_id"]]
        if (planned["input"] != asdict(spec) or planned["provider_value"] != route.value
                or planned["provider_slug"] != route.slug or planned["provider_label"] != route.label
                or planned["expected"] != expected_outcome(planned["readiness"])
                or planned["certification"] != route.certification or planned["status"] != "pending"
                or (route.value != "auto" and planned["resolved_provider"] != route.canonical)
                or not re.fullmatch("[a-f0-9]{64}", planned["route_signature"])
                or not re.fullmatch("[a-f0-9]{64}", planned["fixture_sha256"])):
            raise ValueError("Invalid plan")
        row = dict(planned, planned_at=plan["created_at"])
        if row["case_id"] in attempts:
            rows.append(reconcile(row, cases, fixtures, attempts[row["case_id"]]))
        else:
            rows.append(dict(row, status="not-run", detail="No recorded attempt"))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--matrix", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--fixtures", type=Path, required=True)
    parser.add_argument("--json", type=Path, required=True)
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--results", type=Path, help="Defaults to live-results.json next to cases/")
    args = parser.parse_args()

    try:
        source = json.loads(args.matrix.read_text(encoding="utf-8"))
        attempts = json.loads((args.results or args.cases.parent / "live-results.json").read_text(encoding="utf-8"))
        rows = reconcile_matrix(source, attempts, args.cases.resolve(), args.fixtures.resolve())
    except (KeyError, ValueError, OSError, TypeError, AttributeError):
        print("Certification failed. Check the frozen plan and unique execution records.")
        return 1
    passed = sum(row["status"] == "passed" for row in rows)
    not_run = sum(row["status"] == "not-run" for row in rows)
    payload = {
        "schema": 2,
        "complete": not_run == 0,
        "not_run": not_run,
        "count": len(rows),
        "passed": passed,
        "failed": len(rows) - passed - not_run,
        "real_outputs": sum(row["detail"] == "real-output" for row in rows),
        "agent_mappings": sum(row["detail"] == "agent exchange with supplied mapping" for row in rows),
        "preflight_blocks": sum(row["expected"] == "preflight-block" and row["status"] == "passed" for row in rows),
        "rows": rows,
    }
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    fields = (
        "case_id", "provider_slug", "provider_value", "provider_label", "certification", "readiness",
        "expected", "status", "attempt_directory", "output", "report", "detail", "input_slug",
        "input_mode", "input_fixture", "input_image_based", "input_embedded",
    )
    args.csv.parent.mkdir(parents=True, exist_ok=True)
    with args.csv.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            flat = {key: row.get(key, "") for key in fields}
            flat.update({f"input_{key}": value for key, value in row["input"].items()})
            writer.writerow(flat)
    print(json.dumps({key: value for key, value in payload.items() if key != "rows"}))
    return 0 if passed and not payload["failed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
