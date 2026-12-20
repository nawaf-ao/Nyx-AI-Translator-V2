"""Web GUI endpoints for series memory, the season term pass and the cast draft (Phase 26).

These expose engine features that were only on the command line (``nyx-translator series``,
``season-terms`` and ``cast-draft``). They call the same engine functions with the same limits:

* Series memory, season terms and the local cast draft read and write files on this computer only.
* The AI cast draft sends one request to OpenRouter, only when the request body carries
  ``"confirm_request": true``; its spending limit is checked against the reported cost, as in the CLI.
* Export never overwrites an existing file. The API key is never returned or logged.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from nyx_ai_translator.storage import publication

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from nyx_ai_translator.projects import series
from nyx_ai_translator.projects.cast import load_cast_file, normalize_sheet, sheet_to_csv
from nyx_ai_translator.projects.cast_draft import draft as draft_cast
from nyx_ai_translator.projects.season_terms import SUBTITLE_SUFFIXES, _plain_lines, collect, group_subtitle_files
from nyx_ai_translator.projects.store import ProjectError

DEFAULT_CAST_MODEL = "openai/gpt-6-luna"
MAX_CAST_USD = 1.0
MAX_SEASON_FILES = 200

Ask = Callable[[list[dict[str, str]]], tuple[Any, dict[str, Any]]]


def _error(exc: Exception, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": str(exc)}, status_code=status)


def _text(payload: dict[str, Any], key: str) -> str:
    return " ".join(str(payload.get(key) or "").split())


def _existing_file(value: Any, suffixes: set[str], what: str) -> Path:
    path = Path(str(value or "").strip())
    if not str(path) or path.suffix.lower() not in suffixes or not path.is_file():
        raise ValueError(f"Choose an existing {what} ({', '.join(sorted(suffixes))}).")
    if path.stat().st_size > 50_000_000:
        raise ValueError(f"The {what} is too large.")
    return path


def _new_file(value: Any, suffixes: set[str]) -> Path:
    path = Path(str(value or "").strip())
    if not str(path) or path.suffix.lower() not in suffixes:
        raise ValueError(f"Choose a file name ending in {' or '.join(sorted(suffixes))}.")
    if path.exists():
        raise ValueError(f"{path.name} already exists. Choose a new file name; Nyx never overwrites it.")
    if not path.parent.is_dir():
        raise ValueError(f"The folder {path.parent} does not exist.")
    return path


def _subtitle_lines(path: Path) -> list[str]:
    return _plain_lines(path)


def _series_summary(show: str, root: Path | None, source: str, target: str) -> dict[str, Any]:
    info = series.load_series(show, root, source=source, target=target)
    folder = Path(info["folder"])
    return {
        "show_name": info["show_name"],
        "exists": (folder / "series.json").exists(),
        "cast": info["cast"]["cast"],
        "glossary": info["glossary"],
        "pair": series._pair(source, target),
        "pairs": sorted(p.stem for p in (folder / "glossaries").glob("*.json")) if folder.exists() else [],
        "unassigned_glossary_terms": len(series._read_json(folder / "glossary.json", {}) or {}),
        "translation_memory": Path(info["memory_path"]).exists(),
    }


def register_series_routes(
    app: FastAPI,
    valid_session: Callable[[Request], bool],
    config_loader: Callable[[], dict[str, Any]],
    *,
    series_root: Path | None = None,
    cast_ask_factory: Callable[[dict[str, Any], str, float], Ask] | None = None,
) -> None:
    def denied(request: Request) -> JSONResponse | None:
        return None if valid_session(request) else JSONResponse({"error": "invalid GUI session"}, status_code=403)

    @app.get("/api/series")
    async def series_list(request: Request):
        if (refusal := denied(request)) is not None:
            return refusal
        try:
            return {"series": series.list_series(series_root)}
        except (OSError, ValueError) as exc:
            return _error(exc)

    @app.get("/api/series/show")
    async def series_show(request: Request, show: str, source: str = "", target: str = ""):
        if (refusal := denied(request)) is not None:
            return refusal
        try:
            return _series_summary(show, series_root, source, target)
        except (OSError, ValueError) as exc:
            return _error(exc)

    @app.post("/api/series/cast")
    async def series_cast(request: Request):
        """Merge a cast into the series: from a JSON/CSV file (``import_path``) or a reviewed ``sheet``."""
        if (refusal := denied(request)) is not None:
            return refusal
        try:
            payload = await request.json()
            show = _text(payload, "show")
            if payload.get("import_path"):
                sheet = load_cast_file(_existing_file(payload["import_path"], {".json", ".csv"}, "cast file"))
            elif "sheet" in payload:
                sheet = normalize_sheet(payload["sheet"])[0]
            else:
                raise ValueError("Send a cast file or a cast list.")
            if payload.get("preview"):
                current = series.load_series(show, series_root)["cast"]["cast"]
                names = {row["name"].casefold() for row in current}
                incoming = sheet["cast"]
                return {"before": len(current), "incoming": len(incoming),
                        "new": sum(row["name"].casefold() not in names for row in incoming),
                        "replaced": sum(row["name"].casefold() in names for row in incoming)}
            merged = series.save_cast(show, sheet, series_root)
            return {"saved": True, "cast": merged["cast"]}
        except (OSError, ValueError, TypeError) as exc:
            return _error(exc)

    @app.post("/api/series/cast/export")
    async def series_cast_export(request: Request):
        if (refusal := denied(request)) is not None:
            return refusal
        try:
            payload = await request.json()
            show = _text(payload, "show")
            out = _new_file(payload.get("path"), {".json", ".csv"})
            cast = series.load_series(show, series_root)["cast"]
            text = sheet_to_csv(cast) if out.suffix.lower() == ".csv" else json.dumps(cast, ensure_ascii=False, indent=1) + "\n"
            publication.publish(text.encode("utf-8"), [out])
            return {"path": str(out), "people": len(cast["cast"])}
        except (OSError, ValueError) as exc:
            return _error(exc)

    @app.post("/api/series/glossary")
    async def series_glossary(request: Request):
        """Add approved terms for one language pair: from a glossary file (``import_path``), from the old
        unassigned glossary (``assign_legacy``) or from a list of reviewed ``terms``. ``preview`` writes nothing."""
        if (refusal := denied(request)) is not None:
            return refusal
        try:
            payload = await request.json()
            show = _text(payload, "show")
            source, target = _text(payload, "source"), _text(payload, "target")
            if not series._pair(source, target):
                raise ValueError("Choose the source and target language for these terms.")
            current = series.load_series(show, series_root, source=source, target=target)["glossary"]
            if payload.get("assign_legacy"):
                from nyx_ai_translator.pipeline.context import load_glossary
                legacy = series.series_dir(show, series_root) / "glossary.json"
                if not legacy.is_file():
                    raise ValueError("This series has no older unassigned terms.")
                terms = {**load_glossary(legacy, source_language=source, target_language=target), **current}  # never replaces terms already approved for this pair
            elif payload.get("import_path"):
                from nyx_ai_translator.pipeline.context import load_glossary
                terms = load_glossary(_existing_file(payload["import_path"], {".json"}, "glossary file"),
                                      source_language=source, target_language=target)
            elif isinstance(payload.get("terms"), dict):
                terms = {str(k).strip(): str(v).strip() for k, v in payload["terms"].items() if str(k).strip() and str(v).strip()}
                if len(terms) > 5000:
                    raise ValueError("At most 5,000 terms at a time.")
            else:
                raise ValueError("Send a glossary file, approved terms, or choose the older terms.")
            after = {**current, **terms}
            if payload.get("preview"):
                return {"before": len(current), "after": len(after),
                        "added": sum(k not in current for k in terms),
                        "changed": sum(k in current and current[k] != v for k, v in terms.items())}
            saved = series.save_glossary(show, terms, series_root, source=source, target=target)
            return {"saved": True, "terms": len(saved)}
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            return _error(exc)

    @app.post("/api/series/glossary/export")
    async def series_glossary_export(request: Request):
        if (refusal := denied(request)) is not None:
            return refusal
        try:
            payload = await request.json()
            show = _text(payload, "show")
            source, target = _text(payload, "source"), _text(payload, "target")
            if not series._pair(source, target):
                raise ValueError("Choose the source and target language to export.")
            out = _new_file(payload.get("path"), {".json"})
            glossary = series.load_series(show, series_root, source=source, target=target)["glossary"]
            publication.publish(json.dumps(glossary, ensure_ascii=False, indent=2).encode("utf-8"), [out])
            return {"path": str(out), "terms": len(glossary)}
        except (OSError, ValueError) as exc:
            return _error(exc)

    @app.post("/api/season-terms")
    async def season_terms(request: Request):
        """Collect recurring names and terms across episodes (local, no request)."""
        if (refusal := denied(request)) is not None:
            return refusal
        try:
            payload = await request.json()
            inputs = payload.get("inputs") or []
            if isinstance(inputs, str):
                inputs = [inputs]
            files: list[Path] = []
            for item in inputs[:MAX_SEASON_FILES]:
                path = Path(str(item).strip())
                if path.is_dir():
                    files += sorted(p for p in path.iterdir() if p.suffix.lower() in SUBTITLE_SUFFIXES)
                elif path.suffix.lower() in SUBTITLE_SUFFIXES and path.is_file():
                    files.append(path)
            files = files[:MAX_SEASON_FILES]
            if not files:
                raise ValueError("Choose a folder or subtitle files (SRT, ASS, SSA or VTT).")
            min_episodes = max(1, min(int(payload.get("min_episodes") or 2), 50))
            groups = group_subtitle_files(files)
            rows = collect(groups, min_episodes=min_episodes, min_single=None)
            known = all(re.search(r"(?i)(?:\bs\d+e\d+|\b\d+x\d+|\be(?:p)?\d+)\b", Path(k).name) for k in groups)
            result: dict[str, Any] = {"episodes": len(groups), "count_unit": "episodes" if known else "subtitle-groups", "terms": rows}
            if payload.get("out"):
                out = _new_file(payload["out"], {".json"})
                draft = {"version": 1, "note": "Draft: nothing is used until target_term is filled and status is "
                                                 "\"approved\".", "entries": rows}
                publication.publish((json.dumps(draft, ensure_ascii=False, indent=1) + "\n").encode("utf-8"), [out])
                result["out"] = str(out)
            return result
        except (OSError, ValueError, TypeError) as exc:
            return _error(exc)

    @app.post("/api/season-terms/export")
    async def export_edited_draft(request: Request):
        if (refusal := denied(request)) is not None:
            return refusal
        try:
            payload = await request.json()
            rows = payload.get("entries")
            if not isinstance(rows, list) or not 1 <= len(rows) <= 300:
                raise ValueError("Choose a draft with 1 to 300 entries.")
            entries = []
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError("Invalid draft row.")
                s, t = row.get("source_term"), row.get("target_term")
                if not isinstance(s, str) or not s.strip() or len(s) > 4096 or not isinstance(t, str) or len(t) > 4096:
                    raise ValueError("Invalid draft term or translation.")
                counts = {k: row.get(k) for k in ("episodes", "occurrences")}
                if not all(type(n) is int and n >= 1 for n in counts.values()):
                    raise ValueError("Invalid draft counts.")
                entries.append({"source_term": s, "target_term": t, "status": "proposed", **counts})
            out = _new_file(payload.get("out"), {".json"})
            publication.publish(json.dumps({"version": 1, "entries": entries}, indent=1, ensure_ascii=False).encode("utf-8"), [out])
            return {"out": str(out), "terms": len(entries)}
        except (ValueError, TypeError, OSError) as exc:
            return _error(exc)

    @app.post("/api/cast-draft")
    async def cast_draft(request: Request):
        """Draft a cast list from one subtitle. Local names only unless ``confirm_request`` is true."""
        if (refusal := denied(request)) is not None:
            return refusal
        try:
            payload = await request.json()
            path = _existing_file(payload.get("input"), {".srt", ".ass", ".ssa", ".vtt"}, "subtitle file")
            local_only = bool(payload.get("local_only", True))
            ask: Ask | None = None
            if not local_only:
                if payload.get("confirm_request") is not True:
                    raise ValueError("Confirm the AI request before Nyx sends subtitle lines to OpenRouter.")
                model = str(payload.get("model") or DEFAULT_CAST_MODEL).strip()
                if not re.fullmatch(r"[\w.:/-]{3,120}", model):
                    raise ValueError("Enter a valid OpenRouter model ID.")
                max_usd = float(payload.get("max_usd") if payload.get("max_usd") is not None else 0.05)
                if not 0 < max_usd <= MAX_CAST_USD:
                    raise ValueError(f"The spending limit must be above $0 and at most ${MAX_CAST_USD:.2f}.")
                factory = cast_ask_factory or _openrouter_ask
                ask = factory(config_loader(), model, max_usd)
            result = draft_cast(_subtitle_lines(path), ask)
            usage = result.pop("usage", {}) or {}
            return {**result, "local_only": local_only, "cost": usage.get("cost")}
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            return _error(exc)


def _openrouter_ask(cfg: dict[str, Any], model: str, max_usd: float) -> Ask:
    from nyx_ai_translator.benchmark.scoring import openrouter_judge

    judge = openrouter_judge(cfg, model, cast_budget=max_usd)

    def ask(messages: list[dict[str, str]]) -> tuple[Any, dict[str, Any]]:
        rows, usage = judge(messages)
        if float(usage.get("cost") or 0) > max_usd:
            raise ProjectError(f"The cast draft cost ${usage.get('cost')}, above your limit of ${max_usd}; it was not used.")
        return rows, usage

    return ask
