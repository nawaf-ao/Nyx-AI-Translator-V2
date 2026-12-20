"""Real concurrent publishers, independent file evidence, no provider."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
from threading import Barrier

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService, JobState
from nyx_ai_translator.reports.manifest import BatchManifest
from nyx_ai_translator.storage import publication
from phase31_support import estimate_guard
from phase31b_gate5_support import root as root, sample


def translator(source, lang, target, provider, cfg, **kwargs):
    label = source.parent.name + "-" + target
    data = source.read_bytes().replace(b"Beacon", label.encode())
    result = publication.artifact("translated-output", source.with_suffix(".out.srt"), data)
    requested = kwargs["review_csv"]
    publication.artifact("review", requested if isinstance(requested, Path) else result.with_suffix(".review.csv"),
                         f"id,translated\n1,{label}\n".encode())
    publication.json_artifact("glossary", result.with_suffix(".glossary.json"), {"marker": label})
    return result


def spec(source, reports, **options):
    return GuiJobSpec(input_path=str(source), provider="free", review_csv=True, report_json=True,
                      artifact_directory=str(reports), **options)


def test_parallel_evidence_and_history(root, tmp_path):
    sources = [sample(root / name) for name in ("One", "Two")]
    barrier = Barrier(2)
    reports = root / "common"
    database = tmp_path / "gui.db"

    def simultaneous(*args, **kwargs):
        barrier.wait(timeout=20)
        return translator(*args, **kwargs)

    with estimate_guard() as guard:
        jobs = guard.manage_jobs(GuiJobService(core.default_config, translator=simultaneous, db_path=database))
        previous = {}
        for _ in range(2):
            ids = [jobs.submit(spec(source, reports), enqueue=False).id for source in sources]
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(jobs.run_pending, ids))
            for source, job in zip(sources, results):
                assert job.state == JobState.COMPLETED, job.message
                label = source.parent.name + "-ar"
                payload = json.loads(job.report_path.read_bytes())
                assert payload["job_id"] == job.id and Path(payload["input_path"]) == source
                assert payload["output_path"] == str(job.output_path)
                assert job.output_path.read_bytes() == source.read_bytes().replace(b"Beacon", label.encode())
                for kind, data in (
                    ("review", f"id,translated\n1,{label}\n".encode()),
                    ("glossary", json.dumps({"marker": label}, indent=2).encode()),
                ):
                    artifact = jobs.artifact(job.id, kind + "-ar")
                    assert artifact.read_bytes() == data
                    assert str(artifact) == payload["trace"]["artifacts"][kind]
                for path in {job.output_path, job.report_path, *job.artifacts.values()}:
                    assert path not in previous
                    previous[path] = path.read_bytes()
        assert len(previous) == 16
        assert all(p.read_bytes() == data for p, data in previous.items())
        with sqlite3.connect(database) as db:
            for job in results:
                paths = db.execute("SELECT artifacts_json FROM gui_jobs WHERE id=?", (job.id,)).fetchone()
                assert json.loads(paths[0])["review-ar"] == str(job.artifacts["review-ar"])
            # Age the four jobs out using the real terminal-history cleanup.
            db.executemany("""INSERT INTO gui_jobs(id,spec_json,state,message,error,usage_json,artifacts_json,
                events_json,created_at,updated_at) VALUES(?,'{}','completed','','','{}','{}','[]',0,9999999999)""",
                           [(str(i),) for i in range(100)])
        db.close()
        assert jobs.enforce_history_limit(max_terminal_jobs=100) == 4
        assert all(p.read_bytes() == data for p, data in previous.items())


def test_colliding_target_labels_keep_independent_evidence(root, tmp_path):
    from nyx_ai_translator.agent.security import validate_artifact_kind
    source = sample(root / "Source")
    with estimate_guard() as guard:
        jobs = guard.manage_jobs(GuiJobService(core.default_config, translator=translator, db_path=tmp_path / "db"))
        options = spec(source, root, target_languages=("ar+X", "ar X"))
        job = jobs.run_pending(jobs.submit(options, enqueue=False).id)
        assert job.state == JobState.COMPLETED, job.message
        assert all(validate_artifact_kind(name) for name in job.artifacts)
        assert job.artifacts["review-ar-X"].read_bytes().endswith(b"Source-ar+X\n")
        assert job.artifacts["review-ar-X-2"].read_bytes().endswith(b"Source-ar X\n")
        assert job.artifacts["review-ar-X-2"].name.endswith(".2.csv")


@pytest.mark.parametrize("after", [False, True])
def test_interrupted_after_report_before_history(root, tmp_path, monkeypatch, after):
    class PowerLoss(BaseException):
        pass

    source = sample(root)
    database = tmp_path / "interrupted.db"
    old = root / "episode.en.nyx-report.json"
    old.write_bytes(b"first job")
    with estimate_guard() as guard:
        jobs = guard.manage_jobs(GuiJobService(core.default_config, translator=translator, db_path=database))
        persist = jobs._persist

        def stop_before_history(job, **options):
            if job.report_path and not after:
                raise PowerLoss
            persist(job, **options)
            if job.report_path:
                raise PowerLoss

        monkeypatch.setattr(jobs, "_persist", stop_before_history)
        key = jobs.submit(spec(source, root), enqueue=False).id
        with pytest.raises(PowerLoss):
            jobs.run_pending(key)
        complete = root / "episode.en.nyx-report.2.json"
        before = complete.read_bytes()
        assert json.loads(before)["job_id"] == key
        # PowerLoss above unwinds the stack but leaves this test's PID alive.
        monkeypatch.setattr("nyx_ai_translator.pipeline.execution.probe", lambda pid: (False, None))
        restarted = guard.manage_jobs(GuiJobService(core.default_config, db_path=database))
        recovered = restarted.refresh(key)
        assert recovered.state == JobState.STOPPED
        assert recovered.report_path == (complete if after else None)
        if after:
            retry = restarted.retry(key)
            restarted._executor.shutdown(wait=True)
            assert restarted.refresh(retry.id).report_path == complete
            assert not (root / "episode.en.nyx-report.3.json").exists()
        assert old.read_bytes() == b"first job" and complete.read_bytes() == before


def test_report_failure_after_success(root, tmp_path, monkeypatch):
    source = sample(root)
    attempts = []

    def refuse(event, path):
        if event == "before_publish" and path.name.endswith(".nyx-report.json"):
            attempts.append(path)
            raise OSError("disk full")

    monkeypatch.setattr(publication, "_hook", refuse)
    with estimate_guard() as guard:
        jobs = guard.manage_jobs(GuiJobService(core.default_config, translator=translator, db_path=tmp_path / "db"))
        result = jobs.run_pending(jobs.submit(spec(source, root), enqueue=False).id)
        assert result.state == JobState.COMPLETED_WITH_WARNINGS
        assert result.output_path.exists() and str(result.output_path) in result.message
        assert len(attempts) == 1 and result.report_path is None
        assert result.artifacts["review-ar"].exists() and not attempts[0].exists()


def test_resume_manifest_reads_only_registered_evidence(root, tmp_path, monkeypatch):
    source = sample(root / "Episode")
    reports = root / "reports"
    adjacent = source.with_suffix(".out.review.csv")
    folder = core.translate_folder
    adjacent.write_bytes(b"id,translated\n1,unrelated\n")
    with estimate_guard() as guard, monkeypatch.context() as patch:
        patch.setattr(core, "translate_input_file", translator)
        jobs = guard.manage_jobs(GuiJobService(core.default_config, db_path=tmp_path / "jobs.db",
                                              folder_translator=folder))

        def run(resume=None):
            options = spec(source.parent, reports, input_mode="folder", selected_inputs=(str(source),),
                           review_html=True, resume_run=resume)
            job = jobs.run_pending(jobs.submit(options, enqueue=False).id)
            assert job.state == JobState.COMPLETED, job.message
            return job

        first = run()
        run_id = json.loads(first.report_path.read_bytes())["run"]["id"]
        assert first.report_path == reports / f"run-{run_id}.report.json"
        old = {first.artifacts[k]: first.artifacts[k].read_bytes()
               for k in ("batch-report", "batch-jobs", "batch-review", "batch-results")}
        second = run(run_id)
        assert second.report_path == reports / f"run-{run_id}.report.2.json"
        assert all(p.read_bytes() == data for p, data in old.items())
        for job in (first, second):
            rows = json.loads(job.report_path.read_bytes())["jobs"][0]["review_rows"]
            assert rows == [{"id": "1", "translated": "Episode-ar"}]
            assert json.loads(job.artifacts["batch-results"].read_bytes())["job_id"] == job.id
        with BatchManifest(reports) as manifest:
            evidence = manifest.connection.execute("SELECT kind,path,sha256 FROM run_artifacts").fetchall()
            assert len(evidence) == 8
            for kind, name, digest in evidence:
                assert Path(name) in (first.artifacts[kind], second.artifacts[kind])
                assert hashlib.sha256(Path(name).read_bytes()).hexdigest() == digest
            review = Path(manifest.connection.execute("SELECT path FROM artifacts WHERE kind='review'").fetchone()[0])
            assert review != adjacent
            review.write_bytes(b"id,translated\n1,changed\n")
            assert core.batch_report_data(manifest, run_id)["jobs"][0]["review_rows"] == []


def test_batch_report_race_preserves_job_and_other_reports(root, monkeypatch):
    source = sample(root / "inputs")
    requested = root / "mine.json"
    folder = core.translate_folder
    calls = []

    def race(*args, **kwargs):
        requested.write_bytes(b"occupied")
        calls.append(1)
        return translator(*args, **kwargs)

    with estimate_guard(), monkeypatch.context() as patch, publication.collect() as run:
        patch.setattr(core, "translate_input_file", race)
        rows = folder(source.parent, "en", "fr", "free", core.default_config(),
                      include_paths=[source], report_json=requested, review_html=True, progress=lambda _: None)
    assert calls == [1] and rows[0].output_path.is_file()
    assert requested.read_bytes() == b"occupied"
    assert "batch-report" not in run.paths
    assert str(rows[0].output_path) in run.warnings[0]
    assert all(run.paths[kind].is_file() for kind in ("batch-jobs", "batch-review"))


def test_failure_requires_typed_evidence(root, monkeypatch):
    source = sample(root / "inputs")
    innocent = sample(root / "unrelated")
    folder = core.translate_folder
    calls = []

    def invalid(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError(f"Saved failed output: {innocent}")
        out = publication.artifact("failed-output", root / "episode.fr.failed.srt", source.read_bytes())
        raise publication.ValidationFailure("invalid", out)

    with estimate_guard(), monkeypatch.context() as patch:
        patch.setattr(core, "translate_input_file", invalid)
        outputs = [folder(source.parent, "en", "fr", "free", core.default_config(),
                          include_paths=[source])[0].output_path for _ in range(3)]
    assert outputs == [None, root / "episode.fr.failed.srt", root / "episode.fr.failed.2.srt"]


@pytest.mark.parametrize("kind", ["manifest.sqlite3", "episode.ar.srt", "duplicate"])
def test_batch_explicit_preflight(root, kind, monkeypatch):
    source = sample(root)
    output = root / kind
    folder = core.translate_folder
    with estimate_guard(), monkeypatch.context() as patch:
        patch.setattr(core, "translate_input_file", lambda *a, **kw: pytest.fail("dispatch"))
        with pytest.raises(ValueError, match="new, separate"):
            folder(root, "en", "ar", "free", core.default_config(), run_dir=root, report_json=output,
                   review_html=output if kind == "duplicate" else True, include_paths=[source])
    if kind != "episode.ar.srt":
        assert not (root / "manifest.sqlite3").exists()
        return
    with closing(sqlite3.connect(root / "manifest.sqlite3")) as db:
        assert db.execute("SELECT status FROM runs").fetchall() == [("aborted",)]
        assert db.execute("SELECT COUNT(*) FROM events WHERE event='preflight-aborted'").fetchone() == (1,)


@pytest.mark.parametrize("previous", ["completed", "interrupted"])
def test_refused_resume_preserves_manifest(root, previous):
    from nyx_ai_translator.reports.manifest import BatchManifest

    source = sample(root)
    manifest = BatchManifest(root)
    run_id = manifest.start_run({})
    manifest.seed_jobs(run_id, [source])
    with manifest.connection as db:
        db.execute("UPDATE runs SET status=?", (previous,))
        db.execute("UPDATE jobs SET status='translating', error_message='prior'")
    manifest.close()
    folder = core.translate_folder
    with estimate_guard(), pytest.raises(ValueError, match="new, separate"):
        folder(root, "en", "ar", "free", core.default_config(), run_dir=root,
               resume_run=run_id, report_json=root / "episode.ar.srt")
    with closing(sqlite3.connect(root / "manifest.sqlite3")) as db:
        assert db.execute("SELECT status FROM runs").fetchone() == (previous,)
        assert db.execute("SELECT status, error_message FROM jobs").fetchone() == ("translating", "prior")
