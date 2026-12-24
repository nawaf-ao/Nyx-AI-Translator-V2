"""Decisions about job companions are independent of subtitle edits and provider jobs."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from threading import Barrier

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.pipeline.context import ContextState, load_glossary
from nyx_ai_translator.pipeline.glossary import job_candidates
from nyx_ai_translator.reports.review_server import ReviewSession
from nyx_ai_translator.storage import publication


def pair(root, name="walk.fr.srt"):
    source, output = root / "walk.en.srt", root / name
    for path, lines in [(source, ("Open the quay.", "The quay is quiet.", "A lantern shines.")),
                        (output, ("Ouvrez le quai.", "Le port est calme.", "Une lampe brille."))]:
        path.write_text("\n".join(f"{i}\n00:00:0{i},000 --> 00:00:0{i},800\n{text}\n"
                                  for i, text in enumerate(lines, 1)), encoding="utf-8-sig")
    return source, output, output.with_suffix(".glossary.json")


def term(form="quai", source="quay", language="fr", **extra):
    return dict(source_term=source, suggested_target=form, status="proposed",
                source_language="en", target_language=language) | extra


def write(path, rows):
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")


def decision(data, index=0, **values):
    row = data["glossary"][index]
    return dict(source_term=row["source_term"], row_id=row["row_id"],
                revision=data["glossary_revision"], status="approved") | values


def test_row_choice_uses_only_selected_form_and_language(tmp_path):
    source, output, path = pair(tmp_path)
    original = output.read_bytes()
    variants = [term(), term("port"), term("埠頭", language="ja", status="approved")]
    write(path, variants)
    session = ReviewSession(source, output)
    data = session.data()
    assert [row["example_cue_ids"] for row in data["glossary"]] == [["1"], ["2"], []]
    assert len({row["row_id"] for row in data["glossary"]}) == 3
    for payload in ({"source_term": "quay", "status": "approved"},
                    decision(data, source_term="other"), decision(data, target_language="ar"),
                    decision(data, target_language=""), decision(data, target_language="auto"),
                    decision(data, revision=""), decision(data, row_id="invalid")):
        with pytest.raises(ValueError):
            session.glossary_action(payload)
    assert json.loads(path.read_bytes()) == variants
    session.glossary_action(decision(data, 1, target_term="débarcadère"))
    saved = json.loads(path.read_bytes())
    assert saved == [variants[0], dict(variants[1], status="approved", target_term="débarcadère"), variants[2]]
    assert load_glossary(path, source_language="en", target_language="fr") == {"quay": "débarcadère"}
    assert load_glossary(path, source_language="en", target_language="ja") == {"quay": "埠頭"}
    refreshed = session.data()
    assert refreshed["glossary"][1]["row_id"] == data["glossary"][1]["row_id"]
    with pytest.raises(ValueError, match="Reopen"):
        session.glossary_action(decision(data, 1, status="rejected"))
    with pytest.raises(ValueError, match="conflicts"):
        session.glossary_action(decision(refreshed, target_term="quai"))
    session.glossary_action(decision(refreshed, 1, status="proposed"))
    assert load_glossary(path, source_language="en", target_language="fr") == {}
    assert output.read_bytes() == original


def test_local_typed_rendering_needs_a_confirmed_language(tmp_path):
    source, output, path = pair(tmp_path, "draft.srt")
    output.write_text(output.read_text(encoding="utf-8-sig").replace("Ouvrez le quai.", "اسکله را باز کنید."),
                      encoding="utf-8-sig")
    # No sidecar or filename language. Never use a script heuristic to assign the pair.
    source.write_text(source.read_text(encoding="utf-8-sig").replace("quay", "Quayside"), encoding="utf-8-sig")
    session = ReviewSession(source, output)
    data = session.data()
    assert data["glossary_source_language"] == "en" and not data["glossary_target_language"]
    assert data["glossary"][0]["example_cue_ids"] == ["1", "2"]
    for target, code in [("", "fa"), ("    ", "fa"), ("new\nline", "fa"), ("x" * 201, "fa"),
                         ("اسکله", "auto"), ("اسکله", ""), ("اسکله", "not valid")]:
        with pytest.raises(ValueError):
            session.glossary_action(decision(data, target_term=target, target_language=code))
    assert not path.exists()
    session.glossary_action(decision(data, target_term="اسکله", target_language="fa"))
    assert load_glossary(path, source_language="en", target_language="fa") == {"Quayside": "اسکله"}
    assert not load_glossary(path, source_language="en", target_language="ar")
    assert not load_glossary(path, source_language="de", target_language="fa")


@pytest.mark.parametrize("filename_hint", [True, False])
def test_source_confirmation_cannot_silently_broaden_approval(tmp_path, filename_hint):
    source, output, path = pair(tmp_path)
    if not filename_hint:
        source = source.rename(tmp_path / "walk.srt")
    write(path, [term(source_language="auto")])
    session = ReviewSession(source, output)
    data, before = session.data(), path.read_bytes()
    assert data["glossary_source_language"] == ("en" if filename_hint else "")
    for code in ("", "   ", "auto", "und"):
        with pytest.raises(ValueError, match="Check the language codes"):
            session.glossary_action(decision(data, source_language=code))
    if not filename_hint:
        with pytest.raises(ValueError, match="Check the language codes"):
            session.glossary_action(decision(data))
    assert session.data() == data and path.read_bytes() == before
    session.glossary_action(decision(data, source_language="nl"))
    assert load_glossary(path, source_language="nl", target_language="fr") == {"quay": "quai"}
    assert not load_glossary(path, source_language="en", target_language="fr")


@pytest.mark.parametrize("aliases", ["harbor", ["  "], [None], ["x"] * 17])
def test_malformed_aliases_disable_glossary_without_losing_review(tmp_path, aliases):
    source, output, path = pair(tmp_path)
    write(path, [term(approved_aliases=aliases)])
    before = path.read_bytes()
    session = ReviewSession(source, output)
    data = session.data()
    assert data["glossary_error"] and not data["glossary"] and len(data["rows"]) == 3
    with pytest.raises(ValueError):
        session.set_glossary_status("quay", "approved")
    assert path.read_bytes() == before


def test_local_and_model_examples_and_legacy_boundaries(tmp_path):
    source, output, path = pair(tmp_path)
    context = ContextState(proposed_terms=[term(), term("lampe")])
    rows = [{"source_term": "quay", "status": "proposed", "example_cue_ids": ["1", "2"]}, term()]
    job_candidates(rows, context, "en", "fr")
    assert len(rows) == 3 and rows[2] == term("lampe")
    assert context.proposed_terms == [term(), term("lampe")]
    write(path, rows)
    session = ReviewSession(source, output)
    assert [r["example_cue_ids"] for r in session.data()["glossary"]] == [["1", "2"], ["1"], []]
    assert not load_glossary(path)
    write(path, [term(), term("lampe", "lantern")])
    session = ReviewSession(source, output)
    session.set_glossary_status("quay", "approved")
    session.set_glossary_status("lantern", "rejected")
    assert load_glossary(path) == {"quay": "quai"}


def test_reject_repairs_existing_conflict_but_approval_cannot_create_one(tmp_path):
    source, output, path = pair(tmp_path)
    write(path, [term(status="approved"), term("port", "harbor", approved_aliases=["quay"], status="approved")])
    session = ReviewSession(source, output)
    session.glossary_action(decision(session.data(), 1, status="rejected"))
    before = path.read_bytes()
    with pytest.raises(ValueError, match="conflicts"):
        session.glossary_action(decision(session.data(), 1, target_term="port"))
    assert path.read_bytes() == before and load_glossary(path) == {"quay": "quai"}


@pytest.mark.parametrize("with_base", [False, True])
def test_gui_requires_explicit_numbered_choice(tmp_path, with_base):
    source, output, base = pair(tmp_path)
    numbered = base.with_name("walk.fr.glossary.2.json")
    if with_base:
        write(base, [term("ancien")])
    write(numbered, [term()])
    other = base.with_name("walk.fr.glossary.other.json")
    write(other, [term("excluded")])
    app = create_app(config_loader=core.default_config, job_db_path=tmp_path / "jobs.sqlite")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        opened = client.post("/api/review/open", json={"source_path": str(source), "output_path": str(output)}).json()
        url = "/api/review/" + opened["review_id"]
        data = opened["data"]
        assert not data["glossary"] and not data["glossary_file"]
        assert {r["name"] for r in data["glossary_files"]} == ({base.name, numbered.name} if with_base else {numbered.name})
        assert all(r["modified"] for r in data["glossary_files"])
        for invalid in ["../" + numbered.name, other.name, str(numbered)]:
            assert client.post(url + "/glossary", json={
                "select_file": invalid, "revision": data["glossary_revision"]}).status_code == 400
        assert client.post(url + "/glossary", json={"source_term": "quay", "status": "approved"}).status_code == 400
        choice = {"select_file": numbered.name, "revision": data["glossary_revision"]}
        assert client.post(url + "/glossary", json=choice).json() == {"ok": True}
        data = client.get(url).json()["data"]
        assert data["glossary_file"] == numbered.name and data["glossary"][0]["suggested_target"] == "quai"
        assert client.post(url + "/glossary", json=choice).status_code == 400
        assert client.post(url + "/glossary", json=decision(data, target_term="port")).status_code == 200
        assert load_glossary(numbered) == {"quay": "port"}
        assert not app.state.nyx_runtime.jobs.list()
    assert base.exists() == with_base
    if with_base:
        assert json.loads(base.read_bytes()) == [term("ancien")]
    assert json.loads(other.read_bytes()) == [term("excluded")]


@pytest.mark.parametrize("body", [b"broken", b'{"entries":[]}', b'[1]', b'{"word":"translation"}',
                                 b'[{"status":"approved","source_term":"x","source_term":"y"}]'])
def test_invalid_file_leaves_subtitle_review_available(tmp_path, body):
    source, output, path = pair(tmp_path)
    path.write_bytes(body)
    session = ReviewSession(source, output)
    assert session.data()["glossary_error"] and not session.data()["glossary"]
    with pytest.raises(ValueError):
        session.set_glossary_status("quay", "approved")
    assert session.save({}).is_file() and path.read_bytes() == body


def test_linked_companion_is_never_loaded_or_replaced(tmp_path):
    source, output, path = pair(tmp_path)
    other = tmp_path / "elsewhere.json"
    write(other, [term()])
    try:
        path.hardlink_to(other)
    except OSError:
        pytest.skip("hard links unavailable")
    session = ReviewSession(source, output)
    assert not session.data()["glossary"] and session.data()["glossary_error"]
    with pytest.raises(ValueError):
        session.set_glossary_status("quay", "approved")
    assert path.samefile(other) and not load_glossary(other)


@pytest.mark.parametrize("changed", ["sibling", "source", "draft", "same-size"])
def test_recheck_during_publication(tmp_path, monkeypatch, changed):
    source, output, path = pair(tmp_path)
    write(path, [term()])
    session = ReviewSession(source, output)
    before = session.data()
    original_hook = publication._hook

    def modify(event, file):
        if event == "before_publish" and file == path:
            if changed == "sibling":
                write(path.with_name("walk.fr.glossary.3.json"), [term("port")])
            elif changed == "same-size":
                info = path.stat()
                write(path, [term("port")])
                os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
            else:
                (source if changed == "source" else output).write_bytes(b"changed")
        return original_hook(event, file)

    monkeypatch.setattr(publication, "_hook", modify)
    with pytest.raises(ValueError):
        session.set_glossary_status("quay", "approved")
    assert session.data()["glossary"] == before["glossary"]
    assert json.loads(path.read_bytes()) == [term("port" if changed == "same-size" else "quai")]


def test_refused_write_cannot_leak_into_a_later_save(tmp_path, monkeypatch):
    source, output, path = pair(tmp_path)
    write(path, [term(), term("lampe", "lantern")])
    session = ReviewSession(source, output)
    before, disk = session.data(), path.read_bytes()

    def refuse(*args):
        raise PermissionError("busy")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", refuse)
        with pytest.raises(ValueError, match="Could not save"):
            session.glossary_action(decision(before, target_term="port"))
    assert before == session.data() and disk == path.read_bytes()
    session.glossary_action(decision(before, 1, status="rejected"))
    assert json.loads(path.read_bytes()) == [term(), term("lampe", "lantern", status="rejected")]


def test_simultaneous_sessions_allow_one_writer_only(tmp_path):
    source, output, path = pair(tmp_path)
    write(path, [term()])
    barrier = Barrier(2)

    def submit(value):
        session = ReviewSession(source, output)
        payload = decision(session.data(), target_term=value)
        barrier.wait(timeout=10)
        try:
            session.glossary_action(payload)
        except ValueError:
            return None
        return value

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [v for v in pool.map(submit, ["quai", "port"]) if v]
    assert len(winners) == 1 and load_glossary(path) == {"quay": winners[0]}
