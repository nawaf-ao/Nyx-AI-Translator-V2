"""WebVTT boundaries through the real request, checkpoint and review paths, offline."""

import json
from pathlib import Path

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline import checkpoint, control
from nyx_ai_translator.pipeline.context import ContextState
from nyx_ai_translator.pipeline.memory import TranslationMemory, context_fingerprint
from nyx_ai_translator.providers.protocol import PAYLOAD_HEADER
from nyx_ai_translator.reports.review_server import ReviewSession
from nyx_ai_translator.subtitles.credits import METADATA, SUBNYX_METADATA
from test_phase33_gate2 import route as offline_route


route = offline_route
HEADER = (
    "WEBVTT - local title\nKind: captions\nLanguage: en\n\n"
    "STYLE\n::cue(.blue) { color: navy; }\n\nREGION\nid:footer\nwidth:40%\n\n"
    "NOTE local production details\nDo not send this.\n\n"
)
FIRST = "arrival\n00:01.123 --> 00:03.780 region:footer align:start\n"
SECOND = "00:00:04.001 --> 00:00:06.932 line:85%\n"
THIRD = "exit\n00:07.101 --> 00:09.002\n"


def _request(request):
    user = json.loads(request.data)["messages"][-1]["content"]
    context, _, body = user.rpartition(PAYLOAD_HEADER)
    return context, json.loads(body)


def _answer(values):
    return {"choices": [{"message": {"content": json.dumps(values)}, "finish_reason": "stop"}]}


def _translate(path, cfg):
    context = ContextState(user_context="Genre: mystery", show_name="Quiet Harbor")
    return core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg, resume=True, context_state=context)


@pytest.mark.parametrize(("header", "identifier"), [
    ("WEBVTT\n", ""), ("WEBVTT\n", "Intro\n"), ("WEBVTT\n\n", ""),
    ("WEBVTT\n\n", "NOTE 1\n"), ("WEBVTT\n\n", "STYLE\n"), (HEADER, "REGION\n"),
])
def test_first_timing_takes_priority_over_header_and_metadata(tmp_path, route, header, identifier):
    cfg, install, calls = route
    source = tmp_path / "intro.en.vtt"
    raw = header + identifier + SECOND + "Hello"
    source.write_bytes(raw.encode())
    doc = core.parse_subtitle_text(raw, ".vtt")
    assert not doc.interpretation
    assert [cue["number"] for cue in doc.cues] == [identifier.strip() or "1"]
    install(lambda *_: _answer({"1": "Bonjour"}))
    for _ in range(2):
        output = _translate(source, cfg)
        assert output.read_text(encoding="utf-8-sig").endswith(identifier + SECOND + "Bonjour")
        assert len(calls) == 1
    assert [(row["id"], row["text"]) for row in _request(calls[0])[1]] == [("1", "Hello")]
    assert source.read_bytes() == raw.encode()


def test_local_gap_followed_by_an_ordinary_break_keeps_both_positions(tmp_path, route):
    cfg, install, calls = route
    source = tmp_path / "alphabet.en.vtt"
    source.write_bytes((HEADER + FIRST + "A\n \nB\nC").encode())
    install(lambda *_: _answer({"1": "Un<ASS_BREAK_1>Deux<ASS_BREAK_3>Trois"}))
    output = _translate(source, cfg)
    assert len(calls) == 1
    assert [(r["id"], r["text"]) for r in _request(calls[0])[1]] == [("1", "A<ASS_BREAK_1>B<ASS_BREAK_3>C")]
    assert output.read_text(encoding="utf-8-sig").endswith(FIRST + "Un\n \nDeux\nTrois")


@pytest.mark.parametrize(("gap", "ending"), [("  ", "\n"), ("\t\n \t", "\r\n")])
def test_gui_review_saves_and_reopens_word_edits_around_authored_layout(tmp_path, gap, ending):
    from fastapi.testclient import TestClient
    from nyx_ai_translator.gui.app import create_app

    source, draft = tmp_path / "hall.en.vtt", tmp_path / "hall.fr.vtt"
    original = f"A door.\n{gap}\nA bell."
    translation = f"Une porte.\n{gap}\nUne cloche."
    corrected = f"La porte.\n{gap}\nUne cloche."

    def content(words, neighbor):
        text = HEADER + FIRST + "\t\n" + words + "\n\n" + SECOND + neighbor
        return text.replace("\n", ending).encode("utf-8")

    source.write_bytes(content(original, "Stay here."))
    draft.write_bytes(content(translation, "Reste ici."))
    app = create_app(session_token="review", config_loader=core.default_config, job_db_path=tmp_path / "jobs.db")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")

        def reopen(path):
            response = client.post("/api/review/open", json={"source_path": str(source), "output_path": str(path)})
            assert response.status_code == 200
            return response.json()

        opened = reopen(draft)
        assert opened["data"]["rows"][0]["translated"] == translation
        endpoint = f"/api/review/{opened['review_id']}/save"
        response = client.post(endpoint, json={"edits": {"1": corrected.replace("\n", ending)}})
        assert response.status_code == 200
        saved = Path(response.json()["path"])
        assert saved not in (source, draft)
        assert saved.read_bytes().decode("utf-8-sig") == content(corrected, "Reste ici.").decode()
        assert [(row["id"], row["original"], row["translated"]) for row in reopen(saved)["data"]["rows"]] == [
            ("1", original, corrected), ("2", "Stay here.", "Reste ici."),
        ]
    assert source.read_bytes() == content(original, "Stay here.")
    assert draft.read_bytes() == content(translation, "Reste ici.")


@pytest.mark.parametrize("change", [
    "A\n\nB", "A\r\rB", "A\n \nB", "A\n\t\nB", "A\n  \n  \nB", "A\nB",
    "A\nB\n  \nC", "  \nA\nB", "A\n  ", "A\n  \nNOTE new comment",
])
def test_review_cannot_insert_remove_move_or_reinterpret_a_gap(tmp_path, change):
    draft = tmp_path / "layout.fr.vtt"
    raw = (HEADER + FIRST + "A\n  \nB\n\n" + SECOND + "C").encode()
    draft.write_bytes(raw)
    with pytest.raises(ValueError):
        ReviewSession(draft, draft).save({"1": change})
    assert draft.read_bytes() == raw
    assert list(tmp_path.glob("*.vtt")) == [draft]


@pytest.mark.parametrize(("newline", "bom", "eof"), [("\n", False, ""), ("\r\n", True, "\n")])
@pytest.mark.parametrize("gap", ["  ", "\t", " \t\n\t\n "])
def test_layout_is_local_and_all_words_reach_their_own_id(tmp_path, route, newline, bom, eof, gap):
    cfg, install, calls = route
    cfg["general"].update(default_quality="balanced", character_name_style="off", context_memory="smart",
                          translation_memory=str(tmp_path / "memory.db"))
    source = tmp_path / "harbor.en.vtt"
    voice = "<v Nia><c.blue>Welcome</c> &amp; <00:02.456>stay.</v>"
    translated = voice.replace("Welcome", "Entrez").replace("stay.", "restez.")
    payload = f"A door.\n{gap}\nA bell."
    replacement = f"Une porte.\n{gap}\nUne cloche."
    body = FIRST + gap + "\n" + voice + "\n\n" + SECOND + payload + "\n\n" + THIRD + "Lights out." + eof
    expected = body.replace(voice, translated).replace(payload, replacement).replace("Lights out.", "Feux éteints.")
    original = (HEADER + body).replace("\n", newline).encode("utf-8-sig" if bom else "utf-8")
    source.write_bytes(original)
    first = "<INLINE_TAG_1><INLINE_TAG_2>Welcome<INLINE_TAG_3> <INLINE_TAG_6> <INLINE_TAG_4>stay.<INLINE_TAG_5>"
    answers = {"1": first.replace("Welcome", "Entrez").replace("stay.", "restez."),
               "2": "Une porte.<ASS_BREAK_1>Une cloche.", "3": "Feux éteints."}
    install(lambda *_: _answer(answers))
    for _ in range(2):
        output = _translate(source, cfg)
        assert len(calls) == 1
        assert output.read_bytes().decode("utf-8-sig") == (
            HEADER + f"NOTE {METADATA}\n\nNOTE {SUBNYX_METADATA}\n\n" + expected
        ).replace("\n", newline)
        assert source.read_bytes() == original
        review = ReviewSession(source, output)
        assert [(row["id"], row["original"], row["translated"]) for row in review.data()["rows"]] == [
            ("1", voice, translated), ("2", payload, replacement), ("3", "Lights out.", "Feux éteints."),
        ]
        assert review.save({}).read_bytes() == output.read_bytes()
    context, sent = _request(calls[0])
    assert "Genre: mystery" in context and "Quiet Harbor" in context
    assert [(r["id"], r["text"], r.get("speaker")) for r in sent] == [
        ("1", first, "Nia"), ("2", "A door.<ASS_BREAK_1>A bell.", None), ("3", "Lights out.", None),
    ]
    for local in ("production details", "Do not send", "navy", "footer", "arrival", "<v Nia>", "00:02.456"):
        assert local not in calls[0].data.decode()
    with TranslationMemory(tmp_path / "memory.db") as memory:
        assert {e.source_text: e.target_text for e in memory.entries()} == {
            row["text"]: answers[row["id"]] for row in sent
        }


@pytest.mark.parametrize("separator", ["", "   ", "\t\n \t"])
@pytest.mark.parametrize("name", ["", "second label\n"])
def test_unchanged_boundaries_keep_duplicate_dialogue_independent(tmp_path, route, separator, name):
    cfg, install, calls = route
    source = tmp_path / "signal.en.webvtt"
    middle = "\n" + separator + "\n" + name + SECOND
    body = FIRST + "Wait here." + middle + "Wait here.\n \t\n\t"
    source.write_bytes((HEADER + body).encode())
    doc = core.parse_subtitle_text(HEADER + body, ".webvtt")
    assert not doc.interpretation
    assert [cue["number"] for cue in doc.cues] == ["arrival", name.strip() or "2"]
    install(lambda *_: _answer({"1": "Attends ici.", "2": "Reste là."}))
    output = _translate(source, cfg)
    assert output.read_text(encoding="utf-8-sig").endswith(FIRST + "Attends ici." + middle + "Reste là.\n \t\n\t")
    assert len(calls) == 1
    assert [(r["id"], r["text"]) for r in _request(calls[0])[1]] == [("1", "Wait here."), ("2", "Wait here.")]


@pytest.mark.parametrize("empty", ["", "   \n", " \t\n\t\n", " \nNOTE hidden details\nstaff only\n"])
def test_empty_payload_never_sent_and_metadata_stays_local(tmp_path, route, empty):
    cfg, install, calls = route
    path = tmp_path / "silence.en.vtt"
    body = FIRST + empty + "\n" + SECOND + "The bus stopped.\n \nNOTE local record\n\n" + THIRD + "\t"
    path.write_bytes((HEADER + body).encode())
    install(lambda *_: _answer({"2": "Le bus a freiné."}))
    output = _translate(path, cfg)
    assert len(calls) == 1
    assert [(r["id"], r["text"]) for r in _request(calls[0])[1]] == [("2", "The bus stopped.")]
    assert all(word not in calls[0].data.decode() for word in ("hidden details", "staff only", "local record"))
    assert output.read_text(encoding="utf-8-sig").endswith(body.replace("The bus stopped.", "Le bus a freiné."))
    assert [r["translated"] for r in ReviewSession(path, output).data()["rows"]] == ["", "Le bus a freiné.", ""]


def test_timing_like_dialogue_and_note_are_not_block_starts():
    voice = "<v Lin><ruby>Sun<rt>sol</rt></ruby></v>"
    source = (HEADER.replace("\n\n", "\n \t\n") + FIRST + "The sign reads\nNOTE\n"
              "09:30 --&gt; gate B\n\t\n" + voice + "\n  \nNOTE")
    doc = core.parse_subtitle_text(source, ".vtt")
    assert core.subtitle_preflight(source, doc).ok and len(doc.units) == 1
    unit = doc.units[0]
    assert unit.tags["__speaker__"] == "Lin"
    assert unit.text.count("NOTE") == 2 and "09:30" in unit.text and "gate B" in unit.text
    assert "Sun" in unit.text and "sol" in unit.text and "<ruby>" not in unit.text
    translated = unit.text.replace("gate B", "porte B").replace("Sun", "Soleil")
    assert doc.serialize(core.rebuild_subtitle(doc, {"1": translated})) == (
        source.replace("gate B", "porte B").replace("Sun", "Soleil")
    )


@pytest.mark.parametrize(("body", "reason"), [
    (FIRST + "   \nNOTE hidden\n\n" + SECOND + "\nOrphaned words.\n\n" + THIRD + "Go.", "outside a cue"),
    (FIRST + "Words.\n\nMore dialogue.", "outside a cue"),
    (FIRST + "Words.\n" + SECOND + "More.", "Unparsed timing"),
    (FIRST + "Words.\nnext\n" + SECOND + "More.", "Unparsed timing"),
    (FIRST + "Words.\n \n00:04.000 --> bad\nMore.", "invalid timestamp"),
])
def test_unsafe_boundaries_stop_before_dispatch(tmp_path, route, body, reason):
    cfg, _, calls = route
    path = tmp_path / "unsafe.en.vtt"
    raw = (HEADER + body).encode()
    path.write_bytes(raw)
    with pytest.raises(ValueError, match=reason):
        _translate(path, cfg)
    with pytest.raises(ValueError, match=reason):
        core.estimate_file(path)
    assert not calls and path.read_bytes() == raw
    assert list(tmp_path.glob("*.vtt")) == [path]


@pytest.mark.parametrize("prefix", ["", "\t\n"])
def test_interrupted_job_restores_only_accepted_batch_and_scopes_interpretation(tmp_path, route, prefix):
    cfg, install, calls = route
    path = tmp_path / "pause.en.vtt"
    words = prefix + "The train arrived."
    late = "00:31.000 --> 00:34.000\nThe bridge opened."
    raw = HEADER + FIRST + words + "\n\n" + late
    path.write_bytes(raw.encode())
    doc = core.parse_subtitle_text(raw, ".vtt")
    assert bool(doc.interpretation) == bool(prefix)
    previous = core.parse_subtitle_text(raw.replace(words, ""), ".vtt")
    assert context_fingerprint(previous.units, 1) != context_fingerprint(doc.units, 1)

    def reply(request, attempt):
        if attempt == 2:
            raise control.JobStopped()
        return _answer({"1": "Le train est arrivé."} if attempt == 1 else {"2": "Le pont a ouvert."})

    install(reply)
    with pytest.raises(control.JobStopped):
        _translate(path, cfg)
    slot = checkpoint.checkpoint_path_for(path, None, "fr")
    saved = checkpoint.load_checkpoint(slot)
    assert saved["translations"] == {"1": "Le train est arrivé."}
    assert (":vtt-payload-v1" in saved["context_fingerprint"]) == bool(prefix)
    output = _translate(path, cfg)
    assert [[r["id"] for r in _request(req)[1]] for req in calls] == [["1"], ["2"], ["2"]]
    assert output.read_text(encoding="utf-8-sig").endswith(
        FIRST + prefix + "Le train est arrivé.\n\n00:31.000 --> 00:34.000\nLe pont a ouvert."
    )
