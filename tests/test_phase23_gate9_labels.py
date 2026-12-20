"""Phase 23 Gate 9 (R9): the Claude Code route says where it was tested."""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app

STATIC = Path(__file__).resolve().parents[1] / "nyx_ai_translator" / "gui" / "static"
LABEL = "Claude Code — agent-assisted (tested on Windows)"


def test_claude_route_is_labelled_windows_tested_in_gui_api_and_page():
    app = create_app(session_token="labels", config_loader=core.default_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        page = client.get("/").text
        routes = client.get("/api/providers").json()["routes"]
    claude = next(r for r in routes if r["value"] == "agent:claude")
    assert claude["label"] == LABEL
    assert claude["certification_note"].startswith("Tested on Windows; other platforms not tested.")
    assert f'<option value="agent:claude">{LABEL}</option>' in page


def test_every_locale_translates_the_new_claude_strings():
    js = (STATIC / "nyx.js").read_text(encoding="utf-8")
    assert "Tested on Windows; other platforms not tested." in js
    for locale in ("en", "ar"):
        table = json.loads((STATIC / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
        flat = json.dumps(table, ensure_ascii=False)
        assert LABEL in flat
        assert "Claude Code — agent-assisted\"" not in flat  # the old, unqualified key is gone


def test_agent_route_names_in_help_are_accepted():
    """The agent CLI help names agent:codex and agent:claude; both must route to agent-assisted."""
    from nyx_ai_translator.providers.routing import normalize_provider_alias

    for name in ("agent:codex", "agent:claude", "Agent:Codex"):
        assert normalize_provider_alias(name) == "agent_assisted"
