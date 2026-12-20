#!/usr/bin/env python3
"""Run a reproducible OpenRouter model comparison on the Shadow cue cluster."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from nyx_ai_translator.pipeline.qa import (
    arabic_ambiguous_gender_issue,
    suspicious_english_leftovers,
)
from nyx_ai_translator.subtitle_encoding import read_subtitle_text
from nyx_ai_translator.subtitles.common import parse_subtitle_text


MODELS = (
    "openai/gpt-4o-mini",
    "openai/gpt-4o",
    "openai/gpt-5.4-mini",
    "google/gemini-2.5-flash",
    "anthropic/claude-sonnet-4.6",
    "qwen/qwen3.7-plus",
)

KEY_CUES = {
    "1": "253",
    "5": "257",
    "9": "261",
    "10": "262",
    "12": "264",
    "13": "265",
    "14": "266",
    "15": "267",
    "16": "268",
    "24": "296",
    "25": "297",
}
USAGE_RE = re.compile(r"^usage:\s*(\{.*\})\s*$", re.MULTILINE)


def slug(model: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", model.casefold()).strip("-")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def parse_units(path: Path) -> dict[str, str]:
    decision = read_subtitle_text(path)
    document = parse_subtitle_text(decision.text, path.suffix.lower())
    return {unit.id: unit.text for unit in document.units}


def analyze(source_path: Path, output_path: Path) -> dict[str, Any]:
    source_decision = read_subtitle_text(source_path)
    source_document = parse_subtitle_text(
        source_decision.text,
        source_path.suffix.lower(),
    )
    output_decision = read_subtitle_text(output_path)
    source = {unit.id: unit.text for unit in source_document.units}
    target = parse_units(output_path)
    gender_flags: dict[str, str] = {}
    english_flags = {
        cue_id: words
        for cue_id, _text, words in suspicious_english_leftovers(
            source_document,
            output_decision.text,
        )
    }
    for cue_id, source_text in source.items():
        target_text = target.get(cue_id, "")
        issue = arabic_ambiguous_gender_issue(
            source_text,
            target_text,
            source_language="en",
        )
        if issue:
            gender_flags[cue_id] = issue
    return {
        "source_cue_count": len(source),
        "target_cue_count": len(target),
        "cue_ids_preserved": list(source) == list(target),
        "key_cues": {
            original_number: {
                "internal_id": cue_id,
                "source": source.get(cue_id, ""),
                "target": target.get(cue_id, ""),
            }
            for cue_id, original_number in KEY_CUES.items()
        },
        "gender_flags": gender_flags,
        "english_leftovers": english_flags,
        "output_sha256": sha256(output_path),
        "utf8_decodable": True,
    }


def run_once(
    *,
    repo: Path,
    source: Path,
    output_root: Path,
    model: str,
    repetition: int,
    gender_mode: str,
) -> dict[str, Any]:
    run_dir = output_root / slug(model) / f"run-{repetition:02d}-{gender_mode}"
    run_dir.mkdir(parents=True, exist_ok=True)
    run_source = run_dir / "shadow-25-cues.en.srt"
    shutil.copy2(source, run_source)
    review_path = run_dir / "review.csv"
    command = [
        str(repo / ".venv" / "Scripts" / "python.exe"),
        str(repo / "Nyx-AI-Translator.py"),
        "--subtitle",
        str(run_source),
        "--from",
        "en",
        "--to",
        "ar",
        "--provider",
        "openrouter",
        "--model",
        model,
        "--quality",
        "balanced",
        "--batch-mode",
        "scene",
        "--context-memory",
        "none",
        "--parallel",
        "1",
        "--reasoning-effort",
        "none",
        "--arabic-gender-mode",
        gender_mode,
        "--overwrite",
        "--review-csv",
        str(review_path),
    ]
    environment = dict(os.environ)
    environment["PYTHONIOENCODING"] = "utf-8"
    started = time.perf_counter()
    completed = subprocess.run(
        command,
        cwd=repo,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    wall_seconds = time.perf_counter() - started
    (run_dir / "stdout.log").write_text(completed.stdout, encoding="utf-8")
    (run_dir / "stderr.log").write_text(completed.stderr, encoding="utf-8")
    usage_match = USAGE_RE.search(completed.stdout + "\n" + completed.stderr)
    usage = json.loads(usage_match.group(1)) if usage_match else {}
    outputs = sorted(
        path
        for path in run_dir.glob("*.srt")
        if path.resolve() != run_source.resolve()
    )
    result: dict[str, Any] = {
        "model_requested": model,
        "gender_mode": gender_mode,
        "repetition": repetition,
        "exit_code": completed.returncode,
        "wall_seconds": round(wall_seconds, 3),
        "usage": usage,
        "source_sha256": sha256(run_source),
        "command": [
            value if index != 0 else "<nyx-python>"
            for index, value in enumerate(command)
        ],
        "stdout_tail": completed.stdout.splitlines()[-12:],
        "stderr_tail": completed.stderr.splitlines()[-12:],
    }
    if completed.returncode == 0 and len(outputs) == 1:
        result["output"] = str(outputs[0])
        result["analysis"] = analyze(run_source, outputs[0])
    else:
        result["error"] = (
            f"expected one translated SRT, found {len(outputs)}; "
            f"exit code {completed.returncode}"
        )
    (run_dir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return result


def refresh_existing_results(output_root: Path) -> list[dict[str, Any]]:
    refreshed: list[dict[str, Any]] = []
    for result_path in sorted(output_root.rglob("result.json")):
        result = json.loads(result_path.read_text(encoding="utf-8"))
        run_dir = result_path.parent
        stdout = (run_dir / "stdout.log").read_text(encoding="utf-8")
        stderr = (run_dir / "stderr.log").read_text(encoding="utf-8")
        usage_match = USAGE_RE.search(stdout + "\n" + stderr)
        result["usage"] = json.loads(usage_match.group(1)) if usage_match else {}
        source = run_dir / "shadow-25-cues.en.srt"
        outputs = sorted(
            path
            for path in run_dir.glob("*.srt")
            if path.resolve() != source.resolve()
        )
        if result.get("exit_code") == 0 and len(outputs) == 1:
            result["output"] = str(outputs[0])
            result["analysis"] = analyze(source, outputs[0])
            result.pop("error", None)
        result_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        refreshed.append(result)
    return refreshed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--start-repetition", type=int, default=1)
    parser.add_argument("--gender-mode", choices=("off", "targeted"), default="off")
    parser.add_argument("--models", nargs="*", default=list(MODELS))
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    source = args.source.resolve()
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    existing_runs = refresh_existing_results(output_root)
    source_units = parse_units(source)
    if len(source_units) != 25:
        raise SystemExit(f"expected exactly 25 cues, found {len(source_units)}")
    manifest: dict[str, Any] = {
        "source": str(source),
        "source_sha256": sha256(source),
        "source_cue_count": len(source_units),
        "models": list(args.models),
        "gender_mode": args.gender_mode,
        "repetitions": args.repetitions,
        "fixed_settings": {
            "source_language": "en",
            "target_language": "ar",
            "provider": "openrouter",
            "quality": "balanced",
            "batch_mode": "scene",
            "context_memory": "none",
            "parallel": 1,
            "reasoning_effort": "none",
        },
        "runs": existing_runs,
    }
    for repetition in range(
        args.start_repetition,
        args.start_repetition + args.repetitions,
    ):
        for model in args.models:
            print(
                f"[{args.gender_mode}] repetition {repetition}: "
                f"{model}",
                flush=True,
            )
            result = run_once(
                repo=repo,
                source=source,
                output_root=output_root,
                model=model,
                repetition=repetition,
                gender_mode=args.gender_mode,
            )
            manifest["runs"] = [
                run
                for run in manifest["runs"]
                if not (
                    run.get("model_requested") == model
                    and run.get("repetition") == repetition
                    and run.get("gender_mode") == args.gender_mode
                )
            ]
            manifest["runs"].append(result)
            status = "PASS" if result["exit_code"] == 0 and "analysis" in result else "FAIL"
            print(
                f"  {status} in {result['wall_seconds']}s; "
                f"tokens={result.get('usage', {}).get('total_tokens')}",
                flush=True,
            )
            (output_root / f"manifest-{args.gender_mode}.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
    return 0 if all("analysis" in run for run in manifest["runs"]) else 1


if __name__ == "__main__":
    sys.exit(main())
