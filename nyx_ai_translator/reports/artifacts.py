"""JSON, CSV, and HTML batch report generation."""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import sqlite3
from pathlib import Path
from typing import Any, Callable

from nyx_ai_translator.reports.manifest import BatchManifest
from nyx_ai_translator.security import redact_value
from nyx_ai_translator.storage import publication

def batch_report_data(manifest: BatchManifest, run_id: str) -> dict[str, Any]:
    run_row = manifest.connection.execute("SELECT id,created_at,options_json,status,updated_at FROM runs WHERE id=?", (run_id,)).fetchone()
    jobs: list[dict[str, Any]] = []
    for row in manifest.connection.execute("SELECT * FROM jobs WHERE run_id=? ORDER BY input_path", (run_id,)).fetchall():
        job = dict(row)
        trace_row = manifest.connection.execute(
            "SELECT details_json FROM events WHERE job_id=? AND event='pipeline-trace' ORDER BY id DESC LIMIT 1", (row["id"],)
        ).fetchone()
        job["trace"] = json.loads(trace_row["details_json"]) if trace_row else {}
        job["review_rows"] = []
        review = manifest.connection.execute(
            "SELECT path,sha256 FROM artifacts WHERE job_id=? AND kind='review' ORDER BY id DESC LIMIT 1",
            (row["id"],),
        ).fetchone()
        if review and review["sha256"]:
            try:
                path = Path(review["path"])
                version = publication.Destination.capture(path)
                raw = path.read_bytes()
                version.verify(path)
                if hashlib.sha256(raw).hexdigest() == review["sha256"]:
                    job["review_rows"] = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline="")))
            except (OSError, ValueError, csv.Error):
                pass  # Missing, edited or redirected evidence is unavailable.
        jobs.append(job)
    return {"run": dict(run_row) if run_row else {"id": run_id}, "jobs": jobs}

def write_batch_reports(
    manifest: BatchManifest,
    run_id: str,
    html_path: bool | str | Path = True,
    json_path: bool | str | Path = True,
    *, on_error: Callable[[str, Exception], None] | None = None,
) -> dict[str, Path]:
    if not (json_path or html_path):
        return {}
    data = redact_value(batch_report_data(manifest, run_id), manifest.secrets)
    root = manifest.path.parent
    base = root / f"run-{run_id}"
    json_out = Path(json_path) if isinstance(json_path, (str, Path)) and not isinstance(json_path, bool) else base.with_suffix(".report.json")
    csv_out = base.with_suffix(".jobs.csv")
    html_out = Path(html_path) if isinstance(html_path, (str, Path)) and not isinstance(html_path, bool) else base.with_suffix(".review.html")
    paths: dict[str, Path] = {}

    def save(key: str, kind: str, requested: Path, payload: bytes, generated: bool,
             protected: tuple[Path, ...]) -> None:
        try:
            actual = publication.artifact(kind, requested, payload, generated=generated,
                                          protected=(*protected, manifest.path))
            paths[key] = actual
            manifest.add_run_artifact(run_id, kind, actual, hashlib.sha256(payload).hexdigest())
        except (OSError, ValueError, sqlite3.Error) as exc:
            if on_error is None:
                raise
            on_error(kind, exc)

    if json_path:
        save("json", "batch-report", json_out, json.dumps(data, ensure_ascii=False, indent=2).encode(),
             isinstance(json_path, bool), (csv_out, html_out) if html_path else (csv_out,))
    with io.StringIO(newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "input_path", "status", "output_path", "attempts", "error_class", "error_message",
            "provider", "model", "request_count", "retry_count", "prompt_tokens", "completion_tokens",
            "total_tokens", "cost", "estimated_input_tokens", "estimated_output_tokens", "estimated_cost",
            "requested_parallel", "effective_parallel", "context_mode", "request_interval", "chunk_count",
            "adaptive_initial_limit", "adaptive_minimum_limit", "adaptive_final_limit",
            "rate_limit_events", "concurrency_reductions", "concurrency_recoveries", "global_cooldown_seconds",
        ])
        writer.writeheader()
        for job in data["jobs"]:
            trace = job.get("trace") or {}
            routing, usage = trace.get("routing") or {}, trace.get("usage") or {}
            usage = {key: value for key, value in usage.items() if key not in (usage.get("incomplete_metrics") or ())}
            estimate, scheduler = trace.get("estimate") or {}, trace.get("scheduler") or {}
            adaptive = scheduler.get("adaptive_concurrency") or {}
            row = {key: job.get(key, "") for key in writer.fieldnames}
            row.update({
                "provider": routing.get("provider", ""), "model": routing.get("model", ""),
                "request_count": usage.get("request_count", ""), "retry_count": usage.get("retry_count", ""),
                "prompt_tokens": usage.get("prompt_tokens", ""), "completion_tokens": usage.get("completion_tokens", ""),
                "total_tokens": usage.get("total_tokens", ""), "cost": usage.get("cost", ""),
                "estimated_input_tokens": estimate.get("estimated_input_tokens", ""),
                "estimated_output_tokens": estimate.get("estimated_output_tokens", ""), "estimated_cost": estimate.get("estimated_cost", ""),
                "requested_parallel": scheduler.get("requested_parallel", ""), "effective_parallel": scheduler.get("effective_parallel", ""),
                "context_mode": scheduler.get("context_mode", ""), "request_interval": scheduler.get("request_interval", ""),
                "chunk_count": scheduler.get("chunk_count", ""),
                "adaptive_initial_limit": adaptive.get("initial_limit", ""),
                "adaptive_minimum_limit": adaptive.get("minimum_limit", ""),
                "adaptive_final_limit": adaptive.get("final_limit", ""),
                "rate_limit_events": adaptive.get("rate_limit_events", ""),
                "concurrency_reductions": adaptive.get("reductions", ""),
                "concurrency_recoveries": adaptive.get("recoveries", ""),
                "global_cooldown_seconds": adaptive.get("global_cooldown_seconds", ""),
            })
            writer.writerow(row)

        save("csv", "batch-jobs", csv_out, handle.getvalue().encode(), True, (json_out, html_out))
    if not html_path:
        return paths
    sections: list[str] = []
    for job in data["jobs"]:
        trace = job.get("trace") or {}
        selection = (trace.get("selection") or {}).get("explanation", "")
        execution_summary = {
            "routing": trace.get("routing") or {}, "scheduler": trace.get("scheduler") or {},
            "estimate_vs_actual": trace.get("estimate_vs_actual") or {}, "usage": trace.get("usage") or {},
        }
        cue_rows = []
        for cue in job.get("review_rows", []):
            cue_rows.append(
                "<tr><td>" + html.escape(str(cue.get("id", ""))) + "</td><td>" +
                html.escape(str(cue.get("original", ""))) + "</td><td class='translated'>" +
                html.escape(str(cue.get("translated", ""))) + "</td><td>" +
                html.escape(str(cue.get("warnings", ""))) + "</td></tr>"
            )
        sections.append(
            f"<section class='job' data-status='{html.escape(str(job.get('status', '')))}'>"
            f"<h2>{html.escape(str(job.get('input_path', '')))}</h2>"
            f"<p><b>Status:</b> {html.escape(str(job.get('status', '')))} &nbsp; <b>Attempts:</b> {job.get('attempts', 0)}</p>"
            f"<p><b>Output:</b> {html.escape(str(job.get('output_path') or ''))}</p>"
            f"<p><b>Track selection:</b> {html.escape(selection)}</p>"
            f"<details><summary>Routing, scheduler, estimate, usage, and retries</summary><pre>{html.escape(json.dumps(execution_summary, ensure_ascii=False, indent=2))}</pre></details>"
            f"<p class='error'>{html.escape(str(job.get('error_message') or ''))}</p>"
            "<table><thead><tr><th>ID</th><th>Original</th><th>Translated</th><th>Warnings</th></tr></thead><tbody>" +
            "".join(cue_rows) + "</tbody></table></section>"
        )
    statuses = sorted({str(job.get("status", "")) for job in data["jobs"]})
    buttons = "<button onclick=\"filterJobs('all')\">all</button>" + "".join(
        f"<button onclick=\"filterJobs('{html.escape(status)}')\">{html.escape(status)}</button>" for status in statuses
    )
    document = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Nyx run {html.escape(run_id)}</title>
<style>body{{font-family:system-ui;margin:2rem;background:#10131a;color:#edf1f7}}button{{margin:.2rem;padding:.5rem}}section{{background:#171c26;padding:1rem;margin:1rem 0;border-radius:8px}}table{{width:100%;border-collapse:collapse}}th,td{{border:1px solid #394256;padding:.45rem;vertical-align:top}}.translated{{direction:rtl;text-align:right}}.error{{color:#ff9b9b;white-space:pre-wrap}}</style>
<script>function filterJobs(s){{document.querySelectorAll('.job').forEach(j=>j.style.display=(s==='all'||j.dataset.status===s)?'block':'none')}}</script></head>
<body><h1>Nyx-AI-Translator run {html.escape(run_id)}</h1><nav>{buttons}</nav>{''.join(sections)}</body></html>"""
    save("html", "batch-review", html_out, document.encode(), isinstance(html_path, bool),
         (csv_out, json_out) if json_path else (csv_out,))
    return paths
