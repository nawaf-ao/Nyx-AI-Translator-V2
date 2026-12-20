#!/usr/bin/env python3
"""Drive the real interactive menu across a provider/input certification matrix."""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nyx_ai_translator import core  # noqa: E402
from nyx_ai_translator.models import SubtitleDocument  # noqa: E402
from nyx_ai_translator.subtitles import parse_ass_dialogue_parts, parse_subtitle_text  # noqa: E402


DEFAULT_FIXTURES = ROOT / "tests" / "fixtures" / "menu_certification"


@dataclass(frozen=True)
class Route:
    name: str
    category_choice: str
    provider_choice: str | None = None
    model_prompt: str | None = None

    def answers(self) -> list[str]:
        values = [self.category_choice]
        if self.provider_choice is not None:
            values.append(self.provider_choice)
        if self.model_prompt is not None:
            values.append(self.model_prompt)
        return values


ROUTES = {
    route.name: route for route in [
        Route("free-auto", "1", "1"),
        Route("free-google", "1", "2"),
        Route("free-mymemory", "1", "3"),
        Route("free-libretranslate", "1", "4"),
        Route("ai-openrouter", "2", "1", "n"),
        Route("ai-openai", "2", "2", "n"),
        Route("ai-gemini", "2", "3", "n"),
        Route("ai-deepl", "2", "4"),
        Route("ai-google-cloud", "2", "5"),
        Route("ai-azure", "2", "6"),
        Route("ai-custom-openai", "2", "7", "n"),
        Route("local-ollama", "3", "1", "n"),
        Route("local-argos", "3", "2"),
        Route("local-libretranslate", "3", "3"),
        Route("local-custom-openai", "3", "4", "n"),
        Route("automatic", "4"),
    ]
}


@dataclass(frozen=True)
class InputSpec:
    name: str
    menu_choice: str
    fixture_name: str
    output_name: str
    reference_name: str | None
    image: bool = False
    embedded: bool = False


INPUTS = {
    item.name: item for item in [
        InputSpec("external-srt", "2", "tiny.en.srt", "tiny.ar.srt", "tiny.en.srt"),
        InputSpec("external-ass", "2", "tiny.en.ass", "tiny.ar.ass", "tiny.en.ass"),
        InputSpec("external-ssa", "2", "tiny.en.ssa", "tiny.ar.ssa", "tiny.en.ssa"),
        InputSpec("external-vtt", "2", "tiny.en.vtt", "tiny.ar.vtt", "tiny.en.vtt"),
        InputSpec("external-sup", "3", "tiny-pgs.en.sup", "tiny-pgs.ar.srt", None, image=True),
        InputSpec("embedded-srt", "1", "embedded-srt.mkv", "embedded-srt.ar.srt", "tiny.en.srt", embedded=True),
        InputSpec("embedded-ass", "1", "embedded-ass.mkv", "embedded-ass.ar.ass", "tiny.en.ass", embedded=True),
        InputSpec("embedded-pgs", "1", "embedded-pgs.mkv", "embedded-pgs.ar.srt", None, image=True, embedded=True),
    ]
}


@dataclass
class Result:
    input: str
    route: str
    status: str
    seconds: float
    output: str = ""
    error: str = ""
    checks: dict[str, object] | None = None


def link_or_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, destination)
    except OSError:
        shutil.copy2(source, destination)


def menu_answers(spec: InputSpec, source: Path, route: Route, embedded_track: str = "0") -> list[str]:
    answers = [spec.menu_choice, str(source)]
    if spec.embedded:
        answers.extend(["auto", embedded_track])
    if spec.image:
        answers.extend(["y", "English", "auto", "y"])
        if sys.platform == "win32":  # Only Windows offers to install the native OCR runtime.
            answers.append("n")
        answers.append("y")
    answers.extend(["ar"] if spec.embedded else ["auto", "ar"])
    answers.extend(route.answers())
    answers.append("7")
    return answers


def _timings(document: SubtitleDocument) -> list[tuple[str, str]]:
    return [
        (str(unit.tags.get("__start__", "")), str(unit.tags.get("__end__", "")))
        for unit in document.units
    ]


def _ass_shells(path: Path, *, skip_credit: bool = False) -> list[tuple[str, str]]:
    text = path.read_text(encoding="utf-8-sig")
    shells = []
    for line in text.splitlines():
        parsed = parse_ass_dialogue_parts(line)
        if parsed:
            shells.append((parsed[0], parsed[2]))
    return shells[1:] if skip_credit else shells


def _presentation_markers(text: str) -> list[str]:
    return re.findall(
        r"\{[^{}]*\}|\\[Nnh]|</?[A-Za-z][^<>]*>|<\d{2}:\d{2}(?::\d{2})?[.,]\d{3}>",
        text,
    )


def validate_output(output: Path, reference: Path | None) -> dict[str, object]:
    raw = output.read_bytes()
    text = raw.decode("utf-8-sig")
    utf8_bom = raw.startswith(b"\xef\xbb\xbf")
    replacement_characters = text.count("\ufffd")
    common_mojibake = any(marker in text for marker in ("Ã", "Â", "Ø", "Ù"))
    arabic_characters = sum("\u0600" <= character <= "\u06ff" for character in text)
    checks: dict[str, object] = {
        "utf8_bom": utf8_bom,
        "replacement_characters": replacement_characters,
        "common_mojibake": common_mojibake,
        "arabic_characters": arabic_characters,
    }
    translated = parse_subtitle_text(text, output.suffix.casefold())
    from nyx_ai_translator.subtitles.credits import authored_credit_id
    credit_id = authored_credit_id(translated)
    if credit_id:
        from dataclasses import replace
        translated = replace(translated, units=[u for u in translated.units if u.id != credit_id])
    checks["output_units"] = len(translated.units)
    if reference and reference.exists():
        source_text = reference.read_text(encoding="utf-8-sig")
        source = parse_subtitle_text(source_text, reference.suffix.casefold())
        checks.update({
            "source_units": len(source.units),
            "unit_count_match": len(source.units) == len(translated.units),
            "timings_match": _timings(source) == _timings(translated),
            "presentation_markers_match": (
                len(source.units) == len(translated.units)
                and all(
                    _presentation_markers(source_unit.original_text)
                    == _presentation_markers(output_unit.original_text)
                    for source_unit, output_unit in zip(source.units, translated.units)
                )
            ),
        })
        if output.suffix.casefold() in {".ass", ".ssa"} and reference.suffix.casefold() in {".ass", ".ssa"}:
            checks["ass_shells_match"] = _ass_shells(reference) == _ass_shells(output, skip_credit=bool(credit_id))
    checks["passed"] = bool(
        utf8_bom
        and replacement_characters == 0
        and not common_mojibake
        and arabic_characters > 0
        and checks.get("unit_count_match", True)
        and checks.get("timings_match", True)
        and checks.get("presentation_markers_match", True)
        and checks.get("ass_shells_match", True)
    )
    return checks


def write_summary(root: Path, results: list[Result]) -> None:
    payload = [asdict(result) for result in results]
    (root / "results.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    with (root / "results.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["input", "route", "status", "seconds", "output", "error"])
        writer.writeheader()
        for result in results:
            row = asdict(result)
            row.pop("checks", None)
            writer.writerow(row)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--fixtures", default=str(DEFAULT_FIXTURES))
    parser.add_argument("--inputs", default=",".join(INPUTS))
    parser.add_argument("--routes", default=",".join(ROUTES))
    parser.add_argument("--embedded-track", default="0", help="Embedded track menu answer (number or auto)")
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args()
    output_root = Path(args.output).resolve()
    fixtures = Path(args.fixtures).resolve()
    selected_inputs = [INPUTS[name] for name in args.inputs.split(",") if name]
    selected_routes = [ROUTES[name] for name in args.routes.split(",") if name]
    output_root.mkdir(parents=True, exist_ok=True)
    actual_config = core.config_path()
    results: list[Result] = []

    with tempfile.TemporaryDirectory(prefix="nyx-menu-cert-") as temporary:
        isolated_appdata = Path(temporary) / "appdata"
        isolated_config = isolated_appdata / core.APP_NAME / "config.json"
        isolated_config.parent.mkdir(parents=True, exist_ok=True)
        if actual_config.exists():
            shutil.copy2(actual_config, isolated_config)
        environment = os.environ.copy()
        environment["APPDATA"] = str(isolated_appdata)
        environment["PYTHONUTF8"] = "1"
        for spec in selected_inputs:
            for route in selected_routes:
                scenario = output_root / spec.name / route.name
                if scenario.exists():
                    parser.error(f"Scenario already exists: {scenario}. Pick a fresh --output directory.")
                scenario.mkdir(parents=True, exist_ok=False)
                source = scenario / spec.fixture_name
                fixture = fixtures / spec.fixture_name
                if not fixture.is_file():
                    results.append(Result(
                        spec.name, route.name, "fixture-missing", 0.0,
                        error=f"missing fixture: {fixture}",
                    ))
                    write_summary(output_root, results)
                    continue
                link_or_copy(fixture, source)
                reference = fixtures / spec.reference_name if spec.reference_name else None
                stdin = "\n".join(menu_answers(spec, source, route, args.embedded_track)) + "\n"
                started_at = time.time()
                started = time.perf_counter()
                try:
                    completed = subprocess.run(
                        [sys.executable, str(ROOT / "Nyx-AI-Translator.py")],
                        input=stdin, text=True, encoding="utf-8", errors="replace",
                        capture_output=True, cwd=ROOT, env=environment,
                        timeout=args.timeout, check=False,
                    )
                    elapsed = time.perf_counter() - started
                    log = completed.stdout + "\n--- STDERR ---\n" + completed.stderr
                    (scenario / "run.log").write_text(log, encoding="utf-8")
                    output = scenario / spec.output_name
                    if completed.returncode != 0:
                        result = Result(
                            spec.name, route.name, "menu-failed", elapsed,
                            error=f"menu exited with status {completed.returncode}",
                        )
                    elif output.exists() and output.stat().st_mtime >= started_at - 1.0:
                        if spec.image:
                            recognized = next(iter(scenario.glob("*.ocr.en.srt")), None)
                            if recognized is not None:
                                reference = recognized
                        if spec.embedded and not spec.image:
                            # Production correctly deletes its private extraction
                            # directory before the menu subprocess exits. Re-extract
                            # the selected text track into a certification-owned
                            # temporary directory so timing/style validation uses
                            # the actual embedded source rather than a stale sidecar.
                            with tempfile.TemporaryDirectory(prefix="nyx-menu-reference-") as reference_dir:
                                tracks = core.ffprobe_subtitle_tracks(source)
                                if args.embedded_track.casefold() == "auto":
                                    selected = core.auto_select_subtitle_track(
                                        source,
                                        tracks,
                                        Path(reference_dir),
                                        ["eng", "en", "und"],
                                    ).selected
                                else:
                                    selected = tracks[int(args.embedded_track)]
                                extracted = core.extract_embedded_subtitle(
                                    source, selected, Path(reference_dir),
                                )
                                checks = validate_output(output, extracted)
                        else:
                            checks = validate_output(output, reference)
                        status = "passed" if checks["passed"] else "validation-failed"
                        result = Result(spec.name, route.name, status, elapsed, str(output), checks=checks)
                    else:
                        errors = [
                            line.strip() for line in log.splitlines()
                            if re.search(r" failed(?: \[[^\]]+\])?:", line, re.I) or line.casefold().startswith("could not")
                        ]
                        result = Result(spec.name, route.name, "translation-failed", elapsed, error=" | ".join(errors[-3:]))
                except subprocess.TimeoutExpired as exc:
                    elapsed = time.perf_counter() - started
                    def timeout_text(value: str | bytes | None) -> str:
                        if isinstance(value, bytes):
                            return value.decode("utf-8", errors="replace")
                        return value or ""

                    partial = timeout_text(exc.stdout) + "\n--- STDERR ---\n" + timeout_text(exc.stderr)
                    (scenario / "run.log").write_text(partial, encoding="utf-8")
                    result = Result(spec.name, route.name, "timeout", elapsed, error=f"timeout after {args.timeout}s")
                results.append(result)
                write_summary(output_root, results)
                print(f"{spec.name} | {route.name} | {result.status} | {result.seconds:.2f}s", flush=True)
    return 0 if all(result.status == "passed" for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
