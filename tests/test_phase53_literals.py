"""Visible SRT/ASS dialogue, hidden markup, and local reconstruction. Offline only."""

import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline import qa, readability
from nyx_ai_translator.pipeline.memory import context_fingerprint
from nyx_ai_translator.providers.protocol import PAYLOAD_HEADER
from nyx_ai_translator.reports.bilingual import BilingualReview
from nyx_ai_translator.reports.evidence_text import project_source, projected_quote
from nyx_ai_translator.reports.review_layout import display_text, restore_protected_layout, verify_visible
from nyx_ai_translator.subtitles.ass import restore_tags
from nyx_ai_translator.subtitles.credits import aligned_units
from nyx_ai_translator.subtitles.emphasis import prepare_document
from nyx_ai_translator.subtitles.integrity import review_markup


def subtitle(ext, lines):
    if ext == ".srt":
        return "\n".join(f"{i}\n00:00:{i*4:02},000 --> 00:00:{i*4+3:02},000\n{line}\n"
                         for i, line in enumerate(lines, 1))
    actor = "Actor" if ext == ".ssa" else "Name"
    return (
        f"[Events]\nFormat: Start, End, Style, {actor}, Text\n"
        + "".join(f"Dialogue: 0:00:{i*4:02}.00,0:00:{i*4+3:02}.00,Default,Ari,{line}\n"
                  for i, line in enumerate(lines, 1))
    )


def document(text, ext=".srt"):
    return core.parse_subtitle_text(subtitle(ext, [text]), ext)


OPEN = "<INLINE_TAG_1>"
CLOSE = "<INLINE_TAG_2>"


@pytest.mark.parametrize("ext", [".srt", ".ass", ".ssa"])
def test_offline_request_resume_and_reopened_dialogue(tmp_path, monkeypatch, ext):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "profile")
    source = tmp_path / ("station.en" + ext)
    linebreak = "\n" if ext == ".srt" else r"\N"
    # ASS has already assigned its control token when hash protection runs.
    left, right = (OPEN, CLOSE) if ext == ".srt" else (CLOSE, "<INLINE_TAG_3>")
    shell = '<font title="HIDDEN_ATTRIBUTE" color="#12ab34">'
    rows = [
        ("<Where are you going?>", OPEN + "Where are you going?" + CLOSE,
         OPEN + "Où allez-vous ?" + CLOSE, "<Où allez-vous ?>"),
        ("Say <I am leaving>.", "Say " + OPEN + "I am leaving" + CLOSE + ".",
         "Dis " + OPEN + "Je m’en vais" + CLOSE + ".", "Dis <Je m’en vais>."),
        ("#Always with you#", OPEN + "Always with you" + CLOSE,
         OPEN + "Toujours avec toi" + CLOSE, "#Toujours avec toi#"),
        (shell + "Keep quiet.</font>", OPEN + "Keep quiet." + CLOSE,
         OPEN + "Fais silence." + CLOSE, shell + "Fais silence.</font>"),
        (f"#Come{linebreak}with us!#", left + "Come<ASS_BREAK_1>with us!" + right,
         left + "Viens<ASS_BREAK_1>avec nous !" + right, f"#Viens{linebreak}avec nous !#"),
        ("The bus stopped.", "The bus stopped.", "Le bus s’est arrêté.", "Le bus s’est arrêté."),
        ("<Where are you going?>", OPEN + "Where are you going?" + CLOSE,
         OPEN + "Où partez-vous ?" + CLOSE, "<Où partez-vous ?>"),
    ]
    original = subtitle(ext, [s for s, _, _, _ in rows])
    source.write_text(original, encoding="utf-8")
    expected = subtitle(ext, [s for _, _, _, s in rows])
    if ext != ".srt":
        # Non-visible ASS provenance is retained even when the credit cue is disabled.
        expected = ("; NYX-TRANSLATION: generated-by=Nyx AI Translator; schema=1\n"
                    "; SUBNYX: generated-by=SubNyx; schema=1\n") + expected
    replies = {str(i): row[2] for i, row in enumerate(rows, 1)}
    requests = []

    def send(url, payload, **kwargs):
        assert "HIDDEN_ATTRIBUTE" not in json.dumps(payload)
        items = json.loads(payload["messages"][-1]["content"].rsplit(PAYLOAD_HEADER, 1)[1])
        requests.append(items)
        answers = {item["id"]: replies[item["id"]] for item in items}
        return {"choices": [{"message": {"content": json.dumps(answers)}}]}

    monkeypatch.setattr(core, "json_http", send)
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="fixture")
    cfg["general"].update(add_translator_note=False, character_name_style="off", default_quality="balanced",
                          request_interval=0, fallback_providers=[])
    expected_items = [{"id": str(i), "text": row[1]} for i, row in enumerate(rows, 1)]
    if ext != ".srt":
        for item in expected_items:
            item["speaker"] = "Ari"
    for _ in range(2):
        out = core.translate_subtitle_file(source, "en", "fr", "openrouter", cfg, overwrite=True, resume=True)
        assert requests == [expected_items]
        assert source.read_text(encoding="utf-8") == original
        saved = out.read_text(encoding="utf-8-sig")
        assert saved == expected
        reopened = core.parse_subtitle_text(saved, ext)
        assert [display_text(u, reopened.format) for u in reopened.units] == [
            "<Où allez-vous ?>", "Dis <Je m’en vais>.", "#Toujours avec toi#", "Fais silence.",
            "#Viens\navec nous !#", "Le bus s’est arrêté.", "<Où partez-vous ?>",
        ]
    estimate = core.estimate_file(source, cfg=cfg, provider="openrouter", source_language="en",
                                  targets=("fr",), resume=True)
    assert estimate["privacy_receipt"]["checkpoint_hits"] == len(rows)
    assert requests == [expected_items]


@pytest.mark.parametrize("ext", [".srt", ".ass", ".ssa"])
@pytest.mark.parametrize("left,right", [("<", ">"), ("#", "#")])
def test_only_full_pairs_can_be_repaired_locally(tmp_path, monkeypatch, ext, left, right):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "profile")
    path = tmp_path / ("depart.en" + ext)
    lines = ["<Where are you going?>", "<I am leaving>", "#Always with you#",
             f"Say {left}Good morning!{right}", "The train stopped."]
    path.write_text(subtitle(ext, lines), encoding="utf-8")
    replies = {
        "1": "Où vas-tu ?" + OPEN + CLOSE,
        "2": OPEN + "Je pars" + CLOSE,
        "3": OPEN + CLOSE + "Toujours avec toi",
        "4": "Dis bonne journée !" + OPEN + " " + CLOSE,
        "5": "Le train s’est arrêté.",
    }
    calls = []

    def send(url, payload, **kwargs):
        items = json.loads(payload["messages"][-1]["content"].rsplit(PAYLOAD_HEADER, 1)[1])
        calls.append([(row["id"], row["text"]) for row in items])
        response = {row["id"]: replies[row["id"]] for row in items}
        if len(calls) == 2:
            response["4"] = "Dis " + OPEN + "Bonne journée !" + CLOSE
        return {"choices": [{"message": {"content": json.dumps(response)}}]}

    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="fixture")
    cfg["general"].update(add_translator_note=False, character_name_style="off", default_quality="balanced",
                          request_interval=0, fallback_providers=[])
    monkeypatch.setattr(core, "json_http", send)
    out = core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg, resume=False)
    inline = ("4", "Say " + OPEN + "Good morning!" + CLOSE)
    assert calls == [[("1", OPEN + "Where are you going?" + CLOSE), ("2", OPEN + "I am leaving" + CLOSE),
                      ("3", OPEN + "Always with you" + CLOSE), inline, ("5", "The train stopped.")], [inline]]
    doc = core.parse_subtitle_text(out.read_text(encoding="utf-8-sig"), ext)
    expected = ["<Où vas-tu ?>", "<Je pars>", "#Toujours avec toi#",
                f"Dis {left}Bonne journée !{right}", "Le train s’est arrêté."]
    assert [u.original_text for u in doc.units] == expected
    assert [display_text(u, doc.format) for u in doc.units] == expected


@pytest.mark.parametrize("ext", [".srt", ".ass", ".ssa"])
@pytest.mark.parametrize("mode,locale,keep", [
    ("keep", "ar", True), ("remove", "fr", False), ("automatic", "fr", True), ("automatic", "ar", False),
])
@pytest.mark.parametrize("text,plain", [
    ("<i><I am leaving></i>", "<I am leaving>"),
    ("Ask <Where <b>are</b> we?>", "Ask <Where are we?>"),
    ("Go #with <u>us</u> now#.", "Go #with us now#."),
])
def test_emphasis_around_and_within_dialogue(ext, mode, locale, keep, text, plain):
    doc = prepare_document(document(text, ext), locale, mode)
    unit, = doc.units
    assert display_text(unit, doc.format) == plain
    assert restore_tags(unit.text, unit.tags) == (text if keep else plain)
    assert unit.original_text == (text if keep else plain)
    assert doc.interpretation == ":dialogue-delimiters-v1"


@pytest.mark.parametrize("ext", [".srt", ".ass", ".ssa"])
@pytest.mark.parametrize("body", ["Can we leave?", "Je pars demain", "هل تراني الآن؟", "Wait هنا please!"])
def test_visible_dialogue_survives_review_edits(ext, body):
    raw = f"({body}) <{body}>."
    doc = document(raw, ext)
    unit, = doc.units
    assert unit.text == f"({body}) {OPEN}{body}{CLOSE}."
    assert display_text(unit, doc.format) == project_source(unit, doc.format).text == raw
    assert projected_quote(f"<{body}>", unit, doc.format) == f"<{body}>"
    assert review_markup(raw, doc.format) == []
    changed = "Partons <Nous sommes prêts !>."
    restored = restore_protected_layout(unit, changed, ass_breaks=ext != ".srt")
    verify_visible(unit, doc.format, changed, restored)
    assert restored == changed
    reading = readability.cue_reading(changed, doc.format, 3, readability.resolve_readability_profile("fr"))
    assert reading["cpl"] == len("Partons Nous sommes prêts !.")


@pytest.mark.parametrize("ext", [".srt", ".ass", ".ssa"])
@pytest.mark.parametrize("text,secret", [
    ('<font face="Hidden Font" color="#ABCDEF">Hello</font>', "Hidden Font"),
    ("<custom private>Yes</custom>", "private"),
    ("<Custom internal data>Here</Custom>", "internal"),
    ("<v Private Note>Now</v>", "Private"),
    ("<v.blue-label Private Note.>Now</v>", "Private"),
    ("<img src=x onerror=INERT>Look", "INERT"),
    ('<i title="INERT">Hello</i>', "INERT"),
    ("<00:00:04.123>Here", "04.123"),
    ("x<y and z>w", "y and z"),
    ("#Solo# #First #Second @Visitor", "First"),
    ("#abc and #ABCDEF", "ABCDEF"),
    ("#Unmatched at sunset", "Unmatched"),
    ("See https://example.invalid/#here or info@example.invalid", "example.invalid"),
    ("See &amp; and &#x3f;", "amp"),
    ("Look <INLINE_TAG_7> here", "INLINE_TAG_7"),
])
def test_opaque_controls_keep_previous_interpretation(ext, text, secret):
    doc = document(text, ext)
    unit, = doc.units
    assert secret not in unit.text
    assert restore_tags(unit.text, unit.tags) == text
    assert not doc.interpretation


def test_verbatim_and_vtt_keep_previous_semantics():
    for body in ('print("<Where are you going?>")', '{"value":"#Always with you#"}'):
        doc = document(body)
        assert not doc.interpretation and not doc.units[0].text
        assert doc.units[0].tags["__verbatim__"] == body
    vtt = "WEBVTT\n\n1\n00:01.000 --> 00:03.000\n<v Morning Bell><I am leaving>Now</v>\n"
    doc = core.parse_subtitle_text(vtt, ".vtt")
    unit, = doc.units
    assert not doc.interpretation
    assert display_text(unit, "vtt") == "Now"
    assert unit.tags["__speaker__"] == "Morning Bell"
    assert review_markup(unit.original_text, "vtt") == ["<v Morning Bell>", "<I am leaving>", "</v>"]


def test_ass_overrides_preserved_and_drawing_skipped():
    first = r"{\an8\pos(10,20)}<Are {\i1}you{\i0} ready?>"
    lines = [first, r"{\k15}Stay {\k20}here", r"{\p1}m 0 0 l 10 10{\p0}"]
    doc = core.parse_subtitle_text(subtitle(".ass", lines), ".ass")
    one, two = doc.units
    assert display_text(one, "ass") == "<Are you ready?>"
    assert "pos" not in one.text and "k15" not in two.text
    assert restore_tags(one.text, one.tags) == first
    assert restore_tags(two.text, two.tags) == lines[1]


@pytest.mark.parametrize("ext", [".srt", ".ass", ".ssa"])
def test_speech_is_not_an_italic_tag_and_real_failures_still_fail(ext):
    doc = document("<I am leaving>", ext)
    target = subtitle(ext, ["<Je m’en vais>"])
    assert qa.validate_output(doc, target, "fr").ok
    assert not qa.cue_structure_changed(doc.units[0], core.parse_subtitle_text(target, ext).units[0])
    assert not qa.validate_output(doc, target.replace("vais>", "vais"), "fr").ok
    assert not qa.validate_output(doc, target.replace("vais", "<i>vais</i>"), "fr").ok
    assert not qa.validate_output(document("<i>Stay</i>", ext), subtitle(ext, ["Reste"]), "fr").ok


def test_memory_context_includes_the_newly_visible_neighbor():
    def key(words):
        doc = core.parse_subtitle_text(subtitle(".srt", [words, "Stay here."]), ".srt")
        return context_fingerprint(doc.units, 1)

    assert key("<I am leaving>") != key("<I am returning>")
    assert key("#Always with you#") != key("#Never with you#")


@pytest.mark.parametrize("ext", [".srt", ".ass", ".ssa"])
@pytest.mark.parametrize("text", [
    "#Dead or alive#", "#Fade into you#", '#She said: "Jump!"#',
    '<The watch reads: "07:30".>', "<Stay here; wait for me.>",
    "<U.S. troops are here.>", "<I... don't know.>",
])
def test_ordinary_words_numbers_and_quotes_are_dialogue(ext, text):
    unit, = document(text, ext).units
    assert unit.text == OPEN + text[1:-1] + CLOSE
    assert restore_tags(unit.text, unit.tags) == text


@pytest.mark.parametrize("ext", [".srt", ".ass", ".ssa"])
def test_single_word_draft_guided_by_source_through_paired_review(tmp_path, monkeypatch, ext):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "profile")
    path = tmp_path / ("leaving.en" + ext)
    lines = ["<I am leaving>", "<Meet me at 7.>", "#Bad moon rising#", "#We have 2 hearts#",
             "#Run away!#", "Wait here."]
    path.write_text(subtitle(ext, lines), encoding="utf-8")
    expected = ["<Salgo>", "<Quedamos a las 7.>", "#Luna en ascenso#", "#Tenemos 2 corazones#",
                "#Corre!#", "Espera aquí."]
    calls = []

    def markers(values):
        return [OPEN + s[1:-1] + CLOSE for s in values[:-1]] + values[-1:]

    def send(url, payload, **kwargs):
        items = json.loads(payload["messages"][-1]["content"].rsplit(PAYLOAD_HEADER, 1)[1])
        calls.append([(row["id"], row["text"]) for row in items])
        response = {str(i): text for i, text in enumerate(markers(expected), 1)}
        return {"choices": [{"message": {"content": json.dumps(response)}}]}

    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="fixture")
    cfg["general"].update(add_translator_note=False, character_name_style="off", request_interval=0,
                          default_quality="balanced", fallback_providers=[])
    monkeypatch.setattr(core, "json_http", send)
    out = core.translate_subtitle_file(path, "en", "es", "openrouter", cfg, resume=False)
    assert calls == [[(str(i), text) for i, text in enumerate(markers(lines), 1)]]
    review = BilingualReview(tmp_path / "first.sqlite", path, out)
    packet = review.packet()
    assert [item["draft"] for item in packet["current"]] == markers(expected)
    assert [row["translated"] for row in review.session.rows] == expected
    assert review.session.gui_readings({})["1"]["cpl"] == len("Salgo")
    assert display_text(review.session._aligned["1"], review.session.output_doc.format) == "<Salgo>"
    replacement = OPEN + "Parto" + CLOSE
    review.record(packet, {
        "snapshot": review.key, "checked_ids": packet["ids"],
        "issues": [{"id": "1", "source_quote": "leaving", "reason": "Keep the motion.",
                    "category": "meaning", "replacement": replacement}],
    })
    review.decide("1", "accept")
    reopened = BilingualReview(tmp_path / "second.sqlite", path, review.export())
    assert [row["translated"] for row in reopened.session.rows] == ["<Parto>", *expected[1:]]
    assert reopened.packet()["current"][0]["draft"] == replacement
    assert reopened.packet()["current"][4]["draft"] == OPEN + "Corre!" + CLOSE
    assert display_text(reopened.session._aligned["5"], reopened.session.output_doc.format) == "#Corre!#"
    assert len(calls) == 1


@pytest.mark.parametrize("ext", [".srt", ".ass", ".ssa"])
@pytest.mark.parametrize("word", ["J'arrive.", "Vas-y.", "Partez !", "Corre!", "J'arrive", "Re\u0301ponds !"])
@pytest.mark.parametrize("left,right", [("<", ">"), ("#", "#")])
def test_one_word_punctuation_in_both_delimiters(ext, word, left, right):
    source = document(f"{left}Are you leaving?{right}", ext)
    raw = left + word + right
    paired, = aligned_units(source, document(raw, ext))
    assert paired.text == OPEN + word + CLOSE
    assert restore_tags(paired.text, paired.tags) == raw


@pytest.mark.parametrize("ext", [".srt", ".ass", ".ssa"])
def test_one_word_needs_source_evidence_and_must_not_reveal_attributes(ext):
    source = document("<We are leaving>", ext)
    for reply in ("<Salgo>", "<再见>", "<帰ります>"):
        target = document(reply, ext)
        paired, = aligned_units(source, target)
        assert paired.text == OPEN + reply[1:-1] + CLOSE
        assert display_text(paired, target.format) == reply
        assert not target.interpretation
    result = qa.evaluate_multilingual_qa(source, subtitle(ext, ["<running>"]), target_language="ar")
    assert result.unexpected_script_ids == ("1",)
    for markup in ('<font title="Private attribute">', '<span data-x="Private">', "<Private>text</Private>"):
        target = document(markup, ext)
        paired, = aligned_units(source, target)
        assert "Private" not in paired.text
    unknown = document("<Salgo>", ext)
    assert unknown.units[0].text == OPEN
    assert aligned_units(document("Goodbye.", ext), unknown)[0].text == OPEN
    unknown.units[0].tags["__end__"] = "00:04:12.000"
    assert aligned_units(source, unknown)[0].text == OPEN
