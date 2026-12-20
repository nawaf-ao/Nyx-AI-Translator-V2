import json

from nyx_ai_translator import core
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.agreement import arabic_agreement_hint
from nyx_ai_translator.pipeline.context import ContextState
from nyx_ai_translator.pipeline.qa import arabic_ambiguous_gender_issue
from nyx_ai_translator.pipeline.quality import selective_review_candidates
from nyx_ai_translator.pipeline.profiles import (
    resolve_target_profile,
    with_arabic_gender_mode,
)
from nyx_ai_translator.providers.protocol import translation_prompt
from nyx_ai_translator.subtitles import parse_subtitle_text


def test_english_ambiguous_human_defaults_masculine_without_losing_number():
    singular = arabic_agreement_hint("But I'm nothing but a servant", "en")
    dual = arabic_agreement_hint("Both of you deserve this", "English")
    plural = arabic_agreement_hint("All of you are ready", "eng")

    assert singular is not None
    assert "every-still-unknown-human=masculine" in singular["human_gender"]
    assert "explicit-evidence=singular" in singular["grammatical_number"]
    assert dual is not None
    assert "dual" in dual["grammatical_number"]
    assert "never-collapse-dual-or-plural-to-singular" in dual["grammatical_number"]
    assert plural is not None
    assert "plural" in plural["grammatical_number"]


def test_agreement_hint_tracks_explicit_gender_per_referent_not_whole_cue():
    mixed = arabic_agreement_hint("I warned her", "en")
    female = arabic_agreement_hint("She deserves this", "en")

    assert mixed is not None
    assert "explicit-evidence=female" in mixed["human_gender"]
    assert "resolve-each-referent-from-source" in mixed["human_gender"]
    assert "singular" in mixed["grammatical_number"]
    assert female is not None
    assert "explicit-evidence=female" in female["human_gender"]


def test_agreement_hint_is_not_guessed_for_other_source_languages():
    assert arabic_agreement_hint("Tu le mérites", "fr") is None


def test_strict_arabic_prompt_embeds_per_item_agreement_but_default_does_not():
    units = [
        TranslationUnit("1", "She deserves this", "She deserves this"),
        TranslationUnit("2", "I am only a servant", "I am only a servant"),
        TranslationUnit("3", "The door is open", "The door is open"),
    ]

    default_request = translation_prompt(units, "en", "ar")[1]["content"]
    default_system = translation_prompt(units, "en", "ar")[0]["content"]
    default_payload = json.loads(default_request.split("Translate all subtitle text:\n", 1)[1])
    strict_profile = with_arabic_gender_mode(
        resolve_target_profile("auto", "ar"), "strict",
    )
    arabic_request = translation_prompt(
        units, "en", "ar", target_profile=strict_profile,
    )[1]["content"]
    payload = json.loads(arabic_request.split("Translate all subtitle text:\n", 1)[1])
    french_request = translation_prompt(units, "en", "fr")[1]["content"]
    french_payload = json.loads(french_request.split("Translate all subtitle text:\n", 1)[1])

    assert all("arabic_agreement" not in item for item in default_payload)
    assert "Arabic agreement contract" not in default_request
    assert "otherwise use masculine agreement" not in default_system
    assert "arabic_agreement" not in default_system
    assert payload[0]["arabic_agreement"]["human_gender"].endswith(
        "every-still-unknown-human=masculine"
    )
    assert "singular" in payload[1]["arabic_agreement"]["grammatical_number"]
    assert "arabic_agreement" not in payload[2]
    assert all("arabic_agreement" not in item for item in french_payload)


def test_prior_target_inflection_is_explicitly_non_binding_context():
    state = ContextState(context_token_budget=500)
    state.add_pair(["She is ready."], ["هي جاهزة."])

    normal_block = state.build_context_block()
    block = state.build_context_block(arabic_gender_safety=True)

    assert "Recent original/translated pairs:" in normal_block
    assert "target-language inflections" not in normal_block
    assert "terminology, tone, and continuity reference only" in block
    assert "target-language inflections" in block
    assert "Re-establish agreement from the current source cue" in block


def test_morphology_qa_flags_obvious_feminine_carryover_without_a_word_dictionary():
    assert arabic_ambiguous_gender_issue(
        "But I'm nothing but a servant", "لكنني لست سوى خادمة", source_language="en",
    )
    assert arabic_ambiguous_gender_issue(
        "You always sleep on the floor", "أنتِ تنامين دائمًا على الأرض",
        source_language="English",
    )
    assert arabic_ambiguous_gender_issue(
        "to prove to myself I was still alive",
        "لأثبت لنفسي أنني ما زلت حية",
        source_language="eng",
    )
    assert arabic_ambiguous_gender_issue(
        "But I'm nothing but a servant",
        "لكنني مجرد خادمة،",
        source_language="en",
    )
    assert arabic_ambiguous_gender_issue(
        "But I'm nothing but a servant",
        "لكنني لستُ سوى خادمة",
        source_language="en",
    )
    assert arabic_ambiguous_gender_issue(
        "Sit here and wait.",
        "اجلسي هنا وانتظري.",
        source_language="en",
    )
    assert arabic_ambiguous_gender_issue(
        "Be patient.",
        "تحلّي بالصبر.",
        source_language="en",
    )
    assert arabic_ambiguous_gender_issue(
        "Give me my phone.",
        "أعطيني هاتفي.",
        source_language="en",
    )


def test_morphology_qa_preserves_clear_female_and_clean_masculine_cases():
    assert arabic_ambiguous_gender_issue(
        "I am a female servant", "أنا خادمة", source_language="en",
    ) is None
    assert arabic_ambiguous_gender_issue(
        "Your husband", "زوجكِ", source_language="en",
    ) is None
    assert arabic_ambiguous_gender_issue(
        "But I'm nothing but a servant", "لكنني لست سوى خادم", source_language="en",
    ) is None
    assert arabic_ambiguous_gender_issue(
        "to prove to myself I was still alive",
        "لأثبت لنفسي أنني ما زلت على قيد الحياة",
        source_language="en",
    ) is None
    assert arabic_ambiguous_gender_issue(
        "you're incredibly quick-witted",
        "أنت سريع البديهة بشكل لا يصدق",
        source_language="en",
    ) is None
    assert arabic_ambiguous_gender_issue(
        "Sit here and wait.",
        "اجلس هنا وانتظر.",
        source_language="en",
    ) is None
    assert arabic_ambiguous_gender_issue(
        "Give me my phone.",
        "أعطني هاتفي.",
        source_language="en",
    ) is None
    assert arabic_ambiguous_gender_issue(
        "The key is in my hand.",
        "المفتاح في يدي.",
        source_language="en",
    ) is None
    assert arabic_ambiguous_gender_issue(
        "I'm curious to see",
        "أنا فضولي لرؤية",
        source_language="en",
    ) is None


def test_selective_review_marks_gender_suspect_for_isolated_retry():
    document = parse_subtitle_text(
        "1\n00:00:01,000 --> 00:00:02,000\n"
        "But I'm nothing but a servant\n",
        ".srt",
    )

    candidates = selective_review_candidates(
        document,
        {"1": "لكنني لست سوى خادمة"},
        source_language="en",
        target_language="ar",
        arabic_gender_mode="targeted",
    )

    assert len(candidates) == 1
    assert candidates[0].tags["__review_arabic_gender__"].startswith(
        "possible feminine carryover"
    )
    messages = translation_prompt(candidates, "en", "ar")
    review_system = messages[0]["content"]
    review_payload = json.loads(
        messages[1]["content"].split("Translate all subtitle text:\n", 1)[1]
    )
    assert "review signal, not proof" in review_system
    assert "nearby source context clearly establishes" in review_system
    assert "masculine fallback is binding" not in review_system
    assert review_payload[0]["nearby_source_context"] == [
        {
            "id": "1",
            "text": "But I'm nothing but a servant",
            "current": True,
        }
    ]


def test_balanced_mode_runs_targeted_agreement_safety_only_when_enabled(tmp_path, monkeypatch):
    source = tmp_path / "carryover.srt"
    source.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\n"
        "But I'm nothing but a servant\n",
        encoding="utf-8",
    )
    calls: list[bool] = []

    def fake_translate(units, *args, **kwargs):
        is_gender_review = bool(units[0].tags.get("__review_arabic_gender__"))
        calls.append(is_gender_review)
        return {
            unit.id: (
                "لكنني لست سوى خادم"
                if is_gender_review
                else "لكنني لست سوى خادمة"
            )
            for unit in units
        }

    monkeypatch.setattr(core, "translate_units", fake_translate)
    cfg = core.default_config()
    cfg["general"]["default_quality"] = "balanced"
    cfg["general"]["arabic_gender_mode"] = "targeted"
    trace = {}

    output = core.translate_subtitle_file(
        source, "en", "ar", "openrouter", cfg, overwrite=True, trace=trace,
    )

    assert calls == [False, True]
    assert "خادم" in output.read_text(encoding="utf-8")
    assert "خادمة" not in output.read_text(encoding="utf-8")
    assert trace["selective_review"]["mode"] == "arabic-gender-targeted"


def test_smart_check_accepts_context_supported_feminine_without_forcing_masculine(
    tmp_path, monkeypatch,
):
    source = tmp_path / "female-context.srt"
    source.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nShe is the captain.\n\n"
        "2\n00:00:02,500 --> 00:00:04,000\nYou deserve this.\n",
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    def fake_translate(units, *args, **kwargs):
        calls.append([unit.id for unit in units])
        return {
            unit.id: (
                "أنتِ تستحقين هذا."
                if unit.id == "2"
                else "هي القبطانة."
            )
            for unit in units
        }

    monkeypatch.setattr(core, "translate_units", fake_translate)
    cfg = core.default_config()
    cfg["general"]["default_quality"] = "balanced"
    cfg["general"]["arabic_gender_mode"] = "targeted"
    trace = {}

    output = core.translate_subtitle_file(
        source, "en", "ar", "openrouter", cfg, overwrite=True, trace=trace,
    )

    assert calls == [["1", "2"], ["2"]]
    assert "أنتِ تستحقين هذا." in output.read_text(encoding="utf-8")
    assert trace["selective_review"]["strict_retry_ids"] == []
    assert trace["selective_review"]["contextually_verified_gender_ids"] == ["2"]


def test_arabic_gender_mode_is_ignored_outside_supported_route(tmp_path, monkeypatch):
    source = tmp_path / "french.srt"
    source.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nTu le mérites.\n",
        encoding="utf-8",
    )
    calls: list[int] = []

    def fake_translate(units, *args, **kwargs):
        calls.append(len(units))
        return {unit.id: "أنت تستحق هذا." for unit in units}

    monkeypatch.setattr(core, "translate_units", fake_translate)
    cfg = core.default_config()
    cfg["general"]["arabic_gender_mode"] = "strict"
    trace = {}

    core.translate_subtitle_file(
        source, "fr", "ar", "openrouter", cfg, overwrite=True, trace=trace,
    )

    assert calls == [1]
    assert trace["arabic_gender_handling"] == {
        "requested_mode": "strict",
        "effective_mode": "off",
        "applicable": False,
        "scope": "English-to-Arabic prompt-capable providers only",
    }


def test_default_mode_does_not_add_gender_review_request(tmp_path, monkeypatch):
    source = tmp_path / "default-off.srt"
    source.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\n"
        "But I'm nothing but a servant\n",
        encoding="utf-8",
    )
    calls: list[int] = []

    def fake_translate(units, *args, **kwargs):
        calls.append(len(units))
        return {unit.id: "\u0644\u0643\u0646\u0646\u064a \u0644\u0633\u062a \u0633\u0648\u0649 \u062e\u0627\u062f\u0645\u0629" for unit in units}

    monkeypatch.setattr(core, "translate_units", fake_translate)
    cfg = core.default_config()
    output = core.translate_subtitle_file(
        source, "en", "ar", "openrouter", cfg, overwrite=True,
    )

    assert calls == [1]
    assert "\u062e\u0627\u062f\u0645\u0629" in output.read_text(encoding="utf-8")
    assert cfg["general"]["arabic_gender_mode"] == "off"
