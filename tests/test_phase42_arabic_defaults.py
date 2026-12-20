"""Correct Arabic must survive Free dispatch even with a retired pack selected."""
import ast
import inspect
from urllib.parse import parse_qs

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline import qa
from nyx_ai_translator.providers import free


@pytest.mark.parametrize("helper", [qa.refine_arabic_media_translation, qa.semantic_media_quality_issues])
def test_source_and_pack_are_compatibility_parameters_only(helper):
    assert inspect.signature(helper).parameters["domain_pack"].default == "none"
    tree = ast.parse(inspect.getsource(helper))
    reads = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)}
    assert reads.isdisjoint({"source", "domain_pack"})


@pytest.mark.parametrize("options", [
    {}, {"domain_pack": "none"}, {"domain_pack": None}, {"domain_pack": "fantasy-rpg"},
])
def test_arabic_refinement_preserves_words_and_checks_line_breaks(options):
    source = "The MP spoke at the meeting."
    translated = "تحدث النائب في الاجتماع."
    assert qa.refine_arabic_media_translation(source, translated, "ar", **options) == translated
    assert qa.semantic_media_quality_issues(source, translated, **options) == []

    broken = "اذهب و<ASS_BREAK_1>انتظر."
    assert qa.semantic_media_quality_issues("Go and wait.", broken, **options) == [
        "Arabic bound clitic stranded across subtitle line break",
    ]
    assert qa.refine_arabic_media_translation("Go and wait.", broken, "ar", **options) == (
        "اذهب<ASS_BREAK_1>وانتظر."
    )
    assert qa.semantic_media_quality_issues("Help me.", "ساعد<ASS_BREAK_1>ني.", **options) == [
        "Arabic bound suffix stranded across subtitle line break",
    ]


@pytest.mark.parametrize("pack", ["omitted", "none", None, "fantasy-rpg"])
@pytest.mark.parametrize("fallback", [False, True])
def test_combined_free_preserves_correct_arabic(monkeypatch, pack, fallback):
    replies = {
        "Sam helps seniors.": "يساعد سام كبار السن.",
        "The MP arrived early.": "وصل عضو البرلمان مبكرًا.",
        "Mira opened the window.": "فتحت ميرا النافذة.",
    }
    calls = []

    def get(url, **kwargs):
        endpoint, query = url.split("?", 1)
        source = parse_qs(query)["q"][0]
        calls.append((endpoint, source))
        if endpoint == free.GOOGLE_FREE_ENDPOINT:
            return [] if fallback else [[[replies[source]]]]
        assert endpoint == free.MYMEMORY_ENDPOINT
        return {"responseData": {"translatedText": replies[source]}}

    monkeypatch.setattr(free, "json_get", get)
    cfg = core.default_config()
    if pack == "omitted":
        cfg["general"].pop("domain_pack", None)
    else:
        cfg["general"]["domain_pack"] = pack
    units = [TranslationUnit(str(i), text, text) for i, text in enumerate(replies, 1)]
    result = core.translate_units(units, "en", "ar", "free", cfg, parallel=1)
    assert result == {u.id: replies[u.text] for u in units}
    endpoints = [free.GOOGLE_FREE_ENDPOINT]
    if fallback:
        endpoints.append(free.MYMEMORY_ENDPOINT)
    assert calls == [(endpoint, text) for text in replies for endpoint in endpoints]
