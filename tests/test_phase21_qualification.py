import hashlib
from types import SimpleNamespace

import pytest

from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.ocr.evidence import cue_evidence
from nyx_ai_translator.pipeline.glossary import analyze_glossary_local
from nyx_ai_translator.reports.bilingual import BilingualReview


def test_surface_candidates_are_not_autoapproved():
    text = "Élodie قالت أنيا. テストです。 Ai AI"
    entries = analyze_glossary_local([TranslationUnit(i, text, text) for i in ("1", "2")])
    lookup = {e.source_term:e for e in entries}
    for term in ("Élodie","أنيا","テスト","Ai","AI"):
        assert lookup[term].example_cue_ids == ("1","2") and lookup[term].status == "proposed"


def test_speaker_and_script_hint_are_advisory_and_legacy_packet_replayable(tmp_path):
    src, dst = [tmp_path/f"scene.{lang}.ass" for lang in ("en","ar")]
    head = "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    for path, lines in [(src, ["Come here.", "Thank you, Karina."]),
                        (dst, ["تعال.", "شكرًا يا كاريna."])]:
        path.write_text(head + "".join(
            f"Dialogue: 0,0:00:0{i}.00,0:00:0{i+1}.00,Default,{name},0,0,0,,{line}\n"
            for i,(name,line) in enumerate(zip(["GUEST","HOST"],lines),1)),encoding="utf8")
    review=BilingualReview(tmp_path/"review.sqlite",src,dst)
    review.setup_selection("all",source_language="en",target_language="ar")
    p=review.packet(first=2)
    assert p["current"][0]["speaker"] == "HOST" and p["neighbors"][0]["speaker"] == "GUEST"
    assert p["current"][0]["check_script"] and "not whom they address" in p["instructions"]
    assert "check_script" not in review.packet(first=1,last=1)["current"][0]
    old=review._packet_for(["1"],version=1)
    assert "speaker" not in old["current"][0] and old["schema_version"]==1
    review.record(old,dict(snapshot=review.key,checked_ids=["1"],issues=[]))
    p["current"][0]["speaker"]="INVENTED"
    with pytest.raises(ValueError,match="frozen"):
        review.record(p,dict(snapshot=review.key,checked_ids=["2"],issues=[]))


def test_bitmap_boundaries_keep_equal_and_out_of_order_pts():
    from nyx_ai_translator.ocr.pgs import PgsParseResult
    items=[SimpleNamespace(pts_ticks=t,pts_ms=t,visible=vis) for t,vis in [(10,True),(10,True),(8,True),(9,False),(12,False),(13,True)]]
    assert [x.end_ms for x in PgsParseResult(items).presentations]==[12,12,9,None]


def test_quote_preserves_original_break_and_rejects_invented_word(tmp_path):
    src, dst = [tmp_path/f"scene.{lang}.srt" for lang in ("en","ar")]
    times="1\n00:00:01,000 --> 00:00:03,000\n"
    src.write_text(times+"Wait at the\ngate.\n",encoding="utf8")
    dst.write_text(times+"افتح الباب.\n",encoding="utf8")
    r=BilingualReview(tmp_path/"r.sqlite",src,dst)
    p=r.packet()
    issue=dict(id="1",category="meaning",source_quote="Wait at a gate.",reason="Different action",replacement="انتظر عند الباب.")
    resp=dict(snapshot=r.key,checked_ids=["1"],issues=[issue])
    with pytest.raises(ValueError,match="exact quote"):
        r.record(p,resp)
    issue["source_quote"]="Wait at the gate."
    assert r.record(p,resp)["proposals"][0]["source_quote"]=="Wait at the\ngate."


def test_ocr_crop_retains_identity_and_rejects_source_replacement(tmp_path):
    from test_phase5_pgs_parser import composition_object, end, ods, pcs, pds, wds
    path=tmp_path/"one.sup"
    rle=b"\x01"*8
    obj=(len(rle)+4).to_bytes(3,"big")+b"\x00\x08\x00\x01"+rle
    path.write_bytes(b"".join([pcs(1000,0,128,[composition_object(1,0,50,50)]),
        wds(1000,[(0,0,0,1920,1080)]),pds(1000,0,0,[(1,235,128,128,255)]),
        ods(1000,1,0,192,obj),end(1000),pcs(3000,1,0,[]),end(3000)]))
    cue=SimpleNamespace(index=1,start_ms=1000,end_ms=3000,text="name",confidence=99,warnings=[])
    res=SimpleNamespace(request=SimpleNamespace(source_path=path,language="eng"),cues=[cue],
        language_model="eng.traineddata",source_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    info=cue_evidence(res,1)
    assert info["preview"].startswith("data:image/png;base64,") and len(info["image_sha256"])==64
    assert info["confidence"]==99 and info["recognized"]=="name"
    with pytest.raises(ValueError,match="not found"):
        cue_evidence(res,2)
    path.write_bytes(b"different")
    with pytest.raises(ValueError,match="changed"):
        cue_evidence(res,1)
