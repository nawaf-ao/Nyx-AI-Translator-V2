"""Phase 26: optional tools in Help (status and confirmed installs; nothing real is installed here)."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from nyx_ai_translator.gui.app import create_app


def make_client(tmp_path: Path, system: str = "windows", *, installed=None, package_manager=True, **extra):
    calls: list[list[str]] = []
    state = dict(installed or {"ffmpeg": False, "mkvtoolnix": False, "ocr_runtime": False})

    def runner(command):
        calls.append(command)
        return 0, "ok\n"

    options = {
        "command_runner": runner, "system_name": system, "components_dir": tmp_path / "ocr",
        "tool_probe": lambda tool: state.get(tool, False),
        "package_manager_probe": lambda _system: package_manager,
        **extra,
    }
    app = create_app(session_token="tools", job_db_path=tmp_path / "jobs.sqlite3", tools_options=options)
    client = TestClient(app, base_url="http://127.0.0.1")
    client.get("/")
    return client, calls, state


def wait(client: TestClient, task_id: str) -> dict:
    for _ in range(200):
        task = client.get(f"/api/tools/install/{task_id}").json()
        if task["state"] != "running":
            return task
        time.sleep(0.01)
    raise AssertionError("install task did not finish")


def test_tools_endpoints_need_the_session(tmp_path: Path) -> None:
    app = create_app(session_token="locked", job_db_path=tmp_path / "jobs.sqlite3")
    with TestClient(app, base_url="http://127.0.0.1") as anonymous:
        assert anonymous.get("/api/tools").status_code == 403
        assert anonymous.post("/api/tools/install", json={"tool": "ffmpeg", "confirm": True}).status_code == 403


def test_windows_status_lists_tools_models_and_install_methods(tmp_path: Path) -> None:
    client, calls, _ = make_client(tmp_path)
    data = client.get("/api/tools").json()
    rows = {row["id"]: row for row in data["tools"]}
    assert set(rows) == {"ffmpeg", "mkvtoolnix", "ocr_runtime"}
    assert rows["ffmpeg"]["method"] == "package-manager" and "Gyan.FFmpeg" in rows["ffmpeg"]["command"]
    assert "MoritzBunkus.MKVToolNix" in rows["mkvtoolnix"]["command"] and "FFmpeg" not in rows["mkvtoolnix"]["command"]
    assert rows["ocr_runtime"]["method"] == "download" and rows["ocr_runtime"]["can_install"]
    assert rows["ffmpeg"]["restart_needed"] and not rows["ocr_runtime"]["restart_needed"]
    assert any(model["tesseract_code"] == "eng" for model in data["ocr_models"])
    assert calls == []  # looking at the status never runs anything


def test_install_requires_confirmation_and_runs_only_the_engine_command(tmp_path: Path) -> None:
    client, calls, state = make_client(tmp_path)
    refused = client.post("/api/tools/install", json={"tool": "ffmpeg"})
    assert refused.status_code == 400 and calls == []
    task = client.post("/api/tools/install", json={"tool": "ffmpeg", "confirm": True}).json()
    done = wait(client, task["id"])
    assert done["state"] == "done" and "Close SubNyx and open it again" in done["message"]
    assert len(calls) == 1 and calls[0][1:5] == ["install", "--id", "Gyan.FFmpeg", "-e"]
    assert calls[0][-3:] == ["--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"]
    state["mkvtoolnix"] = True
    assert client.post("/api/tools/install", json={"tool": "nmap", "confirm": True}).status_code == 400


def test_linux_only_shows_the_command_and_never_runs_sudo(tmp_path: Path) -> None:
    client, calls, _ = make_client(tmp_path, "linux", package_manager=False)
    rows = {row["id"]: row for row in client.get("/api/tools").json()["tools"]}
    assert all(not row["can_install"] and row["method"] == "manual" for row in rows.values())
    assert "sudo apt install -y ffmpeg" in rows["ffmpeg"]["command"]
    assert "tesseract-ocr" in rows["ocr_runtime"]["command"]
    for tool in rows:
        response = client.post("/api/tools/install", json={"tool": tool, "confirm": True})
        assert response.status_code == 400 and "command shown" in response.json()["error"]
    assert calls == []


def test_ocr_runtime_and_models_use_the_verified_component_installers(tmp_path: Path) -> None:
    seen: list[str] = []
    client, calls, _ = make_client(
        tmp_path,
        ocr_runtime_installer=lambda folder: seen.append(f"runtime:{folder.name}") or "Reader ready.",
        ocr_model_installer=lambda language, folder: seen.append(f"model:{language.tesseract_code}") or "ok",
    )
    for invalid in (False, 1, "true", [], None):
        denied = client.post("/api/tools/install", json={"tool": "ocr_runtime", "confirm": invalid})
        assert denied.status_code == 400 and not seen
    runtime = wait(client, client.post("/api/tools/install", json={"tool": "ocr_runtime", "confirm": True}).json()["id"])
    assert runtime["state"] == "done" and seen == ["runtime:ocr"]
    codes = [model["code"] for model in client.get("/api/tools").json()["ocr_models"]][:2]
    models = wait(client, client.post("/api/tools/install", json={"tool": "ocr_models", "languages": codes, "confirm": True}).json()["id"])
    assert models["state"] == "done" and len(seen) == 3 and calls == []
    bad = client.post("/api/tools/install", json={"tool": "ocr_models", "languages": ["xx-not-real"], "confirm": True})
    assert bad.status_code == 400


def test_a_failed_install_reports_the_reason_and_one_install_runs_at_a_time(tmp_path: Path) -> None:
    import threading
    release = threading.Event()

    def slow_runner(command):
        release.wait(5)
        return 1, "winget: package not found"

    client, _, _ = make_client(tmp_path, command_runner=slow_runner)
    first = client.post("/api/tools/install", json={"tool": "ffmpeg", "confirm": True}).json()
    second = client.post("/api/tools/install", json={"tool": "mkvtoolnix", "confirm": True})
    assert second.status_code == 400 and "still running" in second.json()["error"]
    release.set()
    failed = wait(client, first["id"])
    assert failed["state"] == "failed" and "code 1" in failed["message"] and "package not found" in failed["output"]
