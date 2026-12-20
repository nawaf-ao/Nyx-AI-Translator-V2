"""Exercise real folder runs and checkpoints, with all paid calls stubbed."""
import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.pipeline.folder_workers import worker_limit
from nyx_ai_translator.pipeline.scheduler import AdaptiveConcurrencyController


def season(root, count):
    root.mkdir()
    for i in range(count):
        (root / f"episode{i}.srt").write_text(
            f"1\n00:00:03,000 --> 00:00:06,000\nThe lighthouse shines {i}.\n\n", encoding="utf8"
        )
    return root


@pytest.mark.parametrize("limit", [2, 4])
def test_episode_isolation_with_real_pipeline(tmp_path, monkeypatch, limit):
    cfg = core.default_config()
    cfg["general"].update(episode_workers=limit, parallel=4, context_memory="smart")
    cfg["providers"]["openrouter"]["api_key"] = "offline"
    folder = season(tmp_path / "season", limit)
    barrier = threading.Barrier(limit, timeout=10)
    calls = []
    notes = []

    def http(url, payload, **kw):
        message = payload["messages"][1]["content"]
        data = json.loads(message.split("Translate all subtitle text:\n")[-1])
        i = next(n for n in range(limit) if f"shines {n}." in message)
        calls.append((i, message, kw.get("concurrency_controller")))
        barrier.wait()
        return {"choices": [{"message": {"content": json.dumps({str(data[0]["id"]): f"تضيء المنارة {i}."})}}]}

    monkeypatch.setattr(core, "json_http", http)
    res = core.translate_folder(folder, "en", "ar", "openrouter", cfg, resume=True, progress=notes.append)
    assert len(calls) == limit, (res, notes)
    assert all(x.status.startswith("completed") for x in res), res
    assert len({id(c[2]) for c in calls}) == 1
    assert calls[0][2].max_limit == limit
    assert len(list((folder / ".nyx-runs" / "checkpoints").glob("*/*.json"))) == limit
    for i, result in enumerate(res):
        assert result.input_path.name == f"episode{i}.srt"
        assert f"المنارة {i}." in result.output_path.read_text(encoding="utf-8-sig")
    assert cfg["general"]["parallel"] == 4
    assert "folder_controller" not in cfg.get("_runtime", {})


def test_isolated_failure_and_explicit_retry(tmp_path, monkeypatch):
    cfg = core.default_config()
    folder = season(tmp_path / "season", 4)
    seen = []

    def attempt(path, source, target, provider, config, **kw):
        seen.append(path.name)
        if path.stem == "episode1" and seen.count(path.name) == 1:
            raise RuntimeError("simulated failure")
        out = path.with_suffix(".ar.srt")
        out.write_text("1\n00:00:03,000 --> 00:00:06,000\nتضيء المنارة.\n\n", encoding="utf8")
        return out

    monkeypatch.setattr(core, "translate_input_file", attempt)
    res = core.translate_folder(folder, "en", "ar", "openrouter", cfg)
    assert [r.status for r in res] == ["completed", "failed", "completed", "completed"]
    resumed = core.translate_folder(folder, "en", "ar", "openrouter", cfg,
                                    include_paths=[res[1].input_path])
    assert [r.status for r in resumed] == ["completed"]
    assert len(seen) == 5 and seen.count("episode1.srt") == 2


def test_controls_and_collision_fallback():
    cfg = core.default_config()
    files = [Path("first.en.srt"), Path("second.srt")]
    assert worker_limit(files, "openrouter", cfg, str)[0] == 2
    assert worker_limit(files, "agent_assisted", cfg, str)[0] == 1
    assert worker_limit(files, "openrouter", cfg, lambda p: "shared")[0] == 1
    cfg["general"]["series_memory"] = True
    assert worker_limit(files, "openrouter", cfg, str)[0] == 1
    for invalid in [True, 0, 5, 2.1]:
        with pytest.raises(ValueError, match="episode_workers"):
            GuiJobSpec(input_path="episodes", episode_workers=invalid)
    spec = GuiJobSpec.from_mapping(dict(input_path="episodes", input_mode="folder", episode_workers=3))
    assert GuiJobService._configured_copy(spec, cfg)["general"]["episode_workers"] == 3


def test_shared_request_interval_and_rate_limit():
    gate = AdaptiveConcurrencyController(4, request_interval=0.035)
    gate.acquire()
    start = time.monotonic()
    gate.acquire()
    assert time.monotonic() - start >= .025
    gate.record_rate_limit(0.01)
    gate.record_success()
    assert gate.current_limit == 2


def test_interrupted_run_resumes_unfinished_files(tmp_path, monkeypatch):
    cfg = core.default_config()
    folder = season(tmp_path / "season", 5)
    barrier = threading.Barrier(2, timeout=10)
    interrupted = True

    def attempt(path, *args, **kw):
        if interrupted:
            barrier.wait()
            raise core.BatchControlSignal("pause")
        out = path.with_suffix(".ar.srt")
        out.write_text("1\n00:00:03,000 --> 00:00:06,000\nتضيء المنارة.\n\n", encoding="utf8")
        return out

    monkeypatch.setattr(core, "translate_input_file", attempt)
    with pytest.raises(core.BatchControlSignal):
        core.translate_folder(folder, "en", "ar", "openrouter", cfg)
    with sqlite3.connect(folder / ".nyx-runs" / "manifest.sqlite3") as db:
        run_id = db.execute("SELECT id FROM runs").fetchone()[0]
        assert db.execute("SELECT count(*) FROM jobs WHERE status='pending'").fetchone()[0] == 3
    db.close()
    interrupted = False
    res = core.translate_folder(folder, "en", "ar", "openrouter", cfg, resume_run=run_id)
    assert len(res) == 5 and all(r.status == "completed" for r in res)
