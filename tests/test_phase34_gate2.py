"""Offline compatibility, memory transfers and evidence, using synthetic subtitles."""
from dataclasses import replace
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from phase31b_gate5_support import repo_work
from test_phase32_gate2 import answer, run, source
from test_phase33_gate2 import cues, fields, rows, route as offline_route
from test_phase34_gate1 import project, subtitle, term, write
from nyx_ai_translator import core
from nyx_ai_translator.pipeline import address_check, agreement, preparation, qa
from nyx_ai_translator.pipeline.context import load_glossary
from nyx_ai_translator.pipeline.memory import TranslationMemory, context_fingerprint
from nyx_ai_translator.projects import ConsistencyAuditor, ProjectError, TerminologyManager, cast_draft
from nyx_ai_translator.projects.consistency import _pair_digest
from nyx_ai_translator.providers.backends import deepl_groups
from nyx_ai_translator.providers.protocol import agent_guidance_from_prompt


route = offline_route


@pytest.fixture
def manager(tmp_path):
    return TerminologyManager(project(tmp_path / "show"))


def record(**kw):
    return dict(dict(source_text="US", target_text="É.-U.", source_language="en", target_language="fr",
                     context_hash="ctx", status="approved", scope="global", notes="révisé", source="editor"), **kw)


def test_edit_preserves_engine_hit_and_metadata(manager):
    with TranslationMemory(manager.store.memory_path) as tm:
        key = tm.propose("US", "Original", "en", "fr", "ctx")
        tm.set_status(key, "approved")
        tm.lookup("US", "en", "fr", "ctx")
    old, = manager.memory_entries()
    edited = manager.upsert_memory(dict(id=key, source_text="US", target_text="Nouvelle",
                                        source_language="en", target_language="fr", status="approved", source="manual"))
    assert {k: edited[k] for k in old if k not in ("updated_at", "target_text")} == {
        k: old[k] for k in old if k not in ("updated_at", "target_text")}
    with TranslationMemory(manager.store.memory_path) as tm:
        assert tm.lookup("US", "en", "fr", "ctx").target_text == "Nouvelle"
        assert not tm.lookup("us", "en", "fr", "ctx")
    with TranslationMemory(manager.store.memory_path) as tm:
        tm.build_search_index()
    assert not manager.upsert_memory(dict(edited, source_text="us now"))["context_hash"]
    with TranslationMemory(manager.store.memory_path, read_only=True) as tm:
        suggestion, = tm.suggest("us now", "en", "fr")
        assert suggestion["id"] == key and not suggestion["automatic_reuse"]
    manual = manager.upsert_memory(record())
    assert not manager.upsert_memory(dict(manual, target_language="de"))["context_hash"]


def test_old_keys_duplicate_and_alternatives(manager):
    with TranslationMemory(manager.store.memory_path) as tm:
        for key, text in [("us", "A"), ("US", "B")]:
            tm.connection.execute("INSERT INTO translations(source_language,target_language,source_text,"
                                  "source_normalized,target_text,context_hash,status) VALUES('en','fr','US',?,?,'ctx','approved')",
                                  (key, text))
        tm.connection.commit()
        hit = tm.lookup("US", "en", "fr", "ctx")
        assert hit.target_text == "B"
        assert tm.propose("US", "B", "en", "fr", "ctx") == hit.id
        assert not tm.lookup("us", "en", "fr", "ctx")
        tm.set_status(tm.propose("US", "C", "en", "fr", "ctx"), "rejected")
    before = manager.memory_entries()
    with pytest.raises(ProjectError, match="duplicate"):
        manager.upsert_memory(dict(before[0], target_text="C"))
    for policy in ("replace", "skip"):
        assert manager.apply_import(dict(kind="memory", rows=[record(target_text="C")]), policy)["skipped"] == 1
    with pytest.raises(ProjectError, match="ambiguous"):
        manager.apply_import(dict(kind="memory", rows=[record()]), "replace")
    assert manager.memory_entries() == before
    assert manager.apply_import(dict(kind="memory", rows=[record()])) == {"added": 0, "replaced": 0, "skipped": 1}
    assert manager.memory_entries() == before
    with TranslationMemory(manager.store.memory_path, read_only=True) as tm:
        assert tm.lookup("US", "en", "fr", "ctx").target_text == "B"


def test_skip_protects_existing_identities(manager):
    manager.upsert_memory(record(status="rejected"))
    manager.upsert_memory(record(context_hash=""))
    incoming = [record(source_text=" US ", target_text="New"), record(context_hash="", target_text="Other"),
                record(context_hash="another"), record(source_text="us"), record(target_language="de")]
    assert manager.apply_import(dict(kind="memory", rows=incoming)) == {"skipped": 2, "added": 3, "replaced": 0}
    with TranslationMemory(manager.store.memory_path, read_only=True) as tm:
        assert tm.lookup("US", "en", "fr", "ctx") is None


def test_proposal_collision_keeps_finished_output(manager, tmp_path, monkeypatch, route):
    cfg, _, _ = route
    cfg["general"]["translation_memory"] = str(manager.store.memory_path)
    path = source(tmp_path, ("Station.",))
    monkeypatch.setattr(core, "translate_chunk", answer)
    # An unprefixed project key for literal text can occupy the engine's namespace.
    key = context_fingerprint(cues("Station."), 0) + ":model-parentheses"
    with TranslationMemory(manager.store.memory_path) as tm:
        tm.connection.execute(
            """INSERT INTO translations(source_language,target_language,source_text,source_normalized,
                   target_text,context_hash,status) VALUES('en','fr','exact-v2:Station.','exact-v2:Station.',?,?,'approved')""",
            (answer(cues("Station."))["1"], key))
        tm.connection.commit()
    before = manager.memory_entries()
    trace = {}
    assert run(path, cfg, trace=trace).is_file()
    assert trace["translation_memory"]["proposal_conflicts"] == 1
    assert trace["translation_memory"]["proposed"] == 0
    assert manager.memory_entries() == before


@pytest.mark.parametrize("historical,expected", [
    (True, "3d1f1ef4f17f0cd5ad4de8801440b3ba9dc6e520e51f27281a68a4a880c68d5a"),
    (False, "7c47c6b3a8c27d3693d055f8cf43f27278937f8d280c85061c5b2320579abbeb"),
])
def test_phase33_fingerprints(tmp_path, monkeypatch, historical, expected):
    if historical:
        monkeypatch.setattr("nyx_ai_translator.pipeline.checkpoint.LLM_TRANSLATION_PROMPT_REVISION", "entity-quotes-2")
    # Generated by ff4f26b, with its historical inline emphasis default set explicitly below.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(core, "translate_chunk", answer)
    cfg = core.default_config()
    cfg["general"]["rtl_inline_style_cleanup"] = "off"
    cfg["general"].update(translation_memory="memory.db", glossary="glossary.json", request_interval=0, parallel=1)
    cfg["providers"]["openrouter"]["api_key"] = "synthetic"
    path = source(tmp_path, [f"Station number {i}." for i in range(1, 6)], step=1)
    write(tmp_path / "glossary.json", [term("Station", "Gare", source_language="en", target_language="fr")])
    run(path, cfg)
    state = core.load_checkpoint(core.checkpoint_path_for(path, None, "fr"))
    assert state["context_fingerprint"] == "aba98524dfa9792e5cdd7e459b61f91a591eb514f39209aa34b50fd180daebec"
    assert state["contract_fingerprint"] == expected


def test_transaction_and_validation(manager, tmp_path):
    for bad in (dict(status="unreviewed"), dict(context_hash=[]), dict(scope="other"), dict(confidence=2)):
        preview = manager.preview_import(write(tmp_path / "m.json", [record(), record(**bad)]), "memory")
        assert not preview["ready"] and preview["errors"][0]["row"] == 2
    old = manager.upsert_memory(record())
    with closing(sqlite3.connect(manager.store.memory_path)) as db:
        db.execute("""CREATE TRIGGER stop BEFORE INSERT ON translations WHEN NEW.source_text='stop'
                      BEGIN SELECT RAISE(ABORT, 'injected'); END""")
    preview = dict(kind="memory", rows=[record(target_text="Change"), record(source_text="stop")])
    with pytest.raises((sqlite3.IntegrityError, ProjectError), match="injected"):
        manager.apply_import(preview, "replace")
    assert manager.memory_entries() == [old]
    preview["rows"].pop()
    assert manager.apply_import(preview, "replace")["replaced"] == 1
    assert manager.memory_entries()[0]["id"] == old["id"]


def test_transfer_context_and_unlabelled_terms(manager):
    values = [record(), record(target_text="Alternative", status="rejected"), record(context_hash="different"),
              record(source_text="us"), record(context_hash="")]
    for item in values:
        manager.upsert_memory(item)
    write(manager.store.glossary_path, {"entries": [term()]})
    with repo_work() as root:
        for ext in ("csv", "json", "tmx"):
            _transfer(manager, root, ext, values, TerminologyManager(project(root / ext)))


def _transfer(manager, tmp_path, ext, values, fresh):
    path = manager.export(tmp_path / ("rows." + ext), "memory")
    preview = fresh.preview_import(path, "memory")
    assert fresh.apply_import(preview)["added"] == len(values)
    assert fresh.apply_import(preview, "replace")["skipped"] == len(values)
    assert [{k: row[k] for k in item} for row, item in zip(fresh.memory_entries(), values)] == values
    with TranslationMemory(fresh.store.memory_path) as tm:
        assert tm.lookup("US", "en", "fr", "ctx").target_text == "É.-U."
        assert not tm.lookup("US", "en", "fr", "unrelated")
    preview = fresh.preview_import(manager.export(tmp_path / ("terms." + ext), "glossary"), "glossary")
    assert preview["rows"][0]["target_language"] == ""


def test_legacy_edges_and_direction(manager, tmp_path, monkeypatch, route):
    cfg, _, _ = route
    cfg["general"]["translation_memory"] = str(manager.store.memory_path)
    lines = ("Go home.", "New station.", "Go home.")
    path = source(tmp_path, lines)
    units = cues(*lines)
    keys = [context_fingerprint(units, i) for i in range(3)]
    assert keys[0] == keys[2]
    with TranslationMemory(manager.store.memory_path) as tm:
        for i in range(2):
            tm.set_status(tm.propose(lines[i], f"Ancien {i}.", "en", "fr", keys[i]), "approved")
    calls = []

    def inject(group, *a, **kw):
        calls.extend(u.id for u in group)
        return answer(group)

    monkeypatch.setattr(core, "translate_chunk", inject)
    trace = {}
    run(path, cfg, trace=trace)
    assert calls == ["1", "3"] and trace["translation_memory"]["hits"] == 1
    edges = manager.memory_entries(status="proposed")
    assert len(edges) == len({e["context_hash"] for e in edges}) == 2
    for entry in edges:
        manager.set_memory_status(entry["id"], "approved")
    calls.clear()
    out = run(path, cfg, checkpoint_dir=tmp_path / "new")
    assert not calls and all(e["target_text"] in out.read_text("utf8") for e in edges)
    assert len(manager.memory_entries()) == 4
    core.translate_subtitle_file(path, "en", "fr", "openai", cfg, overwrite=True)
    assert not calls  # approvals remain reusable between compatible providers
    units[1].tags["__speaker__"] = "Alex"
    assert context_fingerprint(units, 0) != context_fingerprint(units, 2)


def test_phase33_keys_and_default_compatibility(manager, tmp_path, monkeypatch, route):
    cfg, _, _ = route
    path = source(tmp_path)
    cfg["general"].update(translation_memory=str(manager.store.memory_path),
                          glossary=str(write(tmp_path / "single.json", [term(target_language="fr")])))
    units = cues("The old station.", "The new station.", "Next stop.")
    with TranslationMemory(manager.store.memory_path) as tm:
        for i, u in enumerate(units):
            tm.set_status(tm.propose(u.text, f"Ancien {i}.", "en", "fr", context_fingerprint(units, i)
                                     + (":model-parentheses" if i == 2 else "")), "approved")
    before = manager.memory_entries()
    calls = []
    monkeypatch.setattr(core, "translate_chunk", lambda *a, **k: calls.append(a) or answer(*a))
    trace = {}
    core.estimate_file(path, cfg=cfg, provider="openrouter", source_language="en", targets=("fr",), resume=True)
    assert before == manager.memory_entries()
    run(path, cfg, trace=trace)
    assert not calls and trace["translation_memory"]["hits"] == 3
    slot = core.checkpoint_path_for(path, None, "fr")
    run(path, cfg)
    assert not calls and len(manager.memory_entries()) == 3
    assert all(e["use_count"] == 1 for e in manager.memory_entries())
    saved = slot.read_bytes()
    cfg["general"]["formality"] = "more"
    notices = []
    run(path, cfg, progress=notices.append)
    assert slot.read_bytes() == saved and any("checkpoint" in n.lower() and "charg" in n.lower() for n in notices)


@pytest.mark.parametrize("level", ["default", "more", "less"])
def test_deepl_forms_including_repair(route, level):
    cfg, install, calls = route
    cfg["general"]["formality"] = level
    install(lambda *_: rows(["Salut"]))
    core.translate_deepl(cues("<TAG_1>Hi<TAG_2>"), "en", "fr", cfg)
    assert len(calls) == 2
    assert all(fields(req).get("formality") == (None if level == "default" else ["prefer_" + level]) for req in calls)
    near = cues("x" * (128 * 1024 - 60), "y")
    assert len(list(deepl_groups(near, "en", "fr", cfg))) == (1 if level == "default" else 2)


def test_prompt_estimate_and_invalid_before_dispatch(tmp_path, route, monkeypatch):
    cfg, _, _ = route
    path = source(tmp_path, ("You can go.",))
    calls = []

    def send(url, data, **kw):
        calls.append(data)
        return {"choices": [{"message": {"content": '[{"id":"1","text":"Vous pouvez partir."}]'}}]}

    monkeypatch.setattr(core, "json_http", send)
    costs = []
    for level in ("default", "more", "less"):
        cfg["general"]["formality"] = level
        estimate = core.estimate_file(path, cfg=cfg, provider="openrouter", source_language="en", targets=("fr",))
        costs.append(estimate["estimated_input_tokens"])
        run(path, cfg, checkpoint_dir=tmp_path / level)
        assert "formality" not in calls[-1]
        assert ("Formality:" in str(calls[-1])) == (level != "default")
        assert ("Formality:" in agent_guidance_from_prompt(calls[-1]["messages"])["instructions"]) == (level != "default")
    assert len(calls) == 3 and costs[1] != costs[0]
    cfg["general"]["formality"] = "wrong"
    with pytest.raises(ValueError, match="formality"):
        run(path, cfg, checkpoint_dir=tmp_path / "invalid")
    assert len(calls) == 3


def test_regional_english_profile_and_qa(route, tmp_path):
    cfg, _, _ = route
    doc = SimpleNamespace(units=cues("Are you ready?"))
    for mode in ("strict", "targeted"):
        cfg["general"]["arabic_gender_mode"] = mode
        for provider, expected in (("openrouter", mode), ("deepl", "off")):
            prepared = preparation.configure_target(doc, tmp_path / "a.srt", provider, cfg, "en-US", "ar")[0]
            profile = prepared["_runtime"]["target_profile"]
            assert profile.arabic_gender_mode == expected
            prompt = core.translation_prompt(doc.units, "en-US", "ar", None, profile)
            assert ("arabic_agreement" in prompt[-1]["content"]) == (expected == "strict")
    assert agreement.arabic_agreement_hint("Are you ready?", "en-GB")
    assert qa.arabic_ambiguous_gender_issue("Are you ready?", "هل أنتِ مستعدة؟", source_language="en-US")


def test_vocatives_only_and_independent_title_warning():
    cast = {"named_people": [["Kim", "male"]]}
    for text in ("Have you met Ms. Lane?", 'She said "Ms. Lane, come."', "Ms. Lane, wait, Kim!",
                 "Ms. Lane and Mr. Gray, wait!", "Kim, please tell Ms. Lane."):
        assert address_check._addressee_gender(text, cast) is None
    assert address_check._addressee_gender("Ms. Kim, wait!", cast) is None
    assert address_check._addressee_gender("Wait, Ms. Lane.", cast) == "female"
    assert address_check._addressee_gender("Kim, wait!", cast) == "male"
    assert [s.split(":")[0] for s in address_check.cue_issues("Have you met Ms. Lane?", "هل أنتَ مع السيد؟")] == ["title-gender"]


def test_draft_requires_consistent_citation():
    for line, number, expected in (("She left.", 2, "female"), ("He left.", 2, "unknown"),
                                   ("He saw her.", 2, "unknown"), ("She left.", True, "unknown")):
        result = cast_draft.draft(["Deb, she left!", line, "Deb, wait!"],
                                  lambda _: ([["Deb", "yes", "female", number]], {}))
        assert result["sheet"]["cast"][0]["gender"] == expected


def test_dismissal_survives_period_normalization(manager, tmp_path):
    src = subtitle(tmp_path / "a.en.srt", "Raven.")
    out = subtitle(tmp_path / "a.fr.srt", "Raven.")
    audit = ConsistencyAuditor(manager.store)
    new, = audit.audit([(src, out)])
    old = replace(new, id=audit._finding_id(_pair_digest(src, out), new.rule, src, out, new.cue_id, "Raven."),
                  expected="Raven.", alternatives=("Raven.",), status="dismissed")
    audit._save([old], replace_open=True)
    audit.audit([(src, out)])
    assert not audit.findings("open")
    subtitle(out, "Encore Raven.")
    assert audit.audit([(src, out)]) and len(audit.findings("open")) == 1


def test_row_errors_do_not_drop_data(manager, tmp_path):
    path = write(manager.store.glossary_path, {"entries": [term(), None, term(cue_scope={})]})
    before = path.read_bytes()
    errors = []
    assert len(manager.glossary_entries(errors=errors)) == 1 and errors == [2, 3]
    with pytest.raises(ProjectError):
        manager.upsert_glossary(term())
    assert before == path.read_bytes()
    with pytest.raises(ValueError, match="Silo"):
        load_glossary(write(tmp_path / "bad.json", [term(), term(target="Conflict")]))

