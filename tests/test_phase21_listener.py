import json

import pytest

from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.listener import TAG, contradictory_address, listener_evidence
from nyx_ai_translator.pipeline.memory import context_fingerprint
from nyx_ai_translator.providers.protocol import translation_prompt
from nyx_ai_translator.reports.bilingual import BilingualReview


def dialogue(text="You mean the bridge is closed?", prev="The bridge is closed.", gap=1, title="Ms. Vega, over here."):
    rows = [("RIN", title, 1), ("VEGA", prev, 20), ("RIN", text, 21+gap)]
    return [TranslationUnit(str(i), s, s, tags={"__speaker__": n,
            "__start__":f"0:00:{t:02d}.00", "__end__":f"0:00:{t+1:02d}.00"})
            for i,(n,s,t) in enumerate(rows,1)]


def test_only_send_evidence_for_supported_reply():
    units=dialogue()
    before=context_fingerprint(units,2)
    hints=listener_evidence(units,"English","Arabic")
    assert list(hints)==["3"] and hints["3"]["title_cue"]=="1"
    units[2].tags[TAG]=json.dumps(hints["3"])
    assert context_fingerprint(units,2)!=before
    serialized=translation_prompt(units,"en","ar")[-1]["content"]
    assert serialized.count('"reply_evidence"')==1
    assert "reply_evidence" not in translation_prompt(units,"en","fr")[-1]["content"]


@pytest.mark.parametrize("setup",[
    {"title":"Vega is a nice name."}, {"title":"Rin said, “Ms. Vega, over here.”"},
    {"gap":6}, {"gap":19,"prev":"Rin, the bridge is closed."},
    {"text":"You mean the bridge, Ava?"}, {"text":"You all stay here."},
    {"text":"Is she your sister?"}, {"title":"Ms. Vega, did Mr. Vega call?"},
])
def test_abstain_on_weak_or_conflicting_evidence(setup):
    assert not listener_evidence(dialogue(**setup),"en","ar")


def test_turn_boundaries_and_directions():
    units=dialogue(prev="Rin, everyone is home.",text="You're right.",gap=15)
    assert listener_evidence(units,"en","ar")["3"]["link"]=="named you"
    for pair in [("fr","ar"),("en","fr"),("auto","auto")]:
        assert not listener_evidence(units,*pair)
    units[1].tags["__speaker__"]="VEGA/ID"
    assert not listener_evidence(units,"en","ar")
    units=dialogue()
    units[0].tags["__speaker__"]="NORA"
    units[1].text="Nora, the bridge is closed."
    assert not listener_evidence(units,"en","ar")


@pytest.mark.parametrize("text,incorrect",[
    ("تقصد أن الجسر مغلق؟",True),("أتعني أن الجسر مغلق؟",True),
    ("أنتَ على حق.",True),("أنت محق.",True),("أنتِ محقة.",False),
    ("معك حق.",False),("هل تعنين أن الجسر مغلق؟",False),
])
def test_no_warning_for_neutral_or_correct_address(text,incorrect):
    assert contradictory_address({"source_title":"Ms. Vega"},text)==incorrect


def test_review_never_silently_passes_known_contradiction(tmp_path):
    units=dialogue(text="You're right.")
    paths=[tmp_path/(lang+".ass") for lang in ("en","ar")]
    for file,lines in zip(paths,[[u.text for u in units],["هنا.","الجسر مغلق.","أنت محق."]]):
        file.write_text("[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            +"".join(f"Dialogue: 0,{u.tags['__start__']},{u.tags['__end__']},Default,{u.tags['__speaker__']},0,0,0,,{s}\n" for u,s in zip(units,lines)),encoding="utf8")
    r=BilingualReview(tmp_path/"ledger.sqlite",*paths)
    assert "3" in r.setup_selection("flagged",source_language="en",target_language="ar")
    p=r.packet(first=3)
    response=dict(snapshot=r.key,checked_ids=["3"],issues=[])
    assert p["schema_version"]==5 and p["current"][0]["reply_evidence"]["turn"]=="2"
    assert r._packet_for(["3"],version=3)["current"][0]["reply_evidence"] == p["current"][0]["reply_evidence"]
    assert "reply_evidence" not in r._packet_for(["3"],version=2)["current"][0]
    issue=dict(id="3",category="reference",source_quote="right",reason="address",replacement="أنت محق!")
    suspect = r.record(p,dict(response,issues=[issue]))
    assert suspect["uncertain_ids"]==["3"] and not suspect["proposals"]
    assert r.record(p,response)["uncertain_ids"]==["3"]


@pytest.mark.parametrize("ext,source,quoted,valid",[
    ("ass",r"A message \Nfor you.","A message for you.",True),
    ("ass",r"A message\nfor you.","A message for you.",True),
    ("ass",r"A message\Nfor you.","A letter for you.",False),
    ("ass",r"A message\Nnot for you.","A message for you.",False),
    ("srt",r"A message\Nfor you.","A message for you.",False),
])
def test_quoted_visible_words_match_only_real_breaks(tmp_path,ext,source,quoted,valid):
    paths=[tmp_path/f"{lang}.{ext}" for lang in ("en","ar")]
    for path,s in zip(paths,[source,"رسالة."]):
        if ext=="ass":
            body="[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:01.00,0:00:02.00,Default,RIN,0,0,0,,"+s+"\n"
        else:
            body="1\n00:00:01,000 --> 00:00:02,000\n"+s+"\n"
        path.write_text(body,encoding="utf8")
    review=BilingualReview(tmp_path/"r.sqlite",*paths)
    p=review.packet()
    issue=dict(id="1",category="meaning",source_quote=quoted,reason="Missing words",replacement="هذه رسالة لك.")
    response=dict(snapshot=review.key,checked_ids=["1"],issues=[issue])
    if valid:
        assert review.record(p,response)["proposals"][0]["source_quote"]==source
    else:
        with pytest.raises(ValueError,match="exact quote"):
            review.record(p,response)
