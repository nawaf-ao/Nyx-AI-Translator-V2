import json

import pytest

from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.memory import TranslationMemory, normalize_memory_text
from nyx_ai_translator.pipeline.scheduler import _translate_chunk_adaptive
from nyx_ai_translator.providers.protocol import parse_json_mapping


@pytest.mark.parametrize("fault", ["missing", "placeholder", "empty"])
def test_real_json_parser_salvages_valid_cues(fault):
    units = [TranslationUnit(str(i), "<TAG_1>Hello<TAG_2>", "") for i in range(1, 11)]
    calls = []

    def backend(chunk, *_args, **_kwargs):
        calls.append([u.id for u in chunk])
        rows = [{"id": u.id, "text": "<TAG_1>Bonjour<TAG_2>"} for u in chunk]
        if len(calls) == 1:
            if fault == "missing":
                rows = [r for r in rows if r["id"] != "7"]
            else:
                rows[6]["text"] = "Bonjour" if fault == "placeholder" else ""
        return parse_json_mapping(json.dumps(rows), [u.id for u in chunk], chunk)

    result = _translate_chunk_adaptive(units, "en", "fr", "fake", {}, translate_chunk_func=backend)
    assert list(result) == [u.id for u in units]
    assert calls == [[str(i) for i in range(1, 11)], ["7"]]


@pytest.mark.parametrize("rows", [
    [{"id": "1", "text": "one"}, {"id": "99", "text": "bad"}],
    [{"id": "1", "text": "one"}, {"id": "1", "text": "different"}],
])
def test_ambiguous_identity_never_returns_partial_mapping(rows):
    with pytest.raises(ValueError) as caught:
        parse_json_mapping(json.dumps(rows), ["1", "2"])
    assert not getattr(caught.value, "valid_mapping", {})


def test_case_sensitive_exact_memory_and_legacy_rows(tmp_path):
    with TranslationMemory(tmp_path / "memory.sqlite") as tm:
        row = tm.propose("US", "United States", "en", "en", "scene")
        tm.set_status(row, "approved")
        # Simulate an old version's case-folded index.
        tm.connection.execute("UPDATE translations SET source_normalized='us' WHERE id=?", (row,))
        tm.connection.commit()
        assert tm.lookup("us", "en", "en", "scene") is None
    with TranslationMemory(tmp_path / "memory.sqlite") as tm:
        assert tm.lookup("US", "en", "en", "scene").target_text == "United States"
        assert tm.lookup("us", "en", "en", "scene") is None


def test_exact_identity_keeps_negation_numbers_and_case():
    assert normalize_memory_text(" US ") != normalize_memory_text("us")
    assert normalize_memory_text("do not go") != normalize_memory_text("do go")
    assert normalize_memory_text("10") != normalize_memory_text("100")
    assert normalize_memory_text("cafe\u0301") == normalize_memory_text("caf\u00e9")


@pytest.mark.parametrize("value", [None, 7, False, "\ud800", ["text"], {"text": "private-body"}])
def test_g0_bad_value_only_retries_bad_id(value):
    from nyx_ai_translator.models import PartialTranslationError, ProviderValidationError
    from nyx_ai_translator.pipeline.scheduler import accepted_text

    units = [TranslationUnit(i, "Hello", "") for i in ("1", "2")]
    for reply in ({"1": "Bonjour", "2": value}, [{"id": 2, "text": value}, {"id": 1, "text": "Bonjour"}]):
        with pytest.raises(PartialTranslationError) as failure:
            parse_json_mapping(json.dumps(reply), ["1", "2"], units)
        assert failure.value.valid_mapping == {"1": "Bonjour"}
        assert "private-body" not in str(failure.value)
    with pytest.raises(ProviderValidationError, match="non-text|Invalid Unicode"):
        accepted_text({"2": value})


@pytest.mark.parametrize("reply", [
    ["two", "one"], [{"text": "two"}, {"id": 2, "text": "one"}],
    [{"id": 1, "index": 2, "text": "one"}, {"id": 2, "text": "two"}],
    [{"id": 1, "text": "one", "output": "two"}, {"id": 2, "text": "two"}],
    {"1": "one", "private-body": "two"},
    {"results": [{"id": 1, "text": "one"}, {"id": 2, "text": "two"}], "translations": ["x", "y"]},
    {"results": [{"id": 1, "text": "one"}, {"id": 2, "text": "two"}], "data": ["x", "y"]},
])
def test_g0_ambiguous_batch(reply):
    with pytest.raises(ValueError) as failure:
        parse_json_mapping(json.dumps(reply), ["1", "2"])
    assert "private-body" not in str(failure.value)


@pytest.mark.parametrize("reply", [["ok"], {"text": "ok"}, {"results": [{"translation": "ok"}]}])
def test_g0_singleton_identity(reply):
    assert parse_json_mapping(json.dumps(reply), ["17__segment_1"]) == {"17__segment_1": "ok"}
    for raw in ('{"1":"ok"}', '["ok","ok"]', '{"id":1,"text":"ok"}', '["ok"]["ok"]'):
        with pytest.raises(ValueError):
            parse_json_mapping(raw, ["17__segment_1"])
