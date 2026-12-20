import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "Nyx-AI-Translator.py"


def load_module():
    spec = importlib.util.spec_from_file_location("nyx_ai_translator_phase1", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_parse_json_mapping_accepts_wrapped_results_and_alias_keys():
    nyx = load_module()
    raw = '{"translations": [{"index": 1, "translation": "مرحبا"}, {"idx": "2", "content": "العالم"}]}'

    parsed = nyx.parse_json_mapping(raw, expected_ids=["1", "2"])

    assert parsed == {"1": "مرحبا", "2": "العالم"}


def test_parse_json_mapping_extracts_json_from_prose_and_code_fence():
    nyx = load_module()
    raw = '''Here is the result:\n```json\n{"results": [{"id": "a", "translated": "أهلا"}]}\n```\nDone.'''

    parsed = nyx.parse_json_mapping(raw, expected_ids=["a"])

    assert parsed == {"a": "أهلا"}


def test_parse_json_mapping_rejects_missing_expected_id():
    nyx = load_module()
    raw = '[{"id": "1", "text": "مرحبا"}]'

    try:
        nyx.parse_json_mapping(raw, expected_ids=["1", "2"])
    except ValueError as exc:
        msg = str(exc)
    else:
        raise AssertionError("expected ValueError")

    assert "missing expected translation id(s): 2" in msg


def test_parse_json_mapping_rejects_duplicate_ids():
    nyx = load_module()
    raw = '[{"id": "1", "text": "مرحبا"}, {"id": "1", "text": "أهلا"}]'

    try:
        nyx.parse_json_mapping(raw, expected_ids=["1"])
    except ValueError as exc:
        msg = str(exc)
    else:
        raise AssertionError("expected ValueError")

    assert "duplicate translation id: 1" in msg


def test_parse_json_mapping_rejects_lost_placeholders():
    nyx = load_module()
    raw = '[{"id": "1", "text": "مرحبا"}]'
    units = [nyx.TranslationUnit(id="1", text="Hello <TAG_1><ASS_BREAK_2>", original_text="")]

    try:
        nyx.parse_json_mapping(raw, expected_ids=["1"], expected_units=units)
    except ValueError as exc:
        msg = str(exc)
    else:
        raise AssertionError("expected ValueError")

    assert "lost placeholder(s) for id 1" in msg
    assert "<TAG_1>" in msg and "<ASS_BREAK_2>" in msg


def test_parse_json_mapping_rejects_lost_inline_styling_placeholder():
    nyx = load_module()
    units = [nyx.TranslationUnit(id="1", text="<INLINE_TAG_1>Hello<INLINE_TAG_2>", original_text="")]

    with pytest.raises(ValueError, match="INLINE_TAG_1"):
        nyx.parse_json_mapping('[{"id":"1","text":"مرحبا"}]', expected_ids=["1"], expected_units=units)


def test_parse_json_mapping_removes_invented_and_duplicate_internal_placeholders():
    nyx = load_module()
    units = [
        nyx.TranslationUnit("1", "Hello", "Hello"),
        nyx.TranslationUnit("2", "Left<ASS_BREAK_1>Right", "Left\\NRight"),
    ]
    parsed = nyx.parse_json_mapping(
        '[{"id":"1","text":"<ASS_BREAK_1> مرحبا"},'
        '{"id":"2","text":"يسار<ASS_BREAK_1>يمين<ASS_BREAK_1>"}]',
        expected_ids=["1", "2"], expected_units=units,
    )
    assert "<ASS_BREAK_1>" not in parsed["1"]
    assert parsed["2"].count("<ASS_BREAK_1>") == 1
