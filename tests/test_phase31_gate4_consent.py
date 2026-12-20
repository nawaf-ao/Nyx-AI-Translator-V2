"""Consent is explicit at every GUI boundary. No real component or installer is used."""
from contextlib import nullcontext
import copy
import hashlib
import io
import itertools
import json
from pathlib import Path
import platform
import re
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui import app as gui
from nyx_ai_translator.gui.contracts import GUI_OCR_FIELD_SELECTORS, GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.ocr import components as ocr
from nyx_ai_translator.ocr import pipeline
from nyx_ai_translator.ocr.languages import supported_ocr_languages
from phase31_support import FIXTURES, estimate_guard


PERMISSIONS = list(itertools.product([False, True], repeat=2))
PROVIDER = "/api/providers/ai-openai/configure"
TRACK = "/api/playback/example/tracks/track"
SWITCHES = {
    "/api/estimate": ("recursive", "prepare_embedded", "ocr_enabled", "ocr_allow_download",
                      "ocr_install_runtime", "ocr_keep_intermediate", "full_review", "rolling_summary",
                      "term_proposals", "series_memory", "cast_scene_list"),
    "/api/folders/discover": ("recursive", "skip_existing", "ocr_enabled"),
    TRACK + "/ocr": ("allow_download", "install_runtime"),
    TRACK + "/save": ("overwrite_confirmed",),
    PROVIDER: ("enabled", "clear_api_key"),
    "/api/jobs/example/archive": ("archived",),
}


@pytest.fixture
def api(tmp_path, monkeypatch):
    platform.system()
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "settings")
    cfg = core.default_config()
    cfg["ocr"].update(allow_download=True, install_confirmed=True)
    save = Mock(side_effect=lambda data: cfg.update(copy.deepcopy(data)))
    clear = Mock()
    monkeypatch.setattr(gui.credential_store, "clear_credential", clear)
    prepared = Mock(side_effect=lambda *_args, **_kw: nullcontext(
        core.PreparedEstimateInput(FIXTURES / "ten.srt", "ocr", "utf-8-sig", tmp_path)
    ))
    monkeypatch.setattr(core, "prepare_estimate_input", prepared)
    image = tmp_path / "source.sup"
    image.touch()
    forbidden = Mock(side_effect=AssertionError("unexpected translation"))
    app = gui.create_app(config_loader=lambda: cfg, config_saver=save, translator=forbidden,
                         folder_translator=forbidden, job_db_path=tmp_path / "gui.db")
    playback = Mock()
    playback.start_ocr.return_value = {"state": "running"}
    document = playback.document.return_value
    document.public.return_value = {}
    document.save.return_value = tmp_path / "saved.srt"
    monkeypatch.setattr(app.state.nyx_runtime.playbacks, "get", lambda _: playback)
    with estimate_guard(), TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        yield SimpleNamespace(client=client, cfg=cfg, save=save, clear=clear, prepare=prepared,
                              image=image, playback=playback, document=document)
    forbidden.assert_not_called()


@pytest.mark.parametrize("bad", ["false", "true", 0, 1, None, [], {}, ["yes"]])
def test_malformed_switches_rejected_before_action(api, bad):
    before = copy.deepcopy(api.cfg)
    for url, names in SWITCHES.items():
        for name in names:
            payload = {}
            if url == PROVIDER:
                payload = {"clear_api_key": True, "enabled": True, "api_key": "test-only-marker"}
            elif url == "/api/estimate":
                payload = {"input_path": str(api.image), "prepare_embedded": True, "ocr_enabled": True}
            response = api.client.post(url, json={**payload, name: bad})
            assert response.status_code == 400 and name in response.json()["error"]
            assert "test-only-marker" not in response.text
    assert before == api.cfg
    for action in (api.save, api.clear, api.prepare, api.playback.start_ocr, api.playback.document):
        action.assert_not_called()


def test_non_object_json_cannot_mutate(api):
    for url in SWITCHES:
        response = api.client.post(url, json=["enabled"])
        assert response.status_code == 400 and "JSON object" in response.json()["error"]
    api.save.assert_not_called()
    api.clear.assert_not_called()


@pytest.mark.parametrize("download,install", PERMISSIONS)
def test_independent_saved_job_preview_and_playback_permissions(api, download, install):
    settings = api.client.get("/api/settings").json()
    settings.update(ocr_allow_download=download, ocr_install_runtime=install)
    assert api.client.post("/api/settings", json=settings).status_code == 200
    restored = api.client.get("/api/settings").json()
    assert restored["ocr_allow_download"] is download and restored["ocr_install_runtime"] is install
    # Direct payloads must override the saved defaults in either direction.
    api.cfg["ocr"].update(allow_download=not download, install_confirmed=not install)
    permissions = dict(allow_download=download, install_runtime=install)
    spec = GuiJobSpec.from_mapping(dict(input_path=str(api.image), ocr=dict(permissions, enabled=True, language="English")))
    configured = GuiJobService._configured_copy(spec, api.cfg)["ocr"]
    result = api.client.post("/api/estimate", json={
        "input_path": str(api.image), "ocr_language": "English", "prepare_embedded": True,
        "ocr_enabled": True, "ocr_allow_download": download, "ocr_install_runtime": install,
    })
    assert result.status_code == 200 and result.json()["cues"] == 10
    assert api.client.post(TRACK + "/ocr", json=permissions).status_code == 200
    for options in (configured, api.prepare.call_args.args[1]["ocr"], api.playback.start_ocr.call_args.args[1]):
        assert options["allow_download"] is download
        assert options["install_confirmed"] is install


def test_omitted_and_explicit_confirmation(api):
    assert api.client.post("/api/estimate", json={"input_path": str(api.image)}).json()["status"] == "pending-extraction"
    api.prepare.assert_not_called()
    api.client.post("/api/estimate", json={"input_path": str(api.image), "prepare_embedded": True})
    api.client.post(TRACK + "/ocr", json={})
    for options in (api.prepare.call_args.args[1]["ocr"], api.playback.start_ocr.call_args.args[1]):
        assert options["allow_download"] is options["install_confirmed"] is False
    for payload in ({}, {"overwrite_confirmed": False}, {"overwrite_confirmed": True}):
        assert api.client.post(TRACK + "/save", json=payload).status_code == 200
        assert api.document.save.call_args.kwargs["allow_overwrite"] is payload.get("overwrite_confirmed", False)
    for enabled in (True, False):
        assert api.client.post(PROVIDER, json={"enabled": enabled, "clear_api_key": False}).status_code == 200
        assert api.cfg["providers"]["openai"]["enabled"] is enabled
        api.clear.assert_not_called()
    assert api.client.post(PROVIDER, json={"clear_api_key": True}).status_code == 200
    api.clear.assert_called_once()
    assert api.cfg["providers"]["openai"]["enabled"] is False


@pytest.fixture
def components(tmp_path, monkeypatch):
    platform.system()
    data = {"installer": b"synthetic installer", "extractor": b"synthetic extractor"}
    for key, symbol in (("installer", "WINDOWS_TESSERACT"), ("extractor", "WINDOWS_7ZIP_X64")):
        raw = data[key]
        monkeypatch.setattr(ocr, symbol, ocr.ComponentSpec(
            key, "1", "https://example.invalid/" + key, len(raw), hashlib.sha256(raw).hexdigest(),
        ))
    existing = ocr.TesseractRuntime(tmp_path / "runtime", "5.5", True)
    detected = Mock(return_value=None)
    monkeypatch.setattr(ocr, "find_tesseract_runtime", detected)
    monkeypatch.setattr(ocr, "_runtime_version", lambda _: "5.5")
    transfer = Mock(side_effect=lambda url: io.BytesIO(data[url.rsplit("/", 1)[1]]))
    read = []

    def extract(installer, helper, staging):
        read.extend([installer.read_bytes(), helper.read_bytes()])
        assert staging.is_dir() and not list(staging.iterdir())
        (staging / "tesseract.exe").write_bytes(b"synthetic")
        return 0

    install = Mock(side_effect=extract)

    def run(download, allowed):
        return ocr.ensure_tesseract_runtime(tmp_path, allow_download=download, allow_install=allowed,
                                            installer_runner=install, platform_name="Windows", machine_name="AMD64")

    with estimate_guard(), monkeypatch.context() as patch:
        patch.setitem(ocr.download_component.__kwdefaults__, "open_url", transfer)
        yield SimpleNamespace(existing=existing, detected=detected, run=run, transfer=transfer, install=install,
                              data=data, read=read, folder=tmp_path / "downloads")


@pytest.mark.parametrize("download,install", PERMISSIONS)
@pytest.mark.parametrize("cache", ["present", "empty", "installer", "extractor", "both"])
def test_runtime_matrix(components, cache, download, install):
    c = components
    c.folder.mkdir()
    if cache == "present":
        c.detected.return_value = c.existing
    if cache in {"installer", "both"}:
        (c.folder / "tesseract-ocr-w64-setup-5.5.0.20241111.exe").write_bytes(c.data["installer"])
    if cache in {"extractor", "both"}:
        (c.folder / "extractor").write_bytes(c.data["extractor"])
    if cache == "present":
        assert c.run(download, install) is c.existing
    elif install and (download or cache == "both"):
        assert c.run(download, install).managed
        c.install.assert_called_once()
        assert c.read == list(c.data.values())
        assert all(not file.exists() for file in c.install.call_args.args[:2])
        assert c.transfer.call_count == {"empty": 2, "installer": 1, "extractor": 1, "both": 0}[cache]
        return
    else:
        with pytest.raises(ocr.OcrComponentConsentRequired,
                           match="downloads are disabled" if install else "explicit confirmation"):
            c.run(download, install)
    c.install.assert_not_called()
    c.transfer.assert_not_called()


@pytest.mark.parametrize("component", ["installer", "extractor"])
@pytest.mark.parametrize("download", [False, True])
def test_corrupt_cache_cannot_install(components, component, download):
    c = components
    # Seed only the two downloads. An installed runtime would stop acquisition
    # before the corrupt-cache checks this test exercises.
    ocr.download_windows_runtime_installer(c.folder.parent, allow_download=True)
    ocr.download_windows_extractor(c.folder.parent, allow_download=True, machine_name="AMD64")
    path = ocr.managed.resource(c.folder.parent, "downloads") / (
        "extractor" if component == "extractor" else "tesseract-ocr-w64-setup-5.5.0.20241111.exe")
    bad = b"x" * path.stat().st_size
    path.write_bytes(bad)
    c.install.reset_mock()
    c.transfer.reset_mock()
    with pytest.raises(ocr.OcrComponentError, match="verification") as error:
        c.run(download, True)
    assert f"Move the invalid cached file {path.name}" in str(error.value)
    c.install.assert_not_called()
    c.transfer.assert_not_called()
    assert path.read_bytes() == bad


def test_missing_model_never_downloads_without_permission(components, monkeypatch, tmp_path):
    monkeypatch.setattr(ocr, "find_system_language_model", lambda *_: None)
    language = next(item for item in supported_ocr_languages() if item.tesseract_code == "eng")
    with pytest.raises(ocr.OcrComponentConsentRequired, match="downloads are disabled"):
        ocr.resolve_language_model(language, tmp_path, components.existing, allow_download=False)
    components.transfer.assert_not_called()


def test_ocr_error_paths_before_install(components, tmp_path, monkeypatch):
    cfg = core.default_config()
    cfg["ocr"].update(enabled=True, language="auto")
    with pytest.raises(RuntimeError, match="visible OCR language"):
        with core.prepare_estimate_input(tmp_path / "test.sup", cfg):
            pytest.fail("unexpected prepared subtitle")
    monkeypatch.setattr(core, "ensure_embedded_dependencies", lambda **kw: None)
    track = SimpleNamespace(kind="unknown", codec="unsupported", language="und", display_identifiers=lambda: "0")
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _: [track])
    monkeypatch.setattr(core, "extract_embedded_subtitle", lambda *_: tmp_path / "test.sub")
    with pytest.raises(RuntimeError, match="Unsupported embedded subtitle codec"):
        with core.prepare_estimate_input(tmp_path / "test.mkv", cfg, track_choice="0"):
            pytest.fail("unexpected prepared subtitle")
    track.kind = "image"
    with pytest.raises(RuntimeError, match="PGS"):
        with core.prepare_estimate_input(tmp_path / "test.mkv", cfg, track_choice="0"):
            pytest.fail("unexpected prepared subtitle")
    components.install.assert_not_called()
    components.transfer.assert_not_called()


def test_selectors_and_localized_consent_help():
    assert GUI_OCR_FIELD_SELECTORS["allow_download"] == "#ocrConsent"
    assert GUI_OCR_FIELD_SELECTORS["install_runtime"] == "#settingsOcrRuntime"
    root = Path("nyx_ai_translator/gui/static/locales")
    en, ar = (json.loads((root / f"{lang}.json").read_text(encoding="utf-8"))["strings"] for lang in ("en", "ar"))
    for key in ("OCR installation settings", "Missing language models require download permission.",
                "Download missing OCR components and language files", "Allow verified OCR downloads by default"):
        assert en[key] == key and any("\u0600" <= ch <= "\u06ff" for ch in ar[key])
    assert "node --test tests/phase31_ocr_consent.test.cjs" in Path(".github/workflows/ci.yml").read_text()


@pytest.mark.parametrize("options", [
    {}, {"allow_download": "false", "install_confirmed": "true"},
    {"allow_download": 1, "install_confirmed": 1},
    *[dict(allow_download=d, install_confirmed=i) for d, i in PERMISSIONS],
])
def test_pipeline_requires_explicit_permissions(tmp_path, monkeypatch, options):
    runtime = Mock()
    model = Mock(side_effect=ocr.OcrComponentError("model unavailable"))
    monkeypatch.setattr(pipeline, "ensure_tesseract_runtime", runtime)
    monkeypatch.setattr(pipeline, "resolve_language_model", model)
    cfg = dict(options, language="English", components_dir=tmp_path)
    with pytest.raises(ocr.OcrComponentError, match="model unavailable"):
        pipeline.run_native_pgs_ocr(tmp_path / "input.sup", tmp_path, None, cfg)
    assert runtime.call_args.kwargs["allow_install"] is (options.get("install_confirmed") is True)
    for action in (runtime, model):
        assert action.call_args.kwargs["allow_download"] is (options.get("allow_download") is True)


def test_ocr_guidance_uses_shared_text_size():
    root = Path("nyx_ai_translator/gui/static")
    base = (root / "nyx.css").read_text(encoding="utf-8")
    ui = (root / "nyx-ui.css").read_text(encoding="utf-8")
    # The panel's child selector also outranks the later single-class rule.
    assert not re.search(r"\.ocr-(?:panel\s*>\s*p|runtime-status)\s*\{[^}]*font-size:", base)
    assert re.search(r"\.ocr-runtime-status\s*\{[^}]*font-size:\s*var\(--fs-sm\)", ui)
