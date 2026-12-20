"""Keep the provider's accepted words intact through the scheduler and export."""
import re

import pytest

from phase31b_gate5_support import root as root
from nyx_ai_translator import core
from nyx_ai_translator.pipeline import scheduler
from nyx_ai_translator.subtitles import parse_subtitle_text
from nyx_ai_translator.subtitles.ass import strip_bidi_presentation_controls


@pytest.mark.parametrize("pack", ["none", "fantasy-rpg"])
@pytest.mark.parametrize("lang, text", [
    ("ar", "عدو <TAG_1>العدو<TAG_2> صديقي."),
    ("ar", "الأرض <TAG_1>و<TAG_2>القمر."),
    ("ar", "هؤلاء <TAG_1>هم<TAG_2> الفائزون."),
    ("ar", "نأكل <TAG_1>ون <TAG_2>ننام."),
    ("ar", "ساعد<TAG_1>ني<TAG_2> الآن."),
    ("en", "Go <TAG_1>go<TAG_2> now."),
    ("fr", "Le <TAG_1>tout<TAG_2> premier."),
    ("ja", "彼は<TAG_1>本当<TAG_2>に来る。"),
    ("zh", "我<TAG_1>真的<TAG_2>知道。"),
])
def test_preserve_accepted_words_and_spaces(pack, lang, text):
    cfg = core.default_config()
    cfg["general"]["domain_pack"] = pack
    doc = parse_subtitle_text(
        "[Script Info]\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        r"Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,An {\i1}example{\i0} line.", ".ass"
    )
    unit, = doc.units
    result = scheduler._translate_chunk_adaptive(
        [unit], "de", lang, "openrouter", cfg,
        translate_chunk_func=lambda *a, **kw: {unit.id: text},
    )
    assert result[unit.id] == text
    rendered = core.rebuild_subtitle_for_target(doc, result, lang)
    line, = [s for s in rendered.splitlines() if s.startswith("Dialogue:")]
    actual = strip_bidi_presentation_controls(line.split(",", 9)[9])
    assert actual == text.replace("<TAG_1>", r"{\i1}").replace("<TAG_2>", r"{\i0}")
    assert re.sub(r"\{[^}]+\}", "", actual) == re.sub(r"<TAG_\d+>", "", text)


_G1_ASS = ("[Script Info]\n[V4+ Styles]\nFormat: Name, Encoding\nStyle: Default,1\n"
           "[Events]\nFormat: Layer, Start, End, Style, Text, Effect\n"
           "Dialogue: 0,0:00:01.00,0:00:03.00,Default,")
_G1_VTT = ("WEBVTT title\n\nSTYLE\n::cue { color: red; }\n\nREGION\nid:space\n\nNOTE Keep & <i>\n\n"
           "speaker-a\n00:01.000 --> 00:03.000 align:start line:50%\n")
_G1_SRT = "17\n00:00:01,000 --> 00:00:03,000\n"


@pytest.mark.parametrize("ext", [".srt", ".ass", ".ssa", ".vtt"])
def test_g1_unchanged_tokens_and_physical_lines(ext):
    source = (_G1_ASS + r"{\i1}<TAG_1>{\i0}\NKeep" + "\u2028all,fx" if ext in {".ass", ".ssa"} else
              (_G1_SRT if ext == ".srt" else _G1_VTT) + "  <i><INLINE_TAG_2></i> X\u2028Y  ")
    doc = parse_subtitle_text(source, ext)
    for mapping in ({}, {"1": doc.units[0].original_text}, {"1": doc.units[0].text}):
        assert doc.serialize(core.rebuild_subtitle(doc, mapping)) == source
    assert "\u2028" in doc.units[0].original_text


@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\x85", "\v", "\f"])
def test_g1_separators_and_forbidden_controls(sep):
    original = _G1_SRT + f"Before{sep}after\n\n20\n00:00:04,000 --> 00:00:05,000\nTwo\n"
    doc = parse_subtitle_text(original, ".srt")
    assert doc.units[0].original_text == f"Before{sep}after"
    assert core.validate_output(doc, original).ok
    if sep in "\v\f":
        changed = original.replace(sep, "").replace("Two", f"Tw{sep}o")
        assert any("forbidden control" in e and "2" in e for e in core.validate_output(doc, changed).errors)


@pytest.mark.parametrize("ext,source,before,after", [
    (".ass", _G1_ASS + "Hello,fx", "01.00", "01.50"),
    (".ssa", _G1_ASS + "Hello,fx", ",fx", ",different"),
    (".ass", _G1_ASS + "Hello,fx", "Default,Hello", "Sign,Hello"),
    (".vtt", _G1_VTT + "Hello", "align:start", "align:end"),
    (".vtt", _G1_VTT + "Hello", "Keep &", "Changed &"),
    (".srt", _G1_SRT + "Hello", "Hello", "Hello\n\nstranded"),
    (".vtt", _G1_VTT + "Hello", "Hello", "Hello\n\nstranded"),
])
def test_g1_structure(ext, source, before, after):
    doc = parse_subtitle_text(source, ext)
    assert not core.validate_output(doc, source.replace(before, after)).ok


def test_g1_vtt_escape_and_credit():
    original = _G1_VTT + "<v Sam><ruby>字<rt>ji</rt></ruby> &amp; <00:02.000><i>Old</i>"
    doc = parse_subtitle_text(original, ".vtt")
    text = doc.units[0].text.replace("Old", "A & B < 3 --> C")
    rendered = core.rebuild_subtitle(doc, {"1": text})
    assert rendered.rstrip("\n") == original.replace("Old", "A &amp; B &lt; 3 --&gt; C")
    assert core.validate_output(doc, rendered).ok
    credit = core.add_translator_note_to_output(rendered, ".vtt", "A & B --> C")
    assert "A &amp; B --&gt; C" in credit


@pytest.mark.parametrize("ext", [".ass", ".ssa"])
def test_g1_rtl_bilingual_credit_and_suffix(tmp_path, monkeypatch, ext):
    path = tmp_path / ("sample.en" + ext)
    path.write_bytes((_G1_ASS + r"{\i1}First{\i0}\NNext,fx").replace("\n", "\r\n").encode())
    cfg = core.default_config()
    cfg["general"].update(bilingual_output=True, rtl_ass_auto_direction=True, add_translator_note=True,
                          rtl_inline_style_cleanup="off", arabic_gender_mode="off", default_quality="fast")
    def answer(units, *args, **kwargs):
        return {u.id: u.text.replace("First", "أول").replace("Next", "ثان؟") for u in units}
    monkeypatch.setattr(core, "translate_units", answer)
    saved = core.translate_subtitle_file(path, "en", "ar", "openrouter", cfg)
    data = saved.read_bytes().decode("utf-8-sig")
    assert "Style: Default,-1\r\n" in data
    assert "nyx-translator-credit" in data and "\u202b" in data
    cue = parse_subtitle_text(data, ext).units[-1]
    assert cue.tags["__ass_suffix__"] == ",fx"
    assert cue.original_text.count(r"\N") == 3 and r"{\i1}" in cue.original_text and "ثان؟" in cue.original_text


@pytest.mark.parametrize("note", ["First\nSecond", "First\rSecond", "First\fSecond"])
def test_g1_invalid_credit_before_dispatch(tmp_path, monkeypatch, note):
    path = tmp_path / "movie.en.srt"
    path.write_bytes((_G1_SRT + "Source").encode())
    cfg = core.default_config()
    cfg["general"].update(add_translator_note=True, translator_note_text=note, default_quality="fast")
    calls = []

    def translate(units, *args, **kwargs):
        calls.append([unit.id for unit in units])
        return {"1": "Target"}

    monkeypatch.setattr(core, "translate_units", translate)
    with pytest.raises(ValueError, match="translator credit"):
        core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg)
    assert calls == [] and list(tmp_path.glob("*.srt")) == [path]
    with pytest.raises(ValueError, match="translator credit"):
        core.estimate_file(path, provider="openrouter", cfg=cfg, source_language="en", targets=("fr",))
    cfg["general"]["add_translator_note"] = False
    assert core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg).exists()
    assert calls == [["1"]]


def test_g1_damage_after_bilingual_render_kept_as_failed(root, monkeypatch):
    from nyx_ai_translator.storage import publication

    path = root / "movie.en.srt"
    original = (_G1_SRT + "Source").encode()
    path.write_bytes(original)
    cfg = core.default_config()
    cfg["general"].update(bilingual_output=True, add_translator_note=True, default_quality="fast")
    calls, notes = [], []

    def translate(units, *args, **kwargs):
        calls.append([unit.id for unit in units])
        return {"1": "Café"}

    monkeypatch.setattr(core, "translate_units", translate)
    rebuild = core.rebuild_subtitle
    monkeypatch.setattr(core, "rebuild_subtitle", lambda *a, **kw: rebuild(*a, **kw).replace("Source\nCafé", "Café"))
    with publication.collect() as evidence, pytest.raises(publication.ValidationFailure, match="payload|complete") as failure:
        core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg, progress=notes.append)
    saved = failure.value.output
    assert saved.name.endswith(".failed.srt") and evidence.paths["failed-output"] == saved
    assert "translated-output" not in evidence.paths and not any("Saved translated subtitle" in n for n in notes)
    assert "Café" in saved.read_bytes().decode("utf-8-sig")
    assert calls == [["1"]] and path.read_bytes() == original and set(root.glob("*.srt")) == {path, saved}


def test_g1_final_reparse_failure_keeps_serialized_draft(tmp_path, monkeypatch):
    from nyx_ai_translator.pipeline import qa
    from nyx_ai_translator.storage.publication import ValidationFailure

    path = tmp_path / "sample.en.srt"
    path.write_bytes((_G1_SRT + "Source").encode())
    cfg = core.default_config()
    cfg["general"].update(bilingual_output=True, add_translator_note=False, default_quality="fast")
    monkeypatch.setattr(core, "translate_units", lambda *a, **kw: {"1": "Target"})
    parse = qa.parse_subtitle_text

    def reparse(text, ext):
        if "Source\nTarget" in text:
            raise ValueError("synthetic parse error")
        return parse(text, ext)

    monkeypatch.setattr(qa, "parse_subtitle_text", reparse)
    with pytest.raises(ValidationFailure, match="parse") as failure:
        core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg)
    assert failure.value.output.name.endswith(".failed.srt")
    assert failure.value.output.read_bytes().decode("utf-8-sig").endswith("Source\nTarget")


@pytest.mark.parametrize("sep", ["\v", "\f"])
def test_g1_existing_controls_preserved_during_translation(tmp_path, monkeypatch, sep):
    path = tmp_path / "movie.en.srt"
    original = _G1_SRT + f"One{sep}two\n\n20\n00:00:04,000 --> 00:00:05,000\nOld\n"
    path.write_bytes(original.encode())
    cfg = core.default_config()
    cfg["general"].update(add_translator_note=False, default_quality="fast")
    monkeypatch.setattr(core, "translate_units", lambda units, *a, **kw: {u.id: u.text.replace("Old", "New") for u in units})
    output = core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg)
    assert output.read_bytes().decode("utf-8-sig").endswith(original.replace("Old", "New"))


def test_g1_vtt_credit_preserves_block_spacing():
    original = _G1_VTT.replace("\n\n", "\n \t\n") + "One\n\nother\n00:04.000 --> 00:05.000\nTwo\n"
    output = core.add_translator_note_to_output(original, ".vtt", visible=False)
    assert output.startswith(original.split("speaker-a")[0])
    assert output.endswith("speaker-a" + original.split("speaker-a")[1])


def test_g1_vtt_removes_delimiter_formed_during_restoration():
    doc = parse_subtitle_text(_G1_VTT + "Old", ".vtt")
    text = core.rebuild_subtitle(doc, {"1": "A --<TAG_2>> B"})
    assert text.endswith("A --&gt; B\n")


def test_g2_plain_srt_reuses_validated_payloads(tmp_path, monkeypatch):
    from nyx_ai_translator.pipeline import qa
    from nyx_ai_translator.subtitles import common

    src = tmp_path / "simple.srt"
    src.write_bytes(b"1\r\n00:00:01,000 --> 00:00:02,000\r\nHello.")
    counts = []
    parse, payloads = qa.parse_subtitle_text, common.rendered_payloads

    finalize = core.finalize_output

    def check_final(*args, **kwargs):
        def read(text, ext):
            counts.append("reparse")
            return parse(text, ext)
        with monkeypatch.context() as patch:
            patch.setattr(qa, "parse_subtitle_text", read)
            return finalize(*args, **kwargs)

    def render(*args, **kwargs):
        counts.append("payloads")
        return payloads(*args, **kwargs)

    monkeypatch.setattr(core, "finalize_output", check_final)
    monkeypatch.setattr(common, "rendered_payloads", render)
    monkeypatch.setattr(core, "translate_units", lambda *a, **kw: {"1": "Bonjour."})
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", add_translator_note=False)
    out = core.translate_subtitle_file(src, "en", "fr", "openrouter", cfg)
    text = out.read_bytes().decode("utf-8-sig")
    assert text == "1\r\n00:00:01,000 --> 00:00:02,000\r\nBonjour."
    assert counts == ["payloads"]


def test_g2_plain_srt_still_checks_final_payload(tmp_path, monkeypatch):
    from nyx_ai_translator.models import SubtitleDocument
    from nyx_ai_translator.storage.publication import ValidationFailure

    src = tmp_path / "simple.srt"
    src.write_bytes(b"1\n00:00:01,000 --> 00:00:02,000\nHello.\n")
    serialize = SubtitleDocument.serialize
    monkeypatch.setattr(SubtitleDocument, "serialize",
                        lambda doc, text: serialize(doc, text).replace("Bonjour.", "Bon"))
    monkeypatch.setattr(core, "translate_units", lambda *a, **kw: {"1": "Bonjour."})
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", add_translator_note=False)
    with pytest.raises(ValidationFailure, match="payload") as exc:
        core.translate_subtitle_file(src, "en", "fr", "openrouter", cfg)
    assert exc.value.output.name.endswith(".failed.srt")
