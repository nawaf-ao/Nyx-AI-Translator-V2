"""Exercise the folder runner, exclusive publication and SQLite records with offline replies."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import csv
import hashlib
import json
from pathlib import Path
import sqlite3
from threading import Barrier
from types import SimpleNamespace

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.storage import leases, publication, recovery
from nyx_ai_translator.subtitles import credits
from phase31_support import _network_guard
from test_phase23_gate2_existing_subtitles import DOWNLOADED, ENGLISH, NYX, ass, nyx, srt


FRENCH = ["Où vas-tu ce soir ?", "Je vais au marché avec mon frère.", "Reviens avant le coucher du soleil."]
REPLIES = dict(zip(ENGLISH + FRENCH, NYX + DOWNLOADED))


@pytest.fixture
def offline(tmp_path, monkeypatch):
    calls = []
    _network_guard(monkeypatch, pytest.fail)
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "settings")
    monkeypatch.setattr(leases, "state_root", lambda **kw: tmp_path / "private")

    def respond(url, payload, **kwargs):
        request = payload["messages"][-1]["content"]
        items = json.loads(request.rsplit("Translate all subtitle text:\n", 1)[1])
        calls.append([(str(item["id"]), item["text"]) for item in items])
        reply = {str(item["id"]): REPLIES[item["text"]] for item in items}
        return {"choices": [{"message": {"content": json.dumps(reply)}}]}

    monkeypatch.setattr(core, "json_http", respond)
    return calls


def source(folder, name, lines=ENGLISH):
    path = folder / name
    path.write_bytes((ass if path.suffix == ".ass" else srt)(lines).encode("utf8"))
    return path


def run(paths, policy="always", workers=1, **options):
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", episode_workers=workers, overwrite_existing=True,
                          add_translator_note=False, glossary_analysis=options.pop("glossary", "off"))
    cfg["providers"]["openrouter"]["api_key"] = "offline"
    return core.translate_folder(paths[0].parent, "auto", "ar", "openrouter", cfg,
                                 include_paths=paths, overwrite_policy=policy, **options)


def records(folder):
    with closing(sqlite3.connect(folder / ".nyx-runs" / "manifest.sqlite3")) as db:
        jobs = db.execute("SELECT input_path, status, output_path FROM jobs ORDER BY id").fetchall()
        artifacts = db.execute("SELECT kind, path, sha256 FROM artifacts ORDER BY id").fetchall()
    for _, name, digest in artifacts:
        assert hashlib.sha256(Path(name).read_bytes()).hexdigest() == digest
    return jobs, [(kind, Path(name)) for kind, name, _ in artifacts]


def check_output(path, replies):
    doc = core.parse_subtitle_text(path.read_text(encoding="utf-8-sig"), path.suffix)
    assert [unit.original_text.strip("\u202b\u202c") for unit in doc.units] == replies


def check_pair(folder, paths, outputs, calls):
    assert sorted(calls) == sorted([list(zip("123", lines)) for lines in (ENGLISH, FRENCH)])
    for path, replies in zip(outputs, (NYX, DOWNLOADED)):
        check_output(path, replies)
    jobs, artifacts = records(folder)
    assert jobs == [(str(src), "completed", str(out)) for src, out in zip(paths, outputs)]
    assert {p for kind, p in artifacts if kind == "translated-output"} == set(outputs)
    return artifacts


@pytest.mark.parametrize("policy", ["never", "always"])
@pytest.mark.parametrize("workers", [1, 2])
def test_selected_language_siblings_keep_both_results_and_companions(tmp_path, offline, monkeypatch, policy, workers):
    paths = [source(tmp_path, "Harbor.en.srt"), source(tmp_path, "harbor.fr.srt", FRENCH)]
    old = [tmp_path / "HARBOR.ar.review.csv", tmp_path / "harbor.AR.2.glossary.json"]
    for path in old:
        path.write_bytes(b"manual")
    before = {p: p.read_bytes() for p in paths + old}
    monkeypatch.setattr(core, "analyze_glossary_local", lambda units: [
        SimpleNamespace(as_dict=lambda: {"source_term": units[0].text})])
    rows = run(paths, policy, workers, review_csv=True, glossary="local")
    outputs = [tmp_path / "Harbor.ar.srt", tmp_path / "harbor.ar.2.srt"]
    assert [row.output_path for row in rows] == outputs, rows
    artifacts = check_pair(tmp_path, paths, outputs, offline)
    assert len({str(p).casefold() for _, p in artifacts}) == 6
    reviews = [p for kind, p in artifacts if kind == "review"]
    assert reviews == [tmp_path / "Harbor.ar.review.2.csv", tmp_path / "harbor.ar.2.review.csv"]
    glossaries = [p for kind, p in artifacts if kind == "glossary"]
    assert glossaries == [tmp_path / "Harbor.ar.glossary.json", tmp_path / "harbor.ar.2.glossary.2.json"]
    for review, glossary, lines in zip(reviews, glossaries, (ENGLISH, FRENCH)):
        with review.open(encoding="utf8", newline="") as stream:
            assert [r["translated"].strip("\u202b\u202c") for r in csv.DictReader(stream)] == [
                REPLIES[line] for line in lines]
        assert json.loads(glossary.read_bytes())[0]["source_term"] == lines[0]
    assert {p: p.read_bytes() for p in before} == before


@pytest.mark.parametrize("policy", ["never", "always"])
@pytest.mark.parametrize("workers", [1, 2])
def test_late_arrival_before_next_worker_or_after_preflight(tmp_path, offline, monkeypatch, policy, workers):
    paths = [source(tmp_path, "First.en.srt"), source(tmp_path, "Last.fr.srt", FRENCH)]
    late = tmp_path / "Last.ar.srt"
    respond = core.json_http
    barrier = Barrier(2, timeout=15)

    def race(*args, **kwargs):
        response = respond(*args, **kwargs)
        if workers == 2:
            if barrier.wait() == 0:
                late.write_bytes(b"human")
            barrier.wait()
        elif len(offline) == 1:
            late.write_bytes(b"human")
        return response

    monkeypatch.setattr(core, "json_http", race)
    rows = run(paths, policy, workers)
    outputs = [tmp_path / "First.ar.srt", tmp_path / "Last.ar.2.srt"]
    assert [row.output_path for row in rows] == outputs, rows
    check_pair(tmp_path, paths, outputs, offline)
    assert late.read_bytes() == b"human"


def test_simultaneous_batches_claim_one_name_each(tmp_path, offline, monkeypatch):
    paths = [source(tmp_path, "Hill.en.srt"), source(tmp_path, "Hill.fr.srt", FRENCH)]
    barrier = Barrier(2, timeout=15)
    original = publication._publish_no_clobber

    def race(stage, path):
        if path.name == "Hill.ar.srt":
            barrier.wait()
        return original(stage, path)

    monkeypatch.setattr(publication, "_publish_no_clobber", race)
    with ThreadPoolExecutor(2) as pool:
        rows = list(pool.map(lambda p: run([p], run_dir=tmp_path / p.stem)[0], paths))
    assert all(row.status == "completed" for row in rows), rows
    assert {row.output_path.name for row in rows} == {"Hill.ar.srt", "Hill.ar.2.srt"}
    assert len(offline) == 2
    for row, replies in zip(rows, (NYX, DOWNLOADED)):
        check_output(row.output_path, replies)


@pytest.mark.parametrize("edit", ["unchanged", "human", "swap-at-commit"])
def test_force_keeps_prior_marked_output_even_with_a_recorded_digest(tmp_path, offline, monkeypatch, edit):
    src = source(tmp_path, "Tower.en.ass")
    first, = run([src])
    target = tmp_path / "Tower.ar.ass"
    assert first.output_path == target and credits.file_provenance(target) == "marker"
    assert records(tmp_path)[1] == [("translated-output", target)]
    before = target.read_bytes()
    if edit == "human":
        before = before.replace(NYX[0].encode(), DOWNLOADED[0].encode())
        assert before != target.read_bytes()
        target.write_bytes(before)
        assert credits.file_provenance(target) == "marker"
    second = tmp_path / "Tower.ar.2.ass"
    original = publication._publish_no_clobber

    def compete(stage, path):
        if path == second and edit == "swap-at-commit":
            target.rename(tmp_path / "saved.ass")
            target.write_bytes(b"new owner")
            path.write_bytes(b"another writer")
        return original(stage, path)

    monkeypatch.setattr(publication, "_publish_no_clobber", compete)
    row, = run([src], skip_existing=False)
    assert len(offline) == 2 and row.status == "completed", row
    if edit == "swap-at-commit":
        assert target.read_bytes() == b"new owner" and second.read_bytes() == b"another writer"
        assert (tmp_path / "saved.ass").read_bytes() == before
        assert row.output_path == tmp_path / "Tower.ar.3.ass"
    else:
        assert target.read_bytes() == before and row.output_path == second
    check_output(row.output_path, NYX)


def test_restart_does_not_skip_sibling_with_identical_timings(tmp_path, offline):
    paths = [source(tmp_path, "Sea.en.ass"), source(tmp_path, "Sea.fr.ass", FRENCH)]
    outputs = [tmp_path / "Sea.ar.ass", tmp_path / "Sea.ar.2.ass"]

    def cancel(message):
        if message.startswith("Reading subtitle file:") and paths[1].name in message:
            raise core.BatchControlSignal("pause")

    with publication.collect() as run_info, pytest.raises(core.BatchControlSignal):
        run(paths, progress=cancel)
    assert run_info.run_id and len(offline) == 1
    before = outputs[0].read_bytes()
    assert core.existing_subtitle_decision(paths[1], "ar").skip
    row, = run(paths, resume_run=run_info.run_id)
    assert row.output_path == outputs[1] and outputs[0].read_bytes() == before
    check_pair(tmp_path, paths, outputs, offline)
    assert run(paths, resume_run=run_info.run_id) == [] and len(offline) == 2


@pytest.mark.parametrize("policy", ["nyx-only", "any-valid", "never-skip"])
def test_gui_resumes_legacy_always_with_equivalent_skip_behavior(tmp_path, offline, monkeypatch, policy):
    from nyx_ai_translator.gui.contracts import GuiJobSpec
    from nyx_ai_translator.gui.jobs import GuiJobService

    src = source(tmp_path, "Spring.en.srt")
    payload = dict(input_mode="folder", input_path=str(tmp_path), selected_inputs=[str(src)],
                   provider="free", target_languages=["ar"], quality="fast", translator_note="off",
                   existing_subtitles=policy, skip_existing=policy != "never-skip", resume=True)
    jobs = GuiJobService(core.default_config, db_path=tmp_path / "jobs.db")
    calls = []

    def reply(units, *args, **kwargs):
        calls.extend((u.id, u.text) for u in units)
        return {u.id: REPLIES[u.text] for u in units}

    def submit(**options):
        spec = GuiJobSpec.from_mapping({**payload, **options})
        return jobs.run_pending(jobs.submit(spec, enqueue=False).id)

    def interrupt(*args, **kwargs):
        raise core.BatchControlSignal("interrupted before dispatch")

    monkeypatch.setattr(core, "translate_units", reply)
    database = tmp_path / ".nyx-runs" / "manifest.sqlite3"
    try:
        with monkeypatch.context() as patch:
            patch.setattr(core, "translate_input_file", interrupt)
            submit(overwrite_policy="always")
        with closing(sqlite3.connect(database)) as db:
            run_id, original = db.execute("SELECT id, options_json FROM runs").fetchone()
        assert json.loads(original)["skip_existing"] is (policy != "never-skip")
        old = tmp_path / "Spring.ar.srt"
        before = nyx(srt(DOWNLOADED), "srt").encode("utf8")
        old.write_bytes(before)
        done = submit(overwrite_policy="never", resume_run=run_id)
        row, = done.batch_results
        assert old.read_bytes() == before and not offline
        if policy == "never-skip":
            assert row["status"] == "completed" and calls == list(zip("123", ENGLISH))
            check_output(tmp_path / "Spring.ar.2.srt", [r"{\an8}Translated by SubNyx", *NYX])
        else:
            assert row["status"] == "skipped-existing" and not calls
        with closing(sqlite3.connect(database)) as db:
            assert db.execute("SELECT id, options_json FROM runs").fetchall() == [(run_id, original)]
            assert db.execute("SELECT attempts FROM jobs").fetchall() == [(2,)]
    finally:
        jobs.shutdown()


@pytest.mark.parametrize("change", ["effective-skip", "existing-policy", "track"])
def test_legacy_resume_does_not_authorize_different_work(tmp_path, offline, change):
    src = source(tmp_path, "Walk.en.srt")

    def cancel(message):
        if message.startswith("Reading subtitle file:"):
            raise core.BatchControlSignal("pause")

    with publication.collect() as info, pytest.raises(core.BatchControlSignal):
        run([src], skip_existing=change != "effective-skip", progress=cancel)
    before = records(tmp_path)
    changes = {"effective-skip": {}, "existing-policy": {"existing_subtitles": "never-skip"},
               "track": {"track_choice": "3"}}
    with pytest.raises(ValueError, match="settings changed"):
        run([src], policy="never", skip_existing=True, resume_run=info.run_id, **changes[change])
    assert not offline and records(tmp_path) == before


def test_digest_only_skip_requires_the_same_input(tmp_path, offline):
    first = source(tmp_path, "Night.en.srt")
    second = source(tmp_path, "Night.fr.srt", FRENCH)
    original, = run([first])
    credits.receipt_path().write_bytes(b"{}")
    assert not credits.file_provenance(original.output_path)
    same, = run([first])
    assert same.status == "skipped-existing" and same.output_path == original.output_path
    other, = run([second])
    assert len(offline) == 2 and other.output_path == tmp_path / "Night.ar.2.srt"
    check_output(original.output_path, NYX)
    check_output(other.output_path, DOWNLOADED)


def test_report_reservation_survives_companion_collision(tmp_path, offline, monkeypatch):
    src = source(tmp_path, "Path.en.srt")
    manual = tmp_path / "Path.ar.glossary.json"
    manual.write_bytes(b"manual")
    report = tmp_path / "Path.ar.glossary.2.json"
    monkeypatch.setattr(core, "analyze_glossary_local", lambda units: [
        SimpleNamespace(as_dict=lambda: {"source_term": units[0].text})])
    row, = run([src], glossary="local", report_json=report)
    assert len(offline) == 1 and row.status == "completed"
    assert manual.read_bytes() == b"manual"
    assert json.loads(report.read_bytes())["jobs"][0]["output_path"] == str(row.output_path)
    assert ("glossary", tmp_path / "Path.ar.glossary.3.json") in records(tmp_path)[1]


def test_valid_file_substituted_before_recording_is_not_a_success(tmp_path, offline, monkeypatch):
    src = source(tmp_path, "Road.en.srt")
    original = publication.translated

    def swap(path, *args):
        path.write_bytes(srt(DOWNLOADED).encode("utf8"))
        original(path, *args)

    monkeypatch.setattr(publication, "translated", swap)
    row, = run([src])
    assert len(offline) == 1 and row.status == "failed" and row.output_path is None
    assert records(tmp_path) == ([(str(src), "failed", None)], [])
    check_output(tmp_path / "Road.ar.srt", DOWNLOADED)


def test_publication_failure_leaves_recoverable_bytes_without_false_completion(tmp_path, offline, monkeypatch):
    src = source(tmp_path, "Day.en.srt")
    target = tmp_path / "Day.ar.srt"
    target.write_bytes(b"other")
    with monkeypatch.context() as patch:
        original = publication._publish_no_clobber

        def fail(stage, path):
            if path.suffix == ".srt":
                raise PermissionError("simulated publication failure")
            return original(stage, path)

        patch.setattr(publication, "_publish_no_clobber", fail)
        row, = run([src])
    assert row.status == "failed" and row.output_path is None
    assert records(tmp_path) == ([(str(src), "failed", None)], [])
    completed, = recovery.list_completed(src, core.config_dir)
    saved, created = recovery.save_copy(src, completed["operation"], target, core.config_dir)
    assert created and saved == tmp_path / "Day.ar.2.srt"
    assert target.read_bytes() == b"other" and len(offline) == 1
    check_output(saved, NYX)
