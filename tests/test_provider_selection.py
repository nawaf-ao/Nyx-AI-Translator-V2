import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "Nyx-AI-Translator.py"

def load_module():
    spec = importlib.util.spec_from_file_location("nyx_provider_tests", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module

def unit(nyx, text="Hello"):
    return nyx.TranslationUnit(id="1", text=text, original_text=text)

def test_provider_aliases_are_backward_compatible():
    nyx = load_module()
    assert nyx.normalize_provider_alias("free:auto") == "free"
    assert nyx.normalize_provider_alias("free:google") == "google_free"
    assert nyx.normalize_provider_alias("ai:azure") == "azure"
    assert nyx.normalize_provider_alias("local:argos") == "argos"

def test_hierarchical_menu_selects_google_free(monkeypatch):
    nyx = load_module()
    answers = iter(["1", "2"])
    monkeypatch.setattr(nyx, "prompt", lambda *args, **kwargs: next(answers))
    assert nyx.choose_provider(nyx.default_config()) == "google_free"

def test_libretranslate_supports_keyless_server(monkeypatch):
    nyx = load_module()
    cfg = nyx.default_config()
    cfg["providers"]["libretranslate"]["base_url"] = "http://localhost:5000"
    captured = {}
    def fake(url, payload, **kwargs):
        captured.update(url=url, payload=payload)
        return {"translatedText": "?????"}
    monkeypatch.setattr(nyx, "json_http", fake)
    assert nyx.translate_libretranslate([unit(nyx)], "en", "ar", cfg) == {"1": "?????"}
    assert captured["url"] == "http://localhost:5000/translate"
    assert "api_key" not in captured["payload"]

def test_libretranslate_sends_optional_key(monkeypatch):
    nyx = load_module()
    cfg = nyx.default_config()
    cfg["providers"]["libretranslate"].update(base_url="https://example.test", api_key="secret")
    captured = {}
    def fake(url, payload, **kwargs):
        captured["payload"] = payload
        return {"translatedText": "?????"}
    monkeypatch.setattr(nyx, "json_http", fake)
    nyx.translate_libretranslate([unit(nyx)], "en", "ar", cfg)
    assert captured["payload"]["api_key"] == "secret"

def test_argos_uses_installed_offline_language_package(monkeypatch):
    nyx = load_module()
    class Translation:
        def translate(self, text): return "?????"
    class Language:
        def __init__(self, code): self.code = code
        def get_translation(self, target): return Translation()
    package = types.ModuleType("argostranslate")
    translate = types.ModuleType("argostranslate.translate")
    translate.get_installed_languages = lambda: [Language("en"), Language("ar")]
    package.translate = translate
    monkeypatch.setitem(sys.modules, "argostranslate", package)
    monkeypatch.setitem(sys.modules, "argostranslate.translate", translate)
    assert nyx.translate_argos([unit(nyx)], "en", "ar") == {"1": "?????"}

def test_argos_rejects_auto_source(monkeypatch):
    nyx = load_module()
    package = types.ModuleType("argostranslate")
    translate = types.ModuleType("argostranslate.translate")
    translate.get_installed_languages = lambda: []
    package.translate = translate
    monkeypatch.setitem(sys.modules, "argostranslate", package)
    monkeypatch.setitem(sys.modules, "argostranslate.translate", translate)
    try:
        nyx.translate_argos([unit(nyx)], "auto", "ar")
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "explicit source language" in str(exc)
