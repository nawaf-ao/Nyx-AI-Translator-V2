import pytest

from nyx_ai_translator.providers import free


def test_google_free_client_builds_encoded_request_and_validates_response(monkeypatch):
    seen = []

    def fake_get(url):
        seen.append(url)
        return [[["مرحبا بالعالم", "Hello, world", None, None]]]

    monkeypatch.setattr(free, "json_get", fake_get)
    result = free.GoogleFreeTranslator("auto", "ar").translate("Hello, world")

    assert result == "مرحبا بالعالم"
    assert seen[0].startswith("https://translate.googleapis.com/")
    assert "sl=auto" in seen[0]
    assert "tl=ar" in seen[0]
    assert "q=Hello%2C+world" in seen[0]


def test_google_free_client_rejects_malformed_response(monkeypatch):
    monkeypatch.setattr(free, "json_get", lambda _url: {"unexpected": True})
    with pytest.raises(RuntimeError, match="unexpected response"):
        free.GoogleFreeTranslator("en", "ar").translate("Hello")


def test_mymemory_client_uses_explicit_locales_and_decodes_entities(monkeypatch):
    seen = []

    def fake_get(url):
        seen.append(url)
        return {"responseStatus": 200, "responseData": {"translatedText": "Tom &amp; Jerry"}}

    monkeypatch.setattr(free, "json_get", fake_get)
    result = free.MyMemoryFreeTranslator("en", "ar").translate("Tom and Jerry")

    assert result == "Tom & Jerry"
    assert "langpair=en-GB%7Car-SA" in seen[0]


def test_mymemory_client_rejects_auto_source_and_api_errors(monkeypatch):
    with pytest.raises(RuntimeError, match="explicit source"):
        free.MyMemoryFreeTranslator("auto", "ar")

    monkeypatch.setattr(
        free,
        "json_get",
        lambda _url: {"responseStatus": 403, "responseDetails": "quota exhausted"},
    )
    with pytest.raises(RuntimeError, match="available quota"):
        free.MyMemoryFreeTranslator("en", "ar").translate("Hello")


def test_free_marker_fallback_restores_inline_subtitle_styling_tokens():
    class Translator:
        def translate(self, text: str) -> str:
            if "<INLINE_TAG_" in text:
                return text.replace("<INLINE_TAG_1>", "").replace("<INLINE_TAG_2>", "")
            return {"Hello": "مرحبا"}.get(text, text)

    translated = free.translate_preserving_ass_breaks(
        Translator(),
        "<INLINE_TAG_1>Hello<INLINE_TAG_2>",
    )

    assert translated == "<INLINE_TAG_1>مرحبا<INLINE_TAG_2>"


def test_batch_marker_repair_retranslates_only_visible_segments():
    calls = []

    def translate(texts):
        calls.append(list(texts))
        return [text.replace("<INLINE_TAG_1>", "").replace("<INLINE_TAG_2>", "").replace("Hello", "مرحبا") for text in texts]

    translated = free.translate_batch_with_protected_markers(
        translate,
        ["Plain", "<INLINE_TAG_1>Hello<INLINE_TAG_2>"],
    )

    assert translated == ["Plain", "<INLINE_TAG_1>مرحبا<INLINE_TAG_2>"]
    assert calls == [
        ["Plain", "<INLINE_TAG_1>Hello<INLINE_TAG_2>"],
        ["Hello"],
    ]
