import importlib.util
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "Nyx-AI-Translator.py"


def load_module():
    spec = importlib.util.spec_from_file_location("nyx_ai_translator_scheduler", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_translate_units_splits_failed_chunk_until_single_units(monkeypatch):
    nyx = load_module()
    units = [
        nyx.TranslationUnit(id="1", text="Hello", original_text="Hello"),
        nyx.TranslationUnit(id="2", text="World", original_text="World"),
    ]
    calls = []

    def fake_translate_chunk(chunk, source_language, target_language, provider, cfg, progress=None, context_state=None, usage=None):
        calls.append([unit.id for unit in chunk])
        if len(chunk) > 1:
            raise ValueError("missing expected translation id(s): 2")
        return {chunk[0].id: f"AR-{chunk[0].text}"}

    monkeypatch.setattr(nyx, "translate_chunk", fake_translate_chunk)

    result = nyx.translate_units(units, "en", "ar", "openrouter", nyx.default_config())

    assert result == {"1": "AR-Hello", "2": "AR-World"}
    # Phase 24 Gate 3 ladder: the same batch once more (with the validator's reason), then halves.
    assert calls == [["1", "2"], ["1", "2"], ["1"], ["2"]]


def test_translate_units_updates_context_state_after_successful_chunks(monkeypatch):
    nyx = load_module()
    units = [
        nyx.TranslationUnit(id="1", text="First", original_text="First"),
        nyx.TranslationUnit(id="2", text="Second", original_text="Second"),
    ]
    state = nyx.ContextState(context_token_budget=500)

    def fake_translate_chunk(chunk, source_language, target_language, provider, cfg, progress=None, context_state=None, usage=None):
        assert context_state is state
        return {unit.id: f"AR-{unit.text}" for unit in chunk}

    monkeypatch.setattr(nyx, "translate_chunk", fake_translate_chunk)

    result = nyx.translate_units(units, "en", "ar", "openrouter", nyx.default_config(), context_state=state, max_chars=1)

    assert result == {"1": "AR-First", "2": "AR-Second"}
    assert state.previous_pairs == [(["First"], ["AR-First"]), (["Second"], ["AR-Second"])]


def test_translate_units_reports_split_retry_progress(monkeypatch):
    nyx = load_module()
    units = [
        nyx.TranslationUnit(id="1", text="Hello", original_text="Hello"),
        nyx.TranslationUnit(id="2", text="World", original_text="World"),
    ]
    messages = []

    def fake_translate_chunk(chunk, source_language, target_language, provider, cfg, progress=None, context_state=None, usage=None):
        if len(chunk) > 1:
            raise ValueError("bad structured output")
        return {chunk[0].id: f"AR-{chunk[0].text}"}

    monkeypatch.setattr(nyx, "translate_chunk", fake_translate_chunk)

    nyx.translate_units(units, "en", "ar", "openrouter", nyx.default_config(), progress=messages.append)

    assert any("splitting failed chunk" in msg for msg in messages)


def test_parallel_scheduler_merges_out_of_order_results_by_source_ids(monkeypatch):
    nyx = load_module()
    units = [nyx.TranslationUnit(str(i), f"Line {i}", f"Line {i}") for i in range(1, 7)]
    completed = []
    active = 0
    max_active = 0
    lock = threading.Lock()

    def fake_translate_chunk(chunk, source_language, target_language, provider, cfg, progress=None, context_state=None, usage=None):
        nonlocal active, max_active
        unit = chunk[0]
        with lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep({"1": 0.06, "2": 0.01, "3": 0.03}.get(unit.id, 0.005))
        with lock:
            active -= 1
            completed.append(unit.id)
        return {unit.id: f"AR-{unit.text}"}

    monkeypatch.setattr(nyx, "translate_chunk", fake_translate_chunk)
    scheduler_trace = {}
    result = nyx.translate_units(
        units, "en", "ar", "openrouter", nyx.default_config(),
        max_chars=1, parallel=3, context_mode="none", scheduler_trace=scheduler_trace,
    )

    assert list(result) == [unit.id for unit in units]
    assert completed[:3] != ["1", "2", "3"]
    assert max_active >= 2
    assert scheduler_trace["parallelized"] is True
    assert scheduler_trace["effective_parallel"] == 3
    assert scheduler_trace["chunk_count"] == 6


def test_parallel_scheduler_never_creates_more_workers_than_existing_batches(monkeypatch):
    nyx = load_module()
    units = [
        nyx.TranslationUnit(str(i), f"Short line {i}", f"Short line {i}")
        for i in range(1, 4)
    ]
    calls = []

    def fake_translate_chunk(chunk, source_language, target_language, provider, cfg, progress=None, context_state=None, usage=None):
        calls.append([unit.id for unit in chunk])
        return {unit.id: f"AR-{unit.text}" for unit in chunk}

    monkeypatch.setattr(nyx, "translate_chunk", fake_translate_chunk)
    trace = {}
    result = nyx.translate_units(
        units, "en", "ar", "openrouter", nyx.default_config(),
        max_chars=10_000, parallel=4, context_mode="none", scheduler_trace=trace,
    )

    assert list(result) == ["1", "2", "3"]
    assert calls == [["1", "2", "3"]]
    assert trace["chunk_count"] == 1
    assert trace["context_safe_worker_limit"] == 4
    assert trace["effective_parallel"] == 1
    assert trace["active_workers"] == 1
    assert trace["parallelized"] is False


def test_parallel_scheduler_uses_context_safe_caps_and_wave_snapshots(monkeypatch):
    nyx = load_module()
    assert nyx.effective_parallelism(8, "none", "openrouter") == 4
    assert nyx.effective_parallelism(8, "nearby", "openrouter") == 2
    assert nyx.effective_parallelism(8, "smart", "openrouter") == 1
    assert nyx.effective_parallelism(8, "full", "openrouter") == 1

    units = [nyx.TranslationUnit(str(i), f"Line {i}", f"Line {i}") for i in range(1, 5)]
    state = nyx.ContextState(context_token_budget=1000)
    observed_context_sizes = {}

    def fake_translate_chunk(chunk, source_language, target_language, provider, cfg, progress=None, context_state=None, usage=None):
        observed_context_sizes[chunk[0].id] = len(context_state.previous_pairs)
        return {chunk[0].id: f"AR-{chunk[0].text}"}

    monkeypatch.setattr(nyx, "translate_chunk", fake_translate_chunk)
    result = nyx.translate_units(
        units, "en", "ar", "openrouter", nyx.default_config(),
        context_state=state, max_chars=1, parallel=4, context_mode="nearby",
    )

    assert list(result) == ["1", "2", "3", "4"]
    assert observed_context_sizes == {"1": 0, "2": 0, "3": 2, "4": 2}
    assert [pair[0][0] for pair in state.previous_pairs] == ["Line 1", "Line 2", "Line 3", "Line 4"]


def test_smart_context_forces_sequential_translation(monkeypatch):
    nyx = load_module()
    units = [nyx.TranslationUnit(str(i), f"Line {i}", f"Line {i}") for i in range(1, 4)]
    state = nyx.ContextState(context_token_budget=1000)
    seen_context_sizes = []

    def fake_translate_chunk(chunk, source_language, target_language, provider, cfg, progress=None, context_state=None, usage=None):
        seen_context_sizes.append(len(context_state.previous_pairs))
        return {chunk[0].id: f"AR-{chunk[0].text}"}

    monkeypatch.setattr(nyx, "translate_chunk", fake_translate_chunk)
    nyx.translate_units(
        units, "en", "ar", "openrouter", nyx.default_config(),
        context_state=state, max_chars=1, parallel=4, context_mode="smart",
    )

    assert seen_context_sizes == [0, 1, 2]


def test_parallel_worker_usage_is_merged_without_shared_counters(monkeypatch):
    nyx = load_module()
    units = [nyx.TranslationUnit(str(i), f"Line {i}", f"Line {i}") for i in range(1, 5)]
    usage = nyx.ProviderUsage()

    def fake_translate_chunk(chunk, source_language, target_language, provider, cfg, progress=None, context_state=None, usage=None):
        usage.record("openrouter", "test-model", 0.25, {"usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "cost": 0.01}})
        return {chunk[0].id: f"AR-{chunk[0].text}"}

    monkeypatch.setattr(nyx, "translate_chunk", fake_translate_chunk)
    nyx.translate_units(
        units, "en", "ar", "openrouter", nyx.default_config(),
        max_chars=1, parallel=4, context_mode="none", usage=usage,
    )

    assert usage.as_dict() == {
        "provider": "openrouter", "model": "test-model", "request_count": 4,
        "missing_usage_requests": 0, "network_attempt_count": 4,
        "provider_request_counts": {"openrouter": 4},
        "elapsed_seconds": 1.0, "prompt_tokens": 40, "completion_tokens": 20,
        "total_tokens": 60, "cached_tokens": None, "cost": 0.04,
        "retry_count": 0, "retry_scope": "transport-only",
        "retry_categories": [], "retry_delays": [],
        "validation_split_count": 0, "protected_segment_fallback_count": 0,
        "semantic_review_cue_count": 0, "semantic_strict_retry_cue_count": 0,
        "style_alignment_span_count": 0,
        "output_guard_retry_cue_count": 0,
        "same_size_retry_count": 0,
        "unresolved_cue_ids": [],
    }


def test_adaptive_concurrency_reduces_once_per_wave_and_recovers_additively():
    nyx = load_module()
    now = [100.0]
    controller = nyx.AdaptiveConcurrencyController(
        4, success_threshold=2, clock=lambda: now[0],
    )
    live_trace = {}
    controller.attach_trace(live_trace)

    for _ in range(4):
        controller.acquire()
    controller.record_rate_limit(3.0)
    controller.record_rate_limit(2.0)  # Same wave: event counted, no second reduction.

    first_wave = controller.as_dict()
    assert first_wave["final_limit"] == 2
    assert first_wave["minimum_limit"] == 2
    assert first_wave["rate_limit_events"] == 2
    assert first_wave["reductions"] == 1
    assert first_wave["global_cooldown_seconds"] == 3.0
    assert live_trace == first_wave

    now[0] = 104.0
    controller.record_rate_limit(1.0)  # A later wave reduces 2 -> 1.
    second_wave = controller.as_dict()
    assert second_wave["final_limit"] == 1
    assert second_wave["minimum_limit"] == 1
    assert second_wave["reductions"] == 2
    assert second_wave["global_cooldown_seconds"] == 4.0

    now[0] = 106.0
    controller.record_success()
    controller.acquire()
    controller.record_success()
    assert controller.as_dict()["final_limit"] == 2
    assert controller.as_dict()["recoveries"] == 1

    controller.acquire()
    controller.record_success()
    controller.acquire()
    controller.record_success()
    assert controller.as_dict()["final_limit"] == 3
    assert controller.as_dict()["recoveries"] == 2

    zero_delay = nyx.AdaptiveConcurrencyController(4, clock=lambda: now[0])
    zero_delay.acquire()
    zero_delay.acquire()
    zero_delay.record_rate_limit(0.0)
    zero_delay.record_rate_limit(0.0)
    assert zero_delay.as_dict()["reductions"] == 1
    assert zero_delay.as_dict()["final_limit"] == 2

    extended_wave = nyx.AdaptiveConcurrencyController(4, clock=lambda: now[0])
    now[0] = 200.0
    extended_wave.acquire()
    extended_wave.acquire()
    extended_wave.acquire()
    extended_wave.record_rate_limit(1.0)
    extended_wave.record_rate_limit(5.0)  # A peer extends the same global cooldown.
    now[0] = 202.0
    extended_wave.record_rate_limit(1.0)
    assert extended_wave.as_dict()["reductions"] == 1
    now[0] = 206.0
    extended_wave.record_rate_limit(1.0)
    assert extended_wave.as_dict()["reductions"] == 2


def test_adaptive_concurrency_global_cooldown_blocks_other_workers():
    nyx = load_module()
    controller = nyx.AdaptiveConcurrencyController(2)
    controller.acquire()
    controller.record_rate_limit(0.08)
    acquired_after = []

    def wait_for_gate():
        started = time.monotonic()
        controller.acquire()
        acquired_after.append(time.monotonic() - started)
        controller.record_success()

    thread = threading.Thread(target=wait_for_gate)
    thread.start()
    time.sleep(0.02)
    assert acquired_after == []
    thread.join(timeout=1.0)

    assert not thread.is_alive()
    assert acquired_after[0] >= 0.05


@pytest.mark.parametrize("provider", ["openrouter", "gemini"])
def test_scheduler_trace_reports_adaptive_controller_state(monkeypatch, provider):
    nyx = load_module()
    units = [nyx.TranslationUnit(str(i), f"Line {i}", f"Line {i}") for i in range(1, 5)]

    def fake_translate_chunk(chunk, source_language, target_language, provider, cfg, progress=None, context_state=None, usage=None):
        controller = cfg["_runtime"]["adaptive_concurrency_controller"]
        assert controller.max_limit == 4
        return {chunk[0].id: f"AR-{chunk[0].text}"}

    monkeypatch.setattr(nyx, "translate_chunk", fake_translate_chunk)
    scheduler_trace = {}
    nyx.translate_units(
        units, "en", "ar", provider, nyx.default_config(),
        max_chars=1, parallel=4, context_mode="none", scheduler_trace=scheduler_trace,
    )

    assert scheduler_trace["adaptive_concurrency"] == {
        "enabled": True,
        "initial_limit": 4,
        "minimum_limit": 4,
        "final_limit": 4,
        "active_requests": 0,
        "rate_limit_events": 0,
        "reductions": 0,
        "recoveries": 0,
        "success_streak": 0,
        "global_cooldown_seconds": 0.0,
    }
