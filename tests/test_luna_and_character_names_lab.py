import json
from pathlib import Path
from unittest.mock import patch

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import ProviderError, TranslationUnit
from nyx_ai_translator.subtitles.character_names import approved_pairs, format_names


def unit(text="Call Luffy!", **tags):
    return TranslationUnit("91", text, text, tags=tags)


def cfg():
    c = core.default_config()
    c["providers"]["openrouter"].update(api_key="fixture", model="openai/gpt-6-luna")
    return c


def send(c, content, units=None, fail=None, context=None):
    payloads = []
    def http(url, payload, **kwargs):
        payloads.append(json.loads(json.dumps(payload)))
        if fail and len(payloads) == 1:
            raise fail
        return {"choices": [{"message": {"content": content}}]}
    with patch.object(core, "json_http", http):
        result = core.translate_openai_compatible(units or [unit()], "en", "ar", "openrouter", c, context_state=context)
    return result, payloads


@pytest.mark.parametrize("lang", ["ar", "de", "fr"])
@pytest.mark.parametrize("mode,marks", [("model-quotes","ASCII U+0022"),("model-parentheses","(…)"),
                                         ("off",None),("quotes",None),("parentheses",None)])
def test_only_model_styles_change_the_actual_model_prompt(lang,mode,marks):
    c = cfg()
    c["general"]["character_name_style"] = mode
    profile = core.active_target_profile(c,lang)
    prompt = core.translation_prompt([unit("Meet Maya.")],"en",lang,target_profile=profile)
    system = prompt[0]["content"]
    if marks:
        assert marks in system and "Recognize names from the dialogue" in system
        assert "Maya" not in system
    else:
        assert "Recognize names from the dialogue" not in system


def test_model_style_cannot_silently_use_free_provider(tmp_path):
    src = tmp_path / "no-cast.en.srt"
    src.write_text("1\n00:00:01,000 --> 00:00:02,000\nI am Maya.\n",encoding="utf-8")
    c = cfg()
    c["general"]["character_name_style"] = "model-quotes"
    with pytest.raises(ValueError, match="prompt-capable"):
        core.translate_subtitle_file(src,"en","ar","free",c)


def test_luna_keyed_schema_and_existing_validation():
    c = cfg()
    result, (payload,) = send(c, '{"91":"نادِ لوفي!"}')
    schema = payload["response_format"]["json_schema"]
    assert schema["strict"] and schema["schema"]["required"] == ["91"]
    assert not schema["schema"]["additionalProperties"]
    assert schema["schema"]["properties"] == {"91":{"type":"string"}}
    assert result == {"91":"نادِ لوفي!"}
    assert "JSON array" not in payload["messages"][0]["content"]
    with pytest.raises(ValueError, match="lost placeholder"):
        send(c, '{"91":"لوفي"}', [unit("Call <TAG_1>Luffy!")])
    with pytest.raises(ValueError, match="non-text"):
        send(c, '{"91":null}')
    with pytest.raises(ValueError, match="unexpected translation id"):
        send(c, '{"91":"لوفي","92":"لا"}')
    assert send(c, '{"91":"لوفي",}')[0] == {"91":"لوفي"}  # keep existing inexpensive recovery


def test_explicit_schema_rejection_restores_legacy_prompt_and_caches_it():
    c = cfg()
    answer = '[{"id":"91","text":"لوفي"}]'
    _, (initial, retry) = send(c, answer, fail=ProviderError("provider-http","provider HTTP 400 unsupported parameter 'response_format'",
                                                          status=400, reason="response_format"))
    assert "response_format" in initial and "response_format" not in retry
    assert "JSON array" in retry["messages"][0]["content"]
    _, (later,) = send(c, answer)
    assert later == retry


@pytest.mark.parametrize("case", ["disabled","another-model","metadata","budget","quota"])
def test_luna_scope(case):
    c = cfg()
    pc = c["providers"]["openrouter"]
    ctx = None
    if case == "quota":
        with pytest.raises(ProviderError, match="payment"):
            send(c, "", fail=ProviderError("quota","payment required"))
        return
    if case == "disabled":
        pc["structured_replies"] = False
    if case == "another-model":
        pc["model"] = "openai/gpt-4o-mini"
    if case == "metadata":
        ctx = core.ContextState(term_proposals=True)
    if case == "budget":
        c["general"]["request_token_limit"] = 350
    _, (payload,) = send(c, '[{"id":"91","text":"لوفي"}]', context=ctx)
    assert "response_format" not in payload


@pytest.mark.parametrize(("src","dst","want"), [
    ("Luffy!", "لوفي!", '"لوفي"!'),
    ("Luffy!", '"لوفي"!', '"لوفي"!'),
    ("He is here.", "لوفي هنا.", "لوفي هنا."),
    ("Luffy!", "لوفيا!", "لوفيا!"),
    ("Luffy!", "لوفيّان!", "لوفيّان!"),  # a combining mark does not end an Arabic word
    ("Luffy!", "لوفي\u200cا!", "لوفي\u200cا!"),  # Persian join control is not a boundary either
    ("Luffy!", "قبطاننا!", "قبطاننا!"),
    ("Luffy!", "«لوفي»!", "«لوفي»!"),
    ("Luffy!", "(لوفي)!", "(لوفي)!"),
    ("Luffy!", "“<TAG_1>لوفي<TAG_2>”!", "“<TAG_1>لوفي<TAG_2>”!"),
    ("Luffy!", "<TAG_1>لوفي<TAG_2>!", '<TAG_1>"لوفي"<TAG_2>!'),
    ("Luffy!", "هنا<ASS_BREAK_1>لوفي!", 'هنا<ASS_BREAK_1>"لوفي"!'),
    ("Luffy!", "لو<TAG_1>في!", "لو<TAG_1>في!"),
    ("Luffy!", "لوفي لوفي", "لوفي لوفي"),
    ("Mc<TAG_1>Luffy!", "لوفي!", "لوفي!"),
])
def test_typography_does_not_guess_or_break_markup(src,dst,want):
    u = unit(src, __speaker__="Luffy")
    result,_ = format_names([u], {u.id: dst}, {"Luffy":"لوفي"}, "quotes")
    assert result[u.id] == want


def test_only_approved_unambiguous_target_language_names(tmp_path):
    rows = [{"source_term":s,"target_term":t,"category":k,"status":status,"target_language":lang}
            for s,t,k,status,lang in [("Luffy","لوفي","character","approved","ar"),("May","ماي","person","approved","ar"),
                ("Hope","هوب","person","approved","ar"),("Port","ميناء","term","approved","ar"),
                ("Zoro","زورو","name","proposed","ar"),("Ars","Ars","name","approved","fr")]]
    path = tmp_path / "terms.json"
    path.write_text(json.dumps(rows))
    assert approved_pairs({}, {}, path, "en", "ar") == {"Luffy":"لوفي"}
    assert approved_pairs({"cast":[{"name":"Luffy","aliases":[]}]},{"Luffy":"لوفي"},None,"en","ar") == {"Luffy":"لوفي"}


@pytest.mark.parametrize("ext",["srt","ass"])
def test_actual_translation_export_modes_no_extra_call(tmp_path,ext,monkeypatch):
    src = tmp_path / ("demo.en."+ext)
    if ext == "ass":
        body = (Path(__file__).parent/"fixtures/gui/tiny.en.ass").read_text()
        header = body[:body.index("Dialogue:")]
        src.write_text(header + "Dialogue: 0,0:00:01.00,0:00:03.00,Default,Luffy,0,0,0,,"
                       +r"{\i1}Luffy{\i0}!"+"\n",encoding="utf-8")
    else:
        src.write_text("1\n00:00:01,000 --> 00:00:03,000\nLuffy!\n",encoding="utf-8")
    g = tmp_path/"names.json"
    g.write_text(json.dumps([{"category":"character","status":"approved","source_term":"Luffy","target_term":"لوفي"}]))
    calls=[]
    def fake(units,*a,**k):
        calls.append([u.text for u in units])
        return {u.id:u.text.replace("Luffy","لوفي") for u in units}
    monkeypatch.setattr(core, "translate_chunk", fake)
    for mode,expected in [("off","لوفي"),("quotes",'"لوفي"'),("parentheses","(لوفي)")]:
        c=cfg()
        c["general"]["rtl_inline_style_cleanup"] = "keep"
        c["general"].update(glossary=str(g), character_name_style=mode)
        trace={}
        before=len(calls)
        out=core.translate_subtitle_file(src,"en","ar","openrouter",c,overwrite=True,trace=trace)
        text=out.read_text(encoding="utf-8-sig")
        assert ".failed" not in out.name and len(calls)==before+1
        assert calls[-1]==calls[0]
        if mode!="off":
            assert trace["character_names"]["wrapped"]==1
        if ext=="ass":
            visible = text.translate({0x202B: None, 0x202C: None})
            assert r"{\i1}"+expected+r"{\i0}" in visible and "Default,Luffy,0,0,0,," in text
        else:
            assert expected+"!" in text and "00:00:01,000 --> 00:00:03,000" in text
