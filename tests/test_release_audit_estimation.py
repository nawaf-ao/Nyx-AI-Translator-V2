from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.providers.routing import route_translation
from phase31_support import FIXTURES


def test_external_sup_estimate_uses_local_ocr_text_without_provider_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "sample.sup"
    source.write_bytes(b"PG")
    def recognize(_source, output_base, *_args, **_kwargs):
        assert output_base.parent != tmp_path
        recognized = output_base.with_suffix(".ocr.en.srt")
        core.ownership.write_output(recognized, (FIXTURES / "ten.srt").read_bytes())
        return SimpleNamespace(artifacts={"source_srt": recognized})

    monkeypatch.setattr("nyx_ai_translator.ocr.pipeline.run_native_pgs_ocr", recognize)
    cfg = core.default_config()
    cfg["ocr"].update(enabled=True, language="English")

    with core.prepare_estimate_input(source, cfg) as prepared:
        assert prepared.workspace == prepared.path.parent
        assert core.estimate_file(prepared.path, input_encoding=prepared.input_encoding)["units"] == 10
    assert not prepared.path.exists()


def test_external_sup_estimate_refuses_unidentified_visible_language(tmp_path: Path) -> None:
    source = tmp_path / "sample.sup"
    source.write_bytes(b"PG")
    cfg = core.default_config()
    cfg["ocr"].update(enabled=True, language="auto")

    with pytest.raises(RuntimeError, match="no reliable language metadata"):
        with core.prepare_estimate_input(source, cfg):
            pytest.fail("unexpected prepared subtitle")


@pytest.mark.parametrize("default", ["auto", "", "unknown", "ollama"])
def test_invalid_or_disabled_default_never_selects_free(default):
    cfg = core.default_config()
    cfg["general"]["default_provider"] = default
    cfg["providers"]["ollama"]["enabled"] = False
    with pytest.raises((ValueError, RuntimeError), match="default|Unsupported|disabled"):
        route_translation("auto", cfg, {"free": lambda: pytest.fail("unexpected free dispatch")})


@pytest.mark.parametrize("default", [
    "free", "openrouter", "openai", "gemini", "deepl", "azure", "google_cloud",
    "libretranslate", "local:ollama", "argos", "custom_openai",
])
def test_automatic_provider_uses_only_the_configured_default(default):
    cfg = core.default_config()
    cfg["general"]["default_provider"] = default
    name = default.removeprefix("local:")
    cfg["providers"][name]["enabled"] = True
    backends = {"free": lambda: pytest.fail("unexpected free dispatch"), name: lambda: {"1": name}}
    assert route_translation("auto", cfg, backends) == {"1": name}
