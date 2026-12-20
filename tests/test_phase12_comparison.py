from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.projects import ComparisonManager, ProjectStore


def sample_srt(count: int = 10) -> str:
    return "\n".join(
        f"{index}\n00:00:{index:02d},000 --> 00:00:{index:02d},900\nCue {index}: Luffy and Nami\n"
        for index in range(1, count + 1)
    )


def test_comparison_plan_is_bounded_and_uses_identical_cues(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "One Piece")
    source = tmp_path / "ten.en.srt"
    source.write_text(sample_srt(), encoding="utf-8")
    manager = ComparisonManager(store)
    plan = manager.plan(
        source, ["free:google", "free:mymemory", "openrouter"],
        target_language="ar", cue_count=10,
    )
    assert len(plan.cue_ids) == 10
    assert plan.routes == ("google_free", "mymemory", "openrouter")
    assert plan.request_estimates["google_free"] == 10
    assert plan.request_estimates["openrouter"] == 1
    sample = manager.create_sample(plan)
    assert sample.read_text(encoding="utf-8-sig").count("-->") == 10
    manager.register(plan)
    manager.attach_job(plan.comparison_id, "google_free", "job-google")
    manager.attach_job(plan.comparison_id, "mymemory", None, "isolated failure")
    rows = manager.get(plan.comparison_id)[0]["results"]
    assert {row["status"] for row in rows} == {"queued", "failed", "pending"}


def test_comparison_api_requires_confirmation_and_isolates_failures(tmp_path: Path) -> None:
    store = ProjectStore.create(tmp_path, "One Piece")
    source = tmp_path / "ten.en.srt"
    source.write_text(sample_srt(), encoding="utf-8")

    def translator(
        path: Path, _source: str, target: str, provider: str, _cfg: dict, **_kwargs
    ) -> Path:
        if provider == "mymemory":
            raise RuntimeError("simulated route failure")
        output = path.with_name(f"{path.stem}.{provider}.{target}.srt")
        output.write_text(path.read_text(encoding="utf-8-sig"), encoding="utf-8-sig")
        return output

    config = core.default_config()
    app = create_app(
        session_token="compare",
        config_loader=lambda: config,
        translator=translator,
        job_db_path=tmp_path / "jobs.sqlite3",
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        planned = client.post("/api/projects/comparisons/plan", json={
            "project_path": str(store.path),
            "source_path": str(source),
            "routes": ["free:google", "free:mymemory"],
            "target_language": "ar",
            "cue_count": 10,
        })
        assert planned.status_code == 200
        assert planned.json()["estimated_requests"] == 20
        blocked = client.post("/api/projects/comparisons/start", json={
            "token": planned.json()["token"], "confirmed": False,
        })
        assert blocked.status_code == 400

        # A rejected confirmation does not consume the plan or submit a job.
        started = client.post("/api/projects/comparisons/start", json={
            "token": planned.json()["token"], "confirmed": True,
        })
        assert started.status_code == 200
        comparison_id = started.json()["comparison_id"]
        deadline = time.monotonic() + 3
        results = []
        while time.monotonic() < deadline:
            response = client.get("/api/projects/comparisons", params={
                "path": str(store.path), "comparison_id": comparison_id,
            })
            results = response.json()["comparisons"][0]["results"]
            if all(row["status"] in {"completed", "completed-with-warnings", "failed"} for row in results):
                break
            time.sleep(0.03)
        statuses = {row["route"]: row["status"] for row in results}
        assert statuses["google_free"].startswith("completed")
        assert statuses["mymemory"] == "failed"
        assert next(row for row in results if row["route"] == "google_free")["output_path"]
        assert next(row for row in results if row["route"] == "mymemory")["error"]

        rated = client.post("/api/projects/comparisons/rate", json={
            "project_path": str(store.path),
            "comparison_id": comparison_id,
            "route": "google_free",
            "rating": 5,
            "set_project_default": True,
        })
        assert rated.status_code == 200
        assert store.load().defaults.provider == "google_free"
