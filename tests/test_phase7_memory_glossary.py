from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.glossary import analyze_glossary_local, glossary_analysis_prompt
from nyx_ai_translator.pipeline.memory import TranslationMemory, deduplicate_units


def test_memory_requires_approval_and_context_match(tmp_path):
    tm = TranslationMemory(tmp_path / "memory.sqlite")
    entry_id = tm.propose("Hello", "مرحبا", "en", "ar", "scene-a")
    assert tm.lookup("Hello", "en", "ar", "scene-a") is None
    tm.set_status(entry_id, "approved")
    assert tm.lookup(" Hello ", "en", "ar", "scene-a").target_text == "مرحبا"
    assert tm.lookup("hello", "en", "ar", "scene-a") is None
    assert tm.lookup("Hello", "en", "ar", "scene-b") is None
    tm.set_status(entry_id, "rejected")
    assert tm.lookup("Hello", "en", "ar", "scene-a") is None
    tm.close()


def test_deduplication_is_exact_and_scene_local():
    def unit(i, text, start, end):
        return TranslationUnit(str(i), text, text, tags={"__start__": start, "__end__": end})
    units = [unit(1, "Run!", "00:00:01,000", "00:00:02,000"), unit(2, " Run! ", "00:00:02,100", "00:00:03,000"), unit(3, "Run!", "00:00:10,000", "00:00:11,000")]
    representatives, aliases = deduplicate_units(units)
    assert [u.id for u in representatives] == ["1", "2", "3"]
    assert aliases == {}


def test_deduplication_keeps_identical_words_from_different_speakers():
    units = [
        TranslationUnit("1", "You are ready", "", tags={"__speaker__": "Maya"}),
        TranslationUnit("2", "You are ready", "", tags={"__speaker__": "Zaid"}),
    ]
    representatives, aliases = deduplicate_units(units)
    assert [unit.id for unit in representatives] == ["1", "2"]
    assert aliases == {}


def test_local_glossary_proposes_repeated_names_without_spending_tokens():
    units = [TranslationUnit("1", "Maya went to Alderaan", ""), TranslationUnit("2", "Maya left Alderaan", "")]
    candidates = analyze_glossary_local(units)
    terms = {candidate.source_term for candidate in candidates}
    assert {"Maya", "Alderaan"} <= terms
    prompt = glossary_analysis_prompt(units, "Arabic")
    assert "Return JSON" in prompt and "Maya" in prompt


def test_local_glossary_ignores_protected_tags_and_common_contractions():
    units = [
        TranslationUnit("1", "<INLINE_TAG_1>I'm Luffy.<INLINE_TAG_2> I'm ready.", ""),
        TranslationUnit("2", "<INLINE_TAG_1>I'm with Luffy.<INLINE_TAG_2> I'm ready.", ""),
    ]
    terms = {candidate.source_term for candidate in analyze_glossary_local(units)}
    assert "Luffy" in terms
    assert "luffy" not in terms
    assert "I'm" not in terms
    assert not any("INLINE_TAG" in term for term in terms)
    assert "INLINE_TAG" not in glossary_analysis_prompt(units, "Arabic")
