import csv
import importlib.util
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "Nyx-AI-Translator.py"


def load_module():
    spec = importlib.util.spec_from_file_location("nyx_phase4_contract", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


EXPECTED_OPTIONS = {
    "--check", "--install-deps", "--install-optional-deps", "--yes",
    "--subtitle", "--video", "--folder", "--recursive", "--skip-existing",
    "--overwrite-policy", "--run-dir", "--resume-run", "--track",
    "--subtitle-lang", "--from", "--to", "--provider", "--model",
    "--openrouter-sort", "--openrouter-provider-order", "--openrouter-no-fallbacks",
    "--reasoning-effort", "--parallel", "--request-interval", "--context-memory",
    "--estimate-cost", "--estimate-only", "--price-input-per-million",
    "--price-output-per-million", "--overwrite", "--resume", "--checkpoint-dir",
    "--translator-note", "--translator-note-text", "--review-csv", "--review-html",
    "--report-json",
}


EXPECTED_PROVIDER_ALIASES = {
    "agent-assisted": "agent_assisted", "agent:assisted": "agent_assisted",
    "agent:claude": "agent_assisted",
    "agent:codex": "agent_assisted",  # Phase 23 Gate 10: named in agent CLI help
    "free:auto": "free", "free:google": "google_free", "free:mymemory": "mymemory",
    "free:libretranslate": "libretranslate", "ai:openrouter": "openrouter",
    "ai:openai": "openai", "ai:gemini": "gemini", "ai:deepl": "deepl",
    "ai:google_cloud": "google_cloud", "ai:azure": "azure",
    "ai:custom-openai": "custom_openai",
    "local:ollama": "ollama", "local:argos": "argos",
    "local:libretranslate": "libretranslate",
    "local:openai-compatible": "custom_openai",
}


EXPECTED_REPORT_FIELDS = [
    "input_path", "status", "output_path", "attempts", "error_class", "error_message",
    "provider", "model", "request_count", "retry_count", "prompt_tokens",
    "completion_tokens", "total_tokens", "cost", "estimated_input_tokens",
    "estimated_output_tokens", "estimated_cost", "requested_parallel",
    "effective_parallel", "context_mode", "request_interval", "chunk_count",
    "adaptive_initial_limit", "adaptive_minimum_limit", "adaptive_final_limit",
    "rate_limit_events", "concurrency_reductions", "concurrency_recoveries",
    "global_cooldown_seconds",
]


def test_phase4_cli_option_contract():
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    observed = {token for token in result.stdout.split() if token.startswith("--")}
    assert EXPECTED_OPTIONS <= observed


def test_phase4_legacy_and_module_entry_points_have_same_help():
    legacy = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True, cwd=ROOT,
    )
    package = subprocess.run(
        [sys.executable, "-m", "nyx_ai_translator", "--help"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=True, cwd=ROOT,
    )
    legacy_options = {token for token in legacy.stdout.split() if token.startswith("--")}
    package_options = {token for token in package.stdout.split() if token.startswith("--")}
    assert legacy_options == package_options


def test_phase4_config_and_provider_contract():
    nyx = load_module()
    cfg = nyx.default_config()
    # Phase 5 may add top-level configuration without changing Phase 4's
    # provider contract.
    assert list(cfg) == [
        "schema_version",
        "general",
        "ocr",
        "projects",
        "providers",
    ]
    assert cfg["schema_version"] == nyx.CONFIG_SCHEMA_VERSION == 2
    assert set(cfg["providers"]) == {
        "free", "openrouter", "openai", "gemini", "deepl", "google_cloud",
        "azure", "libretranslate", "argos", "ollama", "custom_openai",
        "agent_assisted",
    }
    assert nyx.PROVIDER_ALIASES == EXPECTED_PROVIDER_ALIASES


def test_phase4_jobs_csv_schema_contract(tmp_path):
    nyx = load_module()
    source = tmp_path / "sample.en.srt"
    source.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
    manifest = nyx.BatchManifest(tmp_path / "reports")
    run_id = manifest.start_run({})
    manifest.seed_jobs(run_id, [source])
    manifest.finish_run(run_id)
    paths = nyx.write_batch_reports(manifest, run_id, html_path=False, json_path=True)
    with paths["csv"].open("r", encoding="utf-8", newline="") as handle:
        assert next(csv.reader(handle)) == EXPECTED_REPORT_FIELDS
    manifest.close()
