import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import TranslationUnit, ValidationResult
from nyx_ai_translator.pipeline import checkpoint, qa, scheduler
from nyx_ai_translator.pipeline.context import ContextState
from nyx_ai_translator.subtitles import parse_srt, rebuild_subtitle


def units(count=4):
    return [TranslationUnit(str(index), f"line {index}", f"line {index}") for index in range(1, count + 1)]


def test_core_uses_extracted_context_checkpoint_and_qa():
    assert core.ContextState is ContextState
    assert core.ValidationResult is ValidationResult
    assert core.file_sha256 is checkpoint.file_sha256
    assert core.compatible_checkpoint is checkpoint.compatible_checkpoint
    assert core.validate_output is qa.validate_output
    assert core.write_review_csv is qa.write_review_csv
    assert core.refine_arabic_media_translation is qa.refine_arabic_media_translation


def test_core_uses_extracted_scheduler_primitives():
    assert core.AdaptiveConcurrencyController is scheduler.AdaptiveConcurrencyController
    assert core.chunk_units is scheduler.chunk_units
    assert core.effective_parallelism is scheduler.effective_parallelism
    assert core.estimate_actual_comparison is scheduler.estimate_actual_comparison


def test_scheduler_direct_parallel_stable_id_merge_and_trace():
    source = units(8)
    trace = {}

    def translate_adaptive(chunk, *args, **kwargs):
        return {unit.id: f"ar-{unit.id}" for unit in reversed(chunk)}

    result = scheduler.translate_units(
        source, "en", "ar", "free", core.default_config(), max_chars=50,
        parallel=3, context_mode="none", scheduler_trace=trace,
        translate_adaptive=translate_adaptive,
    )
    assert list(result) == [unit.id for unit in source]
    assert trace["parallelized"] is True
    assert trace["effective_parallel"] == 3


def test_scheduler_direct_split_retry_recovers_failed_batch():
    source = units(4)
    calls = []

    def translator(chunk, *args, **kwargs):
        calls.append([unit.id for unit in chunk])
        if len(chunk) > 1:
            raise ValueError("structured batch response rejected")
        return {chunk[0].id: "مرحبا"}

    result = scheduler._translate_chunk_adaptive(
        source, "en", "ar", "free", core.default_config(),
        translate_chunk_func=translator,
    )
    assert result == {unit.id: "مرحبا" for unit in source}
    assert calls[0] == ["1", "2", "3", "4"]


def test_qa_module_validates_rebuilt_subtitle_directly():
    doc = parse_srt("1\n00:00:00,000 --> 00:00:01,000\nHello\n", ".srt")
    output = rebuild_subtitle(doc, {"1": "مرحبا"})
    result = qa.validate_output(doc, output, "ar")
    assert result.ok
    assert result.errors == []


@pytest.mark.parametrize("pack", ["none", "fantasy-rpg"])
@pytest.mark.parametrize(("source", "translation"), [
    ("The political parties agreed.", "اتفقت الأحزاب السياسية."),
    ("Seniors need better health care.", "يحتاج كبار السن إلى رعاية صحية أفضل."),
    ("The MP addressed parliament.", "خاطب عضو البرلمان المجلس."),
])
def test_general_pipeline_preserves_news_translations(source, translation, pack):
    assert qa.refine_arabic_media_translation(
        source, translation, "ar", domain_pack=pack,
    ) == translation
    assert qa.semantic_media_quality_issues(source, translation, domain_pack=pack) == []
