import importlib.util
import json
import pytest
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "Nyx-AI-Translator.py"


def load_module():
    spec = importlib.util.spec_from_file_location("nyx_ai_translator_phase3_security", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_recursive_redaction_covers_secret_fields_headers_and_urls():
    nyx = load_module()
    secret = "sk-phase3-super-secret"
    value = {
        "api_key": secret,
        "nested": [
            f"Authorization: Bearer {secret}",
            {"url": f"https://example.test/request?key={secret}&mode=test"},
        ],
    }

    redacted = nyx.redact_value(value, [secret])
    serialized = json.dumps(redacted)

    assert secret not in serialized
    assert redacted["api_key"] == "[REDACTED]"
    assert "Bearer [REDACTED]" in redacted["nested"][0]
    assert "key=[REDACTED]" in redacted["nested"][1]["url"]


def test_environment_provider_key_and_model_override_config_file(tmp_path, monkeypatch):
    nyx = load_module()
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps({
        "providers": {"openrouter": {"api_key": "file-key", "model": "file-model"}}
    }), encoding="utf-8")
    monkeypatch.setattr(nyx, "config_path", lambda: config_file)
    monkeypatch.setenv("OPENROUTER_API_KEY", "env-key")
    monkeypatch.setenv("OPENROUTER_MODEL", "env-model")

    cfg = nyx.load_config()

    assert cfg["providers"]["openrouter"]["api_key"] == "env-key"
    assert cfg["providers"]["openrouter"]["model"] == "env-model"


def test_invalid_config_is_not_silently_ignored(tmp_path, monkeypatch):
    nyx = load_module()
    config_file = tmp_path / "config.json"
    config_file.write_text("{not valid json", encoding="utf-8")
    monkeypatch.setattr(nyx, "config_path", lambda: config_file)

    with pytest.warns(RuntimeWarning, match="ignored invalid configuration"):
        cfg = nyx.load_config()

    assert str(config_file) in cfg["_runtime"]["config_warning"]


def test_config_save_is_atomic_and_does_not_persist_runtime_warnings(tmp_path, monkeypatch):
    nyx = load_module()
    config_file = tmp_path / "config.json"
    config_file.write_text('{"old": true}\n', encoding="utf-8")
    monkeypatch.setattr(nyx, "config_path", lambda: config_file)
    nyx.save_config({"general": {"default_provider": "free"}, "_runtime": {"config_warning": "temporary"}})
    saved = json.loads(config_file.read_text(encoding="utf-8"))
    assert saved == {
        "schema_version": nyx.CONFIG_SCHEMA_VERSION,
        "general": {"default_provider": "free"},
    }
    assert list(tmp_path.glob(".config.json.*.tmp")) == []


def test_cli_model_override_has_highest_precedence(tmp_path, monkeypatch):
    nyx = load_module()
    cfg = nyx.default_config()
    cfg["providers"]["openrouter"]["model"] = "env-model"
    subtitle = tmp_path / "sample.en.srt"
    subtitle.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    monkeypatch.setattr(nyx, "load_config", lambda: cfg)

    result = nyx.main([
        "--subtitle", str(subtitle), "--to", "ar", "--provider", "openrouter",
        "--model", "cli-model", "--estimate-only",
    ])

    assert result == 0
    assert cfg["providers"]["openrouter"]["model"] == "cli-model"


def test_fake_key_never_reaches_folder_artifacts_or_progress(tmp_path, monkeypatch):
    nyx = load_module()
    secret = "sk-" + "phase3-artifact-scan-secret"
    source = tmp_path / "input"
    source.mkdir()
    (source / "demo.en.srt").write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8"
    )
    reports = tmp_path / "reports"
    cfg = nyx.default_config()
    cfg["providers"]["openrouter"]["api_key"] = secret
    messages = []

    def fail_translation(*args, **kwargs):
        raise RuntimeError(
            f"Authorization: Bearer {secret}; request failed at "
            f"https://example.test/translate?key={secret}&mode=test"
        )

    monkeypatch.setattr(nyx, "translate_input_file", fail_translation)
    results = nyx.translate_folder(
        source, "en", "ar", "openrouter", cfg,
        overwrite_policy="always", skip_existing=False,
        run_dir=reports, report_json=True, review_html=True,
        progress=messages.append,
    )

    assert results[0].status == "failed"
    assert all(secret not in message for message in messages)
    artifact_bytes = b"".join(path.read_bytes() for path in reports.rglob("*") if path.is_file())
    assert secret.encode() not in artifact_bytes
    assert b"[REDACTED]" in artifact_bytes
