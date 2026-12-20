"""Run benchmark items through real Nyx routes ("arms") for comparison.

Each episode becomes a small SRT built from the chosen cues and their stored
neighbours, in cue order, so context memory sees the same local scene a user's
file would give it. The arm's text for an item is the delivered output of its
own cue. No owner data is used: no translation memory, project, glossary or
approved terms — only the product defaults plus the arm's own settings.
"""

from __future__ import annotations

import json
import random
import re
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .checks import is_target
from .dataset import BenchmarkItem


@dataclass
class EpisodeDoc:
    key: str
    srt: str
    item_index: dict[str, int] = field(default_factory=dict)  # item_id -> 0-based unit position
    cues: int = 0


def _stamp(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


_BREAK = re.compile(r"<ASS_BREAK_\d+>")
_MARKER = re.compile(r"<(?:INLINE_TAG_\d+|NYX_LITERAL_[0-9a-f]{32}_\d+)>")


def plain_text(text: str) -> str:
    """Evidence text with Nyx's stored internal markers turned back into plain subtitle text."""
    return _MARKER.sub("", _BREAK.sub("\n", text)).strip()


def marked_text(text: str) -> str:
    """A plain translated cue in the stored evidence format (line breaks as numbered markers)."""
    lines = [line.strip() for line in text.split("\n")]
    return "".join(line if n == 0 else f"<ASS_BREAK_{n}>{line}" for n, line in enumerate(lines))


def episode_documents(items: Iterable[BenchmarkItem], *, plain: bool = False) -> list[EpisodeDoc]:
    """``plain`` strips stored internal markers (needed when they collide with Nyx's own placeholders)."""
    clean = plain_text if plain else (lambda text: text)
    groups: dict[str, dict[int, str]] = {}
    owners: dict[str, list[tuple[str, int]]] = {}
    for item in items:
        key = f"{item.source_set}/{item.episode}"
        cue = int(item.cue)
        lines = groups.setdefault(key, {})
        for offset, text in enumerate(reversed(item.neighbors_before), 1):
            lines.setdefault(cue - offset, clean(text))
        lines[cue] = clean(item.source)
        for offset, text in enumerate(item.neighbors_after, 1):
            lines.setdefault(cue + offset, clean(text))
        owners.setdefault(key, []).append((item.item_id, cue))
    docs = []
    for key in sorted(groups):
        positions = sorted(groups[key])
        where = {cue: index for index, cue in enumerate(positions)}
        blocks = [f"{n}\n{_stamp(cue * 3.0)} --> {_stamp(cue * 3.0 + 2.5)}\n{groups[key][cue]}"
                  for n, cue in enumerate(positions, 1)]
        docs.append(EpisodeDoc(key, "\n\n".join(blocks) + "\n",
                               {item_id: where[cue] for item_id, cue in owners[key]}, len(positions)))
    return docs


def evaluation_sample(items: list[BenchmarkItem], *, controls: int = 40, others: int = 40,
                      seed: str = "phase23-gate7") -> list[BenchmarkItem]:
    """All address-type target errors, plus a fixed random draw of good cues and other corrections."""
    rng = random.Random(seed)
    target = [i for i in items if is_target(i)]
    good = sorted((i for i in items if i.label == "control"), key=lambda i: i.item_id)
    rest = sorted((i for i in items if i.label != "control" and not is_target(i)
                   and i.severity not in {"optional", "layout-only", "minor"} and i.reference),
                  key=lambda i: i.item_id)
    chosen = target + rng.sample(good, min(controls, len(good))) + rng.sample(rest, min(others, len(rest)))
    return sorted(chosen, key=lambda i: i.item_id)


def arm_config(base: dict[str, Any], *, model: str, quality: str, review_model: str = "") -> dict[str, Any]:
    from nyx_ai_translator import core

    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key=base["providers"]["openrouter"]["api_key"], model=model,
                                          allow_model_fallback=False)
    cfg["general"].update(add_translator_note=False, fallback_providers=[], translation_memory="",
                          default_quality=quality, quality=quality, review_provider="", review_model="",
                          rolling_summary=False, term_proposals=False)
    if review_model:
        cfg["general"].update(review_provider="openrouter", review_model=review_model, reviewer_consent=True)
    return cfg


def _units(text: str) -> list[str]:
    from nyx_ai_translator import core

    return [u.text for u in core.parse_subtitle_text(text, ".srt").units]


def translate_docs(docs: list[EpisodeDoc], cfg: dict[str, Any], work: Path, *, workers: int = 4,
                   progress: Callable[[str], None] | None = None) -> tuple[dict[str, str], dict[str, Any]]:
    """Translate every episode document through ``translate_subtitle_file``; return item texts and usage."""
    from nyx_ai_translator import core
    from nyx_ai_translator.models import ProviderUsage

    work.mkdir(parents=True, exist_ok=True)

    def one(doc: EpisodeDoc) -> tuple[EpisodeDoc, list[str], ProviderUsage]:
        name = doc.key.replace("/", "__")
        source = work / f"{name}.en.srt"
        source.write_text(doc.srt, encoding="utf-8")
        usage = ProviderUsage()
        out = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, output_base=work / name,
                                           overwrite=True, resume=False, usage=usage)
        return doc, _units(out.read_text(encoding="utf-8-sig")), usage

    texts = {key: "" for doc in docs for key in doc.item_index}
    totals: dict[str, Any] = {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "usd": 0.0, "cues": 0,
              "review_cues": 0, "failed_docs": []}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(one, doc) for doc in docs]
        for future, doc in zip(futures, docs):
            try:
                _doc, units, usage = future.result()
            except Exception as exc:  # one bad episode must not void the arm; it is reported
                totals["failed_docs"].append(f"{doc.key}: {type(exc).__name__}: {str(exc)[:160]}")
                continue
            totals["requests"] += usage.request_count
            totals["prompt_tokens"] += usage.prompt_tokens or 0
            totals["completion_tokens"] += usage.completion_tokens or 0
            totals["usd"] += float(usage.cost or 0.0)
            totals["review_cues"] += usage.semantic_review_cue_count or 0
            totals["cues"] += doc.cues
            for item_id, index in doc.item_index.items():
                texts[item_id] = units[index] if index < len(units) else ""
            if progress:
                progress(f"{doc.key}: {doc.cues} cues")
    totals["usd"] = round(totals["usd"], 6)
    return texts, totals


def full_review_docs(docs: list[EpisodeDoc], cfg: dict[str, Any], draft_dir: Path, work: Path, *, model: str,
                     max_requests: int = 40, token_budget: int = 400_000,
                     only_items: bool = False) -> tuple[dict[str, str], dict[str, Any]]:
    """Bilingual review of an existing draft; every proposed edit is accepted.

    ``only_items`` reviews just the scored cues (neighbours are still sent as read-only context),
    which keeps an expensive reviewer inside a benchmark budget.
    """
    from nyx_ai_translator.reports.bilingual import BilingualReview
    from nyx_ai_translator.reports.review_dispatch import (
        dispatch_status, openrouter_sender, reconsider_receipt, review_step,
    )

    work.mkdir(parents=True, exist_ok=True)
    texts = {key: "" for doc in docs for key in doc.item_index}
    totals: dict[str, Any] = {"usd": 0.0, "requests": 0, "proposals": 0, "accepted": 0, "uncertain_kept": 0,
                              "cues": 0, "failed_docs": []}
    for doc in docs:
        name = doc.key.replace("/", "__")
        source = draft_dir / f"{name}.en.srt"
        draft = next((p for p in sorted(draft_dir.glob(f"{name}*.srt")) if p != source), None)
        if draft is None:
            totals["failed_docs"].append(f"{doc.key}: no draft")
            continue
        try:
            review = BilingualReview(work / f"{name}.sqlite", source, draft)
            selected = review.setup_selection("all", source_language="en", target_language="ar")
            if only_items:
                if len(review.rows) != doc.cues:
                    raise ValueError("review rows do not match the episode cues")
                selected = [review.rows[index]["id"] for index in sorted(set(doc.item_index.values()))]

            def finished(state: dict[str, Any]) -> bool:
                if state["review"]["coverage_complete"]:
                    return True
                if not only_items:
                    return False
                with review.connect() as db:
                    checked = {row[0] for row in db.execute("SELECT id FROM nyx_review_outcome")}
                return set(selected or ()) <= checked

            recoveries = 0
            while True:
                out = review_step(review, model=model, max_requests=max_requests, token_budget=token_budget,
                                  sender_factory=lambda: openrouter_sender(cfg), selected_ids=selected)
                if finished(out):
                    break
                last = dispatch_status(review).get("last") or {}
                if (last.get("state") == "blocked" and last.get("note") == "invalid-or-conflicting-receipt"
                        and recoveries < 5):
                    # What a user does in the review table: re-check the received answer locally
                    # (no network); conflicting cues become "uncertain", the rest are kept.
                    reconsider_receipt(review, int(last["id"]))
                    recoveries += 1
                    totals["receipts_reconsidered"] = totals.get("receipts_reconsidered", 0) + 1
                    continue
                if out["state"] != "recorded":
                    break
            status = review.status()
            for proposal in status["proposals"]:
                if proposal["decision"] is None:
                    review.decide(proposal["id"], "accept")
                    totals["accepted"] += 1
            for cue_id in status["uncertain_ids"]:
                review.decide(cue_id, "keep")
                totals["uncertain_kept"] += 1
            totals["proposals"] += len(status["proposals"])
            usage = dispatch_status(review)
            totals["usd"] += float(usage.get("reported_usd") or 0.0)
            totals["requests"] += int(usage.get("requests") or 0)
            totals["tokens"] = totals.get("tokens", 0) + int(usage.get("reported_tokens") or 0)
            totals["unknown_cost_requests"] = totals.get("unknown_cost_requests", 0) + int(
                usage.get("unknown_cost_requests") or 0)
            if only_items:
                edits = {p["id"]: p["replacement"] for p in review.status()["proposals"] if p["decision"] == "accept"}
                saved = review.session.save(edits)
            else:
                saved = review.export()
            units = _units(Path(saved).read_text(encoding="utf-8-sig"))
            totals["cues"] += len(selected or ()) if only_items else doc.cues
            for item_id, index in doc.item_index.items():
                texts[item_id] = units[index] if index < len(units) else ""
        except Exception as exc:
            totals["failed_docs"].append(f"{doc.key}: {type(exc).__name__}: {str(exc)[:160]}")
    totals["usd"] = round(totals["usd"], 6)
    return texts, totals


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
