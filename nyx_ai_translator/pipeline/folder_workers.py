"""Bounded file concurrency for folder jobs. Each episode owns its translation state."""

from __future__ import annotations

import copy
import threading
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path
from typing import Any, Callable

from nyx_ai_translator.models import BatchResult
from nyx_ai_translator.pipeline.scheduler import (
    ADAPTIVE_CONCURRENCY_PROVIDERS,
    AdaptiveConcurrencyController,
)
from nyx_ai_translator.providers.routing import normalize_provider_alias
from nyx_ai_translator.reports.manifest import BatchManifest


def worker_limit(inputs, provider, cfg, output_key):
    """Keep stateful workflows and potentially colliding outputs in source order."""
    general = cfg["general"]
    requested = general.get("episode_workers", 2)
    if type(requested) is not int or not 1 <= requested <= 4:
        raise ValueError("episode_workers must be an integer from 1 to 4")
    if requested == 1 or len(inputs) < 2:
        return 1, ""
    providers = [provider, *(general.get("fallback_providers") or [])]
    if general.get("review_provider"):
        providers.append(general["review_provider"])
    if any(normalize_provider_alias(p) not in ADAPTIVE_CONCURRENCY_PROVIDERS for p in providers):
        return 1, "provider requires sequential files"
    if general.get("series_memory") or general.get("translation_memory"):
        return 1, "shared translation memory"
    if (cfg.get("ocr") or {}).get("enabled"):
        return 1, "shared OCR components"
    if len({output_key(p) for p in inputs}) != len(inputs):
        return 1, "overlapping output names"
    return min(requested, len(inputs)), ""


def run_files(
    inputs: list[Path], workers: int, manifest: BatchManifest, cfg: dict[str, Any],
    progress: Callable[[str], None] | None,
    translate: Callable[..., BatchResult | None],
) -> list[BatchResult]:
    if workers == 1:
        return [r for p in inputs if (r := translate(p, manifest, cfg, progress)) is not None]

    gate = AdaptiveConcurrencyController(
        workers, request_interval=float(cfg["general"].get("request_interval", 0))
    )
    stopped = threading.Event()
    progress_lock = threading.Lock()

    def worker(path: Path) -> BatchResult | None:
        if stopped.is_set():
            return None

        def notify(message: str) -> None:
            if progress:
                with progress_lock:
                    progress(f"[{path.name}] {message}")

        try:
            # Job controls are shared. Provider settings, history, and fallback events are not.
            local = copy.deepcopy({k: v for k, v in cfg.items() if k != "_runtime"})
            local["general"]["parallel"] = 1
            runtime = dict(cfg.get("_runtime") or {})
            for key in ("provider_notices", "fallback_events", "provider_model_fallbacks", "model_dialects"):
                if key in runtime:
                    runtime[key] = copy.deepcopy(runtime[key])
            runtime["folder_controller"] = runtime["adaptive_concurrency_controller"] = gate
            local["_runtime"] = runtime
            # SQLite connections belong to the thread that created them.
            with BatchManifest(manifest.path.parent, secrets=manifest.secrets) as db:
                db.owner = manifest.owner
                return translate(path, db, local, notify if progress else None)
        except BaseException:
            stopped.set()
            raise

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="nyx-episode") as pool:
        futures = [pool.submit(copy_context().run, worker, path) for path in inputs]
        return [r for f in futures if (r := f.result()) is not None]
