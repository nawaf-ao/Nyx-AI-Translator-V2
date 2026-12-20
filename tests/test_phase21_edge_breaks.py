import pytest
import json
from nyx_ai_translator import core
from nyx_ai_translator.pipeline.edge_breaks import repair_plain_srt_wraps


def source(a, b):
    return f"1\n00:00:01,000 --> 00:00:04,000\n{a}\n{b}\n"


@pytest.mark.parametrize(
    "a,b,target",
    [
        ("- Maya", "- Omar", "Bonjour à tous"),
        ("♪ A song", "again", "Tous les jours"),
        ("<i>Wait", "here</i>", "Attends ici"),
        ("[Maya] Stay", "here", "Reste ici"),
        ("Wait", "here", "Attends"),
        ("Wait", "here", "Reste\u00a0ici"),
    ],
)
def test_never_moves_ambiguous_or_unbreakable_text(a, b, target):
    doc = core.parse_subtitle_text(source(a, b), ".srt")
    value = {"1": target + "<ASS_BREAK_1>"}
    original = dict(value)
    assert not repair_plain_srt_wraps(doc, value) and value == original


def test_resume_displaced_srt_wrap_without_any_provider_calls(tmp_path, monkeypatch):
    path = tmp_path / "test.en.srt"
    path.write_text(source("Please stay", "right here."), encoding="utf-8")
    cfg = core.default_config()
    ck = tmp_path / "cache"
    cp = core.checkpoint_path_for(path, ck, "fr")
    monkeypatch.setattr(
        core,
        "translate_units",
        lambda *a, **kw: {"1": "Reste ici<ASS_BREAK_1>avec moi."},
    )
    core.translate_subtitle_file(
        path,
        "en",
        "fr",
        "openrouter",
        cfg,
        overwrite=True,
        resume=True,
        checkpoint_dir=ck,
    )
    state = core.load_checkpoint(cp)
    state["translations"]["1"] = "Reste ici avec moi.<ASS_BREAK_1>"
    cp.write_text(json.dumps(state), encoding="utf-8")

    def forbidden(*args, **kwargs):
        pytest.fail("format-only recovery must not translate again")

    monkeypatch.setattr(core, "translate_units", forbidden)
    monkeypatch.setattr(core, "translate_chunk", forbidden)
    trace = {}
    out = core.translate_subtitle_file(
        path,
        "en",
        "fr",
        "openrouter",
        cfg,
        overwrite=True,
        resume=True,
        checkpoint_dir=ck,
        trace=trace,
    )
    assert trace["local_srt_wrap_repair"] == {"cue_ids": ["1"], "provider_requests": 0}
    assert (
        core.load_checkpoint(cp)["translations"]["1"].replace("<ASS_BREAK_1>", " ")
        == "Reste ici avec moi."
    )
    assert "Reste ici\navec moi." in out.read_text(encoding="utf-8-sig")


def test_styled_displaced_break_routes_only_affected_checkpoint_id(tmp_path,monkeypatch):
    from nyx_ai_translator.pipeline.edge_breaks import displaced_edge_break
    p = tmp_path/"styled.en.srt"
    p.write_text(source("<i>Wait", "here</i>")+"\n2\n00:00:05,000 --> 00:00:06,000\nYes.\n")
    doc = core.parse_subtitle_text(p.read_text(),".srt")
    u=doc.units[0]
    good=u.text.replace("Wait","Attends").replace("here","ici")
    import re
    endmark=re.search(r"<ASS_BREAK_\d+>",good)[0]
    bad=good.replace(endmark," ")+endmark
    assert displaced_edge_break(u,bad) and not displaced_edge_break(u,good)
    assert any(i.code=="displaced-edge-break" and i.cue_id=="1" for i in
               core.professional_subtitle_qa(doc,{"1":bad,"2":"Oui."}).issues)
    calls=[]
    def send(units,*a,**kw):
        calls.append([v.id for v in units])
        return {v.id:{"1":good,"2":"Oui."}[v.id] for v in units}
    monkeypatch.setattr(core,"translate_units",send)
    cfg=core.default_config()
    cfg["general"]["add_translator_note"] = False
    ck=tmp_path/"cp"
    def run():
        return core.translate_subtitle_file(p,"en","fr","openrouter",cfg,overwrite=True,resume=True,checkpoint_dir=ck)
    run()
    path=core.checkpoint_path_for(p,ck,"fr")
    state=core.load_checkpoint(path)
    state["translations"]["1"]=bad
    path.write_text(json.dumps(state))
    calls.clear()
    out=run()
    assert calls == [["1"]]
    assert len(core.parse_subtitle_text(out.read_text(encoding="utf-8-sig"),".srt").units)==2


def test_multiline_card_retry_contract_rejects_empty_middle_and_keeps_siblings():
    from dataclasses import replace
    from nyx_ai_translator.providers.protocol import parse_json_mapping, translation_prompt
    from nyx_ai_translator.pipeline.edge_breaks import occupied_lines
    doc = core.parse_subtitle_text(source("Two\nweeks", "later") +
                                   "\n2\n00:00:05,000 --> 00:00:06,000\nYes.\n", ".srt")
    unit, sibling = doc.units
    bad = "Deux semaines<ASS_BREAK_1><ASS_BREAK_2>après"
    tagged = replace(unit, tags={**unit.tags, "__required_wrap_lines__": json.dumps(occupied_lines(unit.text)),
                                 "__rejected_wrap__": bad})
    assert "required_nonempty_lines" not in str(translation_prompt([unit], "en", "fr"))
    assert "required_nonempty_lines" in str(translation_prompt([tagged], "en", "fr"))
    with pytest.raises(ValueError, match="empty required display line") as exc:
        parse_json_mapping(json.dumps({"1": bad, "2": "Oui."}), ["1","2"], [tagged,sibling])
    assert "1" in str(exc.value)
    good = "Deux<ASS_BREAK_1>semaines<ASS_BREAK_2>après"
    assert parse_json_mapping(json.dumps({"1":good}), ["1"], [tagged]) == {"1":good}


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("bad", ["", "Deux\ufffd", "Deux\x07", "Deux ⟦BAD⟧", "Deux<NYX_LITERAL_abc_8>",
                                 "Deux semaines<ASS_BREAK_1><ASS_BREAK_2>après"])
def test_g2_final_repair_exact_ids(tmp_path, monkeypatch, bad, resume):
    multi = "BREAK" in bad
    first = "Two\nweeks\nlater" if multi else "Two weeks later"
    good = "Deux<ASS_BREAK_1>semaines<ASS_BREAK_2>après" if multi else "Deux semaines après"
    path = tmp_path / "card.srt"
    path.write_text(f"1\n00:00:01,000 --> 00:00:04,000\n{first}\n\n2\n00:00:05,000 --> 00:00:06,000\nYes.\n")
    calls = []

    def send(units, *args, **kwargs):
        calls.append([u.id for u in units])
        if kwargs.get("retry_smaller") and multi:
            assert json.loads(units[0].tags["__required_wrap_lines__"]) == [1, 2, 3]
        value = good if resume or kwargs.get("retry_smaller") else bad
        return {u.id: value if u.id == "1" else "Oui." for u in units}

    monkeypatch.setattr(core, "translate_units", send)
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", add_translator_note=False)
    ck = tmp_path / "checkpoints"

    def run():
        return core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg, overwrite=True,
                                            resume=True, checkpoint_dir=ck)

    cp = core.checkpoint_path_for(path, ck, "fr")
    if resume:
        run()
        state = core.load_checkpoint(cp)
        state["translations"]["1"] = bad
        cp.write_text(json.dumps(state))
        calls.clear()
    output = run()
    assert calls == ([["1"]] if resume else [["1", "2"], ["1"]])
    assert core.load_checkpoint(cp)["translations"] == {"1": good, "2": "Oui."}
    assert "Oui." in output.read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("damage", ["timing", "mixed", "aggregate", "unknown"])
def test_g2_unattributable_failure_never_resends(tmp_path, monkeypatch, damage):
    from nyx_ai_translator.storage.publication import ValidationFailure

    path = tmp_path / "bad.srt"
    path.write_text(source("<i>Stay", "here</i>") + "\n2\n00:00:05,000 --> 00:00:06,000\nYes.\n")
    calls = []

    def send(units, *args, **kwargs):
        calls.append([u.id for u in units])
        first = "<TAG_1>ABC<ASS_BREAK_1>DEF<TAG_2>"
        if damage == "mixed":
            first = "<TAG_1>ABC DEF<TAG_2><ASS_BREAK_1>"
        return {"1": first, "2": "XYZ"}

    monkeypatch.setattr(core, "translate_units", send)
    if damage in {"timing", "mixed"}:
        rebuild = core.rebuild_subtitle_for_target
        monkeypatch.setattr(core, "rebuild_subtitle_for_target",
                            lambda *a, **kw: rebuild(*a, **kw).replace("00:00:05", "00:00:04"))
    if damage == "unknown":
        monkeypatch.setattr(core, "validate_output", lambda *a, **kw: core.ValidationResult(False, ["unknown"]))
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", add_translator_note=False)
    with pytest.raises(ValidationFailure) as exc:
        core.translate_subtitle_file(path, "en", "ar" if damage == "aggregate" else "fr", "openrouter", cfg)
    assert calls == [["1", "2"]]
    assert exc.value.output.name.endswith(".failed.srt")


def test_g2_exhausted_cue_does_not_block_sibling_or_get_repaid(tmp_path, monkeypatch):
    path = tmp_path / "two.srt"
    path.write_text("1\n00:00:01,000 --> 00:00:04,000\nHello.\n\n2\n00:00:05,000 --> 00:00:06,000\nYes.\n")
    calls = []

    def send(units, *args, **kwargs):
        calls.append([u.id for u in units])
        if len(calls) == 1:
            kwargs["usage"].unresolved_cue_ids.append("1")
            return {"1": "Hello.", "2": "Oui\ufffd"}
        return {"2": "Oui."}

    monkeypatch.setattr(core, "translate_units", send)
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", add_translator_note=False)
    ck = tmp_path / "cp"
    for _ in range(2):
        trace = {}
        out = core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg, overwrite=True,
                                           resume=True, checkpoint_dir=ck, trace=trace)
        assert calls == [["1", "2"], ["2"]]
        assert trace["output_checks"]["failed_closed_cue_ids"] == ["1"]
        assert "Oui." in out.read_text(encoding="utf8")


def test_g2_locally_stripped_marker_needs_no_request(tmp_path, monkeypatch):
    path = tmp_path / "local.srt"
    path.write_text("1\n00:00:01,000 --> 00:00:04,000\nYes.\n")
    calls = []

    def send(units, *args, **kwargs):
        calls.append([u.id for u in units])
        return {"1": "Oui.<TAG_88>"}

    monkeypatch.setattr(core, "translate_units", send)
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", add_translator_note=False)
    output = core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg)
    assert calls == [["1"]]
    assert output.read_text(encoding="utf-8-sig").strip().endswith("Oui.")


def test_g2_benign_cleaned_sibling_excluded_from_final_repair(tmp_path, monkeypatch):
    path = tmp_path / "pair.srt"
    path.write_text("1\n00:00:01,000 --> 00:00:04,000\nHello.\n\n2\n00:00:05,000 --> 00:00:06,000\nYes.\n")
    calls = []

    def send(units, *args, **kwargs):
        calls.append([u.id for u in units])
        if len(calls) == 1:
            return {"1": "Salut.<TAG_88>", "2": "Oui\ufffd"}
        return {"2": "Oui."}

    monkeypatch.setattr(core, "translate_units", send)
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", add_translator_note=False)
    output = core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg)
    assert calls == [["1", "2"], ["2"]]
    assert "Salut." in output.read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("literal", [False, True])
def test_g2_keep_paid_dialogue_after_local_control_repair(tmp_path, monkeypatch, literal):
    path = tmp_path / "control.srt"
    text = "Show <TAG_37> and <TAG_45>." if literal else "Show it."
    path.write_text(f"1\n00:00:01,000 --> 00:00:02,000\n{text}\n")
    calls = []

    def send(units, *args, **kwargs):
        calls.append([u.id for u in units])
        answer = units[0].text.replace("Show", "Afficher") if literal else "<i>Afficher.</i>"
        return {"1": answer}

    monkeypatch.setattr(core, "translate_units", send)
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", add_translator_note=False)
    for _ in range(2):
        out = core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg, resume=True,
                                           overwrite=True, checkpoint_dir=tmp_path / "cp")
        saved = out.read_text(encoding="utf-8-sig")
        assert ("Afficher <TAG_37> and <TAG_45>." if literal else "Afficher.") in saved
        assert "<i>" not in saved and "NYX_LITERAL" not in saved
        assert calls == [["1"]]
