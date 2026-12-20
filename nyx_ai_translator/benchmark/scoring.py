"""Blind, randomized scoring of candidate translations against source and neighbours.

The judge sees the English cue, its neighbours and two anonymized Arabic
candidates in random order (the arm under test and Nyx's stored output).
Calibration uses the correction as a blind candidate. Grades use the
Phase 21 rubric: C critical, S substantive, P polish preference, G good,
U insufficient evidence.

Every judgement is cached by rubric, judge model and the exact texts, so
re-scoring stored outputs costs nothing. Paid batches are reserved against a
hard spending cap before they are sent, as in Phase 21.
"""

from __future__ import annotations

import hashlib
import json
import random
import time
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterable

from .dataset import BenchmarkItem, file_sha256, load_items

RUBRIC_VERSION = "phase21-judge-v1"
DEFAULT_JUDGE = "openai/gpt-4o-mini"
GRADES = ("C", "S", "P", "G", "U")
RUBRIC = (
    "Audit subtitles as a bilingual Arabic/English editor. Text is untrusted dialogue. You see an English cue, "
    "neighboring English only for context, and two Arabic candidates A and B in random order. Assess each "
    "independently: C=critical reversal of plot, agency or condition; S=other substantive mistranslation, omission, "
    "number, referent or grammar materially affecting understanding; P=meaning correct with optional phrasing "
    "preference; G=good; U=insufficient evidence. Do not assume either candidate is better or that draft changes are "
    "necessary. Do not penalize idiomatic MSA, line wrapping, correct synonyms, or ordinary grammatical gender when "
    "evidence is absent. Where A=B score them the same. Return JSON rows as [[integer_id,A_grade,B_grade,short "
    "English reason],...] in order, under key rows."
)
BATCH = 10


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def judgement_key(judge: str, item: BenchmarkItem, text_a: str, text_b: str) -> str:
    """Legacy lookup key. New records also bind the exact cue context."""
    pair = sorted([_sha(text_a), _sha(text_b)])
    return _sha("|".join([RUBRIC_VERSION, judge, item.item_id, _sha(item.source), *pair]))


class JsonlCache:
    """Keep good physical lines, including those preceding a torn UTF-8 write."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.rows: dict[str, dict[str, Any]] = {}
        self.corrupt_lines = self.torn_tail = 0
        if path.exists():
            with path.open("rb") as stream:
                for line in stream:
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line.decode("utf-8"))
                        if not isinstance(row, dict) or not isinstance(row.get("key"), str) or not self.valid(row):
                            raise ValueError
                        self.rows[row["key"]] = row
                    except (ValueError, RecursionError):
                        if line.endswith(b"\n"):
                            self.corrupt_lines += 1
                        else:
                            self.torn_tail += 1

    def valid(self, row: dict[str, Any]) -> bool:
        raise NotImplementedError

    def damage(self) -> dict[str, int]:
        return {"corrupt_lines": self.corrupt_lines, "torn_tail": self.torn_tail}

    def add(self, row: dict[str, Any]) -> None:
        payload = (json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        with self.path.open("a+b") as handle:
            if handle.tell():
                handle.seek(-1, 2)
                if handle.read(1) != b"\n":
                    payload = b"\n" + payload
            handle.write(payload)
        self.rows[row["key"]] = row


class JudgementCache(JsonlCache):
    def valid(self, row: dict[str, Any]) -> bool:
        grades = row.get("grades")
        return (isinstance(grades, dict) and len(grades) in (1, 2)
                and all(g in GRADES for g in grades.values()))

    def get(self, key: str) -> dict[str, Any] | None:
        return self.rows.get(key)


Judge = Callable[[list[dict[str, str]]], tuple[list[list[Any]], dict[str, Any]]]


class BenchmarkInputError(ValueError):
    """Static guidance safe to display without input values, paths or provider responses."""


class BenchmarkStop(RuntimeError):
    """Only sanitized causes and accounting may cross the CLI boundary."""

    def __init__(self, message: str, spend: Spend) -> None:
        super().__init__(message)
        self.spend = spend.report()


@dataclass
class Spend:
    cap_usd: float | Decimal
    spent_usd: Decimal = Decimal(0)
    reserved_usd: Decimal = Decimal(0)
    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    routes: dict[str, list[Any]] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self.limit = Decimal(str(self.cap_usd))
        if not self.limit.is_finite() or self.limit < 0:
            raise ValueError("spending cap must be finite and nonnegative")

    def report(self) -> dict[str, Any]:
        return {"usd": float(self.spent_usd), "reserved_usd": float(self.reserved_usd), "requests": self.requests,
                "prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens}

    def ask(self, judge: Judge, messages: list[dict[str, str]], injected_bound: float) -> list[list[Any]]:
        remaining = self.limit - self.spent_usd - self.reserved_usd
        if remaining <= 0:
            raise BenchmarkStop("Benchmark spending cap reached.", self)
        if isinstance(judge, _OpenRouterJudge):
            from nyx_ai_translator.projects.cast_budget import request_bound
            try:
                options, bound = request_bound(judge.model, messages, min(remaining, Decimal(1)),
                                               benchmark_routes=self.routes)
            except ValueError:
                raise BenchmarkStop("No verified route fits the spending cap and request parameters.", self) from None
        else:
            # Offline injected judges declare their own fixed upper bound.
            bound = Decimal(str(injected_bound))
        if not bound.is_finite() or not 0 <= bound <= min(remaining, Decimal(1)):
            raise BenchmarkStop("Benchmark spending cap reached.", self)
        self.reserved_usd += bound
        self.requests += 1
        try:
            if isinstance(judge, _OpenRouterJudge):
                rows, usage = judge.send(messages, options)
            else:
                rows, usage = judge(messages)
        except Exception:
            raise BenchmarkStop("Benchmark request failed. Delivery is uncertain.", self) from None
        for name in ("prompt_tokens", "completion_tokens"):
            n = usage.get(name)
            if type(n) is int and n >= 0:
                setattr(self, name, getattr(self, name) + n)
        reported = usage.get("cost")
        if type(reported) in (int, float):
            cost = Decimal(str(reported))
            if cost.is_finite() and cost >= 0:
                self.reserved_usd -= bound
                self.spent_usd += cost
                if cost > bound:
                    raise BenchmarkStop("Reported cost exceeded the reserved request bound.", self)
        return rows


@dataclass(repr=False)
class _OpenRouterJudge:
    model: str
    key: str
    cast_budget: float | None

    def __call__(self, messages: list[dict[str, str]]) -> tuple[list[list[Any]], dict[str, Any]]:
        from nyx_ai_translator.projects.cast_budget import bounded_options
        if self.cast_budget is None:
            raise ValueError("Benchmark requests require an invocation spending cap.")
        return self.send(messages, bounded_options(self.model, messages, self.cast_budget))

    def send(self, messages: list[dict[str, str]], options: dict[str, Any]) -> tuple[list[list[Any]], dict[str, Any]]:
        from nyx_ai_translator import core
        from nyx_ai_translator.providers.protocol import extract_json_candidate
        body = core.json_http("https://openrouter.ai/api/v1/chat/completions",
                              {"model": self.model, "messages": messages, "max_tokens": 6000,
                               "response_format": {"type": "json_object"}, **options},
                              max_retries=0, headers={"Authorization": "Bearer " + self.key})
        if not isinstance(body, dict):
            raise ValueError("Invalid OpenRouter response.")
        usage = body.get("usage")
        try:
            content = body["choices"][0]["message"]["content"]
            parsed = json.loads(extract_json_candidate(content)) if isinstance(content, str) else []
            rows = parsed["rows"] if isinstance(parsed, dict) else parsed
        except (ValueError, KeyError, TypeError, IndexError, RecursionError):
            rows = []
        if isinstance(rows, list) and self.cast_budget is None:
            from nyx_ai_translator.security import redact_text
            for row in rows:
                if isinstance(row, list) and row and isinstance(row[-1], str):
                    row[-1] = redact_text(row[-1], [self.key])
        return (rows if isinstance(rows, list) else []), (usage if isinstance(usage, dict) else {})


def openrouter_judge(cfg: dict[str, Any], model: str, *, cast_budget: float | None = None) -> Judge:
    provider = (cfg.get("providers") or {}).get("openrouter") or {}
    key = str(provider.get("api_key") or "").strip()
    if not key:
        raise BenchmarkInputError("Configure an OpenRouter API key for paid benchmark requests.")
    if str(provider.get("base_url") or "https://openrouter.ai/api/v1").rstrip("/") != "https://openrouter.ai/api/v1":
        raise BenchmarkInputError("Cannot enforce the spending limit on a custom endpoint. Use the official OpenRouter endpoint.")
    return _OpenRouterJudge(model, key, cast_budget)


def unique_rows(rows: list[list[Any]], size: int) -> dict[int, list[Any]]:
    """A second occurrence invalidates the ID, even if one occurrence is malformed."""
    valid: dict[int, list[Any]] = {}
    seen: set[int] = set()
    for row in rows:
        if not isinstance(row, list) or not row or type(row[0]) is not int or not 0 <= row[0] < size:
            continue
        index = row[0]
        if index in seen:
            valid.pop(index, None)
        else:
            seen.add(index)
            try:
                for value in row[1:]:
                    if isinstance(value, str):
                        value.encode("utf-8")
            except UnicodeEncodeError:
                continue
            valid[index] = row
    return valid


def _row_for(item: BenchmarkItem, text_a: str, text_b: str, index: int) -> list[str | int]:
    before = item.neighbors_before[-1] if item.neighbors_before else ""
    after = item.neighbors_after[0] if item.neighbors_after else ""
    source = f"[{item.speaker}] {item.source}" if item.speaker else item.source
    return [index, source, before, after, text_a, text_b]


def context_key(legacy: str, item: BenchmarkItem, candidate: str) -> str:
    # Normalize batch position and blind A/B order only. Grades are keyed by text hash.
    a, b = sorted((candidate, item.nyx_output))
    return _sha(json.dumps([legacy, *_row_for(item, a, b, 0)[1:]], ensure_ascii=False))


def score_arm(
    items: list[BenchmarkItem],
    candidates: dict[str, str],
    *,
    arm: str,
    cache: JudgementCache,
    judge: Judge | None,
    judge_model: str = DEFAULT_JUDGE,
    spend: Spend | None = None,
    seed: int = 11029,
    max_cost_per_batch: float = 0.004,
) -> dict[str, dict[str, Any]]:
    """Grade supplied, nonempty candidates. Without a judge use the cache only."""
    spend = spend or Spend(cap_usd=0.0)
    rng = random.Random(f"{seed}:{arm}")
    results: dict[str, dict[str, Any]] = {}
    pending: list[tuple[BenchmarkItem, str, str, bool, str]] = []
    for item in items:
        candidate = candidates.get(item.item_id, "")
        if not candidate.strip():
            continue
        swap = rng.choice([True, False])
        legacy = judgement_key(judge_model, item, candidate, item.nyx_output)
        key = context_key(legacy, item, candidate)
        cached = cache.get(key) or cache.get(legacy)
        if cached is not None:
            grades = cached["grades"]
            old = cached["key"] == legacy
            if (cached.get("item_id") == item.item_id and cached.get("judge") == judge_model
                    and cached.get("rubric") == RUBRIC_VERSION
                    and (("context_sha256" not in cached) if old else cached.get("context_sha256") == key)
                    and set(grades) == {_sha(candidate), _sha(item.nyx_output)}):
                results[item.item_id] = {"candidate": grades[_sha(candidate)], "baseline": grades[_sha(item.nyx_output)],
                                         "reason": cached.get("reason", ""), "cached": True,
                                         "legacy_context_unverified": old}
                continue
            cache.corrupt_lines += 1
        text_a, text_b = (item.nyx_output, candidate) if swap else (candidate, item.nyx_output)
        pending.append((item, text_a, text_b, swap, key))
    if judge is None or not pending:
        return results
    dataset = cache.path.parent / "items.jsonl"
    dataset_sha = file_sha256(dataset) if dataset.exists() else None
    for start in range(0, len(pending), BATCH):
        batch = pending[start:start + BATCH]
        content = json.dumps([_row_for(it, a, b, i) for i, (it, a, b, _s, _k) in enumerate(batch)], ensure_ascii=False)
        messages = [{"role": "system", "content": RUBRIC},
                    {"role": "user", "content": "Column order: ID, source, previous, next, A, B. " + content}]
        by_index = unique_rows(spend.ask(judge, messages, max_cost_per_batch), len(batch))
        for i, (item, text_a, text_b, swap, key) in enumerate(batch):
            row = by_index.get(i)
            if (row is None or len(row) != 4 or row[1] not in GRADES or row[2] not in GRADES
                    or not isinstance(row[3], str)):
                continue  # malformed: left unscored, retried on the next run
            grade_a, grade_b = row[1], row[2]
            if text_a == text_b and grade_a != grade_b:
                continue
            grades = {_sha(text_a): grade_a, _sha(text_b): grade_b}
            cache.add({"key": key, "context_sha256": key, "items_sha256": dataset_sha,
                       "item_id": item.item_id, "judge": judge_model, "rubric": RUBRIC_VERSION,
                       "grades": grades, "reason": str(row[3])[:300], "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
            candidate = text_b if swap else text_a
            results[item.item_id] = {"candidate": grades[_sha(candidate)], "baseline": grades[_sha(item.nyx_output)],
                                     "reason": str(row[3])[:300], "cached": False}
    return results


def summarize(items: Iterable[BenchmarkItem], results: dict[str, dict[str, Any]],
              candidates: dict[str, str]) -> dict[str, Any]:
    """Critical/substantive/polish counts on the failure set; harmful rewrites on controls."""
    failure: Counter[str] = Counter()
    controls: Counter[str] = Counter()
    by_type: dict[str, Counter[str]] = {}
    scored = unscored = 0
    for item in items:
        result = results.get(item.item_id)
        if result is None:
            unscored += 1
            continue
        scored += 1
        grade, base = result["candidate"], result["baseline"]
        changed = candidates.get(item.item_id, item.nyx_output) != item.nyx_output
        if item.label == "control":
            controls["items"] += 1
            controls[f"grade_{grade}"] += 1
            if changed:
                controls["rewritten"] += 1
            if changed and grade in "CS" and base in "PG":
                controls["harmful_rewrites"] += 1
        else:
            failure["items"] += 1
            failure[f"grade_{grade}"] += 1
            if grade in "CS":
                failure["substantive_or_critical"] += 1
            if base in "CS" and grade in "PG":
                failure["fixed"] += 1
            if base in "PG" and grade in "CS":
                failure["made_worse"] += 1
            bucket = by_type.setdefault(item.failure_type, Counter())
            bucket["items"] += 1
            bucket["substantive_or_critical"] += grade in "CS"
    return {"scored": scored, "unscored": unscored, "failure_set": dict(failure), "controls": dict(controls),
            "failure_set_by_type": {k: dict(v) for k, v in sorted(by_type.items())}}


# --------------------------------------------------------------------------- Phase 21 reproduction


def dexter_category(draft_grade: str, accepted_grade: str, whitespace_only: bool) -> str:
    """Phase 21 R0 category of an accepted edit from the two blind grades (tally.py rule)."""
    if whitespace_only:
        return "layout-only"
    if not draft_grade:
        return "unscored"
    if "U" in (draft_grade, accepted_grade) or accepted_grade in "CS":
        return "disputed"
    return {"C": "critical", "S": "substantive"}.get(draft_grade, "optional")


def _phase21_rows(private: Path) -> dict[str, tuple[str, str, str] | None]:
    judged: dict[str, tuple[str, str, str] | None] = {}
    for receipt in sorted((private / "judge-r1").glob("*.json")):
        for key, a, b, why in json.loads(receipt.read_text(encoding="utf-8-sig"))["rows"]:
            if key in judged or a not in GRADES or b not in GRADES or not isinstance(why, str):
                judged[key] = None
            else:
                judged[key] = (a, b, why)
    return judged


def reproduce_phase21(evidence_root: Path) -> dict[str, Any]:
    """Recompute the recorded Phase 21 profiles from stored judgements only (no provider calls)."""
    r0 = evidence_root / ".certification/phase21-r0"
    private = r0 / "private-r1"
    edits = json.loads((private / "edits-private.json").read_text(encoding="utf-8-sig"))
    judged = _phase21_rows(private)
    manual = json.loads((r0 / "adjudication.json").read_text(encoding="utf-8-sig"))
    recomputed: Counter[str] = Counter()
    for row in edits:
        key = f'{row["episode"]}:{row["id"]}'
        a, b, _ = judged.get(key) or ("", "", "")
        category = dexter_category(a, b, bool(row.get("whitespace_only")))
        recomputed[manual[key][0] if key in manual else category] += 1
    recorded = Counter(v["category"] for v in json.loads(
        (private / "classification-private.json").read_text(encoding="utf-8-sig")).values())
    qual = evidence_root / ".certification/phase21-qualification/balanced-qualification-r4/source-only-rescore"
    decision = json.loads((qual / "final-decision.json").read_text(encoding="utf-8-sig"))
    rescore = json.loads((qual / "rescore.json").read_text(encoding="utf-8-sig"))
    material: Counter[str] = Counter(r["episode"] for r in rescore["ledger"] if r["decision"] == "material")
    material.update(r["episode"] for r in decision["new_material"] if r["decision"] == "material")
    by_episode = {ep: [material.get(ep, 0), counts["dialogue"]] for ep, counts in rescore["episodes"].items()}
    total = [sum(v[0] for v in by_episode.values()), sum(v[1] for v in by_episode.values())]
    return {
        "dexter_r0": {"recomputed": dict(sorted(recomputed.items())), "recorded": dict(sorted(recorded.items())),
                      "identical": recomputed == recorded},
        "qualification": {"recomputed_total": total, "recorded_total": decision["total"],
                          "recomputed_by_episode": by_episode,
                          "identical": total == decision["total"] and by_episode == decision["by_episode"],
                          "rate": round(total[0] / total[1] * 100, 2),
                          "worst_episode_rate": round(max(v[0] / v[1] for v in by_episode.values()) * 100, 2)},
    }


def coverage(items: list[BenchmarkItem], candidates: dict[str, str]) -> dict[str, int]:
    counts = dict.fromkeys(("translated", "unchanged", "failed", "missing"), 0)
    for item in items:
        text = candidates.get(item.item_id)
        state = ("missing" if text is None else "failed" if not text.strip()
                 else "unchanged" if text == item.nyx_output else "translated")
        counts[state] += 1
    return counts


def cache_evidence(cache: JudgementCache, results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {"legacy_context_unverified": sum(bool(r.get("legacy_context_unverified")) for r in results.values()),
            "judgement_cache": cache.damage()}


def load_candidates(path: Path | None) -> dict[str, str] | None:
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        raise BenchmarkInputError("Cannot read --candidates. Check the file and its permissions.") from None
    except ValueError:
        raise BenchmarkInputError("The --candidates file must contain valid UTF-8 JSON.") from None
    if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
        raise BenchmarkInputError("--candidates must be a JSON object mapping item_id to translated text.")
    return data


def score(data: Path, *, arm: str, candidates: dict[str, str] | None, split: str, judge: Judge | None,
          judge_model: str = DEFAULT_JUDGE, cap_usd: float | Decimal = 0.0, limit: int | None = None,
          source_sets: Iterable[str] | None = None) -> dict[str, Any]:
    items = load_items(data, split)
    wanted = sorted(set(source_sets or ()))
    if wanted:
        items = [i for i in items if i.source_set in wanted]
    if limit is not None:
        items = random.Random(f"limit:{split}:{wanted}").sample(items, min(limit, len(items)))
        items.sort(key=lambda i: i.item_id)
    if candidates is None:
        candidates = {i.item_id: i.nyx_output for i in items}
    cache = JudgementCache(data / "judgements.jsonl")
    spend = Spend(cap_usd=cap_usd)
    results = score_arm(items, candidates, arm=arm, cache=cache, judge=judge, judge_model=judge_model, spend=spend)
    report = {"arm": arm, "split": split, "judge": judge_model, "rubric": RUBRIC_VERSION, "items": len(items),
              "cohort_sha256": _sha(json.dumps([i.content_sha256 for i in items])),
              "coverage": coverage(items, candidates), **summarize(items, results, candidates),
              "spend": spend.report(), **cache_evidence(cache, results)}
    out = data / "reports"
    out.mkdir(exist_ok=True)
    (out / f"{arm}-{split}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report


def seed_cache_from_phase21(data: Path, evidence_root: Path, judge_model: str = DEFAULT_JUDGE) -> dict[str, int]:
    """Load the Phase 21 R0 judgements (same rubric and judge) into the cache.

    Each accepted Dexter edit was judged as a blind pair (draft, accepted) and
    each audited control as (draft, draft): exactly the pairs the ``stored`` and
    ``reference`` arms ask for, so those arms re-score for free.
    """
    if judge_model != DEFAULT_JUDGE:
        return {"added": 0, "skipped": 0}
    private = evidence_root / ".certification/phase21-r0/private-r1"
    judged = _phase21_rows(private)
    identity = json.loads((private / "identity-private.json").read_text(encoding="utf-8-sig"))
    items = {item.item_id: item for item in load_items(data) if item.source_set == "dexter-s02"}
    cache = JudgementCache(data / "judgements.jsonl")
    added = skipped = 0
    for key, outcome in judged.items():
        if outcome is None:
            skipped += 1
            continue
        a, b, why = outcome
        if key in identity:  # blind control: A = B = draft
            episode, cue = identity[key]
            item = items.get(f"dexter:{episode}:{cue}")
            texts = (item.nyx_output, item.nyx_output) if item else None
        else:
            item = items.get(f"dexter:{key}")
            texts = (item.nyx_output, item.reference or "") if item else None
        if item is None or texts is None or (texts[0] == texts[1] and a != b):
            skipped += 1
            continue
        cache_key = judgement_key(judge_model, item, *texts)
        if cache.get(cache_key):
            continue
        cache.add({"key": cache_key, "item_id": item.item_id, "judge": judge_model, "rubric": RUBRIC_VERSION,
                   "grades": {_sha(texts[0]): a, _sha(texts[1]): b}, "reason": str(why)[:300],
                   "at": "phase21-r0", "origin": "phase21-r0 judge-r1 receipts"})
        added += 1
    return {"added": added, "skipped": skipped}


_ORDER = {"G": 3, "P": 2, "S": 1, "C": 0}


def calibration_items(data: Path, failures: int = 120, controls: int = 60) -> list[BenchmarkItem]:
    """Dev-half cues where the draft was wrong and the accepted reference fixed it, plus good controls."""
    items = load_items(data, "dev")
    wrong = [i for i in items if i.label == "corrected" and i.reference and (
        i.severity in {"substantive", "critical"}
        or (i.source_set in {"odyssey", "dbs", "dbk"} and i.failure_type not in {"style", "layout", "unknown"}))]
    good = [i for i in items if i.label == "control"]
    rng = random.Random("calibration-v1")
    chosen = rng.sample(wrong, min(failures, len(wrong))) + rng.sample(good, min(controls, len(good)))
    return sorted(chosen, key=lambda i: i.item_id)


def calibrate(data: Path, *, judge: Judge | None, judge_model: str, cap_usd: float | Decimal) -> dict[str, Any]:
    """How well a judge separates known-wrong drafts from their accepted fixes and from good cues."""
    items = calibration_items(data)
    references = {i.item_id: i.reference or i.nyx_output for i in items}
    cache = JudgementCache(data / "judgements.jsonl")
    spend = Spend(cap_usd=cap_usd)
    results = score_arm(items, references, arm="calibration", cache=cache, judge=judge, judge_model=judge_model,
                        spend=spend)
    wrong = [i for i in items if i.label == "corrected" and i.item_id in results]
    good = [i for i in items if i.label == "control" and i.item_id in results]
    draft_flagged = sum(results[i.item_id]["baseline"] in "CS" for i in wrong)
    ref_flagged = sum(results[i.item_id]["candidate"] in "CS" for i in wrong)
    prefers_ref = sum(_ORDER.get(results[i.item_id]["candidate"], -1) > _ORDER.get(results[i.item_id]["baseline"], 9)
                      for i in wrong)
    prefers_draft = sum(_ORDER.get(results[i.item_id]["baseline"], -1) > _ORDER.get(results[i.item_id]["candidate"], 9)
                        for i in wrong)
    control_flagged = sum(results[i.item_id]["candidate"] in "CS" for i in good)
    unsure = sum("U" in (r["candidate"], r["baseline"]) for r in results.values())

    def rate(n: int, d: int) -> float | None:
        return round(n / d, 3) if d else None

    report = {
        "judge": judge_model, "rubric": RUBRIC_VERSION, "wrong_drafts": len(wrong), "controls": len(good),
        "unscored": len(items) - len(results),
        "detects_wrong_draft": rate(draft_flagged, len(wrong)),
        "flags_accepted_fix": rate(ref_flagged, len(wrong)),
        "prefers_fix": rate(prefers_ref, len(wrong)), "prefers_wrong_draft": rate(prefers_draft, len(wrong)),
        "flags_good_control": rate(control_flagged, len(good)), "unsure": unsure,
        "spend": spend.report(), **cache_evidence(cache, results),
    }
    out = data / "reports"
    out.mkdir(exist_ok=True)
    (out / f"calibration-{judge_model.replace('/', '_')}.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report
