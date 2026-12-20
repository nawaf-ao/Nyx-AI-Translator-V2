"""A fresh target-script repair keeps the user's register and only the affected IDs."""

import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import ProviderValidationError, TranslationUnit
from nyx_ai_translator.pipeline.context import ContextState, context_state_from_config, estimate_context_tokens
from nyx_ai_translator.pipeline.cue_evidence import retry_unit, with_required_wrap
from nyx_ai_translator.providers.protocol import PAYLOAD_HEADER, parse_json_mapping, translation_prompt
from nyx_ai_translator.storage.publication import ValidationFailure


@pytest.mark.parametrize("general", [{}, {"translation_style": "natural"}])
def test_natural_repair_without_context_block(general):
    state = context_state_from_config({"general": general})
    assert state is None
    unit = TranslationUnit("5", "Wait<ASS_BREAK_1>here.", "", tags={
        "<ASS_BREAK_1>": r"\N", "__speaker__": "Pilot",
    })
    repair = retry_unit(unit, "انتظر逃", strict=True, script_leakage=True)
    system, user = translation_prompt([repair], "en", "ar", context_state=state)
    assert "afresh into natural" in system["content"]
    assert "using Arabic letters" in system["content"]
    assert "انتظر逃" not in user["content"]
    item, = json.loads(user["content"].rsplit(PAYLOAD_HEADER, 1)[1])
    assert item["speaker"] == "Pilot" and item["text"] == unit.text


@pytest.mark.parametrize("style", ["formal", "anime", "literal"])
@pytest.mark.parametrize("pressure", ["none", "notes", "show", "glossary"])
def test_requested_style_survives_bounded_context_and_repair(style, pressure):
    unit = TranslationUnit("13", "Find the beacon.", "")
    repair = retry_unit(unit, "Найди逃", strict=True, script_leakage=True)
    # At 100 tokens the long entry fits intact but leaves no room for a style line.
    term = "маяк" * (24 if pressure == "glossary" else 1)
    state = ContextState(translation_style=style, context_token_budget=100,
                         show_name="Journey" * (100 if pressure == "show" else 1),
                         user_context="Signal briefing. " * (120 if pressure == "notes" else 1),
                         glossary={"beacon": term, "unused": "other"})
    style_line = f"Requested translation style: {style}"
    for cue in (unit, repair):
        system, user = translation_prompt([cue], "en", "ru", context_state=state)
        assert "逃" not in system["content"] + user["content"]
        settings = user["content"].split(PAYLOAD_HEADER, 1)[0].rstrip()
        assert settings.splitlines().count(style_line) == 1
        block = settings[settings.index("Context for consistency:"):]
        assert estimate_context_tokens(block) <= state.context_token_budget
        assert f"- beacon = {term}" in block and "unused" not in block
        assert (style_line in block) == (pressure != "glossary")
        if pressure == "notes":
            assert "Signal briefing." in block and "[context truncated]" in block
        if pressure == "none":
            assert block.endswith("Show/media: Journey\n\nUser context: Signal briefing. \n\n" + style_line)


@pytest.mark.parametrize("script_leak", [True, False])
def test_occupied_lines_survive_script_repair_without_echoing_rejected_wrap(script_leak):
    unit = TranslationUnit("6", "- Listen!<ASS_BREAK_1>- The bell.", "", tags={"<ASS_BREAK_1>": r"\N"})
    draft = ("- اسمع逃!" if script_leak else "- اسمع!") + " - الجرس.<ASS_BREAK_1>"
    if script_leak:
        unit = retry_unit(unit, draft, strict=True, script_leakage=True)
    repair = with_required_wrap(unit, [1, 2], draft)
    system, user = translation_prompt([repair], "en", "ar")
    item, = json.loads(user["content"].rsplit(PAYLOAD_HEADER, 1)[1])
    assert item["text"] == unit.text and item["required_nonempty_lines"] == [1, 2]
    assert "required_nonempty_lines" in system["content"]
    if script_leak:
        assert not {"rejected_translation", "rejected_wrap", "draft_translation"}.intersection(item)
        assert "逃" not in user["content"] + system["content"]
    else:
        assert item["rejected_wrap"] == draft
        assert "rejected_wrap" in system["content"]
    with pytest.raises(ProviderValidationError, match="empty required display line"):
        parse_json_mapping(json.dumps({"6": draft}), ["6"], [repair])
    valid = {"6": "- اسمع!<ASS_BREAK_1>- الجرس."}
    assert parse_json_mapping(json.dumps(valid), ["6"], [repair]) == valid


EN = ["The train is early.", "Keep walking.", "The bridge is open.", "The rain stopped.",
      "We have a map.", "The road is clear.", "Keep walking.", "We reached the lake.",
      "The boat is ready.", "The stars are bright."]
RU = ["Поезд прибыл рано.", "Иди дальше.", "Мост открыт.", "Дождь закончился.",
      "У нас есть карта.", "Дорога свободна.", "Продолжай идти.", "Мы дошли до озера.",
      "Лодка готова.", "Звёзды яркие."]


def _srt(lines):
    return "\n\n".join(f"{i}\n00:00:{2*i:02},000 --> 00:00:{2*i+2:02},000\n{line}"
                       for i, line in enumerate(lines, 1))


@pytest.mark.parametrize("style,keyed,rejected,repair_reply", [
    ("formal", True, [], "clean"),
    ("formal", True, ["7"], "ok"),
    # Adjacent cues stay in one repair batch under scene-aware scheduling.
    ("anime", False, ["2", "3"], "ok"),
    ("literal", True, ["3", "4"], "missing"),
    ("formal", False, ["6", "7"], "malformed"),
    ("literal", True, ["5"], "exhausted"),
    ("natural", False, ["6"], "ok"),
    (None, True, ["4"], "ok"),
])
def test_script_repair_style_and_attempts(tmp_path, monkeypatch, style, keyed, rejected, repair_reply):
    source = tmp_path / "journey.en.srt"
    source.write_text(_srt(EN) + "\n", encoding="utf-8")
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="fixture", model="openai/gpt-6-luna",
                                          structured_replies=keyed)
    general = cfg["general"]
    general.update(default_quality="balanced", add_translator_note=False, request_interval=0,
                   fallback_providers=[], translation_memory="", rolling_summary=False,
                   term_proposals=False, context="Genre: travel")
    if style is None:
        general.pop("translation_style")
    else:
        general["translation_style"] = style
    if repair_reply == "exhausted":
        general["qa_mode"] = "pro"
        cfg["_runtime"] = {"explicit_quality_controls": ["qa_mode"]}
    attempts = []
    replies = {str(i): text for i, text in enumerate(RU, 1)}

    def send(url, payload, **kwargs):
        system, user = (m["content"] for m in payload["messages"])
        items = json.loads(user.rsplit(PAYLOAD_HEADER, 1)[1])
        ids = [item["id"] for item in items]
        attempts.append(ids)
        assert ("response_format" in payload) == keyed
        assert [item["text"] for item in items] == [EN[int(uid) - 1] for uid in ids]
        styles = [line for line in user.splitlines() if line.startswith("Requested translation style:")]
        assert styles == [f"Requested translation style: {style or 'natural'}"]
        assert "Genre: travel" in user
        assert "逃" not in user + system
        answer = {uid: replies[uid] for uid in ids}
        if len(attempts) == 1:
            assert "Target-script repair" not in system
            for uid in rejected:
                answer[uid] += "逃"
        else:
            assert "Target-script repair" in system and "using Cyrillic letters" in system
            assert ("afresh into natural" in system) == (style in (None, "natural"))
            assert all(item["target_script_leakage"] for item in items)
            assert "Recent original/translated pairs" not in user
            if len(attempts) == 2 and repair_reply == "missing":
                del answer[rejected[-1]]
            if repair_reply == "exhausted":
                answer[rejected[0]] += "火"
        body = answer if keyed else [{"id": uid, "text": text} for uid, text in answer.items()]
        content = "{" if len(attempts) == 2 and repair_reply == "malformed" else json.dumps(body)
        return {"choices": [{"message": {"content": content}}]}

    monkeypatch.setattr(core, "json_http", send)
    if repair_reply == "exhausted":
        with pytest.raises(ValidationFailure, match="target-language script leakage") as exc:
            core.translate_subtitle_file(source, "en", "ru", "openrouter", cfg, resume=False)
        assert attempts == [list(replies), rejected]
        failed = [line + "火" if str(i) in rejected else line for i, line in enumerate(RU, 1)]
        assert exc.value.output.read_text("utf-8-sig").strip() == _srt(failed)
        return
    output = core.translate_subtitle_file(source, "en", "ru", "openrouter", cfg, resume=False)
    expected = [list(replies)]
    if rejected:
        expected.append(rejected)
    if repair_reply == "missing":
        expected.append(rejected[-1:])
    if repair_reply == "malformed":
        expected.append(rejected)
    assert attempts == expected
    assert output.read_text("utf-8-sig").strip() == _srt(RU)
    assert source.read_text("utf-8") == _srt(EN) + "\n"
