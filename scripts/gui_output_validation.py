#!/usr/bin/env python3
"""Validate already-produced GUI subtitle artifacts without provider calls."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from menu_certification import validate_output
from nyx_ai_translator.subtitles import parse_subtitle_text


SUBTITLE_EXTENSIONS = {".ass", ".srt", ".ssa", ".vtt", ".webvtt"}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--target", default="ar")
    parser.add_argument("--allow-translator-note", action="store_true")
    parser.add_argument("--bilingual", action="store_true")
    parser.add_argument("--case", action="append", default=[], metavar="LABEL=FOLDER")
    args = parser.parse_args()
    results = []
    for raw in args.case:
        label, separator, folder_text = raw.partition("=")
        if not separator:
            raise SystemExit(f"invalid case: {raw}")
        folder = Path(folder_text).resolve()
        sources = sorted(
            path
            for path in folder.glob("*.en.*")
            if path.suffix.casefold() in SUBTITLE_EXTENSIONS
        )
        if len(sources) != 1:
            raise SystemExit(f"{label}: expected one source, found {len(sources)}")
        source = sources[0]
        output = folder / f"{source.stem.rsplit('.en', 1)[0]}.{args.target}{source.suffix}"
        if not output.is_file():
            raise SystemExit(f"{label}: missing expected output {output.name}")
        checks = validate_output(output, source)
        if args.target.casefold().split("-", 1)[0] != "ar":
            checks.update({
                "target_validation": "structural-unicode; language quality reviewed separately",
                "passed": bool(
                    checks["utf8_bom"] and checks["replacement_characters"] == 0
                    and not checks["common_mojibake"] and checks["unit_count_match"]
                    and checks["timings_match"]
                ),
            })
        if args.allow_translator_note:
            source_doc = parse_subtitle_text(source.read_text(encoding="utf-8-sig"), source.suffix)
            output_doc = parse_subtitle_text(output.read_text(encoding="utf-8-sig"), output.suffix)
            source_timing = {unit.id: (unit.tags.get("__start__"), unit.tags.get("__end__")) for unit in source_doc.units}
            output_timing = {unit.id: (unit.tags.get("__start__"), unit.tags.get("__end__")) for unit in output_doc.units}
            original_cues_preserved = all(output_timing.get(unit_id) == timing for unit_id, timing in source_timing.items())
            extra_units = len(output_doc.units) - len(source_doc.units)
            checks.update({
                "feature_mode": "bilingual+translator-note" if args.bilingual else "translator-note",
                "original_cues_preserved": original_cues_preserved,
                "extra_note_units": extra_units,
                "passed": bool(
                    checks["utf8_bom"] and checks["replacement_characters"] == 0
                    and not checks["common_mojibake"] and original_cues_preserved
                    and extra_units == 1
                ),
            })
        results.append({
            "case": label,
            "source": str(source),
            "output": str(output),
            "checks": checks,
            "passed": bool(checks["passed"]),
        })
    output_path = Path(args.output).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    for result in results:
        print(f"{result['case']} | {'passed' if result['passed'] else 'failed'}")
    return 0 if results and all(result["passed"] for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
