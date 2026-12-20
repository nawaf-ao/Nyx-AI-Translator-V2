"""Phase 26 owner decision: the pre-redesign interface lives only in older milestones, not in this tree."""
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import STATIC_DIR, create_app


def test_classic_interface_is_gone() -> None:
    client = TestClient(create_app(session_token="phase26-removed-token", config_loader=core.default_config))
    assert client.get("/classic").status_code == 404
    assert not (STATIC_DIR / "classic").exists()
    assert "/classic" not in (STATIC_DIR / "index.html").read_text(encoding="utf-8")
