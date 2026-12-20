import json
import pytest

from nyx_ai_translator.reports.editing import preview_preset, apply_preview, edit_fingerprint, validate_preset
from nyx_ai_translator.reports.language_aids import word_spans, terminology_matches, approved_terms, run_spelling
from nyx_ai_translator.pipeline.memory import TranslationMemory


def preset(*rules):
    return {"version": 1, "name": "One Piece", "rules": [
        {"find": a, "replacement": b, "whole_word": True} for a, b in rules]}


def test_ordered_rules_one_transaction_protected_and_undo():
    original = {"1": r'{\pos(20,30)}<i>Luffy</i>\NZoro!', "2": "Luffyland"}
    preview = preview_preset(original, preset(("Luffy", "Zoro"), ("Zoro", "Nami")), list(original))
    assert preview["matched_cues"] == 1
    result = apply_preview(original, preview)
    assert result["1"] == r'{\pos(20,30)}<i>Nami</i>\NNami!'
    assert result["2"] == "Luffyland"
    preview["after_fingerprint"] = edit_fingerprint(result)
    assert apply_preview(result, preview, undo=True) == original
    with pytest.raises(ValueError, match="changed since"):
        apply_preview({**original, "2": "changed"}, preview)


@pytest.mark.parametrize("value", [None, {}, {"version": True, "name": "x", "rules": []},
    {"version": 1, "name": "x", "rules": []},
    {"version": 1, "name": "x", "rules": [{"find": "x", "replacement": "y", "whole_word": "true"}]}])
def test_invalid_presets_rejected(value):
    with pytest.raises(ValueError):
        validate_preset(value)


def test_rule_markup_and_empty_cue_rejected_and_arabic_roundtrip():
    with pytest.raises(ValueError):
        preview_preset({"1": "hello"}, preset(("hello", "")), ["1"])
    with pytest.raises(ValueError):
        validate_preset(preset(("hello", "<i>world</i>")))
    p = preset(("لوفي", "لوفي التجريبي"))
    assert validate_preset(json.loads(json.dumps(p))) == p
    assert apply_preview({"1": "لوفي!"}, preview_preset({"1": "لوفي!"}, p, ["1"]))["1"] == "لوفي التجريبي!"


def test_unicode_tokens_keep_offsets_and_protected_tags():
    text = r'{\pos(5,4)}<i>Hello</i>\Nمَرْحَبًا! Luffy’s ship'
    spans = word_spans(text)
    assert [w for w, _, _ in spans] == ["Hello", "مَرْحَبًا", "Luffy’s", "ship"]
    assert all(text[a:b] == word for word, a, b in spans)


def test_spelling_real_dictionary_exclusions_and_no_mutation():
    payload = {"language": "en-US", "edits": {"1": r'<i>Hello</i>\NLuffy recieves the phone.'}, "ignore_words": ["Luffy"]}
    original = json.dumps(payload)
    result = run_spelling(payload)
    assert [row["word"] for row in result["findings"]] == ["recieves"]
    assert "receives" in result["findings"][0]["suggestions"]
    assert json.dumps(payload) == original


def test_spelling_custom_arabic_pair_and_no_english_fallback(tmp_path):
    aff = tmp_path / "ar.aff"
    aff.write_text("SET UTF-8\n", encoding="utf-8")
    aff.with_suffix(".dic").write_text("2\nمرحبا\nلوفي\n", encoding="utf-8")
    payload = {"language":"ar", "edits":{"1":"مرحبا لوفي مرجبا!"}}
    with pytest.raises(ValueError, match="own .aff/.dic"):
        run_spelling(payload)
    payload.update(dictionary_path=str(aff))
    with pytest.raises(ValueError, match="confirm"):
        run_spelling(payload)
    payload["confirm_dictionary_language"] = True
    result = run_spelling(payload)
    assert [x["word"] for x in result["findings"]] == ["مرجبا"]
    assert "مرحبا" in result["findings"][0]["suggestions"]


def test_spelling_invalid_and_bounds(tmp_path):
    with pytest.raises(ValueError, match="1–100"):
        run_spelling({"edits":{}})
    with pytest.raises(ValueError, match="same-name"):
        run_spelling({"edits":{"1":"Hi"},"language":"en", "dictionary_path":str(tmp_path/'none.aff')})


def test_memory_finds_old_entry_full_scan_and_index(tmp_path):
    path = tmp_path / "tm.sqlite"
    with TranslationMemory(path) as memory:
        old = memory.propose("The captain is on the ship.", "القبطان على السفينة", "en", "ar", "original-scene")
        memory.set_status(old,"approved")
        memory.connection.executemany("INSERT INTO translations(source_language,target_language,source_normalized,source_text,target_text,status) VALUES('en','ar',?,?,?,'approved')",
            [(f"filler-{i}", f"zzzzzzzzzz {i}", "حشو") for i in range(5100)])
        memory.connection.commit()
        assert memory.suggest("The captain is on a ship.","en","ar")[0]["id"] == old
        before = memory.connection.execute("SELECT * FROM translations ORDER BY id").fetchall()
        assert memory.build_search_index()["entries"] == 5101
        assert memory.suggest("The captain is on a ship.","en","ar")[0]["id"] == old
        assert memory.connection.execute("SELECT * FROM translations ORDER BY id").fetchall() == before
        new = memory.propose("The captain is on a ship.", "قبطان", "en", "ar", "new")
        assert new not in [r["id"] for r in memory.suggest("The captain is on a ship.","en","ar")]
        memory.set_status(new,"approved")
        assert memory.suggest("The captain is on a ship.","en","ar")[0]["id"] == new
        memory.connection.execute("UPDATE translations SET source_text='A completely different story' WHERE id=?",(new,))
        memory.connection.commit()
        assert memory.suggest("The captain is on a ship.","en","ar")[0]["id"] == old
        memory.connection.execute("DELETE FROM translations WHERE id=?",(old,))
        memory.connection.commit()
        assert old not in [r["id"] for r in memory.suggest("The captain is on a ship.","en","ar")]
    with TranslationMemory(path,read_only=True) as memory:
        assert memory.search_index_available()
        assert memory.suggest("zz", "en","ar") == []  # Short queries use streaming fallback.


def test_index_arabic_quotes_and_language_status_scope(tmp_path):
    with TranslationMemory(tmp_path/'tm.sqlite') as memory:
        idx = memory.propose('قال "مرحبا" للقبطان', 'He said hi', 'ar','en','scene')
        memory.set_status(idx,'approved')
        memory.build_search_index()
        assert memory.suggest('قال "مرحبا" للقبطان','ar','en')[0]['id'] == idx
        assert memory.suggest('قال "مرحبا" للقبطان','ar','fr') == []
        memory.set_status(idx,'rejected')
        assert memory.suggest('قال "مرحبا" للقبطان','ar','en') == []


@pytest.mark.parametrize(('language','term','text'),[
    ('en','captain','The captains are here.'), ('es','barco','Los barcos llegan.'),
    ('fr','bateau','Les bateaux arrivent.'), ('ar','كتاب','الكتاب هنا.')])
def test_word_forms_suggestions_only(language,term,text):
    terms=approved_terms([{'source_term':term,'target_term':'reference','status':'approved'},
                          {'source_term':'ignored','target_term':'wrong','status':'proposed'}])
    result=terminology_matches(text,language,terms)
    assert len(result) == 1
    assert result[0]['match_type'] == 'possible-word-form'
    assert result[0]['automatic_reuse'] is False
    assert text[result[0]['start']:result[0]['end']] == result[0]['matched_text']


def test_terms_no_markup_bridge_or_unsupported_fallback():
    terms=[{'source_term':'captain ship','target_term':'x'}]
    assert terminology_matches('captain <i>ship</i>','en',terms) == []
    assert terminology_matches('captain. ship','en',terms) == []
    with pytest.raises(ValueError,match='unavailable'):
        terminology_matches('船','ja',terms)
    # Snowball is a search stemmer, not a dictionary of Arabic broken plurals.
    assert terminology_matches('الكتب هنا','ar',[{'source_term':'كتاب','target_term':'book'}]) == []


def test_preset_preview_on_session_and_spelling_approved_only(tmp_path):
    from nyx_ai_translator.reports.review_server import ReviewSession
    source=tmp_path/'x.srt'
    source.write_text('1\n00:00:01,000 --> 00:00:03,000\nThe captains see Luffy.\n',encoding='utf-8')
    session=ReviewSession(source,source)
    session.glossary=[{'source_term':'captain','target_term':'Luffy','status':'approved'}]
    assert session.language_aid({'action':'terms','language':'en','cue_id':'1'})['matches']
    result=session.language_aid({'action':'spelling','language':'en','edits':{'1':'Luffy is here.'}})
    assert result['findings'] == [] and result['saved'] is False


def test_new_review_http_boundaries_and_preset_loading(tmp_path):
    from fastapi.testclient import TestClient
    from nyx_ai_translator import core
    from nyx_ai_translator.gui.app import create_app
    source=tmp_path/'source.srt'
    source.write_text('1\n00:00:01,000 --> 00:00:03,000\nHello.\n',encoding='utf-8')
    rules=tmp_path/'rules.json'
    rules.write_text(json.dumps(preset(('Hello','Welcome'))),encoding='utf-8')
    memory_path=tmp_path/'memory.sqlite'
    with TranslationMemory(memory_path) as tm:
        idx=tm.propose('Hello.','Welcome.','en','en','x')
        tm.set_status(idx,'approved')
    app=create_app(session_token='local-test',config_loader=core.default_config,job_db_path=tmp_path/'jobs.sqlite')
    with TestClient(app,base_url='http://127.0.0.1') as client:
        for endpoint in ('/api/review/presets/load','/api/review/presets/save','/api/review/presets/validate','/api/review/nope/language-aid','/api/review/nope/memory-index'):
            assert client.post(endpoint,json={}).status_code == 403
        client.get('/')
        assert client.post('/api/review/presets/load',json={'path':str(rules)}).json()['preset']['name'] == 'One Piece'
        assert client.post('/api/review/presets/load',json={'path':str(source)}).status_code == 400
        exported=tmp_path/'exported.json'
        body={'path':str(exported),'preset':preset(('Hello','Welcome'))}
        assert client.post('/api/review/presets/save',json=body).json()['saved'] is True
        assert json.loads(exported.read_text(encoding='utf-8')) == body['preset']
        before=exported.read_bytes()
        assert client.post('/api/review/presets/save',json=body).status_code == 400
        assert exported.read_bytes() == before
        assert client.post('/api/review/presets/save',json={**body,'path':str(source)}).status_code == 400
        opened=client.post('/api/review/open',json={'source_path':str(source),'output_path':str(source),'memory_path':str(memory_path)}).json()
        endpoint='/api/review/'+opened['review_id']
        assert client.post(endpoint+'/language-aid',headers={'Origin':'https://untrusted.invalid'},json={}).status_code == 403
        assert client.post(endpoint+'/language-aid',json={'action':'spelling','language':'en','edits':{'1':'Hello.'}}).json()['findings'] == []
        assert client.post(endpoint+'/language-aid',json={'action':'spelling','language':'ar','edits':{'1':'Hello.'}}).status_code == 400
        assert client.post(endpoint+'/language-aid',json={'action':'spelling','language':'en','edits':{'99':'Hello.'}}).status_code == 400
        assert client.post(endpoint+'/memory-index',json={}).json()['indexed'] is True
        assert client.post(endpoint+'/suggest',json={'source_language':'en','target_language':'en','cue_id':'1'}).json()['suggestions'][0]['id'] == idx


def test_machine_preset_uses_same_preview_contract(tmp_path):
    from nyx_ai_translator.reports.editing import agent_review_operation
    from nyx_ai_translator.agent.security import AgentPathPolicy
    source=tmp_path/'source.srt'
    source.write_text('1\n00:00:01,000 --> 00:00:03,000\nHello.\n',encoding='utf-8')
    payload={'input_path':str(source),'cue_ids':['1'],'preset':preset(('Hello','Welcome'))}
    policy=AgentPathPolicy((tmp_path,))
    preview=agent_review_operation('review-edit',payload,policy)['preview']
    result=agent_review_operation('review-edit',{**payload,'operation':'apply','expected_preview':preview['preview_id'],'output_path':str(tmp_path/'new.srt')},policy)
    assert result['saved'] and source.read_text().endswith('Hello.\n')


def test_spelling_timeout_releases_worker(monkeypatch):
    import subprocess
    from nyx_ai_translator.reports import language_aids
    def timeout(*args, **kwargs):
        assert kwargs['timeout'] == 20
        raise subprocess.TimeoutExpired('spelling',20)
    monkeypatch.setattr(language_aids.subprocess,'run',timeout)
    for _ in range(2):
        with pytest.raises(ValueError,match='exceeded 20 seconds'):
            language_aids.run_spelling({'edits':{'1':'Hello'},'language':'en'})


def test_review_assistance_locale_entries_are_in_runtime_dictionary():
    from pathlib import Path
    folder=Path(__file__).resolve().parents[1]/'nyx_ai_translator/gui/static/locales'
    for language in ('en','ar'):
        payload=json.loads((folder/f'{language}.json').read_text(encoding='utf-8'))
        assert set(payload) == {'schema_version','language','direction','strings'}
        for label in ('Correction mode','Reusable preset','Local spelling and terminology assistance','Save preset JSON'):
            assert label in payload['strings']
            if language == 'ar':
                assert payload['strings'][label] != label
