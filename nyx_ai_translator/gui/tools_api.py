"""Optional tools in Help (Phase 26): see what is installed and install it after confirmation.

* FFmpeg and MKVToolNix use the operating system's package manager with the same commands as
  ``subnyx --install-deps`` (winget on Windows, Homebrew on macOS). On Linux, and whenever
  the package manager is missing, SubNyx only shows the command to run; it never runs ``sudo``.
* The picture-subtitle reader (Tesseract) and its language models use SubNyx's checksum-verified
  component downloads (``nyx_ai_translator.ocr.components``). Windows gets the pinned portable runtime;
  macOS/Linux show the package command for the reader and can still pre-download language models.
* Nothing runs without ``"confirm": true`` in the request. One installation runs at a time and the page
  polls its progress. Commands are fixed by SubNyx; no request text is ever placed on a command line.
"""

from __future__ import annotations

import platform
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from nyx_ai_translator import core

CommandRunner = Callable[[list[str]], tuple[int, str]]
WINGET_NONINTERACTIVE = ["--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"]
RESTART_NOTE = "Close SubNyx and open it again so it can find the new tool."


def _run_command(command: list[str]) -> tuple[int, str]:
    completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=1800, check=False, stdin=subprocess.DEVNULL)
    return completed.returncode, (completed.stdout or "") + (completed.stderr or "")


def _system() -> str:
    return platform.system().lower()


def _package_commands(tool: str, system: str) -> list[list[str]]:
    """The engine's install command for one tool on this system (never more than the engine would run)."""
    if tool == "ffmpeg":
        return core.system_dependency_commands(include_optional=False, system=system)
    if tool == "mkvtoolnix":
        commands = core.system_dependency_commands(include_optional=True, system=system)
        wanted = [cmd for cmd in commands if any("mkvtoolnix" in part.casefold() for part in cmd)]
        return ([["sudo", "apt", "update"]] if system not in {"windows", "darwin"} else []) + wanted
    if tool == "ocr_runtime":
        if system == "darwin":
            return [[core.find_executable("brew") or "brew", "install", "tesseract"]]
        if system != "windows":
            return [["sudo", "apt", "install", "-y", "tesseract-ocr"]]
    return []


def _package_manager_available(system: str) -> bool:
    if system == "windows":
        return bool(core.find_executable("winget"))
    if system == "darwin":
        return bool(core.find_executable("brew"))
    return False  # Linux: SubNyx shows the command; it never runs sudo for you


def _components_dir() -> Path:
    from nyx_ai_translator.ocr.config import default_component_dir
    return default_component_dir()


def _ocr_languages() -> list[Any]:
    from nyx_ai_translator.ocr.languages import supported_ocr_languages
    return list(supported_ocr_languages())


def _model_installed(language: Any, components_dir: Path) -> bool:
    from nyx_ai_translator.ocr.components import find_language_model, find_system_language_model
    try:
        return bool(find_language_model(language, components_dir) or find_system_language_model(language))
    except Exception:  # noqa: BLE001 - a broken model folder reads as "not installed"
        return False


def _ocr_runtime_installed(components_dir: Path) -> bool:
    from nyx_ai_translator.ocr.components import find_tesseract_runtime
    try:
        return bool(find_tesseract_runtime(components_dir) or core.find_executable("tesseract"))
    except Exception:  # noqa: BLE001
        return bool(core.find_executable("tesseract"))


def _install_ocr_runtime(components_dir: Path) -> str:
    from nyx_ai_translator.ocr.components import ensure_tesseract_runtime
    runtime = ensure_tesseract_runtime(components_dir, allow_download=True, allow_install=True)
    return f"Picture-subtitle reader {runtime.version} is ready."


def _install_ocr_model(language: Any, components_dir: Path) -> str:
    from nyx_ai_translator.ocr.components import ensure_language_model
    ensure_language_model(language, components_dir, allow_download=True)
    return f"{language.display_name} model is ready."


def register_tools_routes(
    app: FastAPI,
    valid_session: Callable[[Request], bool],
    *,
    command_runner: CommandRunner | None = None,
    system_name: str | None = None,
    components_dir: Path | None = None,
    ocr_runtime_installer: Callable[[Path], str] | None = None,
    ocr_model_installer: Callable[[Any, Path], str] | None = None,
    tool_probe: Callable[[str], bool] | None = None,
    package_manager_probe: Callable[[str], bool] | None = None,
) -> None:
    run = command_runner or _run_command
    tasks: dict[str, dict[str, Any]] = {}
    lock = threading.Lock()

    def system() -> str:
        return (system_name or _system()).lower()

    def comps() -> Path:
        return components_dir or _components_dir()

    def installed(tool: str) -> bool:
        if tool_probe is not None:
            return tool_probe(tool)
        if tool == "ffmpeg":
            return bool(core.find_executable("ffmpeg") and core.find_executable("ffprobe"))
        if tool == "mkvtoolnix":
            return bool(core.find_executable("mkvextract"))
        if tool == "ocr_runtime":
            return _ocr_runtime_installed(comps())
        return False

    def can_run_package_manager() -> bool:
        return (package_manager_probe or _package_manager_available)(system())

    def tool_rows() -> list[dict[str, Any]]:
        current = system()
        rows = []
        for tool, name, purpose in (
            ("ffmpeg", "FFmpeg", "Needed to read subtitles inside videos (MKV, MP4) and for Live Review."),
            ("mkvtoolnix", "MKVToolNix", "Optional. Extracts MKV subtitle tracks faster and more reliably."),
            ("ocr_runtime", "Picture-subtitle reader (Tesseract)",
             "Needed to translate picture subtitles (SUP/PGS) by reading their text."),
        ):
            commands = _package_commands(tool, current)
            if tool == "ocr_runtime" and current == "windows":
                method, auto = "download", True  # SubNyx's verified portable runtime
            else:
                auto = bool(commands) and can_run_package_manager()
                method = "package-manager" if auto else "manual"
            rows.append({
                "id": tool, "name": name, "purpose": purpose, "installed": installed(tool),
                "can_install": auto, "method": method,
                "command": "\n".join(" ".join(cmd) for cmd in commands),
                "restart_needed": method == "package-manager",
            })
        return rows

    def model_rows() -> list[dict[str, Any]]:
        folder = comps()
        return [{"code": item.code, "tesseract_code": item.tesseract_code, "name": item.display_name,
                 "installed": _model_installed(item, folder)} for item in _ocr_languages()]

    def start_task(label: str, work: Callable[[dict[str, Any]], str]) -> dict[str, Any]:
        with lock:
            if any(task["state"] == "running" for task in tasks.values()):
                raise ValueError("Another installation is still running. Wait for it to finish.")
            task_id = uuid.uuid4().hex[:12]
            task = {"id": task_id, "label": label, "state": "running", "message": "Starting…",
                    "output": "", "started": time.time()}
            tasks[task_id] = task

        def worker() -> None:
            try:
                message = work(task)
                task.update(state="done", message=message)
            except Exception as exc:  # noqa: BLE001 - reported to the user, never raised in the server
                task.update(state="failed", message=str(exc) or exc.__class__.__name__)

        threading.Thread(target=worker, name=f"nyx-tool-install-{task_id}", daemon=True).start()
        return task

    def package_work(tool: str) -> Callable[[dict[str, Any]], str]:
        commands = _package_commands(tool, system())

        def work(task: dict[str, Any]) -> str:
            for command in commands:
                final = list(command)
                if Path(final[0]).stem.casefold() == "winget":
                    final += WINGET_NONINTERACTIVE
                task["message"] = "Running: " + " ".join(final)
                code, text = run(final)
                task["output"] = (task["output"] + text)[-4000:]
                if code != 0:
                    raise RuntimeError(f"The installer stopped with code {code}. {text.strip()[-400:]}")
            return ("Installed. " + RESTART_NOTE) if not installed(tool) else "Installed and ready."
        return work

    def denied(request: Request) -> JSONResponse | None:
        return None if valid_session(request) else JSONResponse({"error": "invalid GUI session"}, status_code=403)

    @app.get("/api/tools")
    async def tools_status(request: Request):
        if (refusal := denied(request)) is not None:
            return refusal
        return {"platform": platform.system() or "Unknown", "tools": tool_rows(), "ocr_models": model_rows(),
                "restart_note": RESTART_NOTE,
                "running": next((task for task in tasks.values() if task["state"] == "running"), None)}

    @app.post("/api/tools/install")
    async def tools_install(request: Request):
        if (refusal := denied(request)) is not None:
            return refusal
        try:
            payload = await request.json()
            if payload.get("confirm") is not True:
                raise ValueError("Confirm the installation first.")
            tool = str(payload.get("tool") or "")
            if tool == "ocr_models":
                wanted = {str(code) for code in payload.get("languages") or []}
                languages = [item for item in _ocr_languages() if item.code in wanted or item.tesseract_code in wanted]
                if not languages or len(languages) != len(wanted):
                    raise ValueError("Choose languages from the list.")
                installer = ocr_model_installer or _install_ocr_model
                folder = comps()
                names = ", ".join(item.display_name for item in languages)
                return start_task(f"Language models: {names}",
                                  lambda task: " ".join(installer(item, folder) for item in languages))
            row = next((item for item in tool_rows() if item["id"] == tool), None)
            if row is None:
                raise ValueError("Unknown tool.")
            if not row["can_install"]:
                raise ValueError("SubNyx cannot install this here. Run the command shown instead.")
            if tool == "ocr_runtime" and row["method"] == "download":
                folder = comps()
                return start_task(row["name"], lambda task: (ocr_runtime_installer or _install_ocr_runtime)(folder))
            return start_task(row["name"], package_work(tool))
        except (TypeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/api/tools/install/{task_id}")
    async def tools_install_status(task_id: str, request: Request):
        if (refusal := denied(request)) is not None:
            return refusal
        task = tasks.get(task_id)
        if task is None:
            return JSONResponse({"error": "Unknown installation."}, status_code=404)
        return task
