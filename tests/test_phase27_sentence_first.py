import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.gui.settings import GuiDefaults
from nyx_ai_translator.pipeline import scheduler, sentence_style as sf
from nyx_ai_translator.subtitles import parse_subtitle_text, restore_tags


def document(text, style="Default"):
    return parse_subtitle_text(
        "[Script Info]\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        f"Dialogue: 0,0:00:01.00,0:00:02.00,{style},,0,0,0,,{text}",
        ".ass",
    )


@pytest.mark.parametrize(
    "text",
    [
        r"Come {\pos(20,30)\i1}here{\i0}",
        r"Come {\k20}here",
        r"Come {\clip(1,2,3,4)}here",
        r"Come {\move(1,2,3,4)}here",
        r"{\i1}Whole line{\i0}",
        r"Come {\p1}m 0 0 l 2 2{\p0}",
        r"Come {\t(0,10,\fs22)}now",
        r"Two {\b1}bold {\i1}and italic{\i0}{\b0}",
    ],
)
def test_protected_and_uncertain_untouched(text):
    assert not any(sf.plan(u) for u in document(text).units)
    assert not sf.plan(document(r"Turn {\i1}back{\i0}", "Shop Sign").units[0])


@pytest.mark.parametrize(
    "op,cl",
    [
        (r"{\i1}", r"{\i0}"),
        (r"{\b1}", r"{\b0}"),
        (r"{\u1}", r"{\u0}"),
        (r"{\s1}", r"{\s0}"),
        (r"{\fs36}", r"{\fs}"),
        (r"{\fnArial}", r"{\fn}"),
        (r"{\c&HFFFFFF&}", r"{\c}"),
    ],
)
def test_cosmetic_pairs_preserve_visible_words(op, cl):
    unit = document("Come " + op + "back" + cl + " soon").units[0]
    p = sf.plan(unit)
    out, omitted = sf.restore(p, 'Reviens vite.\nNYX_STYLE_SPANS=["Reviens"]')
    assert (
        omitted == 0 and restore_tags(out, unit.tags) == op + "Reviens" + cl + " vite."
    )


def test_reordered_or_ambiguous_local_spans():
    doc = document(r"Pick {\b1}us{\b0} then {\i1}them{\i0}.")
    u = doc.units[0]
    p = sf.plan(u)
    out, n = sf.restore(p, 'eux puis nous\nNYX_STYLE_SPANS=["nous","eux"]')
    assert not n and restore_tags(out, u.tags) == r"{\i1}eux{\i0} puis {\b1}nous{\b0}"
    ref = sf.validation_reference(doc, {u.id: out}, {u.id})
    assert ref.units[0].original_text.index(r"{\i1}") < ref.units[
        0
    ].original_text.index(r"{\b1}")
    for raw in [
        "nous et nous",
        'nous et nous\nNYX_STYLE_SPANS=["nous","et nous"]',
        'unsound\nNYX_STYLE_SPANS=["sound","un"]',
        'un mot\nNYX_STYLE_SPANS=["un mot","mot"]',
    ]:
        out, n = sf.restore(p, raw)
        assert n and sf.TOKEN.sub("", out) == raw.partition("\n")[0]
    with pytest.raises(ValueError):
        sf.restore(p, r"{\pos(1,2)}invented")


def test_luna_request_uses_whole_171_once(monkeypatch):
    u = document(r"Uh, so why did he pick {\i1}me{\i0}?").units[0]
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = "test"
    calls = []

    def http(url, payload, **kw):
        calls.append(payload)
        request = json.loads(
            payload["messages"][1]["content"].split("Translate all subtitle text:\n")[
                -1
            ]
        )
        assert request[0]["text"] == "Uh, so why did he pick me?"
        assert request[0]["source_emphasis"] == ["me"]
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {"1": 'لماذا اختارني أنا؟\nNYX_STYLE_SPANS=["أنا"]'}
                        )
                    }
                }
            ]
        }

    monkeypatch.setattr(core, "json_http", http)
    answer = core.translate_chunk([u], "en", "ar", "openrouter", cfg)
    assert (
        len(calls) == 1
        and restore_tags(answer["1"], u.tags) == r"لماذا اختارني {\i1}أنا{\i0}؟"
    )


def test_403_forced_failure_never_sends_fragment():
    u = document(
        r"As if {\i1}I {\i0}would {\i1}ever{\i0} be in possession of \Nsomething that violates imperial law."
    ).units[0]
    calls = []
    notes = []

    def provider(units, *args, **kw):
        calls.append(units[0].text)
        if len(calls) == 1:
            raise ValueError("lost placeholder for id 1")
        return {"1": "أنا لا أملك شيئًا يخالف قانون الإمبراطورية."}

    answer = scheduler._translate_chunk_adaptive(
        [u],
        "en",
        "ar",
        "openrouter",
        core.default_config(),
        translate_chunk_func=provider,
        progress=notes.append,
    )
    assert calls == [u.text, sf.plan(u).plain]
    assert (
        sf.TOKEN.sub(" ", answer["1"]) == "أنا لا أملك شيئًا يخالف قانون الإمبراطورية."
    )
    assert any("styling omitted" in s for s in notes)


def test_plain_free_once_and_ordinary_cue_no_extra_request(monkeypatch):
    styled = document(r"Call {\i1}me{\i0} now.").units[0]
    calls = []

    def direct(units, *a, **kw):
        calls.append([(u.text, dict(u.tags)) for u in units])
        return {u.id: "اتصل بي." for u in units}

    monkeypatch.setattr(core, "translate_free", direct)
    notes = []
    assert core.translate_chunk(
        [styled], "en", "ar", "free", core.default_config(), progress=notes.append
    ) == {"1": "اتصل بي."}
    assert (
        len(calls) == 1
        and calls[0][0][0] == "Call me now."
        and sf.HINT not in calls[0][0][1]
    )
    assert any("styling omitted" in s for s in notes)
    plain = document("Call me now.").units[0]
    core.translate_chunk([plain], "en", "ar", "free", core.default_config())
    assert calls[1] == [(plain.text, plain.tags)]


def test_default_and_explicit_off_in_gui():
    cfg = core.default_config()
    assert cfg["general"]["character_name_style"] == "auto"
    spec = GuiJobSpec(input_path="test.srt", provider="openrouter")
    assert (
        GuiJobService._configured_copy(spec, cfg)["general"]["character_name_style"]
        == "auto"
    )
    cfg["general"]["character_name_style"] = "off"
    assert (
        GuiJobService._configured_copy(spec, cfg)["general"]["character_name_style"]
        == "off"
    )
    assert (
        GuiJobService._configured_copy(
            GuiJobSpec(
                input_path="test.srt",
                provider="openrouter",
                character_name_style="model-quotes",
            ),
            cfg,
        )["general"]["character_name_style"]
        == "model-quotes"
    )
    assert GuiDefaults.from_config(cfg).character_name_style == "off"
    assert (
        GuiDefaults.from_mapping({"character_name_style": "off"}).apply(
            core.default_config()
        )["general"]["character_name_style"]
        == "off"
    )
    with pytest.raises(ValueError):
        GuiDefaults.from_mapping({"character_name_style": "unsupported"})


def test_new_default_reaches_model_and_saved_off_does_not():
    cfg = core.default_config()
    for mode, expected in (("auto", True), ("off", False)):
        cfg["general"]["character_name_style"] = mode
        system = core.translation_prompt(
            [document("Meet Maya.").units[0]],
            "en",
            "fr",
            target_profile=core.active_target_profile(cfg, "fr"),
        )[0]["content"]
        # Phase 28 part 2: the default asks for names in parentheses for every language.
        assert ("parentheses (…)" in system) is expected


def test_bilingual_cjk_word_boundaries_and_ambiguous_style():
    p = sf.plan(document(r"Call {\b1}me{\b0} at \Nnight.").units[0])
    value, n = sf.restore(p, "夜に電話して。")
    assert (
        n == 1
        and value.count(p.breaks[0]) == 1
        and value.replace(p.breaks[0], "") == "夜に電話して。"
    )
    value, n = sf.restore(p, 'Call me again tomorrow.\nNYX_STYLE_SPANS=["me"]')
    assert (
        n == 0
        and sf.TOKEN.sub(lambda m: " " if m[0] in p.breaks else "", value)
        == "Call me again tomorrow."
    )


def test_leading_span_is_movable_only_if_it_ends_inside_dialogue():
    u = document(r"{\i1}I{\i0} went home.").units[0]
    sf.expose_leading_span(u)
    assert sf.plan(u).plain == "I went home." and "__leading__" not in u.tags
    for text in [r"{\i1}Whole line{\i0}", r"{\pos(10,20)}I {\i1}went{\i0} home."]:
        u = document(text).units[0]
        sf.expose_leading_span(u)
        assert u.tags["__leading__"] and not sf.plan(u)


def test_terminal_plain_retry_reports_cue_instead_of_aborting_episode():
    u = document(r"Are {\i1}you{\i0} here?").units[0]
    calls = []
    def missing(units, *args, **kwargs):
        calls.append(units[0].text)
        return {}
    usage = core.ProviderUsage()
    notes = []
    result = scheduler._translate_chunk_adaptive([u], "en", "ar", "openrouter", core.default_config(),
                    translate_chunk_func=missing, usage=usage, progress=notes.append)
    assert calls == [u.text, "Are you here?"]
    assert result == {u.id: u.text} and usage.unresolved_cue_ids == [u.id]
    assert any("kept source for review" in line for line in notes)
