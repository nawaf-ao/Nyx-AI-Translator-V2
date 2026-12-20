import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "Nyx-AI-Translator.py"


def load_module():
    spec = importlib.util.spec_from_file_location("nyx_ai_translator_context", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_context_state_selects_recent_pairs_within_token_budget():
    nyx = load_module()
    state = nyx.ContextState(context_token_budget=50, translation_style="")
    state.add_pair(["first original long text"], ["الأول طويل"])
    state.add_pair(["second original"], ["الثاني"])
    state.add_pair(["third original"], ["الثالث"])

    flattened = state.build_context_block()
    assert "third original" in flattened
    assert "first original long text" not in flattened


def test_context_block_includes_user_context_glossary_scene_summaries_and_recent_pairs():
    nyx = load_module()
    state = nyx.ContextState(
        user_context="Detective anime; keep legal terms precise.",
        show_name="Detective Conan",
        glossary={"Trial": "تجربة", "Demon Lord": "سيد الشياطين"},
        scene_summaries=["A witness contradicted the suspect."],
        context_token_budget=400,
    )
    state.add_pair(["The Trial starts."], ["تبدأ التجربة."])

    block = state.build_context_block(arabic_gender_safety=True)

    assert "Detective Conan" in block
    assert "Detective anime" in block
    assert "Trial = تجربة" in block
    assert "Demon Lord = سيد الشياطين" in block
    assert "A witness contradicted" in block
    assert "The Trial starts." in block
    assert "Do not infer the current speaker/addressee identity, gender" in block
    assert "Re-establish agreement from the current source cue" in block
    assert "تبدأ التجربة." in block


def test_translation_prompt_uses_context_state_when_provided():
    nyx = load_module()
    state = nyx.ContextState(user_context="Fantasy anime. Trial means اختبار here.", glossary={"Trial": "اختبار"})
    unit = nyx.TranslationUnit(id="1", text="The Trial begins", original_text="The Trial begins")

    messages = nyx.translation_prompt([unit], "en", "ar", context_state=state)
    joined = "\n".join(m["content"] for m in messages)

    assert "Context for consistency" in joined
    assert "Fantasy anime" in joined
    assert "Trial = اختبار" in joined
    assert "The Trial begins" in joined


def test_context_modes_have_distinct_and_honest_payloads():
    nyx = load_module()
    document = [
        nyx.TranslationUnit(str(index), f"Cue {index}", "")
        for index in range(1, 10)
    ]
    current = [document[3]]
    state = nyx.ContextState(context_token_budget=500, document_units=document)
    state.add_pair(["Earlier source"], ["Earlier target"])

    state.mode = "none"
    none = state.build_context_block(current_units=current)
    state.mode = "nearby"
    nearby = state.build_context_block(current_units=current)
    state.mode = "smart"
    smart = state.build_context_block(current_units=current)
    state.mode = "full"
    full = state.build_context_block(current_units=current)

    assert "Nearby source cues" not in none
    assert "Nearby source cues" in nearby
    assert "Earlier target" not in nearby
    assert "Earlier target" in smart
    assert "Wider source window" in full and "Cue 9" not in smart
    assert "Cue 4" not in full and all(full.count(u.text) == 1 for u in document if u not in current)


def test_prompt_exposes_authoritative_speaker_without_moving_context_to_system():
    nyx = load_module()
    unit = nyx.TranslationUnit(
        "1", "Hello", "Hello", tags={"__speaker__": "Maya"},
    )
    state = nyx.ContextState(user_context="Maya is the captain", mode="none")
    messages = nyx.translation_prompt([unit], "en", "ar", context_state=state)
    assert "Maya is the captain" not in messages[0]["content"]
    assert "Maya is the captain" in messages[1]["content"]
    assert '"speaker": "Maya"' in messages[1]["content"]
