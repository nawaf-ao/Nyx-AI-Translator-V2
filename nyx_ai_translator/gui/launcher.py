"""Launch the SubNyx localhost GUI and open it in the user's browser."""

from __future__ import annotations

import argparse
import logging
import secrets
import socket
import sqlite3
import sys
import threading
import webbrowser
from dataclasses import dataclass
from pathlib import Path

from nyx_ai_translator import core
from nyx_ai_translator.diagnostics import (
    configure_diagnostics,
    default_log_directory,
    diagnostic_context,
    new_run_id,
    record_event,
)


@dataclass(frozen=True)
class LaunchSettings:
    host: str
    port: int
    url: str
    session_token: str


def configure_rotating_log(log_dir: Path, cfg: dict | None = None) -> Path:
    """Compatibility wrapper for the historical GUI log configuration."""
    paths = configure_diagnostics(log_dir, cfg)
    logger = logging.getLogger("nyx.gui")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    for handler in logging.getLogger("nyx").handlers:
        logger.addHandler(handler)
    logger.propagate = False
    record_event(
        "gui",
        "gui.launcher.starting",
        stage="startup",
        status="started",
        version=core.VERSION,
    )
    return paths.human_log


def available_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as handle:
        handle.bind(("127.0.0.1", 0))
        return int(handle.getsockname()[1])


def build_launch_settings(port: int = 0) -> LaunchSettings:
    selected = port or available_port()
    if not 1 <= selected <= 65535:
        raise ValueError("GUI port must be between 1 and 65535")
    return LaunchSettings("127.0.0.1", selected, f"http://127.0.0.1:{selected}/", secrets.token_urlsafe(32))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Launch the local SubNyx web GUI")
    parser.add_argument("--port", type=int, default=0, help="Expert port override; default chooses a free local port")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the default browser automatically")
    args = parser.parse_args(argv)
    try:
        import uvicorn
    except ImportError:
        parser.error("SubNyx GUI dependencies are missing; install nyx-ai-translator[gui]")
    from .app import create_app

    settings = build_launch_settings(args.port)
    data_directory = core.config_dir()
    database_error = (
        "SubNyx could not initialize the GUI job database. Check available space and write access "
        "to the SubNyx configuration folder and gui-jobs.sqlite3. Close other SubNyx windows and retry. "
        "If this persists, keep the database for recovery."
    )
    try:
        # Create the private profile before logging, which may use NYX_LOG_DIR.
        data_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        print(database_error, file=sys.stderr)
        return 1
    cfg = core.load_config()
    configure_rotating_log(default_log_directory(data_directory), cfg)
    with diagnostic_context(run_id=new_run_id()):
        record_event(
            "gui",
            "gui.server.starting",
            stage="startup",
            status="started",
            version=core.VERSION,
            platform=core.platform.system(),
        )
        try:
            app = create_app(
                session_token=settings.session_token,
                job_db_path=data_directory / "gui-jobs.sqlite3",
            )
        except sqlite3.DatabaseError:
            print(database_error, file=sys.stderr)
            return 1
        if not args.no_browser:
            threading.Timer(0.8, lambda: webbrowser.open(settings.url)).start()
        print(f"SubNyx GUI: {settings.url}", flush=True)
        uvicorn.run(app, host=settings.host, port=settings.port, log_level="warning", access_log=False)
        record_event(
            "gui",
            "gui.server.stopped",
            stage="shutdown",
            status="completed",
            version=core.VERSION,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
