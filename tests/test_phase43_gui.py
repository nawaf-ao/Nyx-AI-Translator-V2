"""Inline emphasis preferences, new requests and saved GUI jobs."""

from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import _preview_config, create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService


KEY = "rtl_inline_style_cleanup"
CHOICES = ("remove", "keep", "automatic", "off", "emphasis")


@pytest.mark.parametrize("quality", ["fast", "balanced", "refined", "best"])
def test_new_and_saved_gui_policies(quality):
    cfg = core.default_config()
    payload = dict(input_path="scene.srt", quality=quality, provider="ollama",
                   target_languages=["ar", "fa", "fr"], context_memory="smart")
    fresh = GuiJobSpec.from_request(payload)
    assert fresh.rtl_inline_style_cleanup == "remove"
    for version in (1, 2):
        old, *_ = GuiJobService._decode_spec(dict(payload, schema_version=version))
        assert old.rtl_inline_style_cleanup == "off"
    for choice in CHOICES:
        request = {**payload, KEY: choice}
        spec, preview = _preview_config(request, cfg)
        restored, *_ = GuiJobService._decode_spec(spec.as_dict())
        assert restored == GuiJobSpec.from_request(request)
        assert restored.context_memory == "smart"
        assert preview["general"][KEY] == choice
        assert GuiJobService._configured_copy(restored, cfg)["general"][KEY] == choice
    with pytest.raises(ValueError, match="inline style"):
        GuiJobSpec.from_request({**payload, KEY: "on"})


def test_workspace_saves_only_the_emphasis_choice(tmp_path):
    cfg = core.default_config()
    cfg["general"].pop(KEY, None)
    cfg["general"].update(default_provider="ollama", default_quality="refined", parallel=3)
    cfg["providers"]["ollama"].update(model="local", enabled=True)
    original = deepcopy(cfg)
    app = create_app(session_token="style", config_loader=lambda: cfg,
                     config_saver=cfg.update, job_db_path=tmp_path / "jobs.sqlite3")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        assert client.get("/api/settings").json()[KEY] == "remove"
        assert cfg == original
        for choice in CHOICES:
            patch = {KEY: choice}
            assert client.patch("/api/settings", json=patch).json() == patch
            assert client.get("/api/settings").json()[KEY] == choice
            assert cfg == {**original, "general": {**original["general"], **patch}}
        previous = deepcopy(cfg)
        for invalid in ({KEY: "on"}, {KEY: None}, {KEY: []}, {KEY: "keep", "parallel": 2}, {}):
            assert client.patch("/api/settings", json=invalid).status_code == 400
            assert cfg == previous
        legacy = client.get("/api/settings").json()
        legacy.pop(KEY)
        assert client.post("/api/settings", json=legacy).json()[KEY] == "emphasis"
        assert client.post("/api/settings", json={**legacy, KEY: "automatic"}).json()[KEY] == "automatic"
