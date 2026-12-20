"""Minimal local-only HTTP bridge for Nyx's containerized Argos provider."""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import argostranslate.package
import argostranslate.translate


SOURCE = os.environ.get("ARGOS_FROM", "en").strip().lower()
TARGET = os.environ.get("ARGOS_TO", "ar").strip().lower()
MAX_BODY = 1_000_000


def installed_translation(source: str, target: str):
    languages = argostranslate.translate.get_installed_languages()
    source_language = next((item for item in languages if item.code == source), None)
    target_language = next((item for item in languages if item.code == target), None)
    if source_language is None or target_language is None:
        return None
    try:
        return source_language.get_translation(target_language)
    except Exception:
        return None


def ensure_package(source: str, target: str) -> None:
    if installed_translation(source, target) is not None:
        return
    argostranslate.package.update_package_index()
    package = next(
        (
            item
            for item in argostranslate.package.get_available_packages()
            if item.from_code == source and item.to_code == target
        ),
        None,
    )
    if package is None:
        raise RuntimeError(f"No Argos package is available for {source} -> {target}")
    argostranslate.package.install_from_path(package.download())
    if installed_translation(source, target) is None:
        raise RuntimeError(f"Argos package installation failed for {source} -> {target}")


ensure_package(SOURCE, TARGET)


class Handler(BaseHTTPRequestHandler):
    server_version = "NyxArgos/1.0"

    def log_message(self, format: str, *args) -> None:
        print(f"argos-http: {format % args}", flush=True)

    def send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        if self.path == "/health":
            self.send_json(200, {"status": "ready", "source": SOURCE, "target": TARGET})
        elif self.path == "/languages":
            self.send_json(200, {"languages": [SOURCE, TARGET]})
        else:
            self.send_json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        if self.path != "/translate":
            self.send_json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_BODY:
                raise ValueError("invalid request size")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            source = str(payload.get("source") or "").lower()
            target = str(payload.get("target") or "").lower()
            text = payload.get("q")
            if source != SOURCE or target != TARGET:
                raise ValueError(f"this container has only {SOURCE} -> {TARGET} installed")
            if not isinstance(text, str):
                raise ValueError("q must be a string")
            translation = installed_translation(source, target)
            if translation is None:
                raise RuntimeError("translation package is not ready")
            self.send_json(200, {"translatedText": translation.translate(text)})
        except ValueError as exc:
            self.send_json(400, {"error": str(exc)})
        except Exception as exc:
            self.send_json(500, {"error": str(exc)})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 5001), Handler).serve_forever()
