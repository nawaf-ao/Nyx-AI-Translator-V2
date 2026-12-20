import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "Nyx-AI-Translator.py"


def load_module():
    spec = importlib.util.spec_from_file_location("nyx_ai_translator_checkpoint", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_checkpoint_roundtrip_records_input_hash_and_translations(tmp_path):
    nyx = load_module()
    source = tmp_path / "demo.en.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    checkpoint = tmp_path / "demo.state.json"

    nyx.save_checkpoint(checkpoint, source, "en", "ar", "openrouter", "model-a", {"1": "مرحبا"}, warnings=["warn"])
    loaded = nyx.load_checkpoint(checkpoint)

    assert loaded["input_sha256"] == nyx.file_sha256(source)
    assert loaded["translations"] == {"1": "مرحبا"}
    assert loaded["warnings"] == ["warn"]
    assert list(tmp_path.glob(f".{checkpoint.name}.*.tmp")) == []


def test_subtitle_output_is_utf8_bom_and_leaves_no_atomic_temp_file(tmp_path):
    nyx = load_module()
    output = tmp_path / "demo.ar.srt"
    nyx.write_subtitle_text(output, "1\n00:00:01,000 --> 00:00:02,000\nمرحبا\n")
    assert output.read_bytes().startswith(b"\xef\xbb\xbf")
    assert "مرحبا" in output.read_text(encoding="utf-8-sig")
    assert list(tmp_path.glob(f".{output.name}.*.tmp")) == []


def test_translate_subtitle_file_resume_skips_completed_units(tmp_path, monkeypatch):
    nyx = load_module()
    monkeypatch.setattr(nyx, "translation_contract_fingerprint", lambda *args, **kwargs: "")
    sub = tmp_path / "demo.en.srt"
    sub.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nHello\n\n"
        "2\n00:00:03,000 --> 00:00:04,000\nWorld\n",
        encoding="utf-8",
    )
    checkpoint_dir = tmp_path / ".nyx-progress"
    checkpoint = nyx.checkpoint_path_for(sub, checkpoint_dir)
    cfg = nyx.default_config()
    # Balanced now gives prompt models smart context (Phase 23 F10), which changes the
    # checkpoint context fingerprint; this test is about resume, so keep context off.
    cfg["general"]["context_memory"] = "none"
    cfg["_runtime"] = {"explicit_quality_controls": ["context_memory"]}
    nyx.save_checkpoint(
        checkpoint, sub, "en", "ar", "openrouter",
        nyx.provider_model_name("openrouter", cfg), {"1": "مرحبا"},
    )
    seen_units = []

    def fake_translate_units(units, source_language, target_language, provider, cfg, retry_smaller=False, progress=None, context_state=None, max_chars=None, checkpoint_callback=None, usage=None, **kwargs):
        seen_units.extend(unit.id for unit in units)
        return {"2": "العالم"}

    monkeypatch.setattr(nyx, "translate_units", fake_translate_units)

    out = nyx.translate_subtitle_file(
        sub,
        "en",
        "ar",
        "openrouter",
        cfg,
        overwrite=True,
        resume=True,
        checkpoint_dir=checkpoint_dir,
    )

    assert seen_units == ["2"]
    text = out.read_text(encoding="utf-8")
    assert "مرحبا" in text
    assert "العالم" in text
    assert nyx.load_checkpoint(checkpoint)["translations"] == {"1": "مرحبا"}
    loaded = nyx.load_checkpoint(nyx.checkpoint_path_for(sub, checkpoint_dir, "ar"))
    assert loaded["translations"] == {"1": "مرحبا", "2": "العالم"}


def test_checkpoint_rejects_changed_model_or_translation_contract(tmp_path):
    nyx = load_module()
    source = tmp_path / "demo.srt"
    source.write_text("subtitle", encoding="utf-8")
    checkpoint = tmp_path / "state.json"
    nyx.save_checkpoint(
        checkpoint, source, "en", "ar", "openrouter", "model-a", {"1": "مرحبا"},
        contract_fingerprint="contract-a",
    )

    assert nyx.compatible_checkpoint(
        checkpoint, source, "en", "ar", "openrouter",
        model="model-a", contract_fingerprint="contract-a",
    )
    assert not nyx.compatible_checkpoint(
        checkpoint, source, "en", "ar", "openrouter",
        model="model-b", contract_fingerprint="contract-a",
    )
    assert not nyx.compatible_checkpoint(
        checkpoint, source, "en", "ar", "openrouter",
        model="model-a", contract_fingerprint="contract-b",
    )
def test_translate_subtitle_file_ignores_checkpoint_with_different_input_hash(tmp_path, monkeypatch):
    nyx = load_module()
    sub = tmp_path / "demo.en.srt"
    sub.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    checkpoint_dir = tmp_path / ".nyx-progress"
    checkpoint = nyx.checkpoint_path_for(sub, checkpoint_dir)
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_text('{"input_sha256": "wrong", "translations": {"1": "قديم"}}', encoding="utf-8")
    seen_units = []

    def fake_translate_units(units, source_language, target_language, provider, cfg, retry_smaller=False, progress=None, context_state=None, max_chars=None, checkpoint_callback=None, usage=None, **kwargs):
        seen_units.extend(unit.id for unit in units)
        return {"1": "جديد"}

    monkeypatch.setattr(nyx, "translate_units", fake_translate_units)

    out = nyx.translate_subtitle_file(
        sub,
        "en",
        "ar",
        "openrouter",
        nyx.default_config(),
        overwrite=True,
        resume=True,
        checkpoint_dir=checkpoint_dir,
    )

    assert seen_units == ["1"]
    assert "جديد" in out.read_text(encoding="utf-8")
