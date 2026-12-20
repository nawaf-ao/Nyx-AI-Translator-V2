#!/usr/bin/env python3
"""Compare two Arabic subtitle translations with a time-aligned official reference."""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import math
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import nyx_ai_translator.core as core
from nyx_ai_translator.models import ProviderUsage
from nyx_ai_translator.subtitle_encoding import read_subtitle_text
from nyx_ai_translator.subtitles.common import parse_subtitle_text


BIDI_RE = re.compile(r"[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
DIACRITICS_RE = re.compile(r"[\u064b-\u065f\u0670\u0640]")
TAG_RE = re.compile(r"<[^>]+>|\{\\[^}]+\}")
NON_WORD_RE = re.compile(r"[^\w\u0600-\u06ff]+", re.UNICODE)
JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class TimedCue:
    start: float
    end: float
    text: str

    @property
    def midpoint(self) -> float:
        return (self.start + self.end) / 2.0


def timestamp_seconds(value: str) -> float:
    hours, minutes, tail = value.replace(",", ".").split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(tail)


def load_cues(path: Path) -> list[TimedCue]:
    decision = read_subtitle_text(path)
    document = parse_subtitle_text(decision.text, path.suffix.casefold())
    units = {unit.id: unit.text for unit in document.units}
    return [
        TimedCue(
            timestamp_seconds(str(cue["start"])),
            timestamp_seconds(str(cue["end"])),
            units[str(cue["unit_id"])],
        )
        for cue in document.cues
    ]


def normalize_arabic(text: str) -> str:
    text = BIDI_RE.sub("", TAG_RE.sub("", text))
    text = DIACRITICS_RE.sub("", text)
    text = (
        text.replace("أ", "ا")
        .replace("إ", "ا")
        .replace("آ", "ا")
        .replace("ى", "ي")
        .replace("ؤ", "و")
        .replace("ئ", "ي")
    )
    return " ".join(NON_WORD_RE.sub(" ", text).casefold().split())


def token_f1(candidate: str, reference: str) -> float:
    candidate_tokens = collections.Counter(normalize_arabic(candidate).split())
    reference_tokens = collections.Counter(normalize_arabic(reference).split())
    overlap = sum((candidate_tokens & reference_tokens).values())
    if not candidate_tokens or not reference_tokens:
        return 1.0 if candidate_tokens == reference_tokens else 0.0
    precision = overlap / sum(candidate_tokens.values())
    recall = overlap / sum(reference_tokens.values())
    return 2 * precision * recall / (precision + recall) if precision + recall else 0.0


def character_ngram_f1(candidate: str, reference: str, max_order: int = 6) -> float:
    candidate = normalize_arabic(candidate)
    reference = normalize_arabic(reference)
    scores: list[float] = []
    for order in range(1, max_order + 1):
        candidate_ngrams = collections.Counter(
            candidate[index : index + order]
            for index in range(max(0, len(candidate) - order + 1))
        )
        reference_ngrams = collections.Counter(
            reference[index : index + order]
            for index in range(max(0, len(reference) - order + 1))
        )
        overlap = sum((candidate_ngrams & reference_ngrams).values())
        if not candidate_ngrams or not reference_ngrams:
            scores.append(1.0 if candidate_ngrams == reference_ngrams else 0.0)
            continue
        precision = overlap / sum(candidate_ngrams.values())
        recall = overlap / sum(reference_ngrams.values())
        scores.append(
            2 * precision * recall / (precision + recall)
            if precision + recall
            else 0.0
        )
    return sum(scores) / len(scores)


def cue_text(cues: list[TimedCue], start: float, end: float) -> str:
    selected = [
        cue.text
        for cue in cues
        if start <= cue.midpoint < end
    ]
    return "\n".join(selected)


def build_segments(
    english: list[TimedCue],
    official: list[TimedCue],
    variant_a: list[TimedCue],
    variant_b: list[TimedCue],
    seconds: int,
) -> list[dict[str, Any]]:
    duration = max(cue.end for cue in english + official)
    segments: list[dict[str, Any]] = []
    for index in range(math.ceil(duration / seconds)):
        start = index * seconds
        end = (index + 1) * seconds
        source = cue_text(english, start, end)
        if not source:
            continue
        reference = cue_text(official, start, end)
        text_a = cue_text(variant_a, start, end)
        text_b = cue_text(variant_b, start, end)
        segment_id = f"{int(start):05d}-{int(end):05d}"
        segments.append(
            {
                "id": segment_id,
                "start_seconds": start,
                "end_seconds": end,
                "source_english": source,
                "official_arabic": reference,
                "variant_a": text_a,
                "variant_b": text_b,
                "metrics": {
                    "a_character_ngram_f1": character_ngram_f1(text_a, reference),
                    "b_character_ngram_f1": character_ngram_f1(text_b, reference),
                    "a_token_f1": token_f1(text_a, reference),
                    "b_token_f1": token_f1(text_b, reference),
                },
            }
        )
    return segments


def blind_mapping(segment_id: str) -> dict[str, str]:
    swapped = int(hashlib.sha256(segment_id.encode("utf-8")).hexdigest(), 16) % 2
    return {"X": "b", "Y": "a"} if swapped else {"X": "a", "Y": "b"}


def parse_json_content(content: str) -> dict[str, Any]:
    cleaned = JSON_FENCE_RE.sub("", content.strip())
    return json.loads(cleaned)


def judge_batch(
    batch: list[dict[str, Any]],
    cfg: dict[str, Any],
    model: str,
    usage: ProviderUsage,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    blinded: list[dict[str, str]] = []
    mappings: dict[str, dict[str, str]] = {}
    for segment in batch:
        mapping = blind_mapping(segment["id"])
        mappings[segment["id"]] = mapping
        blinded.append(
            {
                "id": segment["id"],
                "english_source": segment["source_english"],
                "professional_arabic_reference": segment["official_arabic"],
                "candidate_X": segment[f"variant_{mapping['X']}"],
                "candidate_Y": segment[f"variant_{mapping['Y']}"],
            }
        )
    system = (
        "You are a professional Arabic audiovisual-localization evaluator. "
        "For each time-aligned segment, compare candidate X and candidate Y "
        "directly with the professional Arabic reference, using the English only "
        "to clarify intended meaning. Do not penalize harmless wording, line-break, "
        "or segmentation differences. Evaluate meaning, omissions/additions, natural "
        "subtitle Arabic, and especially human gender/number agreement. Return only "
        "valid JSON with key 'segments'. Each item must contain: id; overall "
        "('X','Y','tie'); gender ('X','Y','tie','not_applicable'); meaning "
        "('X','Y','tie'); omissions ('X','Y','tie'); and note (maximum 25 words)."
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": json.dumps({"segments": blinded}, ensure_ascii=False),
            },
        ],
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    provider_cfg = cfg["providers"]["openrouter"]
    started = time.perf_counter()
    response = core.json_http(
        provider_cfg["base_url"].rstrip("/") + "/chat/completions",
        payload,
        headers={"Authorization": f"Bearer {provider_cfg['api_key']}"},
    )
    usage.record("openrouter", model, time.perf_counter() - started, response)
    content = response["choices"][0]["message"]["content"]
    parsed = parse_json_content(content)
    rows = parsed.get("segments")
    if not isinstance(rows, list):
        raise ValueError("Judge response does not contain a segments list")
    expected = {segment["id"] for segment in batch}
    actual = {str(row.get("id")) for row in rows if isinstance(row, dict)}
    if actual != expected:
        raise ValueError(
            f"Judge response IDs differ: missing={sorted(expected - actual)}, "
            f"extra={sorted(actual - expected)}"
        )
    unblinded: list[dict[str, Any]] = []
    for row in rows:
        segment_id = str(row["id"])
        mapping = mappings[segment_id]
        converted = {"id": segment_id, "note": str(row.get("note") or "")}
        for category in ("overall", "gender", "meaning", "omissions"):
            choice = str(row.get(category) or "tie").strip()
            blinded_choice = choice.upper()
            converted[category] = (
                mapping[blinded_choice]
                if blinded_choice in {"X", "Y"}
                else choice.casefold()
            )
        unblinded.append(converted)
    return unblinded, response


def aggregate_judgments(rows: list[dict[str, Any]]) -> dict[str, Any]:
    categories: dict[str, Any] = {}
    for category in ("overall", "gender", "meaning", "omissions"):
        counts = collections.Counter(str(row.get(category)) for row in rows)
        categories[category] = dict(sorted(counts.items()))
    return categories


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--english", type=Path, required=True)
    parser.add_argument("--official-arabic", type=Path, required=True)
    parser.add_argument("--variant-a", type=Path, required=True)
    parser.add_argument("--variant-b", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--window-seconds", type=int, default=60)
    parser.add_argument("--judge", action="store_true")
    parser.add_argument("--judge-model", default="openai/gpt-4o")
    parser.add_argument("--judge-batch-size", type=int, default=4)
    args = parser.parse_args()

    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    english = load_cues(args.english.resolve())
    official = load_cues(args.official_arabic.resolve())
    variant_a = load_cues(args.variant_a.resolve())
    variant_b = load_cues(args.variant_b.resolve())
    if len(variant_a) != len(english) or len(variant_b) != len(english):
        raise ValueError(
            "Generated variants must preserve every English cue: "
            f"english={len(english)}, A={len(variant_a)}, B={len(variant_b)}"
        )
    segments = build_segments(
        english,
        official,
        variant_a,
        variant_b,
        args.window_seconds,
    )
    full_reference = "\n".join(cue.text for cue in official)
    full_a = "\n".join(cue.text for cue in variant_a)
    full_b = "\n".join(cue.text for cue in variant_b)
    report: dict[str, Any] = {
        "cue_counts": {
            "english": len(english),
            "official_arabic": len(official),
            "variant_a": len(variant_a),
            "variant_b": len(variant_b),
        },
        "comparison_basis": (
            "Official Arabic and generated tracks are assigned to fixed timeline "
            f"windows by cue midpoint ({args.window_seconds} seconds)."
        ),
        "surface_metrics": {
            "variant_a": {
                "character_ngram_f1": character_ngram_f1(full_a, full_reference),
                "token_f1": token_f1(full_a, full_reference),
            },
            "variant_b": {
                "character_ngram_f1": character_ngram_f1(full_b, full_reference),
                "token_f1": token_f1(full_b, full_reference),
            },
        },
        "segment_count": len(segments),
        "segments": segments,
    }
    if args.judge:
        cfg = core.load_config()
        usage = ProviderUsage()
        excluded_no_reference = [
            segment["id"]
            for segment in segments
            if not normalize_arabic(segment["official_arabic"])
        ]
        automatic_ties = [
            {
                "id": segment["id"],
                "overall": "tie",
                "gender": "tie",
                "meaning": "tie",
                "omissions": "tie",
                "note": "Candidates are identical after normalization.",
            }
            for segment in segments
            if normalize_arabic(segment["official_arabic"])
            and normalize_arabic(segment["variant_a"])
            == normalize_arabic(segment["variant_b"])
        ]
        review_segments = [
            segment
            for segment in segments
            if normalize_arabic(segment["official_arabic"])
            and normalize_arabic(segment["variant_a"])
            != normalize_arabic(segment["variant_b"])
        ]
        judgments: list[dict[str, Any]] = list(automatic_ties)
        raw_dir = output_dir / "judge-raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        for offset in range(0, len(review_segments), args.judge_batch_size):
            batch = review_segments[offset : offset + args.judge_batch_size]
            print(
                f"Judging segments {offset + 1}-"
                f"{offset + len(batch)}/{len(review_segments)}",
                flush=True,
            )
            rows, response = judge_batch(
                batch,
                cfg,
                args.judge_model,
                usage,
            )
            judgments.extend(rows)
            (raw_dir / f"batch-{offset // args.judge_batch_size + 1:03d}.json").write_text(
                json.dumps(response, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            report["judge"] = {
                "model": args.judge_model,
                "blind_labels": True,
                "temperature": 0,
                "excluded_no_reference": excluded_no_reference,
                "automatic_tie_count": len(automatic_ties),
                "provider_judged_count": len(judgments) - len(automatic_ties),
                "usage": usage.as_dict(),
                "aggregate": aggregate_judgments(judgments),
                "segments": judgments,
            }
            (output_dir / "comparison.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
    (output_dir / "comparison.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(
        {
            "surface_metrics": report["surface_metrics"],
            "judge": report.get("judge", {}).get("aggregate"),
            "judge_usage": report.get("judge", {}).get("usage"),
        },
        ensure_ascii=False,
        indent=2,
    ))
    return 0


if __name__ == "__main__":
    sys.exit(main())
