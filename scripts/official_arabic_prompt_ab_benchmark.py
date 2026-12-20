#!/usr/bin/env python3
"""Run a controlled full-subtitle A/B test of Arabic gender prompt wording."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import shutil
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import nyx_ai_translator.core as core
import nyx_ai_translator.pipeline.profiles as profiles
from nyx_ai_translator.models import ProviderUsage
from nyx_ai_translator.pipeline.scheduler import chunk_units
from nyx_ai_translator.providers.protocol import translation_prompt
from nyx_ai_translator.subtitle_encoding import read_subtitle_text
from nyx_ai_translator.subtitles.common import parse_subtitle_text


GENERIC_GENDER_RULE = "Preserve gender using surrounding context."
EXPLICIT_FALLBACK_RULE = (
    "Use feminine human agreement only when the source text or unambiguous "
    "surrounding context establishes a female referent; otherwise use masculine "
    "agreement for gender-ambiguous human references, without inheriting feminine "
    "agreement from a nearby unrelated cue."
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def variant_profile(include_explicit_fallback: bool) -> profiles.TargetProfile:
    gender_prefixes = (
        "Use surrounding cues to preserve speaker and addressee gender",
        "Use feminine human agreement only when the source text",
        "Preserve gender using surrounding context.",
    )
    rules = [
        rule
        for rule in profiles.ARABIC_MEDIA_PROFILE.prompt_rules
        if not rule.startswith(gender_prefixes)
    ]
    insertion = min(3, len(rules))
    rules.insert(insertion, GENERIC_GENDER_RULE)
    if include_explicit_fallback:
        rules.insert(insertion + 1, EXPLICIT_FALLBACK_RULE)
    return replace(
        profiles.ARABIC_MEDIA_PROFILE,
        prompt_rules=tuple(rules),
        arabic_gender_mode="off",
    )


def prompt_snapshot(source: Path, profile: profiles.TargetProfile) -> dict[str, Any]:
    decision = read_subtitle_text(source)
    document = parse_subtitle_text(decision.text, source.suffix.casefold())
    chunks = chunk_units(
        document.units,
        max_chars=3500,
        scene_aware=True,
        max_tokens=900,
        hard_gap_seconds=2.0,
    )
    messages = translation_prompt(
        chunks[0],
        "en",
        "ar",
        target_profile=profile,
    )
    return {
        "system": messages[0]["content"],
        "first_user_chunk": messages[1]["content"],
        "chunk_sizes": [len(chunk) for chunk in chunks],
    }


def benchmark_config(model: str) -> dict[str, Any]:
    cfg = copy.deepcopy(core.load_config())
    cfg["_runtime"] = {}
    cfg["general"].update(
        {
            "default_quality": "balanced",
            "input_encoding": "auto",
            "overwrite_existing": True,
            "add_translator_note": False,
            "parallel": 1,
            "request_interval": 0.0,
            "context_memory": "none",
            "target_profile": "auto",
            "arabic_gender_mode": "off",
            "context": "",
            "context_file": "",
            "glossary": "",
            "show_name": "",
            "translation_style": "natural",
            "fallback_providers": [],
            "translation_memory": "",
            "glossary_analysis": "off",
            "bilingual_output": False,
            "reflow_target": False,
            "qa_mode": "normal",
        }
    )
    cfg["providers"]["openrouter"].update(
        {
            "enabled": True,
            "model": model,
        }
    )
    return cfg


def run_variant(
    *,
    source: Path,
    run_dir: Path,
    label: str,
    profile: profiles.TargetProfile,
    model: str,
) -> dict[str, Any]:
    run_dir.mkdir(parents=True, exist_ok=True)
    run_source = run_dir / "official.en.srt"
    shutil.copy2(source, run_source)
    snapshot = prompt_snapshot(run_source, profile)
    (run_dir / "prompt-system.txt").write_text(
        snapshot["system"],
        encoding="utf-8",
    )
    (run_dir / "prompt-first-user-chunk.txt").write_text(
        snapshot["first_user_chunk"],
        encoding="utf-8",
    )
    usage = ProviderUsage()
    trace: dict[str, Any] = {}
    progress_lines: list[str] = []

    original_profile = profiles.ARABIC_MEDIA_PROFILE
    original_registry_profile = profiles.TARGET_PROFILES["arabic-media"]
    profiles.ARABIC_MEDIA_PROFILE = profile
    profiles.TARGET_PROFILES["arabic-media"] = profile
    started = time.perf_counter()
    try:
        output = core.translate_subtitle_file(
            run_source,
            "en",
            "ar",
            "openrouter",
            benchmark_config(model),
            output_base=run_source,
            overwrite=True,
            progress=lambda message: (
                progress_lines.append(message),
                print(f"[{label}] {message}", flush=True),
            )[-1],
            usage=usage,
            trace=trace,
        )
        exit_status = "completed"
        error = None
    except Exception as exc:
        output = None
        exit_status = "failed"
        error = f"{type(exc).__name__}: {exc}"
    finally:
        profiles.ARABIC_MEDIA_PROFILE = original_profile
        profiles.TARGET_PROFILES["arabic-media"] = original_registry_profile

    elapsed = time.perf_counter() - started
    (run_dir / "progress.log").write_text(
        "\n".join(progress_lines) + ("\n" if progress_lines else ""),
        encoding="utf-8",
    )
    (run_dir / "trace.json").write_text(
        json.dumps(trace, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    result = {
        "variant": label,
        "status": exit_status,
        "error": error,
        "model": model,
        "provider": "openrouter",
        "source": str(run_source),
        "source_sha256": sha256(run_source),
        "output": str(output) if output is not None else None,
        "output_sha256": sha256(output) if output is not None else None,
        "elapsed_seconds": round(elapsed, 3),
        "usage": usage.as_dict(),
        "gender_rules": [
            rule
            for rule in profile.prompt_rules
            if rule in {GENERIC_GENDER_RULE, EXPLICIT_FALLBACK_RULE}
        ],
        "prompt_snapshot_chunk_count": len(snapshot["chunk_sizes"]),
        "prompt_snapshot_chunk_sizes": snapshot["chunk_sizes"],
        "scheduler_chunk_count": (
            (trace.get("scheduler") or {}).get("chunk_count")
        ),
    }
    (run_dir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    if error:
        raise RuntimeError(error)
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--model", default=core.RECOMMENDED_OPENROUTER_MODEL)
    parser.add_argument(
        "--variant",
        choices=("a", "b", "both"),
        default="both",
    )
    args = parser.parse_args()

    source = args.source.resolve()
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    variants = {
        "a": (
            "A-context-only",
            output_root / "variant-a-context-only" / "run-01",
            variant_profile(False),
        ),
        "b": (
            "B-explicit-fallback",
            output_root / "variant-b-explicit-fallback" / "run-01",
            variant_profile(True),
        ),
    }
    selected = ("a", "b") if args.variant == "both" else (args.variant,)
    manifest: dict[str, Any] = {
        "source": str(source),
        "source_sha256": sha256(source),
        "model": args.model,
        "fixed_settings": {
            "source_language": "en",
            "target_language": "ar",
            "provider": "openrouter",
            "quality": "balanced",
            "batch_mode": "scene",
            "context_memory": "none",
            "parallel": 1,
            "reasoning_effort": "none",
            "arabic_gender_mode": "off",
        },
        "variants": [],
    }
    manifest_path = output_root / "translation-manifest.json"
    for key in selected:
        label, run_dir, profile = variants[key]
        print(f"Starting {label}", flush=True)
        result = run_variant(
            source=source,
            run_dir=run_dir,
            label=label,
            profile=profile,
            model=args.model,
        )
        manifest["variants"].append(result)
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
