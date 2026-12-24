"""An upgraded credit must not cause duplicate requests for completed cues."""
import copy

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline import checkpoint, control
from test_phase33_gate2 import fields, route as offline_route, rows


route = offline_route
OLD_DEFAULT = "Translated By Nyx Translator"


@pytest.mark.parametrize("fingerprint", [checkpoint.translation_contract_fingerprint, checkpoint.resume_contract])
def test_credit_presentation_reuses_the_previous_default_contract(fingerprint):
    cfg = core.default_config()
    general = cfg["general"]
    current = fingerprint(cfg, "openrouter", "en", "fr")
    assert general["translator_note_text"] == "Translated by SubNyx"
    general["translator_note_text"] = OLD_DEFAULT
    assert fingerprint(cfg, "openrouter", "en", "fr") == current
    for label in ("Translated by Nyx Translator", OLD_DEFAULT + " and friends", "ترجمة الفريق", ""):
        general["translator_note_text"] = label
        assert fingerprint(cfg, "openrouter", "en", "fr") == current
    general.update(translator_note_text=OLD_DEFAULT, add_translator_note=False)
    assert fingerprint(cfg, "openrouter", "en", "fr") == current
    general.update(_credit_contributor="Selma", add_translator_note=True)
    assert fingerprint(cfg, "openrouter", "en", "fr") == current
    general.update(translation_style="formal")
    assert fingerprint(cfg, "openrouter", "en", "fr") != current


def test_upgrade_resumes_only_the_interrupted_batch_and_writes_new_credit(route, tmp_path):
    current, install, calls = route
    current["general"]["add_translator_note"] = True
    previous = copy.deepcopy(current)
    previous["general"]["translator_note_text"] = OLD_DEFAULT
    source = tmp_path / "upgrade.en.srt"
    source.write_text("".join(
        f"{i}\n00:00:{s:02},000 --> 00:00:{s+1:02},000\nHello number {i}.\n\n"
        for i, s in enumerate((1, 2, 20, 21), 1)
    ), encoding="utf8")
    replies = {f"Hello number {i}.": f"Bonjour numéro {i}." for i in range(1, 5)}

    def answer(request, attempt):
        if attempt == 2:
            raise control.JobStopped()
        return rows([replies[text] for text in fields(request)["text"]])

    install(answer)
    with pytest.raises(control.JobStopped):
        core.translate_subtitle_file(source, "en", "fr", "deepl", previous, resume=True)
    slot = checkpoint.checkpoint_path_for(source, None, "fr")
    saved = checkpoint.load_checkpoint(slot)
    assert set(saved["translations"]) == {"1", "2"}
    estimate = core.estimate_file(source, cfg=current, provider="deepl", source_language="en",
                                  targets=("fr",), resume=True)
    assert estimate["components"]["translation_requests"] == 1 and len(calls) == 2
    output = core.translate_subtitle_file(source, "en", "fr", "deepl", current, resume=True)
    assert [fields(req)["text"] for req in calls] == [list(replies)[:2], list(replies)[2:], list(replies)[2:]]
    assert checkpoint.load_checkpoint(slot)["contract_fingerprint"] == saved["contract_fingerprint"]
    doc = core.parse_subtitle_text(output.read_text(encoding="utf-8-sig"), ".srt")
    assert doc.units[0].original_text == r"{\an8}Translated by SubNyx"
    assert [unit.text for unit in doc.units[1:]] == list(replies.values())
