"""Secure localhost-only SubNyx GUI application shell."""

from __future__ import annotations

import asyncio
import copy
import json
import os
import platform
import re
import secrets
import sqlite3
import subprocess
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

try:
    from fastapi import Depends, FastAPI, Request
    from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
    from fastapi.staticfiles import StaticFiles
except ImportError as exc:  # pragma: no cover - exercised by launcher guidance
    raise RuntimeError("SubNyx GUI dependencies are missing; install nyx-ai-translator[gui]") from exc

from nyx_ai_translator import core
from nyx_ai_translator.models import add_observation, reported_metric
from nyx_ai_translator import credentials as credential_store
from nyx_ai_translator import data_lifecycle
from nyx_ai_translator.gui.contracts import CLI_GUI_PARITY, GUI_SCHEMA_VERSION, PARITY_GROUPS, GuiJobSpec, estimate_input_mode
from nyx_ai_translator.gui.exposure import public_feature_exposures
from nyx_ai_translator.gui.jobs import DEFAULT_HISTORY_PAGE_SIZE, MAX_HISTORY_PAGE_SIZE, GuiJobService
from nyx_ai_translator.gui.native_picker import NativePicker, PickerResult
from nyx_ai_translator.gui.providers import public_routes, route_for_slug
from nyx_ai_translator.gui.settings import GuiDefaults
from nyx_ai_translator.providers import discovery as provider_discovery
from nyx_ai_translator.providers.self_test import run_provider_transaction
from nyx_ai_translator.providers import http as provider_http
from nyx_ai_translator.pipeline.batch_plan import estimate_paths
from nyx_ai_translator.pipeline.quality import QUALITY_MODES, quality_controls, quality_settings
from nyx_ai_translator.ocr.config import OcrSettings
from nyx_ai_translator.playback import PlaybackRegistry
from nyx_ai_translator.playback.streaming import media_file_response
from nyx_ai_translator.playback.tracks import RevisionConflict
from nyx_ai_translator.security import collect_secret_values, redact_text
from nyx_ai_translator.reports.review_server import ReviewSession
from nyx_ai_translator.projects import (
    ProjectDefaults,
    ProjectError,
    ProjectStore,
    TerminologyManager,
    ConsistencyAuditor,
    ComparisonManager,
    ComparisonPlan,
)
from nyx_ai_translator.diagnostics import (
    DEFAULT_BACKUP_COUNT,
    DEFAULT_MAX_BYTES,
    configuration_error as diagnostics_configuration_error,
    configured_paths as configured_diagnostic_paths,
    default_log_directory,
    diagnostic_paths,
    export_support_bundle,
    support_bundle_preview,
)
from nyx_ai_translator.subtitle_encoding import SubtitleEncodingUncertain, read_subtitle_text


MAX_API_BODY_BYTES = 1_048_576
SESSION_COOKIE = "nyx_gui_session"
STATIC_DIR = Path(__file__).with_name("static")


def _open_local_folder(path: Path) -> None:
    """Open one fixed local diagnostics directory without accepting a command."""
    resolved = path.expanduser().resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    system = platform.system().casefold()
    if system == "windows":
        startfile = getattr(os, "startfile")
        startfile(str(resolved))
    elif system == "darwin":
        subprocess.Popen(  # noqa: S603
            ["open", str(resolved)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        subprocess.Popen(  # noqa: S603
            ["xdg-open", str(resolved)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )




def _checked_switches(payload: Any, *names: str) -> dict[str, Any]:
    """Check every supplied switch before path work, configuration or vault mutation."""
    if not isinstance(payload, dict):
        raise ValueError("Expected a JSON object")
    for name in names:
        if name in payload and type(payload[name]) is not bool:
            raise ValueError(f"{name} must be a boolean")
    return payload


def _required_path(value: Any, message: str) -> Path:
    # Path("") represents the working directory. Validate before constructing it.
    if not isinstance(value, str) or not value.strip() or re.search(r"[\x00\ud800-\udfff]", value):
        raise ValueError(message)
    return Path(value)


def _history_integer(request: Request, name: str, default: int) -> int:
    # Retain the query parser's last-value semantics, but reject any malformed occurrence.
    result = default
    for value in request.query_params.getlist(name):
        if not re.fullmatch(r"[+-]?[0-9]+", value.strip()):
            raise ValueError
        result = int(value)
    return result


def _estimate_units(paths: list[Path], *, target_count: int, cfg=None, target_language="ar",
                    source_language="auto", requested_parallel=1, glossary_path=None, **options):
    """Compatibility entry point for callers with one repeated language."""
    options.update(input_path=str(paths[0]), target_languages=[target_language], source_language=source_language,
                   parallel=requested_parallel, glossary=glossary_path)
    spec, configured = _preview_config(options, cfg or core.default_config())
    return estimate_paths(paths, configured, spec.provider, spec.source_language,
                          spec.target_languages * target_count, input_encoding=spec.input_encoding, aggregate=True,
                          input_price=options.get("price_input_per_million"), output_price=options.get("price_output_per_million"))


def _preview_config(payload, cfg):
    """Use the job's project and setting rules without granting consent or submitting a job."""
    from dataclasses import fields

    options = {f.name: payload[f.name] for f in fields(GuiJobSpec) if f.name in payload}
    if options.get("project_path"):
        options = ProjectStore.open(Path(options["project_path"]), preview=True).bind_job_payload(options)
    if options.get("input_mode") == "media":
        options["input_mode"] = "video"
    options["context_token_budget"] = min(20000, max(100, int(options.get("context_token_budget") or 800)))
    options["scene_gap_seconds"] = min(30.0, max(0.1, float(options.get("scene_gap_seconds") or 2)))
    options["parallel"] = max(1, int(options.get("parallel") or 1))
    reviewer = {key: options.pop(key, "") for key in ("review_provider", "review_model")}
    for key in ("price_input_per_million", "price_output_per_million"):
        options.pop(key, None)
    spec = GuiJobSpec.from_request(options)
    configured = GuiJobService._configured_copy(spec, cfg)
    configured["general"].update(reviewer)
    configured["ocr"]["allow_download"] = payload.get("ocr_allow_download", spec.ocr.allow_download)
    return spec, configured


def _host_name(value: str) -> str:
    candidate = value.strip()
    if candidate.startswith("["):
        return candidate.split("]", 1)[0].lstrip("[").casefold()
    return candidate.split(":", 1)[0].casefold()


def _safe_origin(value: str | None) -> bool:
    if not value:
        return True
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and (parsed.hostname or "").casefold() in {
        "127.0.0.1", "localhost", "::1",
    }


def _masked_provider_data(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    result = []
    for name, provider in (cfg.get("providers") or {}).items():
        result.append({
            "name": name,
            "status": core.provider_setup_status(name, cfg),
            "enabled": bool(provider.get("enabled", True)),
            "model": provider.get("model") or None,
            "has_api_key": bool(provider.get("api_key")),
        })
    return result


@dataclass
class GuiRuntime:
    session_token: str
    picker: Any
    config_loader: Callable[[], dict[str, Any]]
    config_saver: Callable[[dict[str, Any]], None]
    jobs: GuiJobService
    playbacks: PlaybackRegistry
    folder_opener: Callable[[Path], None] = _open_local_folder
    reviews: dict[str, ReviewSession] = field(default_factory=dict)


def create_app(
    *, session_token: str | None = None, picker: Any | None = None,
    config_loader: Callable[[], dict[str, Any]] = core.load_config,
    config_saver: Callable[[dict[str, Any]], None] = core.save_config,
    translator: Callable[..., Path] = core.translate_input_file,
    folder_translator: Callable[..., list[Any]] = core.translate_folder,
    job_db_path: Path | None = None,
    folder_opener: Callable[[Path], None] = _open_local_folder,
    series_root: Path | None = None,
    cast_ask_factory: Callable[..., Any] | None = None,
    tools_options: dict[str, Any] | None = None,
) -> FastAPI:
    terminology_previews: dict[str, tuple[str, dict[str, Any]]] = {}
    comparison_plans: dict[str, tuple[str, ComparisonPlan, int]] = {}
    runtime = GuiRuntime(
        session_token=session_token or secrets.token_urlsafe(32),
        picker=picker or NativePicker(),
        config_loader=config_loader,
        config_saver=config_saver,
        jobs=GuiJobService(
            config_loader,
            translator,
            db_path=job_db_path,
            folder_translator=folder_translator,
        ),
        playbacks=PlaybackRegistry(),
        folder_opener=folder_opener,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        await asyncio.to_thread(runtime.playbacks.shutdown)
        runtime.jobs.shutdown()

    app = FastAPI(
        title=core.DISPLAY_NAME, version=core.VERSION,
        docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan,
    )
    app.state.nyx_runtime = runtime
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    def project_summary(store: ProjectStore) -> dict[str, Any]:
        manifest = store.load()
        return {
            **manifest.as_dict(),
            "path": str(store.path),
            "glossary_path": str(store.glossary_path),
            "translation_memory_path": str(store.memory_path),
            "history": store.jobs(),
            "doctor": store.doctor(),
        }

    def remember_project(path: Path) -> None:
        cfg = copy.deepcopy(runtime.config_loader())
        projects = cfg.setdefault("projects", {})
        recent = [
            str(Path(item).expanduser().resolve())
            for item in projects.get("recent", [])
            if str(item).strip()
        ]
        canonical = str(path.resolve())
        projects["recent"] = [canonical, *[item for item in recent if item != canonical]][:12]
        runtime.config_saver(cfg)

    @app.middleware("http")
    async def local_security(request: Request, call_next):
        host = _host_name(request.headers.get("host", ""))
        if host not in {"127.0.0.1", "localhost", "::1", "testserver"}:
            return JSONResponse({"error": "invalid host"}, status_code=403)
        if not _safe_origin(request.headers.get("origin")):
            return JSONResponse({"error": "invalid origin"}, status_code=403)
        length = request.headers.get("content-length")
        if length:
            try:
                if int(length) > MAX_API_BODY_BYTES:
                    return JSONResponse({"error": "request body too large"}, status_code=413)
            except ValueError:
                return JSONResponse({"error": "invalid content length"}, status_code=400)
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            body = await request.body()
            if len(body) > MAX_API_BODY_BYTES:
                return JSONResponse({"error": "request body too large"}, status_code=413)
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            if request.cookies.get(SESSION_COOKIE) != runtime.session_token:
                return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        script_policy = "script-src 'self' 'wasm-unsafe-eval'"
        if request.url.path.endswith("/static/vendor/jassub/jassub-worker.js"):
            # Pinned JASSUB 1.8.8 uses Emscripten embind's new Function inside
            # its isolated worker. The main GUI never receives this allowance.
            script_policy += " 'unsafe-eval'"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self'; "
            f"{script_policy}; worker-src 'self'; "
            "connect-src 'self'; media-src 'self'; frame-ancestors 'none'; base-uri 'none'"
        )
        return response

    def page_with_session(path: Path) -> FileResponse:
        response = FileResponse(path, media_type="text/html")
        response.set_cookie(
            SESSION_COOKIE, runtime.session_token, httponly=True,
            samesite="strict", secure=False, path="/",
        )
        return response

    @app.get("/", response_class=HTMLResponse)
    async def index():
        return page_with_session(STATIC_DIR / "index.html")

    @app.get("/api/bootstrap")
    async def bootstrap():
        cfg = runtime.config_loader()
        requirements = core.check_requirements()
        return {
            "schema_version": GUI_SCHEMA_VERSION,
            "app": core.APP_NAME,
            "version": core.VERSION,
            "local_only": True,
            "legacy_credit": core.has_legacy_credit(cfg),
            "settings_warning_keys": (cfg.get("_runtime") or {}).get("settings_warning_keys", []),
            "providers": _masked_provider_data(cfg),
            "provider_routes": public_routes(cfg),
            "quality_defaults": {key: quality_controls(key) for key in QUALITY_MODES},
            "requirements": {
                "python_ok": requirements["python_ok"],
                "ffmpeg": bool(requirements["tools"].get("ffmpeg")),
                "ffprobe": bool(requirements["tools"].get("ffprobe")),
                "mkvextract": bool(requirements["tools"].get("mkvextract")),
                "tesseract": bool(requirements["tools"].get("tesseract")),
                "tesseract_english_model": bool(requirements["tools"].get("tesseract_english_model")),
            },
            "parity": {
                "cli_feature_count": len(CLI_GUI_PARITY),
                "panels": [{"name": name, "count": len(options)} for name, options in PARITY_GROUPS.items()],
            },
        }

    def safe_provider_error(exc: BaseException, cfg: dict[str, Any]) -> str:
        return redact_text(str(exc).strip() or exc.__class__.__name__, collect_secret_values(cfg))[:2000]

    @app.get("/api/providers")
    async def provider_routes(request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        return {"routes": public_routes(runtime.config_loader()), "version": core.VERSION,
                "platform": platform.system()}

    @app.get("/api/projects")
    async def list_projects(request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        cfg = runtime.config_loader()
        projects = []
        for raw in (cfg.get("projects") or {}).get("recent", []):
            try:
                projects.append(project_summary(ProjectStore.open(Path(str(raw)))))
            except (OSError, ProjectError) as exc:
                projects.append({
                    "path": str(raw), "status": "unavailable",
                    "error": str(exc),
                })
        return {"projects": projects}

    @app.post("/api/projects")
    async def create_project(request: Request):
        try:
            payload = _checked_switches(await request.json())
            parent = _required_path(payload.get("parent_path"), "Choose where the .nyx-project folder will live")
            options = payload.get("defaults")
            if options is None:
                options = {}
            if not isinstance(options, dict):
                raise ValueError("project defaults must be an object")
            preset = quality_settings(str(options.get("quality", "balanced")))
            defaults = ProjectDefaults.from_mapping({
                "qa_mode": preset.qa_mode, "context_memory": preset.context_memory, **options,
            })
            store = ProjectStore.create(
                parent,
                str(payload.get("name") or ""),
                kind=str(payload.get("kind") or "series"),
                season=str(payload.get("season") or ""),
                defaults=defaults,
                notes=str(payload.get("notes") or ""),
            )
            remember_project(store.path)
            return project_summary(store)
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/projects/open")
    async def open_project(request: Request):
        try:
            payload = await request.json()
            store = ProjectStore.open(Path(str(payload.get("path") or "")))
            remember_project(store.path)
            return project_summary(store)
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/api/projects/inspect")
    async def inspect_project(path: str, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            return project_summary(ProjectStore.open(Path(path)))
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/projects/update")
    async def update_project(request: Request):
        try:
            payload = await request.json()
            store = ProjectStore.open(Path(str(payload.pop("path", ""))))
            manifest = store.update(payload)
            return {**project_summary(store), "updated_at": manifest.updated_at}
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/projects/lifecycle")
    async def project_lifecycle(request: Request):
        try:
            payload = _checked_switches(await request.json())
            action = str(payload.get("action") or "")
            if action == "relocate":
                parent = _required_path(payload.get("parent_path"), "Choose where the .nyx-project folder will live")
            store = ProjectStore.open(Path(str(payload.get("path") or "")))
            if action == "archive":
                store.archive(True)
            elif action == "restore":
                store.archive(False)
            elif action == "delete":
                store.mark_deleted()
            elif action == "duplicate":
                store = store.duplicate(
                    Path(str(payload.get("parent_path") or store.path.parent)),
                    str(payload.get("name") or f"{store.load().name} Copy"),
                )
                remember_project(store.path)
            elif action == "relocate":
                store = store.relocate(parent)
                remember_project(store.path)
            else:
                raise ValueError("unsupported project lifecycle action")
            return project_summary(store)
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/api/projects/doctor")
    async def project_doctor(path: str, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            return ProjectStore.open(Path(path)).doctor()
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/projects/doctor/export")
    async def export_project_doctor(request: Request):
        try:
            payload = await request.json()
            path = ProjectStore.open(
                Path(str(payload.get("project_path") or ""))
            ).export_diagnostics(Path(str(payload.get("export_path") or "")))
            return {"path": str(path)}
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/api/projects/terminology")
    async def project_terminology(
        request: Request, path: str, kind: str = "glossary", q: str = "",
        status: str | None = None,
    ):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            manager = TerminologyManager(ProjectStore.open(Path(path), preview=True))
            if kind == "glossary":
                errors: list[int] = []
                rows = [entry.as_dict() for entry in manager.glossary_entries(query=q, status=status, errors=errors)]
                if errors:
                    return {"kind": kind, "rows": rows, "invalid_rows": errors}
            elif kind == "memory":
                rows = manager.memory_entries(query=q, status=status)
            else:
                raise ValueError("terminology kind must be glossary or memory")
            return {"kind": kind, "rows": rows}
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/projects/terminology")
    async def edit_project_terminology(request: Request):
        try:
            payload = await request.json()
            manager = TerminologyManager(
                ProjectStore.open(Path(str(payload.get("path") or "")))
            )
            kind = str(payload.get("kind") or "glossary")
            action = str(payload.get("action") or "upsert")
            value = dict(payload.get("entry") or {})
            if kind == "glossary":
                if action == "upsert":
                    result: Any = manager.upsert_glossary(value).as_dict()
                elif action == "status":
                    result = manager.set_glossary_status(
                        str(payload.get("id") or ""), str(payload.get("status") or "")
                    ).as_dict()
                elif action == "delete":
                    manager.delete_glossary(str(payload.get("id") or ""))
                    result = {"deleted": True}
                elif action == "merge":
                    result = manager.merge_glossary(
                        str(payload.get("keep_id") or ""),
                        [str(item) for item in payload.get("remove_ids") or []],
                    ).as_dict()
                else:
                    raise ValueError("unsupported glossary action")
            elif kind == "memory":
                if action == "upsert":
                    result = manager.upsert_memory(value)
                elif action == "status":
                    result = manager.set_memory_status(
                        int(payload["id"]), str(payload.get("status") or "")
                    )
                elif action == "delete":
                    manager.delete_memory(int(payload["id"]))
                    result = {"deleted": True}
                else:
                    raise ValueError("unsupported memory action")
            else:
                raise ValueError("terminology kind must be glossary or memory")
            return {"result": result}
        except (KeyError, OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/projects/terminology/import-preview")
    async def preview_project_terminology(request: Request):
        try:
            payload = await request.json()
            store = ProjectStore.open(Path(str(payload.get("project_path") or "")), preview=True)
            preview = TerminologyManager(store).preview_import(
                Path(str(payload.get("import_path") or "")),
                str(payload.get("kind") or "glossary"),
            )
            token = ""
            if preview["ready"]:
                token = secrets.token_urlsafe(18)
                # A cancelled dialog leaves an unused snapshot. Keep a bounded
                # number so simultaneous tabs can still confirm their own imports.
                if len(terminology_previews) >= 8:
                    terminology_previews.pop(next(iter(terminology_previews)))
                terminology_previews[token] = (str(store.path), preview)
            return {
                "token": token, "kind": preview["kind"], "format": preview["format"],
                "row_count": len(preview["rows"]), "errors": preview["errors"],
                "sample": preview["rows"][:20], "ready": preview["ready"],
                "project_name": preview["project_name"], "language_pairs": preview["language_pairs"],
                "other_pairs": preview["other_pairs"],
            }
        except (OSError, TypeError, ValueError, sqlite3.Error) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/projects/cast")
    async def project_cast(request: Request):
        from nyx_ai_translator.projects.cast import read_sheet, review_sheet
        try:
            payload = await request.json()
            preview = "cast_import_path" in payload or ("sheet" in payload and payload.get("approval") is None)
            store = ProjectStore.open(Path(str(payload.get("project_path") or "")), preview=preview)
            if "cast_import_path" in payload:
                file = Path(str(payload["cast_import_path"]))
                if file.suffix.lower() != ".json" or not file.is_file() or file.stat().st_size > 1_000_000:
                    raise ValueError("Choose a cast JSON file of at most 1 MB.")
                return review_sheet(store, json.loads(file.read_text(encoding="utf-8-sig")))
            if "sheet" not in payload:
                return {"sheet": read_sheet(store)}
            return review_sheet(store, payload["sheet"], payload.get("approval"))
        except (ValueError, TypeError, OSError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/projects/terminology/import-apply")
    async def apply_project_terminology(request: Request):
        try:
            payload = await request.json()
            token = str(payload.get("token") or "")
            if token not in terminology_previews:
                raise ValueError("terminology import preview expired or was not found")
            path, preview = terminology_previews.pop(token)
            store = ProjectStore.open(Path(path))
            with store.edit_lock():
                project = store.load()
                if (str(store.path) != path or project.project_id != preview["project_id"]
                        or project.name != preview["project_name"]
                        or project.defaults.source_language != preview["source_language"]
                        or project.defaults.target_languages != preview["target_languages"]):
                    raise ProjectError("The project changed. Preview the import again.")
                # Only the staged rows can be applied, even if the file changed.
                return TerminologyManager(store).apply_import(preview, str(payload.get("conflict") or "skip"))
        except (OSError, TypeError, ValueError, sqlite3.Error) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/projects/terminology/export")
    async def export_project_terminology(request: Request):
        try:
            payload = await request.json()
            path = TerminologyManager(
                ProjectStore.open(Path(str(payload.get("project_path") or "")))
            ).export(
                Path(str(payload.get("export_path") or "")),
                str(payload.get("kind") or "glossary"),
            )
            return {"path": str(path)}
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/projects/consistency/audit")
    async def audit_project_consistency(request: Request):
        try:
            payload = await request.json()
            auditor = ConsistencyAuditor(
                ProjectStore.open(Path(str(payload.get("project_path") or "")))
            )
            pairs = [
                (
                    Path(str(item.get("source_path") or "")),
                    Path(str(item.get("output_path") or "")),
                )
                for item in payload.get("pairs") or []
                if isinstance(item, dict)
            ]
            if not pairs:
                raise ValueError("choose at least one source/output subtitle pair")
            findings = auditor.audit(pairs)
            return {"findings": [finding.as_dict() for finding in findings], "notices": auditor.notices}
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/api/projects/consistency")
    async def project_consistency(
        request: Request, path: str, status: str | None = None,
    ):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            rows = ConsistencyAuditor(
                ProjectStore.open(Path(path))
            ).findings(status=status)
            return {"findings": rows}
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/projects/consistency/resolve")
    async def resolve_project_consistency(request: Request):
        try:
            payload = await request.json()
            row = ConsistencyAuditor(
                ProjectStore.open(Path(str(payload.get("project_path") or "")))
            ).resolve(
                str(payload.get("finding_id") or ""),
                str(payload.get("action") or ""),
                str(payload.get("value") or ""),
            )
            return {"finding": row}
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/projects/consistency/correct")
    async def correct_project_consistency(request: Request):
        try:
            payload = await request.json()
            auditor = ConsistencyAuditor(
                ProjectStore.open(Path(str(payload.get("project_path") or "")))
            )
            if not payload.get("finding_ids"):
                raise ValueError("select the findings to correct")
            notices: list[str] = []
            output = auditor.apply_corrections(
                Path(str(payload.get("output_path") or "")), payload.get("corrections"),
                finding_ids=payload["finding_ids"], notices=notices,
            )
            return {"path": str(output), "history_pending": bool(notices)}
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/projects/comparisons/plan")
    async def plan_project_comparison(request: Request):
        try:
            payload = await request.json()
            store = ProjectStore.open(Path(str(payload.get("project_path") or "")))
            preset = quality_settings(store.load().defaults.quality)
            budget = int(payload.get("batch_tokens", preset.batch_token_budget))
            if budget < 100:
                raise ValueError("batch token budget must be at least 100")
            plan = ComparisonManager(store).plan(
                Path(str(payload.get("source_path") or "")),
                [str(item) for item in payload.get("routes") or []],
                target_language=str(payload.get("target_language") or ""),
                cue_ids=[str(item) for item in payload.get("cue_ids") or []] or None,
                cue_count=int(payload.get("cue_count", 10)),
                batch_tokens=budget,
            )
            token = secrets.token_urlsafe(18)
            comparison_plans[token] = (str(store.path), plan, budget)
            return {
                "token": token,
                **plan.as_dict(),
                "confirmation": (
                    f"Run {len(plan.routes)} routes over {len(plan.cue_ids)} identical "
                    f"cues; approximately {plan.estimated_requests} provider request(s)."
                ),
            }
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/projects/comparisons/start")
    async def start_project_comparison(request: Request):
        try:
            payload = await request.json()
            if payload.get("confirmed") is not True:
                raise ValueError("provider comparison requires explicit confirmation")
            token = str(payload.get("token") or "")
            if token not in comparison_plans:
                raise ValueError("comparison plan expired or was not found")
            project_path, plan, budget = comparison_plans.pop(token)
            store = ProjectStore.open(Path(project_path))
            manager = ComparisonManager(store)
            sample = manager.create_sample(plan)
            manager.register(plan)
            submitted: list[dict[str, Any]] = []
            for route in plan.routes:
                try:
                    options = {
                        "project_path": str(store.path),
                        "input_mode": "subtitle",
                        "input_path": str(sample),
                        "target_languages": [plan.target_language],
                        "provider": route,
                        "batch_tokens": budget,
                        "overwrite": False,
                        "artifact_directory": str(
                            store.path / "reports" / "comparisons"
                            / plan.comparison_id / route
                        ),
                    }
                    spec = GuiJobSpec.from_request(store.bind_job_payload(options))
                    job = runtime.jobs.submit(spec)
                    manager.attach_job(plan.comparison_id, route, job.id)
                    submitted.append({"route": route, "job_id": job.id, "status": job.state.value})
                except (OSError, TypeError, ValueError) as exc:
                    manager.attach_job(plan.comparison_id, route, None, str(exc))
                    submitted.append({"route": route, "job_id": None, "status": "failed", "error": str(exc)})
            return {
                "comparison_id": plan.comparison_id,
                "sample_path": str(sample),
                "submitted": submitted,
            }
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    def refresh_comparison(store: ProjectStore, comparison_id: str) -> list[dict[str, Any]]:
        manager = ComparisonManager(store)
        comparisons = manager.get(comparison_id)
        if not comparisons:
            raise ValueError("comparison not found")
        for row in comparisons[0]["results"]:
            job_id = row.get("job_id")
            if not job_id:
                continue
            job = runtime.jobs.get(str(job_id))
            if job is None:
                continue
            usage = job.usage or {}
            manager.update_result(
                comparison_id,
                str(row["route"]),
                status=job.state.value,
                output_path=str(job.output_path) if job.output_path else None,
                elapsed_seconds=max(0.0, job.updated_at - job.created_at),
                requests=(
                    int(usage["request_count"])
                    if usage.get("request_count") is not None else None
                ),
                tokens=reported_metric(usage, "total_tokens"),
                cost=reported_metric(usage, "cost"),
                qa={"message": job.message},
                error=job.error,
            )
        return manager.get(comparison_id)

    @app.get("/api/projects/comparisons")
    async def project_comparisons(
        request: Request, path: str, comparison_id: str | None = None,
    ):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            store = ProjectStore.open(Path(path))
            if comparison_id:
                comparisons = refresh_comparison(store, comparison_id)
            else:
                historical = ComparisonManager(store).get()
                comparisons = []
                for item in historical:
                    comparisons.extend(refresh_comparison(store, str(item["id"])))
            return {
                "comparisons": comparisons
            }
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/projects/comparisons/rate")
    async def rate_project_comparison(request: Request):
        try:
            payload = await request.json()
            store = ProjectStore.open(Path(str(payload.get("project_path") or "")))
            route = str(payload.get("route") or "")
            ComparisonManager(store).rate(
                str(payload.get("comparison_id") or ""),
                route,
                int(payload.get("rating")),
            )
            if payload.get("set_project_default") is True:
                defaults = store.set_comparison_provider(route)
                return {"ok": True, "defaults": defaults.as_dict()}
            return {"ok": True}
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/api/settings")
    async def gui_settings(request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        return GuiDefaults.from_config(runtime.config_loader()).as_dict()

    @app.patch("/api/settings")
    @app.post("/api/settings")
    async def save_gui_settings(request: Request):
        try:
            incoming = await request.json()
            cfg = copy.deepcopy(runtime.config_loader())
            if request.method == "PATCH":
                # The workspace remembers this choice without applying the Settings form.
                if not isinstance(incoming, dict) or set(incoming) != {"rtl_inline_style_cleanup"}:
                    raise ValueError("expected only the inline emphasis setting")
                choice = GuiDefaults.from_mapping(incoming).rtl_inline_style_cleanup
                cfg.setdefault("general", {})["rtl_inline_style_cleanup"] = choice
                runtime.config_saver(cfg)
                return {"rtl_inline_style_cleanup": choice}
            if isinstance(incoming, dict):
                current = GuiDefaults.from_config(cfg)
                incoming.setdefault("character_name_style", current.character_name_style)
                incoming.setdefault("rtl_inline_style_cleanup", current.rtl_inline_style_cleanup)
                incoming.setdefault("rtl_ass_auto_direction", current.rtl_ass_auto_direction)
            defaults = GuiDefaults.from_mapping(incoming)
            canonical = core.normalize_provider_alias(defaults.default_provider)
            if canonical == "auto" or canonical not in {route["canonical"] for route in public_routes(cfg)}:
                raise ValueError("unknown default provider route")
            incoming["default_provider"] = canonical
            incoming.setdefault("default_model", cfg.get("providers", {}).get(canonical, {}).get("model") or "")
            GuiDefaults.from_mapping(incoming).apply(cfg)
            runtime.config_saver(cfg)
            return GuiDefaults.from_config(cfg).as_dict()
        except Exception as exc:
            return JSONResponse({"error": safe_provider_error(exc, runtime.config_loader())}, status_code=400)

    @app.post("/api/settings/export")
    async def export_gui_settings(request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            payload = await request.json()
            requested = Path(str(payload.get("path") or "")).expanduser().absolute()
            destination = requested if requested.suffix.casefold() == ".json" else requested.with_suffix(".json")
            protected = (core.config_path(), core.config_backup_path())
            if any(os.path.lexists(path) or core._aliases_source(path, protected)
                   for path in (requested, destination)):
                raise ValueError("Choose a new settings export file.")
            destination.parent.mkdir(parents=True, exist_ok=True)
            transferable = core.export_transferable_settings(
                runtime.config_loader()
            )
            contents = json.dumps(transferable, ensure_ascii=False, indent=2) + "\n"
            from nyx_ai_translator.storage.publication import publish
            publish(contents.replace("\n", os.linesep).encode("utf-8"), [destination], protected=protected)
            return {"status": "exported", "path": str(destination)}
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/settings/import")
    async def import_gui_settings(request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            payload = await request.json()
            if payload.get("confirmed") is not True:
                raise ValueError("settings import requires explicit confirmation")
            source = Path(str(payload.get("path") or "")).expanduser().resolve()
            if not source.is_file() or source.stat().st_size > MAX_API_BODY_BYTES:
                raise ValueError("choose a SubNyx settings JSON file up to 1 MB")
            imported = json.loads(source.read_text(encoding="utf-8-sig"))
            cfg = core.import_transferable_settings(
                imported, runtime.config_loader(),
            )
            settings = GuiDefaults.from_config(cfg).as_dict()
            runtime.config_saver(cfg)
            return {
                "status": "imported",
                "path": str(source),
                "settings": settings,
                "legacy_credit": core.has_legacy_credit(cfg),
            }
        except (
            OSError,
            UnicodeError,
            json.JSONDecodeError,
            TypeError,
            ValueError,
        ) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/providers/{slug}/configure")
    async def configure_provider(slug: str, request: Request):
        try:
            route = route_for_slug(slug)
            payload = _checked_switches(await request.json(), "enabled", "clear_api_key", "confirm_endpoint_change")
            allowed = set(route.setup_fields) | {
                "enabled", "clear_api_key", "credential_mode", "confirm_endpoint_change",
            }
            unknown = sorted(set(payload) - allowed)
            if unknown:
                raise ValueError("unknown provider setting(s): " + ", ".join(unknown))
            cfg = copy.deepcopy(runtime.config_loader())
            provider = cfg.setdefault("providers", {}).setdefault(route.canonical, {})
            if "credential_mode" in payload:
                mode = str(payload.get("credential_mode") or "").casefold()
                if mode not in credential_store.CREDENTIAL_MODES:
                    raise ValueError("unknown credential storage mode")
                payload["credential_mode"] = mode
            for field in route.setup_fields:
                if field not in payload:
                    continue
                value = str(payload[field] or "").strip()
                if field == "api_key" and not value:
                    payload.pop(field)
                    continue
                if field in {"base_url", "endpoint"} and value and not value.casefold().startswith(("http://", "https://")):
                    raise ValueError(f"{field.replace('_', ' ')} must use http:// or https://")
                payload[field] = value
            credential_store.authorize_endpoint(cfg, route.canonical, payload)
            if "credential_mode" in payload:
                provider["credential_mode"] = payload["credential_mode"]
            for field in route.setup_fields:
                if field not in payload:
                    continue
                if field == "api_key" and payload[field] != provider.get(field):
                    provider.pop("credential_source", None)
                provider[field] = payload[field]
            if payload.get("clear_api_key") is True:
                credential_store.clear_credential(cfg, route.canonical)
            if "enabled" in payload:
                provider["enabled"] = payload["enabled"]
            runtime.config_saver(cfg)
            return {"saved": True, "route": route.public(runtime.config_loader())}
        except credential_store.EndpointConsentRequired as exc:
            return JSONResponse({"error": str(exc), "code": "endpoint-consent-required"}, status_code=400)
        except (TypeError, ValueError, OSError, credential_store.CredentialStoreError) as exc:
            return JSONResponse({"error": redact_text(exc, collect_secret_values(locals().get("payload", {})))}, status_code=400)

    @app.get("/api/providers/{slug}/health")
    async def provider_health(slug: str, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            route = route_for_slug(slug)
            cfg = runtime.config_loader()
            report = await asyncio.to_thread(
                provider_discovery.provider_health,
                route.canonical, cfg, json_get=provider_http.json_get,
            )
            report["route"] = slug
            report.update(route.evidence())
            report["certification"] = route.certification
            report["certification_note"] = route.certification_note
            report["problems"] = [redact_text(str(item), collect_secret_values(cfg)) for item in report.get("problems", [])]
            report.pop("models", None)
            return report
        except (RuntimeError, ValueError) as exc:
            cfg = runtime.config_loader()
            return JSONResponse({"error": safe_provider_error(exc, cfg)}, status_code=400)

    @app.post("/api/providers/{slug}/transaction-test")
    async def provider_transaction_test(slug: str, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            payload = await request.json()
            if payload.get("confirmed") is not True:
                raise ValueError(
                    "Confirm the real provider transaction; it may consume "
                    "quota, tokens, or a free-service request."
                )
            route = route_for_slug(slug)
            cfg = runtime.config_loader()
            result = await asyncio.to_thread(
                run_provider_transaction,
                route.canonical,
                cfg,
                core.translate_units,
            )
            report = result.as_dict()
            report["route"] = slug
            report.update(route.evidence())
            report["certification"] = route.certification
            report["certification_note"] = route.certification_note
            report["message"] = redact_text(
                str(report.get("message") or ""),
                collect_secret_values(cfg),
            )
            return report
        except (TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/api/providers/{slug}/models")
    async def provider_models(slug: str, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            route = route_for_slug(slug)
            cfg = runtime.config_loader()
            page = max(1, int(request.query_params.get("page", "1")))
            page_size = min(10, max(1, int(request.query_params.get("page_size", "10"))))
            query = request.query_params.get("q", "").strip().casefold()
            sort = request.query_params.get("sort", "most-popular")
            models = await asyncio.to_thread(
                provider_discovery.discover_models,
                route.canonical, cfg, json_get=provider_http.json_get, sort=sort,
            )
            if query:
                models = [item for item in models if query in item.id.casefold() or query in item.name.casefold()]
            total = len(models)
            pages = max(1, (total + page_size - 1) // page_size)
            page = min(page, pages)
            start = (page - 1) * page_size
            return {
                "route": slug, "page": page, "page_size": page_size,
                "pages": pages, "total": total,
                "configured_model": ((cfg.get("providers") or {}).get(route.canonical) or {}).get("model") or None,
                "items": [item.as_dict() for item in models[start:start + page_size]],
            }
        except (RuntimeError, ValueError) as exc:
            cfg = runtime.config_loader()
            return JSONResponse({"error": safe_provider_error(exc, cfg)}, status_code=400)

    @app.post("/api/providers/{slug}/model")
    async def select_provider_model(slug: str, request: Request):
        try:
            route = route_for_slug(slug)
            model = str((await request.json()).get("model") or "").strip()
            if not model:
                raise ValueError("model ID is required")
            if not provider_discovery.provider_capabilities(route.canonical).supports_model_selection:
                raise ValueError(f"{route.label} does not use selectable models")
            cfg = copy.deepcopy(runtime.config_loader())
            cfg.setdefault("providers", {}).setdefault(route.canonical, {})["model"] = model
            runtime.config_saver(cfg)
            return {"saved": True, "model": model, "route": route.public(cfg)}
        except (TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/picker")
    async def picker_endpoint(request: Request):
        payload = await request.json()
        kind = str(payload.get("kind") or "")
        try:
            result: PickerResult = await asyncio.to_thread(runtime.picker.pick, kind)
            return {"path": result.path, "cancelled": result.cancelled}
        except (ValueError, RuntimeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/path/validate")
    async def validate_path(request: Request):
        payload = await request.json()
        raw = str(payload.get("path") or "").strip().strip('"').strip("'")
        if not raw:
            return JSONResponse({"error": "path is required"}, status_code=400)
        path = Path(raw).expanduser().resolve()
        if not path.exists():
            return JSONResponse({"error": "path does not exist"}, status_code=404)
        return {
            "path": str(path), "name": path.name,
            "kind": "folder" if path.is_dir() else "file",
            "suffix": "" if path.is_dir() else path.suffix.casefold(),
            "bytes": None if path.is_dir() else path.stat().st_size,
        }

    def encoding_response(exc: SubtitleEncodingUncertain):
        return JSONResponse({"error": exc.choice_message, "code": "encoding-uncertain", "candidates": exc.candidates,
                             "previews": exc.previews}, status_code=400)

    @app.post("/api/estimate")
    async def estimate_usage(request: Request):
        """Estimate tokens without contacting a translation provider."""
        try:
            payload = _checked_switches(
                await request.json(), "recursive", "prepare_embedded", "ocr_enabled",
                "ocr_allow_download", "ocr_install_runtime", "ocr_keep_intermediate",
                "full_review", "rolling_summary", "term_proposals", "series_memory", "cast_scene_list",
                "nfo_context", "shorten_long_dialogue", "resume",
            )
            return await asyncio.to_thread(estimate_preview, payload)
        except SubtitleEncodingUncertain as exc:
            return encoding_response(exc)
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    def estimate_preview(payload: dict[str, Any]) -> dict[str, Any]:
        # Cancellation of the awaiting task does not stop its thread. Only
        # this worker can close the workspace, after parsing has finished.
        with ExitStack() as preparation:
            raw = str(payload.get("input_path") or "").strip().strip('"').strip("'")
            path = Path(raw).expanduser().resolve()
            if not raw or not path.exists():
                raise ValueError("choose and inspect an input before estimating usage")
            requested = str(payload.get("input_mode") or "auto")
            mode = estimate_input_mode(path, "video" if requested == "media" else requested, folder_preview=True)
            spec, configured = _preview_config(payload, runtime.config_loader())
            metadata_language = None
            selected = [Path(str(item)).expanduser().resolve() for item in (payload.get("selected_inputs") or [])]
            extracted_locally = False
            input_encoding = spec.input_encoding
            if mode == "folder":
                if selected:
                    candidates = selected
                    if any(not item.is_file() or not item.is_relative_to(path) for item in candidates):
                        raise ValueError("estimated folder inputs must stay inside the selected folder")
                else:
                    # What a folder run queues: one source per episode, one listing per directory.
                    candidates = core.plan_folder_inputs(
                        path, spec.target_languages[0],
                        recursive=payload.get("recursive", False),
                        source_language=spec.source_language,
                        preferred_languages=[str(v) for v in (payload.get("subtitle_languages") or [])] or None,
                    ).queued
                paths = [item for item in candidates if item.suffix.casefold() in core.SUPPORTED_SUBTITLES]
                unavailable = len(candidates) - len(paths)
            elif path.suffix.casefold() in core.SUPPORTED_SUBTITLES:
                paths, unavailable = [path], 0
            elif payload.get("prepare_embedded", False):
                estimate_cfg = copy.deepcopy(configured)
                ocr_cfg = estimate_cfg.setdefault("ocr", {})
                ocr_cfg.update({
                    "enabled": payload.get("ocr_enabled", False),
                    "language": str(payload.get("ocr_language") or "auto"),
                    "engine": str(payload.get("ocr_engine") or "auto"),
                    "components_dir": payload.get("ocr_components_dir") or ocr_cfg.get("components_dir"),
                    "allow_download": payload.get("ocr_allow_download", False),
                    "install_confirmed": payload.get("ocr_install_runtime", False),
                    "keep_intermediate": payload.get("ocr_keep_intermediate", False),
                })
                prepared = preparation.enter_context(core.prepare_estimate_input(
                    path,
                    estimate_cfg,
                    source_language=spec.source_language, track_choice=str(spec.track),
                    preferred_languages=[
                        str(item) for item in (payload.get("subtitle_languages") or [])
                        if str(item).strip()
                    ],
                ))
                if prepared.origin == "ocr":
                    configured = core._ocr_input_config(estimate_cfg, prepared)
                paths, unavailable = [prepared.path], 0
                input_encoding = prepared.input_encoding
                extracted_locally = True
                metadata_language = prepared.language
            else:
                paths, unavailable = [], 1
            estimate = estimate_paths(
                paths, configured, spec.provider, spec.source_language, spec.target_languages,
                input_encoding=input_encoding, resume=spec.resume,
                checkpoint_dir=Path(spec.checkpoint_dir) if spec.checkpoint_dir else None,
                media_path=path if extracted_locally else None, metadata_language=metadata_language,
                input_price=payload.get("price_input_per_million"), output_price=payload.get("price_output_per_million"),
                pending_files=unavailable, aggregate=True, folder=mode == "folder")
            estimate["estimated_provider_fee"] = estimate["estimated_cost"]
            if not paths:
                return estimate
            estimate["unavailable_files"] = unavailable
            estimate["extracted_locally"] = extracted_locally
            if estimate.get("full_review"):
                route = estimate["privacy_receipt"]["provider"]
                estimate["full_review"]["translator_model"] = str(payload.get("model") or core.provider_model_name(route, configured) or route)
            return estimate

    @app.post("/api/media/scan")
    async def scan_media(request: Request):
        payload = await request.json()
        raw = str(payload.get("path") or "").strip().strip('"').strip("'")
        path = Path(raw).expanduser().resolve()
        if not path.is_file() or path.suffix.casefold() not in core.VIDEO_EXTENSIONS:
            return JSONResponse({"error": "select a supported local media file"}, status_code=400)
        try:
            from nyx_ai_translator.ocr.languages import metadata_language
            tracks = await asyncio.to_thread(core.ffprobe_subtitle_tracks, path)
            if not tracks:
                return JSONResponse({"error": "no embedded subtitle tracks found"}, status_code=404)
            source = str(payload.get("source_language") or "auto")
            return {
                "path": str(path),
                **core.media_probe.recommendation(tracks, source, payload.get("languages")),
                "tracks": [{
                    "source_match": core.media_probe.source_matches(track, source),
                    "ocr_language": metadata_language(track.language) if track.kind == "image" else None,
                    "stable_id": f"subtitle:{track.subtitle_ordinal}:global:{track.global_index}",
                    "subtitle_ordinal": track.subtitle_ordinal,
                    "global_index": track.global_index,
                    "matroska_track_id": track.matroska_track_id,
                    "codec": track.codec,
                    "kind": track.kind,
                    "language": track.language,
                    "title": track.title,
                    "default": track.default,
                    "forced": track.forced,
                    "identifiers": track.display_identifiers(),
                } for track in tracks],
            }
        except (RuntimeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/folders/discover")
    async def discover_folder(request: Request):
        try:
            payload = _checked_switches(await request.json(), "recursive", "skip_existing", "ocr_enabled", "bilingual")
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        try:
            folder = _required_path(payload.get("path"), "select an existing local folder").expanduser().resolve()
            if not folder.is_dir():
                raise ValueError
        except (OSError, RuntimeError, ValueError):
            return JSONResponse({"error": "select an existing local folder"}, status_code=400)
        recursive = payload.get("recursive", False)
        target = str(payload.get("target_language") or "ar")
        skip_existing = payload.get("skip_existing", True)
        existing_policy = str(payload.get("existing_subtitles") or core.DEFAULT_EXISTING_SUBTITLE_POLICY)
        if existing_policy not in core.EXISTING_SUBTITLE_POLICIES:
            return JSONResponse({"error": "invalid existing subtitles policy"}, status_code=400)
        ocr_enabled = payload.get("ocr_enabled", False)

        source_language = str(payload.get("source_language") or "auto")
        preferred = [str(v) for v in (payload.get("subtitle_languages") or ["eng", "en", "und"])]

        def inspect() -> dict[str, Any]:
            probes: dict[Path, Any] = {}

            def probe(path: Path) -> list[Any]:
                # One ffprobe per video, shared by episode grouping and track display.
                if path not in probes:
                    try:
                        probes[path] = core.ffprobe_subtitle_tracks(path)
                    except (RuntimeError, ValueError) as exc:
                        probes[path] = exc
                if isinstance(probes[path], Exception):
                    raise probes[path]
                return probes[path]

            # Same scan, episode plan and existing-subtitle decision as folder execution.
            index = core.FolderIndex(folder, recursive)
            from nyx_ai_translator.media.folder_sources import probe_in_parallel
            probes.update({
                path: value for path, value in probe_in_parallel(
                    (p for p in index.all_files()
                     if p.suffix.casefold() in core.VIDEO_EXTENSIONS and not core.is_translated_target_file(p, target)),
                    core.ffprobe_subtitle_tracks,
                ).items()
                # Other errors are left uncached so they surface exactly as before.
                if not isinstance(value, Exception) or isinstance(value, (RuntimeError, ValueError))
            })
            plan = core.plan_folder_inputs(
                folder, target, recursive=recursive, source_language=source_language,
                preferred_languages=preferred, probe=probe, index=index,
            )
            not_queued = plan.not_queued()
            episode_of = {path: p.episode for p in plan.episodes
                          for path in [*([p.chosen] if p.chosen else []), *(x for x, _ in p.not_queued)]}
            candidates = [
                item for item in plan.index.all_files()
                if item.suffix.casefold() in (core.SUPPORTED_SUBTITLES | core.IMAGE_SUBTITLE_EXTENSIONS | core.VIDEO_EXTENSIONS | {".sub", ".idx"})
                and not core.is_translated_target_file(item, target)
            ]
            items: list[dict[str, Any]] = []
            previews: tuple[dict[str, str], ...] = ()
            for item in candidates:
                suffix = item.suffix.casefold()
                status, detail, track, selectable = "ready", "text subtitle", None, True
                existing = core.existing_subtitle_decision(
                    item, target,
                    suffix if suffix in core.SUPPORTED_SUBTITLES else ".srt" if suffix in core.IMAGE_SUBTITLE_EXTENSIONS else None,
                    existing_policy, siblings=plan.index.files_in(item.parent), bilingual=payload.get("bilingual", False),
                )
                if existing.skip and skip_existing:
                    status, detail, selectable = "skipped-existing", existing.reason, False
                elif suffix in {".sub", ".idx"}:
                    status, detail, selectable = "unsupported-image", "DVD/VobSub is not supported by Standard SubNyx OCR", False
                elif suffix in core.IMAGE_SUBTITLE_EXTENSIONS:
                    status = "ready" if ocr_enabled else "needs-ocr"
                    detail = "external PGS/SUP; OCR enabled" if ocr_enabled else "external PGS/SUP requires OCR and a confirmed image language"
                elif suffix in core.VIDEO_EXTENSIONS:
                    try:
                        tracks = probe(item)
                        if not tracks:
                            status, detail, selectable = "no-subtitle", "no embedded subtitle tracks", False
                        else:
                            selection = core.select_subtitle_track(core.media_probe.source_tracks(tracks, source_language), preferred)
                            chosen = selection.selected
                            track = {"ordinal": chosen.subtitle_ordinal, "codec": chosen.codec, "kind": chosen.kind, "language": chosen.language}
                            if not core.media_probe.usable(chosen):
                                status, detail, selectable = "unsupported-track", f"unsupported codec: {chosen.codec}", False
                            elif chosen.kind == "image" and not ocr_enabled:
                                status, detail = "needs-ocr", f"recommended track {chosen.subtitle_ordinal} is image-based"
                            else:
                                detail = f"recommended track {chosen.subtitle_ordinal}: {chosen.codec} ({chosen.kind})"
                    except core.media_probe.SourceTrackMismatch as exc:
                        status, detail, selectable = "source-track-mismatch", str(exc), False
                    except (RuntimeError, ValueError) as exc:
                        status, detail, selectable = "probe-failed", str(exc), False
                else:
                    try:
                        decision = read_subtitle_text(
                            item,
                            override=str(payload.get("input_encoding") or "auto"), fallback=True,
                        )
                        document = core.checked_document(decision, suffix)
                        if not document.units:
                            raise ValueError("no translatable subtitle cues")
                        detail = (
                            f"{len(document.units)} cue(s) · {decision.encoding} "
                            f"({decision.confidence:.0%})"
                        )
                        if document.parse_warnings:
                            detail += " · " + document.parse_warnings[0]
                    except SubtitleEncodingUncertain as exc:
                        status, detail, selectable = "encoding-uncertain", exc.choice_message, False
                        previews = previews or exc.previews
                    except (OSError, ValueError) as exc:
                        status, detail, selectable = "malformed", str(exc), False
                selected = selectable
                if item in not_queued and status in {"ready", "needs-ocr"}:
                    # Another source is used for this episode; tick it to add this one too.
                    status, detail, selected = "not-queued", not_queued[item], False
                items.append({
                    "path": str(item), "relative_path": str(item.relative_to(folder)),
                    "name": item.name, "suffix": suffix, "status": status,
                    "detail": detail, "track": track, "selectable": selectable,
                    "selected": selected, "existing": existing.as_dict(),
                    "episode": episode_of.get(item),
                })
            counts: dict[str, int] = {}
            for inspected_item in items:
                counts[inspected_item["status"]] = counts.get(inspected_item["status"], 0) + 1
            return {"folder": str(folder), "recursive": recursive, "target_language": target, "counts": counts, "items": items, "previews": previews}

        return await asyncio.to_thread(inspect)

    def valid_session(request: Request) -> bool:
        return request.cookies.get(SESSION_COOKIE) == runtime.session_token

    @app.get("/api/diagnostics")
    async def diagnostics(request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        requirements = core.check_requirements()
        cfg = runtime.config_loader()
        log_paths = configured_diagnostic_paths() or diagnostic_paths(
            default_log_directory(core.config_dir())
        )
        states: dict[str, int] = {}
        for job in runtime.jobs.list():
            states[job.state.value] = states.get(job.state.value, 0) + 1
        log_files = [log_paths.human_log, log_paths.event_log]
        last_write_unix = max(
            (
                path.stat().st_mtime
                for path in log_files
                if path.is_file()
            ),
            default=None,
        )
        return {
            "app": core.APP_NAME,
            "version": core.VERSION,
            "gui_schema_version": GUI_SCHEMA_VERSION,
            "database_schema_version": runtime.jobs.schema_version,
            "loopback_only": True,
            "requirements": {
                "python": bool(requirements["python_ok"]),
                "ffmpeg": bool(requirements["tools"].get("ffmpeg")),
                "ffprobe": bool(requirements["tools"].get("ffprobe")),
                "mkvextract": bool(requirements["tools"].get("mkvextract")),
                "tesseract": bool(requirements["tools"].get("tesseract")),
                "tesseract_english_model": bool(requirements["tools"].get("tesseract_english_model")),
            },
            "job_states": states,
            "job_recovery_warnings": list(runtime.jobs.recovery_warnings),
            "settings_warning": (cfg.get("_runtime") or {}).get("settings_warning", ""),
            "settings_warning_keys": (cfg.get("_runtime") or {}).get("settings_warning_keys", []),
            "config_recovery_warning": str((cfg.get("_runtime") or {}).get("config_warning") or ""),
            "configured_provider_count": sum(
                1 for route in public_routes(cfg)
                if route["slug"] != "automatic" and not str(route["readiness"]).startswith("needs") and route["readiness"] != "disabled"
            ),
            "logging": {
                "available": not bool(diagnostics_configuration_error()),
                "directory": str(log_paths.directory),
                "human_log": str(log_paths.human_log),
                "event_log": str(log_paths.event_log),
                "configuration_error": diagnostics_configuration_error(),
                "max_bytes_per_file": DEFAULT_MAX_BYTES,
                "backup_count_per_log": DEFAULT_BACKUP_COUNT,
                "last_write_unix": last_write_unix,
                "preview": support_bundle_preview(log_paths.directory),
            },
        }

    @app.post("/api/diagnostics/open-logs")
    async def open_diagnostics_logs(request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        paths = configured_diagnostic_paths() or diagnostic_paths(
            default_log_directory(core.config_dir())
        )
        try:
            await asyncio.to_thread(runtime.folder_opener, paths.directory)
            return {"status": "opened", "path": str(paths.directory)}
        except OSError as exc:
            return JSONResponse(
                {"error": f"could not open diagnostics folder: {exc.__class__.__name__}"},
                status_code=400,
            )

    def support_readiness() -> dict[str, Any]:
        requirement_report = core.check_requirements()
        cfg = runtime.config_loader()
        tools = requirement_report.get("tools") or {}
        return {
            "requirements": {
                "python": bool(requirement_report.get("python_ok")),
                "ffmpeg": bool(tools.get("ffmpeg")),
                "ffprobe": bool(tools.get("ffprobe")),
                "mkvextract": bool(tools.get("mkvextract")),
                "tesseract": bool(tools.get("tesseract")),
                "tesseract_english_model": bool(tools.get("tesseract_english_model")),
            },
            "providers": [
                {
                    "slug": route.get("slug"),
                    "provider": route.get("provider"),
                    "model": route.get("model"),
                    "readiness": route.get("readiness"),
                    "certification": route.get("certification"),
                }
                for route in public_routes(cfg)
            ],
        }

    @app.get("/api/diagnostics/support-preview")
    async def diagnostics_support_preview(request: Request, job_id: str | None = None):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        paths = configured_diagnostic_paths() or diagnostic_paths(
            default_log_directory(core.config_dir())
        )
        selected_job = runtime.jobs.get(job_id) if job_id else None
        job = selected_job.public() if selected_job is not None else None
        return support_bundle_preview(paths.directory, job=job)

    @app.post("/api/diagnostics/export")
    async def export_diagnostics_bundle(request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            payload = await request.json()
            destination = Path(str(payload.get("export_path") or ""))
            job_id = str(payload.get("job_id") or "")
            selected = runtime.jobs.get(job_id) if job_id else None
            paths = configured_diagnostic_paths() or diagnostic_paths(
                default_log_directory(core.config_dir())
            )
            exported = await asyncio.to_thread(
                export_support_bundle,
                destination,
                log_dir=paths.directory,
                app_version=core.VERSION,
                readiness=support_readiness(),
                job=selected.public() if selected else None,
            )
            return {"status": "exported", "path": str(exported)}
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/api/repair-guidance")
    async def repair_guidance(request: Request):
        """Describe safe dependency repair without pretending the browser installs system software."""
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        system = platform.system().casefold()
        if system == "windows":
            steps = [
                {
                    "title": "One-click release repair",
                    "command": "1 - Install SubNyx.cmd",
                    "detail": "Close SubNyx, then run this file again from the extracted release folder. It repairs the isolated runtime and verified OCR components.",
                },
                {
                    "title": "PowerShell alternative",
                    "command": "powershell -ExecutionPolicy Bypass -File .\\install-windows-full.ps1 -DesktopShortcut",
                    "detail": "Use this only when the one-click command file is unavailable. Run it from the release folder.",
                },
            ]
        elif system == "darwin":
            steps = [{
                "title": "Install media and OCR tools",
                "command": "brew install ffmpeg mkvtoolnix tesseract",
                "detail": "Then reinstall SubNyx with its GUI dependencies and reopen the local interface.",
            }]
        else:
            steps = [
                {
                    "title": "Debian / Ubuntu",
                    "command": "sudo apt install ffmpeg mkvtoolnix tesseract-ocr",
                    "detail": "Install system media/OCR tools, then reopen SubNyx and run diagnostics again.",
                },
                {
                    "title": "Fedora",
                    "command": "sudo dnf install ffmpeg mkvtoolnix tesseract",
                    "detail": "Package names can vary by distribution repository.",
                },
            ]
        return {
            "platform": platform.system() or "Unknown",
            "automatic_install": False,
            "summary": "SubNyx diagnoses missing system components here; installation remains an explicit operating-system action.",
            "steps": steps,
        }

    @app.get("/api/features")
    async def feature_availability(request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        features = public_feature_exposures()
        surface_counts: dict[str, int] = {}
        for feature in features:
            for surface in feature["surfaces"]:
                surface_counts[str(surface)] = surface_counts.get(str(surface), 0) + 1
        return {"features": features, "surface_counts": surface_counts}

    @app.post("/api/jobs/cleanup")
    async def cleanup_jobs(request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            payload = await request.json()
            if payload.get("confirmed") is not True:
                raise ValueError("job-history cleanup requires explicit confirmation")
            removed = runtime.jobs.cleanup_stale_jobs(max_age_days=int(payload.get("max_age_days", 90)))
            return {"removed": removed}
        except (TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/jobs")
    async def create_job(request: Request):
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError("job must be an object")
            if payload.get("project_path"):
                payload = ProjectStore.open(
                    Path(str(payload["project_path"])), preview=payload.get("estimate_only") is True
                ).bind_job_payload(payload)
            spec = GuiJobSpec.from_request(payload)
            job = runtime.jobs.submit(spec)
            return job.public()
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/api/jobs")
    async def list_jobs(request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            page = max(1, _history_integer(request, "page", 1))
            size = _history_integer(request, "page_size", DEFAULT_HISTORY_PAGE_SIZE)
            page_size = min(MAX_HISTORY_PAGE_SIZE, max(1, size))
            if (page - 1) * page_size > 2**63 - 1:  # SQLite OFFSET is a signed 64-bit integer.
                raise ValueError
        except ValueError:
            return JSONResponse({"error": "Invalid job history page or page size."}, status_code=400)
        result = runtime.jobs.history_page(
            page=page,
            page_size=page_size,
            state=str(request.query_params.get("state", "")),
            provider=str(request.query_params.get("provider", "")),
            query=str(request.query_params.get("q", "")),
            archived=str(request.query_params.get("archived", "false")).casefold()
            in {"1", "true", "yes"},
        )
        result["recovery_warnings"] = list(runtime.jobs.recovery_warnings)
        return result

    @app.post("/api/jobs/{job_id}/archive")
    async def archive_job(job_id: str, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            payload = _checked_switches(await request.json(), "archived")
            return runtime.jobs.archive(
                job_id, payload.get("archived", True),
            ).public()
        except (TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    inventory_revisions: dict[str, str] = {}

    @app.get("/api/data/inventory")
    async def data_inventory(request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        database = (
            job_db_path or (core.config_dir() / "gui-jobs.sqlite3")
        ).expanduser().resolve()
        snapshot = await asyncio.to_thread(
            data_lifecycle.inventory,
            core.config_dir(),
            runtime.config_loader(),
            job_database=database,
        )
        for entry in snapshot["entries"]:
            if "revision" in entry:
                inventory_revisions[entry["id"]] = entry["revision"] or ""
        return snapshot

    @app.post("/api/data/cleanup")
    async def cleanup_local_data(request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            payload = await request.json()
            if (
                str(payload.get("category") or "") == "playback-review-cache"
                and await asyncio.to_thread(lambda: bool(runtime.playbacks.active_count))
            ):
                raise ValueError("close every playback review before removing its cache")
            cfg = runtime.config_loader()
            components = Path(
                (cfg.get("ocr") or {}).get("components_dir")
                or core.default_config()["ocr"]["components_dir"]
            )
            category = str(payload.get("category") or "")
            revision = payload.get("revision", inventory_revisions.get(category, ""))
            if not isinstance(revision, str):
                raise ValueError(data_lifecycle.CHANGED)
            return await asyncio.to_thread(
                data_lifecycle.cleanup,
                category,
                revision=revision,
                confirmed=payload.get("confirmed") is True,
                config_root=core.config_dir(),
                components_root=components,
                cfg=cfg,
                job_database=job_db_path,
            )
        except data_lifecycle.CleanupError as exc:
            return JSONResponse({"error": str(exc), "status": exc.status}, status_code=400)
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def job_action(job_id: str, action: str):
        try:
            method = {
                "pause": runtime.jobs.pause,
                "continue": runtime.jobs.continue_job,
                "stop": runtime.jobs.stop,
                "retry": runtime.jobs.retry,
                "run-again": runtime.jobs.run_again,
            }[action]
            return method(job_id).public()
        except (KeyError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/jobs/{job_id}/pause")
    async def pause_job(job_id: str):
        return await job_action(job_id, "pause")

    @app.post("/api/jobs/{job_id}/continue")
    async def continue_job(job_id: str):
        return await job_action(job_id, "continue")

    @app.post("/api/jobs/{job_id}/stop")
    async def stop_job(job_id: str):
        return await job_action(job_id, "stop")

    @app.post("/api/jobs/{job_id}/retry")
    async def retry_job(job_id: str):
        return await job_action(job_id, "retry")

    @app.post("/api/jobs/{job_id}/run-again")
    async def run_again_job(job_id: str):
        return await job_action(job_id, "run-again")

    @app.post("/api/jobs/{job_id}/retry-selected")
    async def retry_selected_job(job_id: str, request: Request):
        try:
            payload = await request.json()
            return runtime.jobs.retry_selected(job_id, list(payload.get("paths") or [])).public()
        except (TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/api/jobs/{job_id}")
    async def get_job(job_id: str, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session", "code": "invalid-session"}, status_code=403)
        job = runtime.jobs.lookup(job_id)
        if job is None:
            return JSONResponse({"error": "job not found", "code": "job-not-found"}, status_code=404)
        return job.public()

    @app.api_route("/api/jobs/{job_id}/recovery", methods=["GET", "POST"])
    async def job_recovery(job_id: str, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            if request.method == "GET":
                return await asyncio.to_thread(runtime.jobs.job_recovery, job_id)
            payload = await request.json()
            if (not isinstance(payload, dict) or payload.keys() - {"operation", "destination"}
                    or not isinstance(payload.get("operation"), str)
                    or not re.fullmatch(r"[0-9a-f]{32}", payload["operation"])
                    or ("destination" in payload and not isinstance(payload["destination"], str))):
                raise ValueError("Invalid recovery selection")
            return await asyncio.to_thread(runtime.jobs.job_recovery, job_id,
                                           payload["operation"], payload.get("destination"))
        except (OSError, RuntimeError, TypeError, ValueError, sqlite3.Error):
            return JSONResponse({
                "error": "Cannot verify or save the selected copy. Check the destination and keep the recovery files.",
            }, status_code=400)

    @app.get("/api/jobs/{job_id}/artifacts/{kind}")
    async def get_artifact(job_id: str, kind: str, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        artifact = runtime.jobs.artifact(job_id, kind)
        if artifact is None:
            return JSONResponse({"error": "artifact not found"}, status_code=404)
        media_type = "application/json" if artifact.suffix.casefold() == ".json" else "text/plain; charset=utf-8"
        return FileResponse(artifact, media_type=media_type, filename=artifact.name)

    def playback_session(playback_id: str):
        session = runtime.playbacks.get(playback_id)
        if session is None:
            raise ValueError("playback review session not found")
        return session

    def safe_playback_error(exc: BaseException, *paths: Path | None) -> str:
        message = str(exc).strip() or exc.__class__.__name__
        for path in paths:
            if path is None:
                continue
            message = message.replace(str(path), path.name)
            message = message.replace(str(path.parent), "<local-folder>")
        message = re.sub(r"(?i)[a-z]:\\[^\r\n|]+", "<local-path>", message)
        message = re.sub(r"(?<!\w)/(?:[^\s/]+/)+[^\s|]+", "<local-path>", message)
        return message[:1200]

    # FastAPI runs each synchronous playback endpoint in its worker pool. Only
    # read the request body on the async loop, before registry or track locks.
    class InvalidPlaybackBody(ValueError):
        pass

    @app.exception_handler(InvalidPlaybackBody)
    async def invalid_playback_body(request: Request, exc: InvalidPlaybackBody):
        return JSONResponse({"error": "Expected a JSON object"}, status_code=400)

    async def playback_body(request: Request) -> dict:
        try:
            return _checked_switches(await request.json())
        except ValueError as exc:
            raise InvalidPlaybackBody from exc

    @app.post("/api/playback/open")
    def open_playback(payload: dict = Depends(playback_body)):
        media: Path | None = None
        try:
            media = Path(str(payload.get("media_path") or "")).expanduser().resolve()
            preferred = [
                str(item).strip() for item in list(payload.get("preferred_languages") or [])
                if str(item).strip()
            ][:12]
            if not media.is_file() or media.suffix.casefold() not in core.VIDEO_EXTENSIONS:
                raise ValueError("select an existing supported local media file")
            session = runtime.playbacks.create(media, preferred)
            return session.public()
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            return JSONResponse({"error": safe_playback_error(exc, media)}, status_code=400)

    @app.get("/api/playback/{playback_id}")
    def playback_status(playback_id: str, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            return playback_session(playback_id).public()
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

    @app.post("/api/playback/{playback_id}/prepare")
    def prepare_playback(playback_id: str):
        try:
            session = playback_session(playback_id)
            return session.preparation.start().public()
        except (RuntimeError, ValueError) as exc:
            return JSONResponse({"error": safe_playback_error(exc)}, status_code=400)

    @app.post("/api/playback/{playback_id}/cancel")
    def cancel_playback(playback_id: str):
        try:
            return playback_session(playback_id).preparation.cancel().public()
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

    @app.post("/api/playback/{playback_id}/subtitles/add")
    def add_playback_subtitle(playback_id: str, payload: dict = Depends(playback_body)):
        subtitle: Path | None = None
        try:
            subtitle = Path(str(payload.get("path") or "")).expanduser().resolve()
            session = playback_session(playback_id)
            candidate = session.add_subtitle(subtitle)
            return {"track": candidate.public(), "session": session.public()}
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            return JSONResponse({"error": safe_playback_error(exc, subtitle)}, status_code=400)

    @app.post("/api/playback/{playback_id}/subtitles/select")
    def select_playback_subtitle(playback_id: str, payload: dict = Depends(playback_body)):
        try:
            session = playback_session(playback_id)
            candidate = session.select(str(payload.get("track_id") or ""))
            return {"track": candidate.public(), "session": session.public()}
        except (TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.delete("/api/playback/{playback_id}/subtitles/{track_id}")
    def remove_playback_subtitle(playback_id: str, track_id: str):
        try:
            session = playback_session(playback_id)
            session.remove_subtitle(track_id)
            return {"ok": True, "session": session.public()}
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            return JSONResponse({"error": safe_playback_error(exc)}, status_code=400)

    def reading_settings(options: Any) -> dict[str, Any]:
        if not isinstance(options, dict):
            raise ValueError("invalid reading profile")
        if "readability_profile" not in options:
            options = runtime.config_loader().get("general", {})
        return {key: options.get(key) for key in ("readability_profile", "readability_config", "style_profile")}

    @app.get("/api/playback/{playback_id}/tracks/{track_id}/index")
    def playback_track_index(playback_id: str, track_id: str, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            encoding = request.query_params.get("input_encoding", "auto")
            session = playback_session(playback_id)
            document = session.document(track_id, encoding)
            selected = json.loads(request.headers.get("X-Nyx-Reading", "{}"))
            data = document.index(reading_settings=reading_settings(selected))
            result = session.ocr_evidence.get(track_id)
            if result is not None:
                from nyx_ai_translator.ocr.languages import resolve_ocr_language
                language = resolve_ocr_language(result.request.language)
                data.update(ocr_language_name=language.display_name,
                            ocr_issues=[str(c.index) for c in result.cues if c.warnings or not c.text],
                            ocr_missing_end=result.missing_end, ocr_language=result.request.language)
            return data
        except SubtitleEncodingUncertain as exc:
            return encoding_response(exc)
        except (OSError, RuntimeError, ValueError) as exc:
            return JSONResponse({"error": safe_playback_error(exc)}, status_code=400)

    @app.get("/api/playback/{playback_id}/tracks/{track_id}/cues")
    def playback_track_cues(
        playback_id: str, track_id: str, request: Request, start: int = 0, limit: int = 80,
    ):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            document = playback_session(playback_id).document(track_id)
            return document.cues(start, limit)
        except (OSError, RuntimeError, ValueError) as exc:
            return JSONResponse({"error": safe_playback_error(exc)}, status_code=400)

    @app.get("/api/playback/{playback_id}/tracks/{track_id}/search")
    def search_playback_track(
        playback_id: str, track_id: str, request: Request, q: str = "", limit: int = 2_000,
    ):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            document = playback_session(playback_id).document(track_id)
            return document.search(q, limit=limit)
        except (OSError, RuntimeError, ValueError) as exc:
            return JSONResponse({"error": safe_playback_error(exc)}, status_code=400)

    @app.get("/api/playback/{playback_id}/tracks/{track_id}/content")
    def playback_track_content(playback_id: str, track_id: str, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            document = playback_session(playback_id).document(track_id)
            return document.content()
        except (OSError, RuntimeError, ValueError) as exc:
            return JSONResponse({"error": safe_playback_error(exc)}, status_code=400)

    @app.patch("/api/playback/{playback_id}/tracks/{track_id}/cues/{cue_id}")
    def patch_playback_cue(
        playback_id: str, track_id: str, cue_id: str, payload: dict = Depends(playback_body),
    ):
        try:
            document = playback_session(playback_id).document(track_id)
            return document.patch(
                cue_id, str(payload.get("text") or ""), int(payload["revision"]),
            )
        except RevisionConflict as exc:
            return JSONResponse({"error": str(exc), "conflict": True}, status_code=409)
        except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
            return JSONResponse({"error": safe_playback_error(exc)}, status_code=400)

    def playback_track_history_action(
        playback_id: str, track_id: str, action: str, payload: dict,
    ):
        try:
            document = playback_session(playback_id).document(track_id)
            operation = document.undo if action == "undo" else document.redo
            return operation(int(payload["revision"]))
        except RevisionConflict as exc:
            return JSONResponse({"error": str(exc), "conflict": True}, status_code=409)
        except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
            return JSONResponse({"error": safe_playback_error(exc)}, status_code=400)

    @app.post("/api/playback/{playback_id}/tracks/{track_id}/draft")
    def choose_playback_draft(playback_id: str, track_id: str, request: Request, payload: dict = Depends(playback_body)):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            document = playback_session(playback_id).document(track_id)
            return document.choose_draft(payload["id"], payload["action"], int(payload["revision"]))
        except RevisionConflict as exc:
            return JSONResponse({"error": str(exc), "conflict": True}, status_code=409)
        except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
            return JSONResponse({"error": safe_playback_error(exc)}, status_code=400)

    @app.post("/api/playback/{playback_id}/tracks/{track_id}/undo")
    def undo_playback_track(playback_id: str, track_id: str, payload: dict = Depends(playback_body)):
        return playback_track_history_action(playback_id, track_id, "undo", payload)

    @app.post("/api/playback/{playback_id}/tracks/{track_id}/redo")
    def redo_playback_track(playback_id: str, track_id: str, payload: dict = Depends(playback_body)):
        return playback_track_history_action(playback_id, track_id, "redo", payload)

    @app.post("/api/playback/{playback_id}/tracks/{track_id}/save")
    def save_playback_track(playback_id: str, track_id: str, payload: dict = Depends(playback_body)):
        output: Path | None = None
        try:
            payload = _checked_switches(payload, "overwrite_confirmed")
            if str(payload.get("output_path") or "").strip():
                output = Path(str(payload["output_path"])).expanduser().absolute()
            document = playback_session(playback_id).document(track_id)
            path = document.save(
                output,
                allow_overwrite=payload.get("overwrite_confirmed", False),
                expected_revision=int(payload["revision"]) if "revision" in payload else None,
            )
            return {"ok": True, "output_path": str(path), **document.public()}
        except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
            return JSONResponse({"error": safe_playback_error(exc, output)}, status_code=400)

    @app.post("/api/playback/{playback_id}/save")
    def save_all_playback_tracks(playback_id: str):
        try:
            session = playback_session(playback_id)
            failures: list[str] = []
            draft_warnings: list[str] = []
            paths = session.save_all_dirty(failures, draft_warnings=draft_warnings)
            return {
                "ok": not failures,
                "draft_warning": bool(draft_warnings),
                **({"failed_tracks": failures} if failures else {}),
                "saved": len(paths),
                "output_paths": [str(path) for path in paths],
                "session": session.public(),
            }
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            return JSONResponse({"error": safe_playback_error(exc)}, status_code=400)

    @app.post("/api/playback/{playback_id}/tracks/{track_id}/ocr-result")
    def attach_playback_ocr_result(
        playback_id: str, track_id: str, payload: dict = Depends(playback_body),
    ):
        path: Path | None = None
        try:
            session = playback_session(playback_id)
            path = _required_path(payload.get("path"), "Choose an editable text track.").expanduser().absolute()
            candidate = session.attach_ocr_result(track_id, path, language=payload.get("language", "auto"))
            snapshot = session.public()  # Refresh dirty flags for an already edited attachment.
            return {"track": candidate.public(), "session": snapshot}
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            return JSONResponse({"error": safe_playback_error(exc, path)}, status_code=400)

    @app.post("/api/playback/{playback_id}/tracks/{track_id}/ocr")
    def start_playback_ocr(playback_id: str, track_id: str, payload: dict = Depends(playback_body)):
        try:
            payload = _checked_switches(payload, "allow_download", "install_runtime")
            from nyx_ai_translator.ocr.managed import settings as managed_ocr_settings
            cfg = runtime.config_loader()
            values = dict(cfg.get("ocr") or {})
            values.update({
                "enabled": True,
                "language": str(payload.get("language") or "auto"),
                "allow_download": payload.get("allow_download", False),
                "install_confirmed": payload.get("install_runtime", False),
                "keep_intermediate": True,
            })
            config = managed_ocr_settings(OcrSettings.from_mapping(values).as_dict(), cfg, core.config_dir())
            return playback_session(playback_id).start_ocr(track_id, config)
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            return JSONResponse({"error": safe_playback_error(exc)}, status_code=400)

    @app.get("/api/playback/{playback_id}/tracks/{track_id}/bitmap/{index}")
    def playback_bitmap(playback_id: str, track_id: str, index: int, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        from nyx_ai_translator.ocr.evidence import cue_evidence
        try:
            result = playback_session(playback_id).ocr_evidence.get(track_id)
            if result is None:
                raise ValueError("No verified bitmap for this track. Run OCR in this playback session.")
            return JSONResponse(cue_evidence(result, index), headers={"Cache-Control":"no-store"})
        except (OSError, ValueError, RuntimeError) as exc:
            return JSONResponse({"error": safe_playback_error(exc)}, status_code=400)

    @app.get("/api/playback/{playback_id}/tracks/{track_id}/ocr")
    def playback_ocr_status(playback_id: str, track_id: str, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            return playback_session(playback_id).ocr_status(track_id)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

    @app.api_route("/api/playback/{playback_id}/media", methods=["GET", "HEAD"])
    def stream_playback_media(playback_id: str, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            session = playback_session(playback_id)
            return media_file_response(session.stream_path(), session)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)

    @app.delete("/api/playback/{playback_id}")
    def close_playback(playback_id: str):
        if not runtime.playbacks.delete(playback_id):
            return JSONResponse({"error": "playback review session not found"}, status_code=404)
        return {"ok": True}

    @app.post("/api/review/open")
    async def open_review(request: Request):
        try:
            payload = await request.json()
            source = Path(str(payload.get("source_path") or "")).expanduser().resolve()
            output = Path(str(payload.get("output_path") or "")).expanduser().resolve()
            review_csv = Path(str(payload["review_csv"])).expanduser().resolve() if payload.get("review_csv") else None
            memory = Path(str(payload["memory_path"])).expanduser().resolve() if payload.get("memory_path") else None
            if not source.is_file() or not output.is_file():
                raise ValueError("source and translated subtitle paths must exist")
            if source.suffix.casefold() not in core.SUPPORTED_SUBTITLES or output.suffix.casefold() not in core.SUPPORTED_SUBTITLES:
                raise ValueError("integrated review supports text subtitle formats")
            session = await asyncio.to_thread(
                ReviewSession, source, output, review_csv=review_csv, memory_path=memory,
                input_encoding=str(payload.get("input_encoding") or "auto"),
            )
            review_id = secrets.token_urlsafe(12)
            session.reading_settings = reading_settings(payload)
            data = await asyncio.to_thread(session.gui_data)
            runtime.reviews[review_id] = session
            while len(runtime.reviews) > 8:
                runtime.reviews.pop(next(iter(runtime.reviews)))
            return {"review_id": review_id, "data": data}
        except SubtitleEncodingUncertain as exc:
            return encoding_response(exc)
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    def review_session(review_id: str) -> ReviewSession:
        session = runtime.reviews.get(review_id)
        if session is None:
            raise ValueError("review session not found")
        return session

    @app.get("/api/review/{review_id}")
    async def review_data(review_id: str, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            return {"review_id": review_id, "data": await asyncio.to_thread(review_session(review_id).gui_data)}
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

    @app.post("/api/review/{review_id}/dismiss-warnings")
    async def review_dismiss_warnings(review_id: str, request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        try:
            payload = await request.json()
            return {"review_id": review_id, "data": review_session(review_id).dismiss_warnings(str(payload.get("id") or ""))}
        except (TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.delete("/api/review/{review_id}")
    async def close_review(review_id: str):
        return {"removed": runtime.reviews.pop(review_id, None) is not None}

    # Register the literal preset save path before the parameterized review path.
    @app.post("/api/review/presets/save")
    async def review_preset_save(request: Request):
        from nyx_ai_translator.reports.editing import validate_preset
        try:
            payload = await request.json()
            from nyx_ai_translator.storage import publication
            preset = validate_preset(payload["preset"])
            path = Path(str(payload["path"])).expanduser().absolute()
            if path.suffix.lower() != ".json" or not path.parent.is_dir():
                raise ValueError("choose a new JSON file in an existing folder")
            publication.json_artifact("preset", path, preset, generated=False)
            return {"path": str(path), "saved": True}
        except FileExistsError:
            return JSONResponse({"error": "preset path already exists; choose a new filename"}, status_code=400)
        except (KeyError, OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/review/{review_id}/bilingual")
    async def bilingual_exchange(review_id: str, request: Request):
        import sqlite3
        from nyx_ai_translator.reports.bilingual import BilingualReview
        try:
            session=review_session(review_id)
            if await asyncio.to_thread(session._fingerprints) != session._input_hashes:
                raise ValueError("subtitle changed since opening; reopen it")
            payload=await request.json()
            if not isinstance(payload,dict):
                raise ValueError("expected an action object")
            parent=(job_db_path.parent if job_db_path else core.config_dir())/"bilingual-reviews"
            parent.mkdir(parents=True,exist_ok=True)
            from nyx_ai_translator.pipeline.best_review import review_ledger_path
            # Same name rule as the Best quality review, so its suggestions open here.
            ledger = await asyncio.to_thread(
                BilingualReview, review_ledger_path(parent, session.source_path, session.output_path),
                session.source_path, session.output_path, input_encoding=session.input_encoding,
            )
            action=payload.get("action")
            if action=="setup-info":
                return ledger.setup_info()
            if action in {"playback-status", "playback-decide", "playback-export"}:
                from nyx_ai_translator.reports.playback_findings import playback_action
                if ledger.session._input_hashes != session._input_hashes:
                    raise ValueError("Review snapshot changed; reopen the matching files.")
                return await asyncio.to_thread(
                    lambda: playback_action(ledger, playback_session(payload["playback_id"]), payload),
                )
            if action == "reconsider-receipt":
                from nyx_ai_translator.reports.review_dispatch import reconsider_receipt
                return reconsider_receipt(ledger,payload.get("request_id"))
            if action in ("paid-step","usage","acknowledge-rejection"):
                from nyx_ai_translator.reports.review_dispatch import acknowledge_rejection, dispatch_status, openrouter_sender, review_step
                if action=="acknowledge-rejection":
                    return acknowledge_rejection(ledger,payload.get("request_id"))
                if action=="usage":
                    return dispatch_status(ledger)
                if payload.get("consent") is not True:
                    raise ValueError("Explicit consent to send review packets to OpenRouter is required.")
                model = payload.get("model") or runtime.config_loader()["providers"]["openrouter"]["model"]
                selected = await asyncio.to_thread(ledger.setup_selection, payload.get("scope","all"),
                    source_language=payload.get("source_language",""),target_language=payload.get("target_language",""),
                    glossary=payload.get("approved_glossary") or None,
                    first=payload.get("first",1),last=payload.get("last"))
                return await asyncio.to_thread(review_step,ledger,model=model,
                    max_requests=payload.get("max_requests"),token_budget=payload.get("token_budget"),
                    selected_ids=selected,
                    sender_factory=lambda:openrouter_sender(runtime.config_loader()))
            if action=="packet":
                return ledger.packet(first=int(payload.get("first",1)),last=payload.get("last"),limit=int(payload.get("limit",10)))
            if action=="record":
                if not isinstance(payload.get("packet"),dict) or not isinstance(payload.get("response"),dict):
                    raise ValueError("expected a packet and response object")
                return ledger.record(payload["packet"],payload["response"])
            if action=="decide":
                return ledger.decide(payload["id"],payload["decision"])
            if action=="export":
                return {"path":str(ledger.export())}
            if action=="status":
                return ledger.status()
            raise ValueError("unknown bilingual review action")
        except (KeyError,OSError,TypeError,ValueError,sqlite3.Error) as exc:
            return JSONResponse({"error":str(exc)},status_code=400)

    async def updated_readings(session: ReviewSession, edits: dict[str, str]) -> dict[str, Any] | None:
        # A successful publication or editor action must stay successful if optional metrics fail.
        try:
            return await asyncio.to_thread(session.gui_readings, edits)
        except Exception:
            return None

    @app.post("/api/review/{review_id}/save")
    async def save_review(review_id: str, request: Request):
        try:
            payload = await request.json()
            session = review_session(review_id)
            path = await asyncio.to_thread(session.save_request, payload)
            return {"path": str(path), "readings": await updated_readings(session, payload["edits"])}
        except (OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/review/{review_id}/tm")
    async def review_tm(review_id: str, request: Request):
        try:
            payload = await request.json()
            review_session(review_id).set_tm_status(int(payload["id"]), str(payload["status"]))
            return {"ok": True}
        except (KeyError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/review/{review_id}/edit")
    async def review_edit(review_id: str, request: Request):
        try:
            session = review_session(review_id)
            result = session.edit_action(await request.json())
            if "edits" in result:
                result["readings"] = await updated_readings(session, result["edits"])
            return result
        except (KeyError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/review/{review_id}/suggest")
    async def review_suggest(review_id: str, request: Request):
        try:
            payload = await request.json()
            return {"suggestions": await asyncio.to_thread(review_session(review_id).memory_suggestions,
                str(payload["cue_id"]), str(payload["source_language"]), str(payload["target_language"]))}
        except sqlite3.Error:
            return JSONResponse({"error": "translation memory is invalid or unavailable"}, status_code=400)
        except (KeyError, OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/review/presets/validate")
    async def review_preset_validate(request: Request):
        from nyx_ai_translator.reports.editing import validate_preset
        try:
            return {"preset": validate_preset(await request.json())}
        except (TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/review/presets/load")
    async def review_preset_load(request: Request):
        from nyx_ai_translator.reports.editing import validate_preset
        try:
            payload = await request.json()
            path = Path(str(payload["path"]))
            if not path.is_file() or path.suffix.lower() != ".json" or path.stat().st_size > 256000:
                raise ValueError("choose a preset JSON file of at most 256 KB")
            return {"preset": validate_preset(json.loads(path.read_text(encoding="utf-8-sig")))}
        except (KeyError, OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/review/{review_id}/memory-index")
    async def review_memory_index(review_id: str):
        try:
            return await asyncio.to_thread(review_session(review_id).optimize_memory_search)
        except sqlite3.Error:
            return JSONResponse({"error": "translation memory is invalid or unavailable"}, status_code=400)
        except (OSError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/review/{review_id}/language-aid")
    async def review_language_aid(review_id: str, request: Request):
        try:
            return await asyncio.to_thread(review_session(review_id).language_aid, await request.json())
        except (KeyError, OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/review/{review_id}/glossary")
    async def review_glossary(review_id: str, request: Request):
        try:
            payload = await request.json()
            await asyncio.to_thread(review_session(review_id).glossary_action, payload)
            return {"ok": True}
        except (KeyError, OSError, TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/api/benchmarks")
    async def benchmarks(request: Request):
        if not valid_session(request):
            return JSONResponse({"error": "invalid GUI session"}, status_code=403)
        groups: dict[str, dict[str, Any]] = {}
        for job in runtime.jobs.list():
            provider = job.spec.provider
            row = groups.setdefault(provider, {"provider": provider, "jobs": 0, "completed": 0, "failed": 0, "request_count": 0, "total_tokens": None, "cost": None})
            row["jobs"] += 1
            if job.state.value.startswith("completed"):
                row["completed"] += 1
            elif job.state.value in {"failed", "needs-ocr"}:
                row["failed"] += 1
            add_observation(row, job.usage, "total_tokens", "cost")
        for row in groups.values():
            row["requests"] = row.pop("request_count")
            row["tokens"] = row.pop("total_tokens")
            row.pop("retry_count", None)
        return {"rows": sorted(groups.values(), key=lambda item: item["provider"])}

    @app.get("/api/logo")
    async def logo():
        return FileResponse(STATIC_DIR / "nyx-logo.png", media_type="image/png")

    from nyx_ai_translator.gui.series_api import register_series_routes
    register_series_routes(app, valid_session, runtime.config_loader, series_root=series_root,
                           cast_ask_factory=cast_ask_factory)
    from nyx_ai_translator.gui.tools_api import register_tools_routes
    register_tools_routes(app, valid_session, **(tools_options or {}))

    return app
