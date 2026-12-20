import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline.context import ContextState
from nyx_ai_translator.pipeline.memory import context_fingerprint
from nyx_ai_translator.subtitles.speaker_context import (
    apply_speaker_context,
    confirmed_names,
)


def doc(*lines):
    return core.parse_subtitle_text(
        "\n\n".join(
            f"{i}\n00:00:{i:02},000 --> 00:00:{i:02},900\n{s}"
            for i, s in enumerate(lines, 1)
        ),
        ".srt",
    )


def test_confirmed_only_and_no_loss():
    d = doc(
        "[Maya] <i>Hello!</i>",
        "[Door opens]",
        "[Omar] Run!",
        "[Maya]",
        "[Maya] ♪ Wait ♪",
        "[Maya] Go!\n- No!",
        "[Maya] Go!\n[Omar] No!",
        "[Maya]\nHello!",
        "I saw [Maya] here.",
    )
    before = [u.text for u in d.units]
    assert apply_speaker_context(d, "") == 0
    assert apply_speaker_context(d, "maya") == 1
    assert [u.text for u in d.units[1:]] == before[1:]
    u = d.units[0]
    assert u.tags["__speaker__"] == "Maya" and u.original_text == "[Maya] <i>Hello!</i>"
    assert core.restore_tags(u.text, u.tags) == "<i>Hello!</i>"
    m = core.translation_prompt([u], "en", "fr")
    assert '"speaker": "Maya"' in m[1]["content"] and "[Maya]" not in m[1]["content"]
    assert "not whom they address" in m[0]["content"]


def test_sparse_retries_never_supply_distant_middle_cues():
    d = doc(*[f"Cue {n}" for n in range(24)])
    d.units[1].tags["__speaker__"] = "Maya"
    s = ContextState(document_units=d.units, mode="nearby", context_token_budget=800)
    block = s.build_context_block(current_units=[d.units[2], d.units[20]])
    assert (
        "- 2 [speaker: Maya]: Cue 1" in block
        and "Cue 11" not in block
        and "- 21:" not in block
    )


def test_memory_and_validation():
    d = doc("[Maya] I am ready.", "[Omar] I am ready.")
    apply_speaker_context(d, "Maya,Omar")
    a = context_fingerprint(d.units[:1], 0)
    assert a != context_fingerprint(d.units[1:], 0)
    with pytest.raises(ValueError):
        confirmed_names("Maya\nOther")
