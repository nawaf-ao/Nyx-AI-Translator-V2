from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.quality import quality_settings, selective_review_candidates
from nyx_ai_translator.providers.protocol import translation_prompt
from nyx_ai_translator.subtitles import parse_subtitle_text


def test_quality_modes_change_real_pipeline_controls():
    fast = quality_settings("fast")
    refined = quality_settings("refined")
    assert fast.batch_token_budget > refined.batch_token_budget
    assert fast.context_memory == "none"
    assert refined.context_memory == "smart"
    assert refined.selective_semantic_review


def test_selective_review_targets_only_suspicious_cues_and_changes_prompt():
    source = "1\n00:00:01,000 --> 00:00:02,000\nHello\n\n2\n00:00:03,000 --> 00:00:04,000\nGoodbye\n"
    doc = parse_subtitle_text(source, ".srt")
    review = selective_review_candidates(doc, {"1": "Hello", "2": "وداعا"})
    assert [unit.id for unit in review] == ["1"]
    messages = translation_prompt(review, "en", "ar")
    assert "Selective review pass" in messages[0]["content"]
    assert "draft_translation" in messages[1]["content"]


def test_clean_cues_do_not_trigger_extra_review_request():
    source = "1\n00:00:01,000 --> 00:00:02,000\nHello\n"
    doc = parse_subtitle_text(source, ".srt")
    assert selective_review_candidates(doc, {"1": "مرحبا"}) == []


def test_multilingual_leftover_warning_enters_refined_review():
    source = "1\n00:00:01,000 --> 00:00:03,000\nLook outside!\n"
    doc = parse_subtitle_text(source, ".srt")
    review = selective_review_candidates(
        doc, {"1": "انظر outside!"}, source_language="en", target_language="ar",
    )
    assert [unit.id for unit in review] == ["1"]


def test_strict_review_prompt_forbids_copying_ui_labels():
    unit = TranslationUnit("1", "ENDURANCE +1, AGILITY +1", "ENDURANCE +1, AGILITY +1", tags={"__review_translation__": "التحمل +1، agility +1", "__review_strict__": "1"})
    messages = translation_prompt([unit], "en", "ar")
    assert "prior review result still failed QA" in messages[0]["content"]
    assert "Translate every ordinary source word and UI label" in messages[0]["content"]
    assert "game UI" not in messages[0]["content"]


def test_single_uppercase_code_does_not_trigger_review():
    source = "1\n00:00:01,000 --> 00:00:03,000\nNASA: Channel 1\n"
    doc = parse_subtitle_text(source, ".srt")
    review = selective_review_candidates(
        doc, {"1": "NASA: القناة 1"}, source_language="en", target_language="ar",
    )
    assert review == []


def test_legacy_pack_does_not_send_a_correct_translation_to_review():
    source = "1\n00:00:01,000 --> 00:00:04,000\nThe MP spoke.\n"
    doc = parse_subtitle_text(source, ".srt")
    assert selective_review_candidates(
        doc, {"1": "تحدث النائب."}, source_language="en", target_language="ar",
        domain_pack="fantasy-rpg",
    ) == []
