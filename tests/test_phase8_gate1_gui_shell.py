from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import MAX_API_BODY_BYTES, SESSION_COOKIE, create_app
from nyx_ai_translator.gui.launcher import build_launch_settings
from nyx_ai_translator.gui.native_picker import NativePicker, PickerResult


class FakePicker:
    def __init__(self, path: Path | None):
        self.path = path
        self.calls = []

    def pick(self, kind: str) -> PickerResult:
        self.calls.append(kind)
        return PickerResult(str(self.path.resolve()) if self.path else None, self.path is None)


def configured_test_config() -> dict:
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(enabled=True, api_key="gate1-super-secret-key", model="openai/gpt-4o-mini")
    cfg["providers"]["gemini"].update(enabled=True, api_key="gate1-another-secret")
    return cfg


def client_for(tmp_path: Path, picker: FakePicker | None = None) -> tuple[TestClient, FakePicker]:
    selected_picker = picker or FakePicker(tmp_path)
    app = create_app(
        session_token="gate1-session-token",
        picker=selected_picker,
        config_loader=configured_test_config,
    )
    return TestClient(app, base_url="http://127.0.0.1"), selected_picker


def test_branded_shell_is_offline_local_and_sets_protected_session(tmp_path):
    client, _picker = client_for(tmp_path)
    response = client.get("/")
    assert response.status_code == 200
    page = BeautifulSoup(response.text, "html.parser")
    assert page.title.string == client.app.title == core.DISPLAY_NAME
    brand = page.select_one("a.brand")
    assert brand["aria-label"] == f"{core.DISPLAY_NAME} home"
    assert brand.img["alt"] == f"{core.DISPLAY_NAME} official logo"
    assert brand.strong.string == "SubNyx" and brand.small.string == "AI Subtitle Translator"
    favicon = page.select_one('link[rel="icon"]')["href"]
    assert favicon == brand.img["src"]
    icon = client.get(favicon)
    assert icon.status_code == 200 and icon.headers["cache-control"] == "no-store"
    assert icon.content == client.get("/api/logo").content
    assert favicon == f"/static/nyx-logo.png?v={sha256(icon.content).hexdigest()[:8]}"
    assert "Runs on this computer" in response.text
    assert 'type="file"' not in response.text
    assert "https://" not in response.text and "http://" not in response.text
    assert SESSION_COOKIE in response.cookies
    assert "HttpOnly" in response.headers["set-cookie"]
    assert "SameSite=strict" in response.headers["set-cookie"]
    assert response.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in response.headers["content-security-policy"]


def test_bootstrap_exposes_readiness_but_never_secret_values(tmp_path):
    client, _picker = client_for(tmp_path)
    client.get("/")
    response = client.get("/api/bootstrap")
    payload = response.json()
    serialized = response.text
    assert payload["version"] == core.VERSION
    assert payload["local_only"] is True
    assert payload["parity"]["cli_feature_count"] == 105
    assert "gate1-super-secret-key" not in serialized
    assert "gate1-another-secret" not in serialized
    openrouter = next(item for item in payload["providers"] if item["name"] == "openrouter")
    assert openrouter["has_api_key"] is True
    assert openrouter["status"] == "configured"


def test_mutation_requires_gui_session_cookie(tmp_path):
    client, _picker = client_for(tmp_path)
    response = client.post("/api/path/validate", json={"path": str(tmp_path)})
    assert response.status_code == 403
    assert response.json()["error"] == "invalid GUI session"


def test_bad_host_and_origin_are_rejected(tmp_path):
    client, _picker = client_for(tmp_path)
    assert client.get("/", headers={"host": "attacker.example"}).status_code == 403
    client.get("/")
    response = client.post(
        "/api/path/validate", json={"path": str(tmp_path)},
        headers={"origin": "https://attacker.example"},
    )
    assert response.status_code == 403
    assert response.json()["error"] == "invalid origin"


def test_loopback_origin_and_real_path_validation_work_without_upload(tmp_path):
    subtitle = tmp_path / "episode.en.srt"
    subtitle.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    client, _picker = client_for(tmp_path)
    client.get("/")
    response = client.post(
        "/api/path/validate", json={"path": f'"{subtitle}"'},
        headers={"origin": "http://127.0.0.1:9876"},
    )
    assert response.status_code == 200
    assert response.json() == {
        "path": str(subtitle.resolve()), "name": subtitle.name,
        "kind": "file", "suffix": ".srt", "bytes": subtitle.stat().st_size,
    }


def test_native_picker_endpoint_returns_only_selected_path(tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"not-uploaded")
    picker = FakePicker(media)
    client, picker = client_for(tmp_path, picker)
    client.get("/")
    response = client.post("/api/picker", json={"kind": "media"})
    assert response.status_code == 200
    assert response.json() == {"path": str(media.resolve()), "cancelled": False}
    assert picker.calls == ["media"]
    assert not any("upload" in route.path for route in client.app.routes)


def test_picker_cancel_and_unsupported_kind_are_actionable(tmp_path):
    client, _picker = client_for(tmp_path, FakePicker(None))
    client.get("/")
    assert client.post("/api/picker", json={"kind": "folder"}).json()["cancelled"] is True
    try:
        NativePicker().pick("arbitrary")
    except ValueError as exc:
        assert "unsupported picker kind" in str(exc)
    else:
        raise AssertionError("unsupported picker kind was accepted")


def test_request_body_limit_is_enforced_even_when_session_is_valid(tmp_path):
    client, _picker = client_for(tmp_path)
    client.get("/")
    response = client.post(
        "/api/path/validate",
        content=b"x" * (MAX_API_BODY_BYTES + 1),
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413


def test_official_logo_is_packaged_unchanged():
    project = Path(__file__).parents[1]
    source = project / "assets" / "logo.png"
    packaged = project / "nyx_ai_translator" / "gui" / "static" / "nyx-logo.png"
    expected = "e74ba08813eacc4848d7274301cf5c10e94ade7573d52ba77ef5ca9caddcdcba"
    assert sha256(source.read_bytes()).hexdigest() == expected
    assert sha256(packaged.read_bytes()).hexdigest() == expected


def test_launcher_is_fixed_to_loopback_and_uses_random_session():
    first = build_launch_settings()
    second = build_launch_settings()
    assert first.host == second.host == "127.0.0.1"
    assert first.url == f"http://127.0.0.1:{first.port}/"
    assert first.session_token != second.session_token
    assert build_launch_settings(18791).url == "http://127.0.0.1:18791/"


def test_unknown_and_missing_paths_fail_without_provider_work(tmp_path):
    client, _picker = client_for(tmp_path)
    client.get("/")
    assert client.post("/api/path/validate", json={"path": ""}).status_code == 400
    assert client.post("/api/path/validate", json={"path": str(tmp_path / "missing.srt")}).status_code == 404
