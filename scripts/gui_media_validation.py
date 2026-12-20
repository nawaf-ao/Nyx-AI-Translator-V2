#!/usr/bin/env python3
"""Validate completed embedded/OCR GUI artifacts and source immutability."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from menu_certification import validate_output


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--fixtures", required=True)
    parser.add_argument("--case", action="append", default=[], metavar="LABEL=FOLDER")
    args = parser.parse_args()
    fixtures = Path(args.fixtures).resolve()
    results = []
    for raw in args.case:
        label, separator, folder_text = raw.partition("=")
        if not separator:
            raise SystemExit(f"invalid case: {raw}")
        folder = Path(folder_text).resolve()
        reports = sorted(folder.glob("*.nyx-report.json"))
        if len(reports) != 1:
            raise SystemExit(f"{label}: expected one report, found {len(reports)}")
        report = json.loads(reports[0].read_text(encoding="utf-8"))
        source_input = Path(report["input_path"])
        output = Path(report["output_path"])
        trace = report.get("trace") or {}
        ocr = trace.get("ocr") or {}
        reference_text = (ocr.get("artifacts") or {}).get("source_srt") or trace.get("extracted_path")
        reference = Path(reference_text) if reference_text else None
        if reference is None or not reference.is_file():
            raise SystemExit(f"{label}: reference subtitle artifact missing")
        checks = validate_output(output, reference)
        original = fixtures / source_input.name
        immutable = original.is_file() and sha256(source_input) == sha256(original)
        passed = bool(checks["passed"] and immutable)
        results.append({
            "case": label,
            "input": str(source_input),
            "input_sha256": sha256(source_input),
            "source_immutable": immutable,
            "reference": str(reference),
            "output": str(output),
            "checks": checks,
            "ocr": {
                "enabled": bool(ocr),
                "cache_hit": ocr.get("cache_hit"),
                "source_sha256": ocr.get("source_sha256"),
                "cue_count": ocr.get("cue_count"),
                "cache_metadata": (ocr.get("artifacts") or {}).get("cache_metadata"),
            },
            "passed": passed,
        })
    output_path = Path(args.output).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    for result in results:
        print(f"{result['case']} | {'passed' if result['passed'] else 'failed'} | immutable={result['source_immutable']}")
    return 0 if results and all(item["passed"] for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
