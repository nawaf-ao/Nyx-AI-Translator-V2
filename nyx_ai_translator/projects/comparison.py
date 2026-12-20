"""Bounded, explicit provider comparison plans and durable observations."""

from __future__ import annotations

import json
import math
import re
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping

from nyx_ai_translator.storage import publication

from nyx_ai_translator.providers.capabilities import provider_capabilities
from nyx_ai_translator.providers.routing import normalize_provider_alias
from nyx_ai_translator.subtitles import parse_subtitle_text
from nyx_ai_translator.subtitle_encoding import read_subtitle_text

from .store import ProjectError, ProjectStore


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _srt_timestamp(value: str, fallback_seconds: float) -> str:
    match = re.match(r"(?:(\d+):)?(\d+):(\d+)(?:[,.](\d+))?", value.strip())
    if match:
        hours = int(match.group(1) or 0)
        minutes = int(match.group(2))
        seconds = int(match.group(3))
        milliseconds = int((match.group(4) or "0").ljust(3, "0")[:3])
    else:
        whole = int(fallback_seconds)
        hours, remainder = divmod(whole, 3600)
        minutes, seconds = divmod(remainder, 60)
        milliseconds = int((fallback_seconds - whole) * 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{milliseconds:03d}"


@dataclass(frozen=True)
class ComparisonPlan:
    comparison_id: str
    source_path: str
    cue_ids: tuple[str, ...]
    routes: tuple[str, ...]
    target_language: str
    estimated_requests: int
    request_estimates: dict[str, int]
    estimated_characters: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "comparison_id": self.comparison_id,
            "source_path": self.source_path,
            "cue_ids": list(self.cue_ids),
            "routes": list(self.routes),
            "target_language": self.target_language,
            "estimated_requests": self.estimated_requests,
            "request_estimates": dict(self.request_estimates),
            "estimated_characters": self.estimated_characters,
        }


class ComparisonManager:
    def __init__(self, store: ProjectStore) -> None:
        self.store = store

    def plan(
        self,
        source_path: Path,
        routes: Iterable[str],
        *,
        target_language: str,
        cue_ids: Iterable[str] | None = None,
        cue_count: int = 10,
        batch_tokens: int = 900,
    ) -> ComparisonPlan:
        source_path = source_path.expanduser().resolve()
        if not source_path.is_file():
            raise ProjectError("comparison source subtitle does not exist")
        document = parse_subtitle_text(
            read_subtitle_text(source_path).text, source_path.suffix.casefold()
        )
        requested = list(cue_ids or [])
        selected = (
            [unit for unit in document.units if unit.id in set(requested)]
            if requested else document.units[:cue_count]
        )
        if not 3 <= len(selected) <= 20:
            raise ProjectError("provider comparison requires between 3 and 20 cues")
        normalized_routes = []
        for route in routes:
            canonical = normalize_provider_alias(str(route))
            if canonical not in normalized_routes:
                normalized_routes.append(canonical)
        if len(normalized_routes) < 2:
            raise ProjectError("provider comparison requires at least two different routes")
        content_tokens = max(1, math.ceil(sum(len(unit.text) for unit in selected) / 4))
        batches = max(1, math.ceil(content_tokens / max(100, batch_tokens)))
        estimates = {}
        for route in normalized_routes:
            capabilities = provider_capabilities(route)
            estimates[route] = batches if capabilities.translation_mode == "llm" else len(selected)
        return ComparisonPlan(
            comparison_id=uuid.uuid4().hex,
            source_path=str(source_path),
            cue_ids=tuple(unit.id for unit in selected),
            routes=tuple(normalized_routes),
            target_language=target_language.strip(),
            estimated_requests=sum(estimates.values()),
            request_estimates=estimates,
            estimated_characters=sum(len(unit.text) for unit in selected),
        )

    def create_sample(self, plan: ComparisonPlan) -> Path:
        source_path = Path(plan.source_path)
        document = parse_subtitle_text(
            read_subtitle_text(source_path).text, source_path.suffix.casefold()
        )
        selected = [unit for unit in document.units if unit.id in set(plan.cue_ids)]
        output_dir = self.store.path / "reports" / "comparisons" / plan.comparison_id
        output_dir.mkdir(parents=True, exist_ok=True)
        sample = output_dir / "comparison-sample.srt"
        blocks = []
        for index, unit in enumerate(selected, 1):
            start = _srt_timestamp(
                str(unit.tags.get("__start__") or ""), float(index - 1) * 2,
            )
            end = _srt_timestamp(
                str(unit.tags.get("__end__") or ""), float(index - 1) * 2 + 1.8,
            )
            blocks.append(f"{index}\n{start} --> {end}\n{unit.original_text}\n")
        return publication.artifact("comparison", sample, "\n".join(blocks).encode("utf-8-sig"))

    def register(self, plan: ComparisonPlan) -> None:
        with closing(sqlite3.connect(self.store.benchmarks_path)) as db:
            db.execute(
                """INSERT INTO comparisons(
                    id,created_at,sample_json,routes_json,estimated_requests,status
                ) VALUES(?,?,?,?,?,'running')""",
                (
                    plan.comparison_id, _now(),
                    json.dumps(plan.as_dict(), ensure_ascii=False),
                    json.dumps(plan.routes, ensure_ascii=False),
                    plan.estimated_requests,
                ),
            )
            for route in plan.routes:
                db.execute(
                    """INSERT INTO comparison_results(
                        comparison_id,route,status
                    ) VALUES(?,?,'pending')""",
                    (plan.comparison_id, route),
                )
            db.commit()

    def attach_job(
        self, comparison_id: str, route: str, job_id: str | None, error: str = ""
    ) -> None:
        with closing(sqlite3.connect(self.store.benchmarks_path)) as db:
            cursor = db.execute(
                """UPDATE comparison_results SET job_id=?,status=?,error=?
                WHERE comparison_id=? AND route=?""",
                (
                    job_id,
                    "queued" if job_id else "failed",
                    error[:2000],
                    comparison_id,
                    normalize_provider_alias(route),
                ),
            )
            if cursor.rowcount != 1:
                raise ProjectError("comparison route was not found")
            db.commit()

    def update_result(
        self,
        comparison_id: str,
        route: str,
        *,
        status: str,
        output_path: str | None,
        elapsed_seconds: float | None,
        requests: int | None,
        tokens: int | None,
        cost: float | None,
        qa: Mapping[str, Any] | None,
        error: str = "",
    ) -> None:
        with closing(sqlite3.connect(self.store.benchmarks_path)) as db:
            db.execute(
                """UPDATE comparison_results SET
                    output_path=?,status=?,elapsed_seconds=?,requests=?,tokens=?,
                    cost=?,qa_json=?,error=?
                WHERE comparison_id=? AND route=?""",
                (
                    output_path, status, elapsed_seconds, requests, tokens, cost,
                    json.dumps(dict(qa or {}), ensure_ascii=False), error[:2000],
                    comparison_id, normalize_provider_alias(route),
                ),
            )
            terminal = db.execute(
                """SELECT COUNT(*) FROM comparison_results
                WHERE comparison_id=? AND status IN ('pending','queued','created',
                'scanning','extracting','ocr','translating','waiting-agent',
                'paused','stopping','validating')""",
                (comparison_id,),
            ).fetchone()[0]
            if terminal == 0:
                db.execute(
                    "UPDATE comparisons SET status='completed' WHERE id=?",
                    (comparison_id,),
                )
            db.commit()

    def rate(self, comparison_id: str, route: str, rating: int) -> None:
        if rating not in {1, 2, 3, 4, 5}:
            raise ProjectError("comparison rating must be from 1 to 5")
        with closing(sqlite3.connect(self.store.benchmarks_path)) as db:
            cursor = db.execute(
                """UPDATE comparison_results SET rating=?
                WHERE comparison_id=? AND route=?""",
                (rating, comparison_id, normalize_provider_alias(route)),
            )
            if cursor.rowcount != 1:
                raise ProjectError("comparison route was not found")
            db.commit()

    def get(self, comparison_id: str | None = None) -> list[dict[str, Any]]:
        with closing(sqlite3.connect(self.store.benchmarks_path)) as db:
            db.row_factory = sqlite3.Row
            if comparison_id:
                comparisons = db.execute(
                    "SELECT * FROM comparisons WHERE id=?", (comparison_id,)
                ).fetchall()
            else:
                comparisons = db.execute(
                    "SELECT * FROM comparisons ORDER BY created_at DESC"
                ).fetchall()
            result = []
            for comparison in comparisons:
                rows = db.execute(
                    """SELECT * FROM comparison_results
                    WHERE comparison_id=? ORDER BY route""",
                    (comparison["id"],),
                ).fetchall()
                result.append({
                    **dict(comparison),
                    "sample": json.loads(comparison["sample_json"]),
                    "routes": json.loads(comparison["routes_json"]),
                    "results": [
                        {**dict(row), "qa": json.loads(row["qa_json"])}
                        for row in rows
                    ],
                })
        return result
