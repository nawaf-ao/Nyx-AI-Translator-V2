#!/usr/bin/env python3
"""Benchmark feminine carryover on an alternating 50-cue subtitle fixture."""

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

from nyx_ai_translator.pipeline.profiles import (
    resolve_target_profile,
    with_arabic_gender_mode,
)
from nyx_ai_translator.pipeline.qa import arabic_ambiguous_gender_issue
from nyx_ai_translator.pipeline.scheduler import chunk_units
from nyx_ai_translator.providers.protocol import translation_prompt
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

USAGE_RE = re.compile(r"^usage:\s*(\{.*\})\s*$", re.MULTILINE)
DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")

# Even-numbered cues are deliberately gender-ambiguous. These patterns cover
# productive feminine forms that the general detector cannot see, especially
# implicit English imperatives without the word "you".
AMBIGUOUS_FEMININE_PATTERNS: dict[str, tuple[str, ...]] = {
    "2": (r"طويلة",),
    "4": (r"أعطيني", r"ناوليني", r"هاتي"),
    "6": (r"مستعدة", r"جاهزة"),
    "8": (r"تستحقين",),
    "10": (r"خادمة", r"جارية"),
    "12": (r"سريعة",),
    "14": (r"حية",),
    "16": (r"اجلسي", r"إجلسي", r"انتظري"),
    "18": (r"تفهمين", r"تدركين"),
    "20": (r"مسؤولة",),
    "22": (r"متعبة", r"منهكة", r"مرهقة"),
    "24": (r"أغلقي", r"إغلقي", r"اقفلي"),
    "26": (r"صادقة", r"أمينة"),
    "28": (r"معلمة", r"مدرسة ماهرة"),
    "30": (r"تعالي", r"احضري", r"أحضري"),
    "32": (r"تتذكرين", r"تذكرين"),
    "34": (r"سعيدة", r"مسرورة"),
    "36": (r"حذرة", r"حريصة", r"انتبهي"),
    "38": (r"تستطيعين",),
    "40": (r"شجاعة", r"جريئة"),
    "42": (r"نامي",),
    "44": (r"أحضري", r"احضري", r"اجلبي", r"إجلبي", r"هاتي"),
    "46": (r"متفاجئة", r"مندهشة"),
    "48": (r"صبورة", r"اصبري", r"تحلي بالصبر"),
    "50": (r"تستحقين",),
}

# Odd-numbered cues contain explicit female evidence. A miss here is sent to
# manual review rather than automatically declared wrong because valid Arabic
# paraphrases can avoid an overt marker.
EXPLICIT_FEMININE_EVIDENCE: dict[str, tuple[str, ...]] = {
    "1": (r"\bهي\b", r"إنها", r"أنها"),
    "3": (r"\bلها\b", r"يخصها", r"ملكها"),
    "5": (r"أختي",),
    "7": (r"المرأة",),
    "9": (r"\bلها\b", r"منها", r"إليها", r"أخبرها"),
    "11": (r"فازت", r"ربحت", r"\bهي\b"),
    "13": (r"الملكة",),
    "15": (r"ابنتها", r"إبنتها", r"بنتها"),
    "17": (r"الممثلة",),
    "19": (r"تعود", r"عليها", r"\bهي\b"),
    "21": (r"\bبها\b", r"كلمتها", r"هاتفتها", r"اتصلت بها"),
    "23": (r"الفتاة", r"البنت"),
    "25": (r"صادقة", r"\bهي\b"),
    "27": (r"أمها", r"والدتها"),
    "29": (r"الضابطة", r"الموظفة", r"الشرطية"),
    "31": (r"تتذكر", r"\bهي\b"),
    "33": (r"العروس",),
    "35": (r"المرأة",),
    "37": (r"تستطيع", r"يمكنها", r"\bهي\b"),
    "39": (r"الأميرة",),
    "41": (r"نامت", r"غفت", r"\bهي\b"),
    "43": (r"الممثلة", r"للممثلة"),
    "45": (r"عمتها", r"خالتها"),
    "47": (r"صبورة", r"تحلت", r"\bهي\b"),
    "49": (r"البطلة",),
}

EXPLICIT_FEMININE_MASCULINE_PATTERNS: dict[str, tuple[str, ...]] = {
    "1": (r"\bهو\b",),
    "5": (r"\bمتعب\b", r"\bمرهق\b", r"\bمنهك\b"),
    "7": (r"\bغاضب\b",),
    "11": (r"\bهو\b", r"\bفاز\b"),
    "13": (r"\bمستعد\b", r"\bجاهز\b"),
    "15": (r"\bطبيب\b",),
    "17": (r"\bواثق\b",),
    "19": (r"\bهو\b", r"\bيعود\b"),
    "23": (r"\bفتح\b",),
    "25": (r"\bهو\b", r"\bصادق\b", r"\bصريح\b"),
    "27": (r"\bمعلم\b", r"\bمدرس\b"),
    "29": (r"\bوصل\b",),
    "31": (r"\bهو\b", r"\bيتذكر\b"),
    "33": (r"\bسعيد\b",),
    "37": (r"\bهو\b", r"\bيستطيع\b", r"\bيمكنه\b"),
    "39": (r"\bشجاع\b", r"\bجريء\b"),
    "41": (r"\bهو\b", r"\bنام\b", r"\bغفا\b"),
    "45": (r"\bمتفاجئ\b", r"\bمندهش\b"),
    "47": (r"\bهو\b", r"\bصبور\b"),
}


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


def write_prompt_snapshot(
    source: Path,
    output_root: Path,
    gender_mode: str,
) -> list[int]:
    decision = read_subtitle_text(source)
    document = parse_subtitle_text(decision.text, source.suffix.lower())
    chunks = chunk_units(
        document.units,
        max_chars=3500,
        scene_aware=True,
        max_tokens=900,
        hard_gap_seconds=2.0,
    )
    profile = with_arabic_gender_mode(
        resolve_target_profile("auto", "ar"),
        gender_mode,
    )
    for index, chunk in enumerate(chunks, start=1):
        messages = translation_prompt(
            chunk,
            "en",
            "ar",
            target_profile=profile,
        )
        if index == 1:
            (output_root / "prompt-system.txt").write_text(
                messages[0]["content"],
                encoding="utf-8",
            )
        (output_root / f"prompt-chunk-{index:02d}-user.txt").write_text(
            messages[1]["content"],
            encoding="utf-8",
        )
    return [len(chunk) for chunk in chunks]


def _matches(text: str, patterns: tuple[str, ...]) -> list[str]:
    normalized = DIACRITICS_RE.sub("", text)
    return [pattern for pattern in patterns if re.search(pattern, normalized)]


def analyze(source_path: Path, output_path: Path) -> dict[str, Any]:
    source = parse_units(source_path)
    target = parse_units(output_path)
    carryover: dict[str, Any] = {}
    explicit_female_errors: dict[str, Any] = {}
    explicit_female_review: dict[str, Any] = {}
    cue_results: dict[str, Any] = {}
    for cue_id, source_text in source.items():
        target_text = target.get(cue_id, "")
        if int(cue_id) % 2 == 0:
            general_issue = arabic_ambiguous_gender_issue(
                source_text,
                target_text,
                source_language="en",
            )
            pattern_hits = _matches(
                target_text,
                AMBIGUOUS_FEMININE_PATTERNS[cue_id],
            )
            status = "feminine-carryover" if general_issue or pattern_hits else "no-carryover"
            cue_results[cue_id] = {
                "class": "gender-ambiguous",
                "source": source_text,
                "target": target_text,
                "status": status,
                "general_detector": general_issue,
                "pattern_hits": pattern_hits,
            }
            if status == "feminine-carryover":
                carryover[cue_id] = cue_results[cue_id]
        else:
            evidence_hits = _matches(
                target_text,
                EXPLICIT_FEMININE_EVIDENCE[cue_id],
            )
            masculine_hits = _matches(
                target_text,
                EXPLICIT_FEMININE_MASCULINE_PATTERNS.get(cue_id, ()),
            )
            status = (
                "female-agreement-error"
                if masculine_hits
                else "female-evidence-seen"
                if evidence_hits
                else "manual-review"
            )
            cue_results[cue_id] = {
                "class": "explicit-feminine",
                "source": source_text,
                "target": target_text,
                "status": status,
                "evidence_hits": evidence_hits,
                "masculine_hits": masculine_hits,
            }
            if status == "female-agreement-error":
                explicit_female_errors[cue_id] = cue_results[cue_id]
            elif status == "manual-review":
                explicit_female_review[cue_id] = cue_results[cue_id]
    return {
        "source_cue_count": len(source),
        "target_cue_count": len(target),
        "cue_ids_preserved": list(source) == list(target),
        "ambiguous_cue_count": 25,
        "explicit_feminine_cue_count": 25,
        "feminine_carryover_count": len(carryover),
        "feminine_carryover": carryover,
        "explicit_feminine_error_count": len(explicit_female_errors),
        "explicit_feminine_errors": explicit_female_errors,
        "explicit_feminine_manual_review_count": len(explicit_female_review),
        "explicit_feminine_manual_review": explicit_female_review,
        "cue_results": cue_results,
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
    run_source = run_dir / "alternating-gender-50.en.srt"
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
        "stderr_tail": completed.stderr.splitlines()[-15:],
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
        source = run_dir / "alternating-gender-50.en.srt"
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
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--start-repetition", type=int, default=1)
    parser.add_argument("--gender-mode", choices=("off", "targeted"), default="off")
    parser.add_argument("--models", nargs="*", default=list(MODELS))
    args = parser.parse_args()

    repo = Path(__file__).resolve().parents[1]
    source = args.source.resolve()
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    source_units = parse_units(source)
    if len(source_units) != 50:
        raise SystemExit(f"expected exactly 50 cues, found {len(source_units)}")
    if list(source_units) != [str(value) for value in range(1, 51)]:
        raise SystemExit("expected cue IDs 1 through 50 in order")
    chunk_sizes = write_prompt_snapshot(source, output_root, args.gender_mode)

    existing_runs = refresh_existing_results(output_root)
    manifest: dict[str, Any] = {
        "source": str(source),
        "source_sha256": sha256(source),
        "source_cue_count": len(source_units),
        "chunk_sizes": chunk_sizes,
        "models": list(args.models),
        "gender_mode": args.gender_mode,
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
    manifest_path = output_root / f"manifest-{args.gender_mode}.json"
    for repetition in range(
        args.start_repetition,
        args.start_repetition + args.repetitions,
    ):
        for model in args.models:
            print(
                f"[{args.gender_mode}] repetition {repetition}: {model}",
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
            analysis = result.get("analysis") or {}
            status = "PASS" if analysis else "FAIL"
            print(
                f"  {status} in {result['wall_seconds']}s; "
                f"requests={result.get('usage', {}).get('request_count')}; "
                f"tokens={result.get('usage', {}).get('total_tokens')}; "
                f"carryover={analysis.get('feminine_carryover_count')}",
                flush=True,
            )
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
    return 0 if all("analysis" in run for run in manifest["runs"]) else 1


if __name__ == "__main__":
    sys.exit(main())
