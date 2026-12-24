"""Terminal preferences and one-run provider choices, using isolated profiles and offline HTTP."""

import json
import os
from http.client import RemoteDisconnected
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest

from nyx_ai_translator import core, diagnostics
from nyx_ai_translator.gui.jobs import GuiJobService, GuiJobSpec
from nyx_ai_translator.providers.discovery import ProviderModel
from nyx_ai_translator.providers.protocol import PAYLOAD_HEADER
from phase31_support import estimate_guard, record_provider_requests


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "profile")
    vault = Mock()
    keys = {}
    vault.get.side_effect = lambda name: keys.get(name, "")
    vault.set.side_effect = keys.__setitem__
    monkeypatch.setattr(core.credential_store, "default_store", lambda: vault)
    cfg = core.default_config()
    cfg["general"].update(default_provider="openai", fallback_providers=["openrouter", "custom_openai"],
                          add_translator_note=False, best_review_model="saved/reviewer")
    cfg["projects"]["recent"] = ["project-one", "project-two"]
    for name in ("openai", "openrouter", "custom_openai"):
        cfg["providers"][name].update(enabled=True, api_key="synthetic-menu-credential",
                                      model="saved/model", base_url=f"https://{name}.invalid/v1")
    yield cfg
    diagnostics.close_diagnostics()


def _profile():
    return json.loads(core.config_path().read_text(encoding="utf-8"))


def _answers(monkeypatch, *values):
    answers = iter(values)
    monkeypatch.setattr("builtins.input", lambda message: next(answers))


@pytest.mark.parametrize("choices,quality", [
    (["7"], None), (["4", "6", "5", "7", "7"], None), (["4", "6", "x", "7", "7"], None),
    (["4", "6", "1", "7", "7"], "fast"), (["4", "6", "2", "7", "7"], "balanced"),
    (["4", "6", "3", "7", "7"], "refined"), (["4", "6", "4", "", "7", "7"], "best"),
])
@pytest.mark.parametrize("backups", [[], ["openrouter"], ["openrouter", "ollama", "custom_openai"]])
def test_menu_quality_only(monkeypatch, profile, choices, quality, backups):
    profile["general"].update(fallback_providers=backups, reviewer_consent=True, review_model="stored/model",
                              context="Stored context", translation_memory="stored.db")
    core.save_config(profile)
    expected = _profile()
    before = core.config_path().read_bytes()
    with estimate_guard():
        _answers(monkeypatch, *choices)
        assert core.main([]) == 0
        _answers(monkeypatch, "7")
        assert core.main([]) == 0
    if quality:
        expected["general"]["default_quality"] = quality
    else:
        assert core.config_path().read_bytes() == before
        assert not core.config_backup_path().exists()
    assert _profile() == expected
    assert core.load_config()["general"]["fallback_providers"] == backups


OVERRIDES = [
    "--fallback-provider", "deepl", "--fallback-provider", "google_free",
    "--reviewer-consent", "--review-model", "temporary/review", "--translation-memory", "temporary.db",
    "--model", "temporary/model", "--context", "Temporary context", "--openrouter-no-fallbacks",
    "--best-review-model", "temporary/best", "--ocr-components-dir", "temporary-ocr", "--ocr-install-runtime",
]


@pytest.mark.parametrize("reviewer", ["", "chosen/reviewer"])
def test_repeated_menu_edits_keep_command_overrides_out_of_profile(monkeypatch, profile, capsys, reviewer):
    core.save_config(profile)
    expected = _profile()
    _answers(monkeypatch, "4", "6", "1", "6", "4", reviewer, "2", "1", "2", "7", "7")
    with estimate_guard():
        assert core.main(OVERRIDES) == 0
    expected["general"].update(default_quality="best", default_provider="google_free")
    if reviewer:
        expected["general"]["best_review_model"] = reviewer
    assert _profile() == expected
    assert not core.load_config()["general"].get("reviewer_consent")
    output = capsys.readouterr()
    assert "synthetic-menu-credential" not in output.out + output.err + core.config_path().read_text("utf-8")


def test_model_and_ocr_edits_only_save_the_selected_fields(monkeypatch, profile):
    profile["ocr"]["enabled"] = True
    core.save_config(profile)
    expected = _profile()
    _answers(monkeypatch, "4", "4", "n", "5", "1", "1", "7", "7")
    with record_provider_requests(lambda req: pytest.fail("unexpected provider request")) as sent:
        monkeypatch.setattr(core.provider_discovery, "discover_models",
                            lambda *args, **kwargs: [ProviderModel("chosen/model", "Chosen", "openrouter")])
        assert core.main(OVERRIDES) == 0
    expected["ocr"]["enabled"] = False
    expected["providers"]["openrouter"]["model"] = "chosen/model"
    assert _profile() == expected and not sent


@pytest.mark.parametrize("enable,language,install,changes", [
    ("", "", "", {}),
    ("y", "", "", {"enabled": True}),
    ("y", "English", "y", {"enabled": True, "language": "en", "install_confirmed": True}),
    ("y", "French", "n", {"enabled": True, "language": "fr", "install_confirmed": False}),
])
def test_ocr_only_persists_explicit_answers(monkeypatch, profile, enable, language, install, changes):
    monkeypatch.setattr(core.platform, "system", lambda: "Windows")
    core.save_config(profile)
    expected = _profile()
    _answers(monkeypatch, "4", "4", enable, language, "", "", install, "", "7", "7")
    with estimate_guard():
        assert core.main([*OVERRIDES, "--ocr", "--ocr-language", "English", "--ocr-no-download"]) == 0
    expected["ocr"].update(changes)
    assert _profile() == expected
    assert core.config_backup_path().exists() == bool(changes)


def test_best_prompt_distinguishes_runtime_and_saved_model(monkeypatch, profile):
    core.save_config(profile)
    prompts = Mock(side_effect=["4", "6", "4", "", "7", "7"])
    monkeypatch.setattr("builtins.input", prompts)
    with estimate_guard():
        assert core.main(OVERRIDES) == 0
    reviewer_prompt = prompts.call_args_list[3].args[0]
    assert "This run uses temporary/best" in reviewer_prompt
    assert "Enter leaves the saved model unchanged" in reviewer_prompt
    assert _profile()["general"]["best_review_model"] == "saved/reviewer"


def test_discovery_failure_manual_enter_keeps_active_model(monkeypatch, profile):
    core.save_config(profile)
    before = core.config_path().read_bytes()
    active = core.load_config()
    active["providers"]["openai"]["model"] = "temporary/model"
    _answers(monkeypatch, "y", "")
    with record_provider_requests(lambda req: pytest.fail("unexpected request")) as sent:
        monkeypatch.setattr(core.provider_discovery, "discover_models", Mock(side_effect=OSError("offline")))
        assert core.select_provider_model("openai", active) == "temporary/model"
    assert not sent and core.config_path().read_bytes() == before


def test_explicitly_retyping_runtime_model_persists_only_the_choice(monkeypatch, profile):
    core.save_config(profile)
    expected = _profile()
    expected["providers"]["openai"]["model"] = "temporary/model"
    monkeypatch.setattr(core, "prompt_secret", lambda name, previous: previous)
    _answers(monkeypatch, "4", "1", "4", "temporary/model", "7", "7")
    with estimate_guard():
        assert core.main(OVERRIDES) == 0
    assert _profile() == expected


def test_provider_enter_does_not_persist_temporary_model_or_endpoint(monkeypatch, profile):
    profile["providers"]["libretranslate"].update(
        enabled=True, api_key="synthetic-menu-credential", base_url="https://saved.invalid")
    core.save_config(profile)
    expected = _profile()
    monkeypatch.setenv("LIBRETRANSLATE_URL", "https://temporary.invalid")
    monkeypatch.setattr(core, "prompt_secret", lambda name, previous: previous)
    prompts = Mock(side_effect=["4", "1", "4", "", "1", "1", "", "7", "7"])
    monkeypatch.setattr("builtins.input", prompts)
    with estimate_guard():
        assert core.main(OVERRIDES) == 0
    assert "https://temporary.invalid" in prompts.call_args_list[6].args[0]
    assert _profile() == expected


@pytest.mark.parametrize(("variable", "answers"), [
    ("OPENAI_MODEL", ("4", "temporary-model")),
    ("NYX_TRANSLATOR_MODEL", ("4", "temporary-model")),
    ("AZURE_TRANSLATOR_REGION", ("8", "", "temporary-model")),
])
def test_provider_retyped_environment_value_cannot_report_false_save(monkeypatch, profile, capsys,
                                                                     variable, answers):
    core.save_config(profile)
    before = core.config_path().read_bytes()
    monkeypatch.setenv(variable, "temporary-model")
    monkeypatch.setattr(core, "prompt_secret", lambda name, previous: previous)
    _answers(monkeypatch, "4", "1", *answers, "7", "7")
    with estimate_guard():
        assert core.main([]) == 0
    output = capsys.readouterr().out
    assert "Provider not saved" in output and "Saved config" not in output
    assert core.config_path().read_bytes() == before


@pytest.mark.parametrize("replace_key", [False, True])
def test_retyping_environment_endpoint_refuses_the_whole_provider_edit(monkeypatch, profile, capsys, replace_key):
    profile["providers"]["libretranslate"].update(
        enabled=True, api_key="synthetic-menu-credential", base_url="https://saved.invalid")
    core.save_config(profile)
    before = core.config_path().read_bytes()
    vault = core.credential_store.default_store()
    vault.reset_mock()
    temporary = "https://temporary.invalid"
    monkeypatch.setenv("LIBRETRANSLATE_URL", temporary)
    monkeypatch.setattr(core, "prompt_secret", lambda name, previous: "synthetic-replacement" if replace_key else previous)
    _answers(monkeypatch, "4", "1", "1", temporary, "7", "7")
    with estimate_guard():
        assert core.main(OVERRIDES) == 0
    output = capsys.readouterr()
    assert "Provider not saved" in output.out and "environment override" in output.out
    assert "Saved config" not in output.out and "synthetic-" not in output.out + output.err
    vault.set.assert_not_called()
    vault.delete.assert_not_called()
    assert core.config_path().read_bytes() == before and not core.config_backup_path().exists()
    monkeypatch.delenv("LIBRETRANSLATE_URL")
    reopened = core.load_config()["providers"]["libretranslate"]
    assert reopened["base_url"] == "https://saved.invalid" and reopened["api_key"] == "synthetic-menu-credential"


def test_failed_quality_write_keeps_previous_profile(monkeypatch, profile, capsys):
    core.save_config(profile)
    before = core.config_path().read_bytes()
    replace = os.replace

    def deny(source, destination):
        if Path(destination) == core.config_path():
            raise PermissionError("private failure detail")
        return replace(source, destination)

    with estimate_guard(), monkeypatch.context() as patch:
        patch.setattr(os, "replace", deny)
        _answers(patch, "4", "6", "3")
        assert core.main(OVERRIDES) == 1
    output = capsys.readouterr()
    assert "Could not save settings" in output.err and "private failure detail" not in output.err
    assert core.config_path().read_bytes() == before
    assert core.load_config()["general"]["default_quality"] == "balanced"
    assert not list(core.config_dir().glob("*.tmp"))
    with estimate_guard():
        _answers(monkeypatch, "4", "6", "3", "7", "7")
        assert core.main([]) == 0
    assert core.load_config()["general"]["default_quality"] == "refined"


@pytest.mark.parametrize("menu", [False, True])
@pytest.mark.parametrize("failure,backups,hosts", [
    ("", [], ["openai"]),
    ("rejected", [], ["openai"]),
    ("rejected", ["custom_openai"], ["openai", "custom_openai"]),
    ("rejected", ["openrouter", "custom_openai"], ["openai", "openrouter"]),
    # Automatic model name formatting rejects a non-prompt-capable route before dispatch.
    ("rejected", ["unknown-provider"], []),
    ("lost", ["openrouter"], ["openai"]),
])
def test_effective_route_after_quality_save(tmp_path, monkeypatch, profile, menu, failure, backups, hosts):
    source = tmp_path / "market.en.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:03,000\nOpen the door.\n\n"
                      "2\n00:00:03,000 --> 00:00:06,000\nClose the window.\n", encoding="utf-8")
    core.save_config(profile)
    flags = [arg for provider in backups for arg in ("--fallback-provider", provider)]
    args = ["--subtitle", str(source), "--from", "en", "--to", "fr", "--provider", "openai", *flags]
    edits = ["4", "6", "1", "7"]
    if not menu:
        with estimate_guard():
            _answers(monkeypatch, *edits, "7")
            assert core.main([]) == 0
            assert core.main([*args, "--estimate-only"]) == (1 if "unknown-provider" in backups else 0)
    else:
        _answers(monkeypatch, *edits, "2", str(source), "en", "fr", "2", "2", "n", "7")
    replies = {"1": "Ouvre la porte.", "2": "Ferme la fenêtre."}

    def respond(request):
        if request.host == "openai.invalid":
            if failure == "lost":
                raise RemoteDisconnected()
            if failure == "rejected":
                raise HTTPError(request.full_url, 401, "denied", {}, BytesIO())
        payload = {"choices": [{"message": {"content": json.dumps(replies)}, "finish_reason": "stop"}]}
        return BytesIO(json.dumps(payload).encode())

    success = not failure or len(hosts) == 2
    with record_provider_requests(respond) as sent:
        assert core.main(flags if menu else args) == (0 if menu or success else 1)
    assert [r.host for r in sent] == [name + ".invalid" for name in hosts]
    for request in sent:
        user = json.loads(request.data)["messages"][-1]["content"]
        assert json.loads(user.rpartition(PAYLOAD_HEADER)[2]) == [
            {"id": "1", "text": "Open the door."}, {"id": "2", "text": "Close the window."}]
    output = tmp_path / "market.fr.srt"
    assert output.exists() == success
    if success:
        doc = core.parse_subtitle_text(output.read_text("utf-8-sig"), ".srt")
        assert doc.units[0].original_text == r"{\an8}Translated by SubNyx"
        assert [(cue["number"], unit.text) for cue, unit in zip(doc.cues[1:], doc.units[1:], strict=True)] == list(replies.items())
    saved = core.load_config()
    assert saved["general"]["fallback_providers"] == profile["general"]["fallback_providers"]
    assert saved["general"]["default_quality"] == "fast"
    for choices in ((), ("deepl",)):
        spec = GuiJobSpec(input_path=str(source), fallback_providers=choices)
        assert GuiJobService._configured_copy(spec, saved)["general"]["fallback_providers"] == list(choices)
