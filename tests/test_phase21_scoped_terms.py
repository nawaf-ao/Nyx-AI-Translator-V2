import hashlib
import json
import pytest
from nyx_ai_translator import core
from nyx_ai_translator.pipeline.context import load_glossary
from nyx_ai_translator.pipeline.scene_terms import bind_scene_terms
from nyx_ai_translator.pipeline.memory import context_fingerprint


def test_same_words_different_cues_and_track(tmp_path):
    s = "1\n00:00:01,100 --> 00:00:02,100\nPort!\n\n2\n00:00:06,100 --> 00:00:07,100\nPort!\n"
    p = tmp_path / "en.srt"
    p.write_bytes(s.encode())
    g = tmp_path / "g.json"
    scope = {
        "first": 1,
        "last": 1,
        "target_language": "ar",
        "source_sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
    }
    e = {
        "source_term": "Port",
        "target_term": "الميسرة",
        "status": "approved",
        "cue_scope": scope,
    }
    g.write_text(json.dumps([e]), encoding="utf-8")
    assert load_glossary(g) == {}
    doc = core.parse_subtitle_text(s, ".srt")
    assert not bind_scene_terms(doc, g, p, "fr")
    assert bind_scene_terms(doc, g, p, "ar")
    messages = core.translation_prompt(doc.units, "en", "ar")
    rows = json.loads(
        messages[-1]["content"].split("Translate all subtitle text:\n")[1]
    )
    assert rows[0]["terms_for_this_cue"] == {"Port": "الميسرة"}
    assert "terms_for_this_cue" not in rows[1]
    assert context_fingerprint(doc.units[:1], 0) != context_fingerprint(
        doc.units[1:], 0
    )
    from nyx_ai_translator.reports.language_aids import approved_terms

    assert approved_terms([e]) == []
    assert not bind_scene_terms(doc, g, p, "fr")
    assert all("__scene_terms__" not in u.tags for u in doc.units)
    g.write_text(json.dumps([e, dict(e, target_term="OTHER")]), encoding="utf-8")
    with pytest.raises(ValueError, match="Conflicting"):
        bind_scene_terms(doc, g, p, "ar")
    p.write_bytes((s + "\n").encode())
    fresh = core.parse_subtitle_text(s, ".srt")
    diagnostics = {}
    assert not bind_scene_terms(fresh, g, p, "ar", diagnostics=diagnostics)
    assert diagnostics == {"other_source_revision": 2}


def test_alias_narrow_scope_wins_independently_of_entry_order(tmp_path):
    s = "1\n00:00:01,000 --> 00:00:02,000\nBell.\n\n2\n00:00:03,000 --> 00:00:04,000\nBell.\n"
    p = tmp_path / "sample.en.srt"
    p.write_bytes(s.encode())
    g = tmp_path / "terms.json"
    scope = dict(first=1, last=2, source_sha256=hashlib.sha256(p.read_bytes()).hexdigest(), target_language="fr")
    broad = dict(source_term="The Bell", approved_aliases=["Bell"], target_term="cloche", status="approved", cue_scope=scope)
    narrow = dict(broad, target_term="La Belle", cue_scope=dict(scope, first=2))
    for entries in ([broad, narrow], [narrow, broad]):
        doc = core.parse_subtitle_text(s, ".srt")
        g.write_text(json.dumps(entries))
        assert bind_scene_terms(doc, g, p, "fr")
        assert [json.loads(u.tags["__scene_terms__"]) for u in doc.units] == [{"Bell":"cloche"}, {"Bell":"La Belle"}]
