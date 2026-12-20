import pytest
from nyx_ai_translator import core
from nyx_ai_translator.subtitles.integrity import subtitle_preflight


def srt(*texts):
    return "\n".join(f"{i}\n00:00:0{i},000 --> 00:00:0{i+1},000\n{text}\n" for i,text in enumerate(texts,1))


def test_zero_srt_is_preserved_but_reverse_not_allowed():
    for end, ok in (("01",True),("00",False)):
        raw = srt("Flash").replace("02,000",end+",000")
        doc = core.parse_subtitle_text(raw, ".srt")
        assert subtitle_preflight(raw,doc).ok == ok
        assert core.rebuild_subtitle(doc,{"1":"F"}) == raw.replace("Flash","F")


@pytest.mark.parametrize("header",["WEBVTT","WEBVTT - restored"])
def test_short_webvtt_and_credit_order(header):
    raw = header+"\nKind: captions\nLanguage: en\n\nSTYLE\n::cue {color: red}\n\nREGION\nid:r\n\nid\n00:08.000 --> 00:10.000\nHello\n"
    doc = core.parse_subtitle_text(raw,".vtt")
    assert subtitle_preflight(raw,doc).ok
    out = core.add_translator_note_to_output(raw,"vtt")
    assert out.startswith(raw.split("\n\n")[0]+"\n\n")
    assert out.index("REGION") < out.index("nyx-translator-note") < out.index("\nid\n")
    assert core.add_translator_note_to_output(out,"vtt") == out


def test_literal_transport_tokens_must_belong_to_the_same_cue():
    raw = srt("Print <TAG_1> twice: <TAG_1>", "Other")
    doc = core.parse_subtitle_text(raw,".srt")
    assert core.validate_output(doc,raw).ok
    moved = raw.replace("twice: <TAG_1>","twice:").replace("Other","Other <TAG_1>")
    assert not core.validate_output(doc,moved).ok
    assert not core.validate_output(doc,raw.replace("Other","Other <TAG_2>")).ok


def test_protect_sign_and_code_without_freezing_prose():
    doc = core.parse_subtitle_text(srt(r"{\an8}CLOSED",'{"id": 7, "text": "Ready"}','{Are you there?}'),".srt")
    assert doc.units[0].text == "CLOSED" and doc.units[1].text == ""
    assert "there" in doc.units[2].text
    code = srt("print('hi')")
    assert not core.validate_output(core.parse_subtitle_text(code, ".srt"), code.replace("hi","bye")).ok
    out = core.rebuild_subtitle(doc,{"1":"مغلق","2":"wrong","3":"{هل أنت هنا؟}"})
    assert r"{\an8}مغلق" in out and '{"id": 7, "text": "Ready"}' in out


@pytest.mark.parametrize("phrase,required", [
    ("Use @light_keeper and #beacon.", ["@light_keeper","#beacon"]),
    ("Copy שלום and می‌روم exactly.", ["שלום","می‌روم"]),
    ("<ruby>海<rt>umi</rt></ruby> means sea.", ["<ruby>海<rt>umi</rt></ruby>"]),
    ("print('hello')", ["print('hello')"]),
    ("Price:&nbsp;7&nbsp;coins", ["&nbsp;"]),
    ("Visit www.lantern.example or mail crew@lantern.example.", ["www.lantern.example","crew@lantern.example"]),
])
def test_explicit_literal_examples_are_protected_but_surrounding_dialogue_is_not(phrase,required):
    doc = core.parse_subtitle_text(srt(phrase),".srt")
    unit = doc.units[0]
    assert all(s not in unit.text for s in required)
    assert all(s in core.rebuild_subtitle(doc,{unit.id:unit.text}) for s in required)
    assert core.parse_subtitle_text(srt("I said שלום again."),".srt").units[0].text.endswith("שלום again.")
    assert core.parse_subtitle_text(srt("Give me the print (today)."),".srt").units[0].text.startswith("Give me")

def test_ruby_lemma_qa_exempts_only_the_intact_source_example():
    label = "<ruby>海<rt>umi</rt></ruby>"
    doc = core.parse_subtitle_text(srt(label+" means sea."),".srt")
    assert core.validate_output(doc,srt(label+" تعني البحر."),"ar",source_language="en",strict_script_qa=True).ok
    assert not core.validate_output(doc,srt(label+" تعني 海 البحر."),"ar",source_language="en",strict_script_qa=True).ok


def test_source_licensed_foreign_literal_is_not_script_leakage_elsewhere():
    raw = srt("Copy שלום exactly.", "Close the gate.")
    doc = core.parse_subtitle_text(raw,".srt")
    out = srt("انسخ שלום تمامًا.", "أغلق الباب.")
    assert core.validate_output(doc,out,"ar",source_language="en",strict_script_qa=True).ok
    leaked = out.replace("أغلق الباب.", "أغلق שלום الباب.")
    assert not core.validate_output(doc,leaked,"ar",source_language="en",strict_script_qa=True).ok

def test_one_broken_cue_keeps_good_siblings_and_reports_source(tmp_path,monkeypatch):
    f = tmp_path/"small.srt"
    f.write_text(srt("A <i>small</i> lamp.","Get out.",'{"id": 7}'),encoding="utf8")
    calls = []
    def translate(units,*a,**kw):
        calls.append([u.id for u in units])
        return {"1":"Une petite lampe.","2":"Sortez."}
    monkeypatch.setattr(core,"translate_units",translate)
    cfg = core.default_config()
    cfg["general"]["rtl_inline_style_cleanup"] = "keep"
    cfg["general"].update(default_quality="balanced", add_translator_note=False)
    trace = {}
    out = core.translate_subtitle_file(f,"en","fr","openrouter",cfg,trace=trace)
    raw = out.read_text("utf-8-sig")
    assert 'A <i>small</i> lamp.' in raw and "Sortez." in raw and '{"id": 7}' in raw
    assert calls == [["1","2"]]
    assert trace["output_checks"]["failed_closed_cue_ids"] == ["1"]
    doc = core.parse_subtitle_text(f.read_text(),".srt")
    assert not core.validate_output(doc,f.read_text().replace("00:00:01,000","00:00:00,000")).ok
