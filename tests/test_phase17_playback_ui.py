from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app


ROOT = Path(__file__).parents[1]
STATIC = ROOT / "nyx_ai_translator" / "gui" / "static"


def test_playback_workspace_is_complete_and_has_no_inline_script() -> None:
    source = (STATIC / "index.html").read_text(encoding="utf-8")
    soup = BeautifulSoup(source, "html.parser")
    required = {
        "playbackReviewPanel", "playbackMediaPath", "openPlaybackReview",
        "playbackWorkspace", "playbackVideo", "playbackTrackTabs",
        "playbackOcrPanel", "playbackCueViewport", "playbackCueEditor",
        "playbackUndo", "playbackRedo", "savePlaybackSubtitle",
        "playbackCueSearch", "playbackFollowCue", "playbackPreviousCue",
        "playbackNextCue", "saveAllPlaybackSubtitles", "removePlaybackSubtitle",
        "subtitleReviewPanel", "playbackTrackLoading", "parallelWorkers",
        "estimateEmbeddedButton", "reviewTranslationArtifact",
    }
    assert required <= {str(element.get("id")) for element in soup.select("[id]")}
    assert soup.select_one('script[src="/static/playback-review.js?v=0.15.0"][type="module"]')
    assert soup.select_one('link[href="/static/playback-review.css?v=0.15.0"]')
    assert not soup.select("[onclick], [onchange], [onsubmit], [oninput]")
    ids = [str(element.get("id")) for element in soup.select("[id]")]
    assert len(ids) == len(set(ids))
    assert all(button.get("aria-label") for button in soup.select(".nav-item"))
    assert [button.get("data-section") for button in soup.select(".nav-item")][:2] == [
        "workspace", "review",
    ]
    assert len(soup.select("#parallelWorkers")) == 1
    assert soup.select_one("#advancedControls #parallelWorkers") is not None  # Phase 26: Translator, speed and cost group


def test_playback_javascript_uses_windowed_rows_and_safe_text_nodes() -> None:
    source = (STATIC / "playback-review.js").read_text(encoding="utf-8")
    assert "const WINDOW_SIZE = 64" in source
    assert "?start=${start}&limit=${WINDOW_SIZE}" in source
    assert "setDirectionalText(text, cue.text)" in source
    assert "innerHTML" not in source
    assert "JASSUB" in source
    assert "renderer._loaded" in source
    assert "offscreenRender: false" in source
    assert "asyncRender: false" in source
    assert "destroyRenderer" in source
    assert "pagehide" in source
    assert "requestVideoFrameCallback" in source
    assert "/search?q=" in source
    assert "setFollowCue" in source
    assert "saveAllTracks" in source
    assert "removeManualTrack" in source
    assert "clearTrackWorkspace" in source
    assert "nyx:languagechange" in source
    assert "credentials: \"same-origin\"" in source
    assert "nyx:open-playback-review" in source
    assert 'setFollowCue(false' in source
    assert 'addEventListener("pointerdown"' not in source
    assert "setDirectionalText(text, cue.text)" in source
    assert 'element.dir = RTL_TEXT_RE.test(text) ? "rtl" : "auto"' in source
    # Phase 28 part 2: tracks are a dropdown with unique labels (ten tabs overflowed and cut labels).
    assert "function trackLabels(tracks)" in source
    assert "select.replaceChildren(...tracks.map((track, index) => trackOption(track, labels[index])))" in source
    assert "defaultReferenceId(others)" in source and "chosenReferenceId" in source


def test_playback_arabic_text_uses_real_bidi_controls_not_invalid_css_auto() -> None:
    source = (STATIC / "index.html").read_text(encoding="utf-8")
    soup = BeautifulSoup(source, "html.parser")
    css = (STATIC / "playback-review.css").read_text(encoding="utf-8")

    for element_id in ("playbackTextOverlay", "playbackCurrentCue", "playbackCueText"):
        assert soup.select_one(f"#{element_id}").get("dir") == "auto"
    assert "direction: auto" not in css
    assert css.count("unicode-bidi: plaintext") >= 4


def test_review_layout_has_no_outer_nested_scrollbar() -> None:
    source = (STATIC / "playback-review.css").read_text(encoding="utf-8")
    editor = re.search(r"\.playback-editor\s*\{(?P<body>[^}]*)\}", source)
    assert editor is not None
    body = editor.group("body")
    assert "max-height" not in body
    assert "overflow-y: auto" not in body
    assert "overflow: visible" in body
    cue_viewport = re.search(r"\.playback-cue-viewport\s*\{(?P<body>[^}]*)\}", source)
    assert cue_viewport is not None
    assert "overflow-y: auto" in cue_viewport.group("body")
    # In bilingual layout the list is in a normal block, not a flex column.
    # A flex-basis alone lets the episode-height spacer push the editor away.
    assert "max-block-size:" in cue_viewport.group("body")
    soup = BeautifulSoup((STATIC / "index.html").read_text(encoding="utf-8"), "html.parser")
    # Owner layout (Phase 28 part 2): both pickers and the editor beside the player; the list below it,
    # with every list action in one toolbar on the list.
    assert soup.select_one("#playbackEditor .playback-pickers select#playbackTrackTabs")
    assert soup.select_one("#playbackEditor .playback-pickers select#playbackReference")
    assert soup.select_one("#playbackEditor > #playbackCueEditor #playbackEditOriginal")
    toolbar = soup.select_one(".playback-comparison > .playback-list-toolbar")
    for control in ("playbackCueSearch", "playbackPreviousCue", "playbackNextCue", "playbackFollowCue",
                    "playbackUndo", "playbackRedo", "saveAllPlaybackSubtitles", "savePlaybackSubtitle"):
        assert toolbar.select_one(f"#{control}"), control
    assert soup.select_one(".playback-comparison > .playback-list-toolbar ~ #playbackCueViewport")
    toggle = toolbar.select_one("button#playbackFollowCue")
    assert toggle and toggle["aria-controls"] == "playbackCueViewport"
    assert toggle["aria-pressed"] == "true" and toggle.get_text(strip=True) == "Auto-scroll: on"
    assert not soup.select("#playbackWorkspace .eyebrow")


def test_jassub_overlay_is_anchored_to_the_video_frame() -> None:
    source = (STATIC / "playback-review.css").read_text(encoding="utf-8")
    rule = re.search(
        r"\.playback-video-frame\s*>\s*\.JASSUB\s*\{(?P<body>[^}]*)\}",
        source,
    )
    assert rule is not None
    body = rule.group("body")
    assert "position: absolute !important" in body
    assert "inset: 0" in body
    assert "width: 100%" in body
    assert "height: 100%" in body


def test_vendored_renderer_is_pinned_local_and_licensed() -> None:
    vendor = STATIC / "vendor" / "jassub"
    expected = {
        "jassub.es.js", "jassub-worker.js", "jassub-worker.wasm",
        "jassub-worker-modern.wasm", "default.woff2", "NotoSansArabic.ttf",
        "COPYRIGHT", "LICENSE-JASSUB", "LICENSE-NOTO-SANS-ARABIC", "README-NYX.md",
    }
    assert expected <= {path.name for path in vendor.iterdir() if path.is_file()}
    readme = (vendor / "README-NYX.md").read_text(encoding="utf-8")
    assert "1.8.8" in readme
    assert "Runtime use does not require Node.js" in readme
    # Fixed digests of the reviewed Phase 35 distribution, including the SIMD build.
    assets = {
        "default.woff2": "886929903707c5bb28b07cd2eed69921b3d5ef5c49c73a0dd1e187ebf6546a4c",
        "jassub-worker-modern.wasm": "465401b1b406e4f010dd2494a9cee47d78a1725b8adc3f381437fd32f0c1e9c2",
        "jassub-worker.js": "0fb9a83f96fc39426e733a94f3e7fe4e37099324c08328450ba032b653e85707",
        "jassub-worker.wasm": "b6e9d3b1a6318ecfb9728c03a763b1e60796ca59d454820913deec62eebb8927",
        "jassub.es.js": "dd25d6534ccf4c7701477518064effcf81af27f1f32bc00aa18a9cf2ff102c62",
        "NotoSansArabic.ttf": "63111b5b2e074dd48cc67692e0a2726d86ee94c1c37fe8598257b7b4e87e869e",
    }
    for name, digest in assets.items():
        assert hashlib.sha256((vendor / name).read_bytes()).hexdigest() == digest, name
    assert hashlib.sha256((vendor / "COPYRIGHT").read_bytes()).hexdigest() == (
        "420f27cc7703563bb12842b10244f4a4951dc8bbcc5456050e696db96533edfb"
    )
    script = (STATIC / "playback-review.js").read_text(encoding="utf-8")
    assert "http://" not in script and "https://" not in script


def test_phase17_static_strings_have_arabic_localization() -> None:
    locale = json.loads((STATIC / "locales" / "ar.json").read_text(encoding="utf-8"))
    strings = locale["strings"]
    required = {
        "Playback review", "Subtitle-only review", "Open media for review",
        "Media file", "Preferred subtitle languages", "Open playback review",
        "Close media", "Choose a subtitle", "Add subtitle", "Run OCR",
        "Save reviewed copy", "Apply edit", "Restore original",
    }
    assert required <= strings.keys()
    assert all(re.search(r"[\u0600-\u06ff]", strings[key]) for key in required)


def test_playback_fields_receive_isolated_information_help() -> None:
    source = (STATIC / "nyx.js").read_text(encoding="utf-8")
    for control_id in (
        "playbackMediaPath", "playbackPreferredLanguages", "playbackCueSearch",
        "playbackSubtitlePath", "playbackOcrLanguage", "playbackOcrDownload",
        "playbackOcrInstall",
    ):
        assert re.search(rf"^\s*{re.escape(control_id)}\s*:", source, re.MULTILINE)
    assert 'hint.className = "field-hint"' in source
    assert "label.appendChild(hint)" in source


def test_package_data_includes_nested_renderer_assets() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"static/vendor/jassub/*"' in pyproject


def test_eval_permission_is_scoped_to_the_pinned_renderer_worker() -> None:
    app = create_app(session_token="phase17-csp", config_loader=core.default_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        page = client.get("/")
        worker = client.get("/static/vendor/jassub/jassub-worker.js")
    assert "'unsafe-eval'" not in page.headers["content-security-policy"]
    assert "'unsafe-eval'" in worker.headers["content-security-policy"]
    assert "worker-src 'self'" in page.headers["content-security-policy"]
