"""Phase 31 Gate 0 regression controls. All traffic and inference are synthetic."""

import asyncio
import logging
import multiprocessing
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
from unittest.mock import MagicMock
import urllib.request

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core, diagnostics
from nyx_ai_translator.agent import service
from nyx_ai_translator.agent.exchange import AgentTranslationExchange
from nyx_ai_translator.agent.jobs import launch_agent_worker
from nyx_ai_translator.benchmark.scoring import openrouter_judge
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.ocr import components
from nyx_ai_translator.pipeline import glossary, sentence_style
from nyx_ai_translator.pipeline.wrap_groups import internal_boundaries
from nyx_ai_translator.projects import cast_budget
from nyx_ai_translator.providers import backends, discovery, free
from nyx_ai_translator.reports import review_dispatch
from nyx_ai_translator.reports.review_layout import _place_on_word_edge
from nyx_ai_translator.subtitles.ass import set_ass_auto_base_direction
from phase31_support import (
    FIXTURES, ForbiddenAttempt, cue_signature, estimate_guard, inventory, source_hash,
)


def test_wrap_and_style_boundaries():
    assert internal_boundaries("a(b c)d", 5) == {2, 3, 4, 5}
    assert internal_boundaries("a(b c)d", 4) == set()
    assert internal_boundaries("(unclosed", 20) == set()
    assert _place_on_word_edge("Mira42", 3, set(), "", "") == 0
    assert _place_on_word_edge("Mira42", 4, set(), "", "") == 6
    assert _place_on_word_edge("Mira42", 3, {3}, "", "") == 3


def test_sentence_layout_and_translation_ids():
    mapping = core.parse_json_mapping('{"7":"<TAG_1>مرحبًا<TAG_2>"}', expected_ids=["7"])
    layouts = {}
    cfg = {"_runtime": {"sentence_layouts": layouts}}
    sentence_style.remember(cfg, "7", mapping["7"])
    sentence_style.remember(cfg, "7", mapping["7"])
    assert layouts == {"7": {("<TAG_1>", "<TAG_2>")}}
    with pytest.raises(ValueError, match=r"missing expected translation id\(s\): 8"):
        core.parse_json_mapping('{"7":"مرحبًا"}', expected_ids=["7", "8"])


@pytest.mark.parametrize("budget", [None, 0.01, 0.0])
@pytest.mark.parametrize(("answer", "rows"), [('{"rows":[[1,2]]}', [[1, 2]]), ("{", []), ("{}", [])])
def test_benchmark_retries(monkeypatch, budget, answer, rows):
    calls = []

    def fake_http(url, payload, *, headers, max_retries):
        calls.append(max_retries)
        return {"choices": [{"message": {"content": answer}}], "usage": {"prompt_tokens": 5}}

    monkeypatch.setattr(core, "json_http", fake_http)
    monkeypatch.setattr(cast_budget, "bounded_options", lambda *args: {})
    cfg = {"providers": {"openrouter": {"api_key": "fixture"}}}
    judge = openrouter_judge(cfg, "fixture", cast_budget=budget)
    if budget is None:
        with pytest.raises(ValueError, match="spending cap"):
            judge([])
        assert not calls
        return
    assert judge([]) == (rows, {"prompt_tokens": 5})
    assert calls == [0]


def test_configured_canary_redacted_from_diagnostics(tmp_path: Path):
    canary = "fictional gate zero credential"
    diagnostics.configure_diagnostics(tmp_path, {"providers": {"openrouter": {"api_key": canary}}})
    try:
        logging.getLogger("nyx").warning("gate-zero probe %s", canary)
        diagnostics.flush_diagnostics()
        logs = "\n".join((tmp_path / name).read_text(encoding="utf-8")
                         for name in ("nyx.log", "nyx-events.jsonl"))
        assert "gate-zero probe" in logs and "[REDACTED]" in logs
        assert canary not in logs
    finally:
        diagnostics.close_diagnostics()


@pytest.mark.parametrize(("provider", "adapter"), [
    ("openrouter", "openai_compatible"),
    ("ollama", "ollama"),
    ("local:ollama", "ollama"),
    ("local:argos", "argos"),
    ("local:libretranslate", "libretranslate"),
    ("local:openai-compatible", "openai_compatible"),
])
def test_real_router_stops_at_adapter(provider, adapter):
    # Keep the real router so an early translate_chunk spy cannot mask a missing adapter.
    route = core.translate_chunk
    with pytest.raises(ForbiddenAttempt, match=rf"^translation\.translate_{adapter}$"):
        with estimate_guard():
            route([TranslationUnit("1", "probe", "probe")], "en", "ar", provider, {})


def test_offline_argos_inference_is_guarded():
    with pytest.raises(ForbiddenAttempt, match="translation.translate_argos"):
        with estimate_guard():
            backends.translate_argos([], "en", "ar", normalize_language=core.normalize_language, cfg={})


@pytest.mark.parametrize(("owner", "name", "category"), [
    (core, "translate_chunk", "translation"),
    (core, "analyze_glossary_with_provider", "glossary"),
    (glossary, "analyze_glossary_ai", "glossary"),
    (core, "run_full_review", "review"),
    (review_dispatch, "review_step", "review"),
    (discovery, "discover_models", "discovery"),
    (service, "provider_health", "health"),
    (core, "json_http", "adapter"),
    (free, "json_get", "adapter"),
    (cast_budget, "json_get", "adapter"),
    (AgentTranslationExchange, "create_batch", "exchange"),
    (AgentTranslationExchange, "set_job_state", "exchange"),
    (AgentTranslationExchange, "cancel_job", "exchange"),
    (AgentTranslationExchange, "cancel_batch", "exchange"),
])
def test_swallowed_attempt_still_fails_without_echoing_arguments(owner, name, category):
    with pytest.raises(ForbiddenAttempt, match=rf"^{category}\.{name}$"):
        with estimate_guard():
            try:
                getattr(owner, name)("private test argument")
            except Exception:
                pass


def test_swallowed_durable_worker_launch_fails_guard(tmp_path, monkeypatch):
    # A regression in the guard must never launch an actual detached worker.
    monkeypatch.setattr(sys, "executable", str(tmp_path / "absent-python.exe"))
    with pytest.raises(ForbiddenAttempt, match=r"^process\.Popen$"):
        with estimate_guard():
            try:
                launch_agent_worker(tmp_path / "jobs.sqlite3", "synthetic")
            except Exception:
                pass
    assert inventory(tmp_path) == {}


@pytest.mark.parametrize("launch", [subprocess.Popen, subprocess.run])
def test_process_guard_blocks_imported_popen_and_run(launch):
    with pytest.raises(ForbiddenAttempt, match=r"^process\.Popen$"):
        with estimate_guard():
            launch(["synthetic-tool", "private argument"])


@pytest.mark.parametrize("name", [
    name for name in dir(os)
    if name.startswith(("spawn", "posix_spawn")) or name in {"startfile", "system"}
])
def test_os_launch_blocked(name):
    with pytest.raises(ForbiddenAttempt, match=rf"^process\.{name}$"):
        with estimate_guard():
            getattr(os, name)()


def test_multiprocessing_start_blocked():
    worker = multiprocessing.Process()
    with pytest.raises(ForbiddenAttempt, match=r"^process\.multiprocessing$"):
        with estimate_guard():
            worker.start()
    assert worker.pid is None


def test_fake_executable_is_exact_scoped_and_in_process():
    command = ["synthetic-tool", "--version"]
    factory = MagicMock()
    process = factory.return_value.__enter__.return_value
    process.communicate.return_value = (b"fixture", b"")
    process.poll.return_value = 0
    with pytest.raises(ForbiddenAttempt, match=r"^process\.Popen$"):
        with estimate_guard() as guard:
            with guard.fake_executable(command, factory):
                result = subprocess.run(command, capture_output=True, check=True)
                assert result.stdout == b"fixture"
            subprocess.Popen(command)
    factory.assert_called_once()


@pytest.mark.parametrize(("argv", "options"), [
    (["synthetic-tool", "--other"], {}),
    (["synthetic-tool"], {"shell": True}),
    (["synthetic-tool"], {"executable": "other"}),
])
def test_fake_executable_cannot_authorize_other_launches(argv, options):
    factory = MagicMock()
    with pytest.raises(ForbiddenAttempt, match=r"^process\.Popen$"):
        with estimate_guard() as guard, guard.fake_executable(["synthetic-tool"], factory):
            subprocess.Popen(argv, **options)
    factory.assert_not_called()


@pytest.mark.parametrize("daemon", [False, True])
def test_unfinished_thread_detected_before_patches_restore(daemon):
    # The join releases the worker deterministically, without a sleep or real I/O.
    release = threading.Event()
    original = core.json_http
    observed = []

    class Worker(threading.Thread):
        def run(self):
            release.wait()
            observed.append(core.json_http is not original)

        def join(self, timeout=None):
            release.set()
            super().join(timeout)

    worker = Worker(daemon=daemon)
    try:
        with pytest.raises(ForbiddenAttempt, match=r"^thread\.unfinished$"):
            with estimate_guard():
                worker.start()
    finally:
        worker.join()
    assert observed == [True]
    assert core.json_http is original


@pytest.mark.parametrize("stuck", [False, True])
def test_client_worker_finishing_after_loop_close(monkeypatch, stuck):
    from anyio._backends._asyncio import WorkerThread

    # Hold a real worker after it consumes the shutdown signal. Let the
    # guard's join finish it, or simulate exhausting the shared deadline.
    release = threading.Event()
    workers = []
    joins = []
    run = WorkerThread.run
    app = FastAPI()

    @app.get("/")
    def ping():
        workers.append(threading.current_thread())
        return "ok"

    def delayed_exit(worker):
        run(worker)
        release.wait(timeout=10)

    def join(worker, timeout=None):
        joins.append(timeout)
        if not stuck:
            release.set()
            threading.Thread.join(worker, timeout)

    monkeypatch.setattr(WorkerThread, "run", delayed_exit)
    monkeypatch.setattr(WorkerThread, "join", join)

    def exercise():
        with estimate_guard(), TestClient(app) as client:
            assert client.get("/").json() == "ok"

    try:
        if stuck:
            with pytest.raises(ForbiddenAttempt, match=r"^thread\.unfinished$"):
                exercise()
        else:
            exercise()
    finally:
        release.set()
        for worker in workers:
            threading.Thread.join(worker, timeout=2)
    assert len(joins) == 1 and 0 < joins[0] <= 2
    assert len(workers) == 1 and not workers[0].is_alive()


def test_gui_jobs_drained_while_guarded(tmp_path):
    started = threading.Event()
    release = threading.Event()

    class Jobs(GuiJobService):
        def shutdown(self):
            release.set()
            super().shutdown()

    def work():
        started.set()
        release.wait(timeout=5)
        return core.json_http

    with estimate_guard() as guard:
        jobs = guard.manage_jobs(Jobs(core.default_config, agent_exchange_db_path=tmp_path / "exchange.db"))
        guarded_http = core.json_http
        task = jobs._executor.submit(work)
        assert started.wait(timeout=5)
    assert task.done() and task.result() is guarded_http
    assert guarded_http is not core.json_http


def test_ocr_acquisition_has_a_separate_boundary(tmp_path):
    with pytest.raises(ForbiddenAttempt, match=r"^ocr\._open_url$"):
        with estimate_guard():
            components.download_component(components.model_spec("eng"), tmp_path / "eng", allow_download=True)
    assert inventory(tmp_path) == {}


@pytest.mark.parametrize("address", ["192.0.2.1", "127.0.0.1", "::1"])
@pytest.mark.parametrize("operation", ["connect", "connect_ex"])
def test_unregistered_connections_denied(address, operation):
    if address == "::1" and not socket.has_ipv6:
        pytest.skip("IPv6 sockets unavailable")
    family = socket.AF_INET6 if address == "::1" else socket.AF_INET
    with socket.socket(family) as sock, pytest.raises(ForbiddenAttempt, match=f"network.{operation}"):
        with estimate_guard():
            getattr(sock, operation)((address, 443))


def test_unknown_http_client_and_dns_are_blocked():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with pytest.raises(ForbiddenAttempt, match="network.connect"):
        with estimate_guard():
            opener.open("http://unregistered.invalid/")
    with pytest.raises(ForbiddenAttempt, match="network.getaddrinfo"):
        with estimate_guard():
            socket.getaddrinfo("unregistered.invalid", 80)


def test_async_connection_does_not_inherit_socketpair_permission():
    async def attempt():
        await asyncio.open_connection("127.0.0.1", 443)

    with pytest.raises(ForbiddenAttempt, match=r"^network\."):
        with estimate_guard():
            asyncio.run(attempt())


def test_listener_permission_expires():
    with pytest.raises(ForbiddenAttempt, match=r"^network\.create_connection$"):
        with estimate_guard() as guard:
            with guard.listener() as server:
                address = server.getsockname()
                with socket.create_connection(address, timeout=2) as client:
                    assert client.getpeername() == address
            socket.create_connection(address, timeout=2)


def test_asyncio_and_in_process_client():
    app = FastAPI()

    @app.get("/")
    async def ping():
        await asyncio.sleep(0)
        return {"ok": True}

    with estimate_guard():
        assert asyncio.run(ping()) == {"ok": True}
        with TestClient(app) as client:
            assert client.get("/").json() == {"ok": True}


@pytest.mark.parametrize(("ext", "section"), [("ass", "[V4+ Styles]"), ("ssa", "[V4 Styles]")])
def test_rtl_auto_direction_only_changes_fixture_style_encoding(ext, section):
    text = (FIXTURES / f"ten.{ext}").read_text(encoding="utf-8")
    style = next(line for line in text.splitlines() if line.startswith("Style:"))
    assert section in text and style.startswith(f"Style: Veil-{ext.upper()},")
    assert style.endswith(",1")
    updated, count = set_ass_auto_base_direction(text)
    assert count == 1
    assert updated == text.replace(style, style[:-1] + "-1")
    assert set_ass_auto_base_direction(updated) == (updated, 0)


@pytest.mark.parametrize("ext", ["srt", "ass", "ssa", "vtt"])
def test_ten_cue_inspection_preserves_source(tmp_path, ext):
    source = tmp_path / f"ten.{ext}"
    shutil.copyfile(FIXTURES / source.name, source)
    original = source_hash(source)
    before = inventory(tmp_path)

    def timestamp(second):
        if ext in ("ass", "ssa"):
            return f"0:00:{second:02}.00"
        return f"00:00:{second:02},000"

    expected = tuple(
        (str(i), {"srt": str(100 + i), "vtt": f"card-{i}"}.get(ext),
         timestamp(i * 2 - 1), timestamp(i * 2))
        for i in range(1, 11)
    )
    with estimate_guard():
        assert cue_signature(source) == expected
        text = source.read_text(encoding="utf-8")
        assert "هل وصلت، Mira 42؟" in text and "Café" in text and "<TAG_37>" in text
        assert text.count(f"Beacon-{ext.upper()}-") == 10
        assert core.estimate_file(source)["units"] == 10
        assert cue_signature(source) == expected
    assert source_hash(source) == original
    assert inventory(tmp_path) == before
