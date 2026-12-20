"""Producer evidence, private extraction and explicit interrupted-operation cleanup."""
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from nyx_ai_translator import core, data_lifecycle
from nyx_ai_translator.media import extract
from nyx_ai_translator.pipeline import best_review
from nyx_ai_translator.storage import abandoned, leases, ownership, removal
from phase31_support import FIXTURES
from phase31b_support import isolated_worker
from test_phase31b_gate0_guards import derived as derived, row, translated


@pytest.fixture(autouse=True)
def isolated_records(tmp_path, monkeypatch):
    # This suite interrupts producers and enumerates the entire local record store.
    # Never list or collect another test's registered workspaces.
    for name in ("LOCALAPPDATA", "APPDATA", "XDG_CONFIG_HOME"):
        root = tmp_path / name
        root.mkdir()
        monkeypatch.setenv(name, str(root))


@pytest.mark.parametrize("kind", ["playback", "preparation", "ocr-stage"])
def test_live_then_interrupted_worker(tmp_path, kind):
    script = """
from pathlib import Path
from nyx_ai_translator.storage import abandoned, ownership
root = Path.cwd()
kind = KIND
def wait(path):
    print(path.name, flush=True)
    sys.stdin.readline()
if kind == "ocr-stage":
    with abandoned.ocr_stage(root, b"generated") as stage:
        wait(stage.path)
else:
    work = ownership.Workspace(root / "work", kind, "operation")
    with work.producing(root / "work" / "part") as initial:
        (root / "work" / "part").write_bytes(b"partial")
        wait(root / "work")
""".replace("KIND", repr(kind))
    category = "abandoned-workspaces"
    protected = [tmp_path / name for name in ("nyx-old", "episode.recovery", "episode.ocr.en.srt",
                                                "state.translate_state.json", ".nyx-ocr-unowned.srt.tmp")]
    for path in protected:
        path.write_bytes(b"protected")
    with isolated_worker(tmp_path, script) as process:
        name = process.stdout.readline().strip()
        assert name
        target = tmp_path / name
        assert target.exists() and not abandoned.available()
        if kind != "ocr-stage":
            record, = leases.state_directory().glob("*.resource")
            assert removal.collect(record.stem, target, kind, "operation").status == "busy"
        process.kill()
        process.wait(timeout=15)
    entry = row(tmp_path, category)
    assert target.exists() and entry["workspace_count"] == 1

    def clean(revision, confirm):
        return data_lifecycle.cleanup(category, confirmed=confirm, revision=revision,
                                      config_root=tmp_path, components_root=tmp_path / "components")

    with pytest.raises(ValueError):
        clean(entry["revision"], False)
    with pytest.raises(ValueError):
        clean("stale", True)
    assert target.exists()
    assert clean(entry["revision"], True)["status"] == "ok"
    assert not target.exists() and not abandoned.available()
    assert all(p.read_bytes() == b"protected" for p in protected)


@pytest.mark.skipif(os.name != "nt", reason="Windows profile migration")
def test_local_record_and_legacy_rendezvous(tmp_path, monkeypatch):
    root = tmp_path / "root"
    work = ownership.Workspace(root, "preparation", "run")
    old = leases.state_directory(legacy=True)
    local = leases.state_directory()
    assert local.is_relative_to(Path(os.environ["LOCALAPPDATA"]).resolve())
    assert old != local and not list(old.glob("*.resource"))
    key = hashlib.sha256(os.fsencode(os.path.normcase(str(root.resolve())))).hexdigest()
    bridge = leases.Lease(old / (key + ".lock"), exclusive=False, create=True)
    try:
        with pytest.raises(leases.Busy), leases.lease(root, exclusive=True):
            pytest.fail("legacy user was ignored")
    finally:
        bridge.close()
    with leases.lease(root):
        monkeypatch.setenv("APPDATA", str(tmp_path / "changed"))
        with pytest.raises(leases.Busy), leases.lease(root, exclusive=True):
            pytest.fail("local user was ignored")
        assert leases.state_directory() == local and not abandoned.available()
    work.close()
    assert abandoned.collect(abandoned.available()[0]).status == "ok"


def test_producer_substitution_and_replaced_root_are_never_collected(tmp_path):
    root = tmp_path / "work"
    work = ownership.Workspace(root, "playback", "task")
    path = root / "output"
    with pytest.raises(ValueError, match="changed"), work.producing(path):
        path.rename(root / "away")
        path.write_bytes(b"other")
    work.close()
    assert path not in work.plan.entries and not abandoned.available()
    assert removal.collect(work.id, root, "playback", "task").status == "blocked"
    assert path.read_bytes() == b"other"
    work = ownership.Workspace(tmp_path / "old", "preparation", "run")
    work.close()
    item, = abandoned.available()
    item.root.rename(tmp_path / "previous")
    item.root.mkdir()
    assert abandoned.collect(item).status == "blocked" and item.root.exists()


@pytest.mark.parametrize("codec", ["dvd_subtitle", "subrip"])
@pytest.mark.parametrize("interrupt", [False, True])
def test_partial_extraction_and_companion_registered_before_validation(tmp_path, codec, interrupt):
    video = tmp_path / "episode.mkv"
    video.write_bytes(b"media")
    made = []

    def command(args, **kwargs):
        path = Path(args[-1])
        assert path.is_file()
        made.append(path)
        path.write_bytes(b"")
        if codec == "dvd_subtitle":
            companion = path.with_suffix(".sub")
            assert companion.exists()
            companion.write_bytes(b"partial")
        if interrupt:
            raise InterruptedError("cancelled")
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    with pytest.raises((OSError, ValueError, RuntimeError)), core._private_workspace("translation") as root:
        extract.extract_embedded_subtitle(video, core.SubtitleTrack(0, 0, None, codec, "eng"), root,
                                         find_executable_func=lambda _: "double", run_command_func=command)
    assert made and not root.exists()


@pytest.mark.parametrize("kind", ["sup", "pgs"])
@pytest.mark.parametrize("retain", [True, False])
def test_ocr_visibility_sentinel_and_failure(tmp_path, derived, kind, retain):
    derived.cfg["general"]["input_encoding"] = "cp1256"
    derived.cfg["ocr"]["keep_intermediate"] = retain
    occupied = [tmp_path / f"episode.ocr.en{i}.srt" for i in ("", ".2", ".3")]
    for path in occupied:
        path.write_bytes(b"corrected")
    retained = tmp_path / "episode.ocr.en.4.srt"

    def cancel(*args, **kwargs):
        raise InterruptedError("cancelled")

    with pytest.raises(InterruptedError):
        derived.run(kind, cancel)
    assert retained.exists() is retain
    trace = {}
    assert derived.run(kind, translated, trace=trace).is_file()
    artifacts = trace["ocr"]["artifacts"]
    assert all(Path(value).is_file() for value in artifacts.values())
    assert "scratch" not in json.dumps(trace["ocr"])
    assert "extracted_path" not in trace
    assert artifacts.get("source_srt") == (str(retained) if retain else None)
    assert all(path.read_bytes() == b"corrected" for path in occupied)
    assert derived.recognized == [1]


def test_review_source_reopens_after_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(best_review, "review_ledger_dir", lambda: tmp_path / "ledger")
    data = (FIXTURES / "ten.srt").read_bytes()
    with core._private_workspace("translation") as root:
        source = root / "ten.srt"
        ownership.write_output(source, data)
        first = best_review.keep_review_source(source)
        first.write_bytes(b"edited")
        second = best_review.keep_review_source(source)
        assert best_review.keep_review_source(source) == second
    assert not root.exists() and first.read_bytes() == b"edited"
    assert len(core.parse_subtitle_text(second.read_text(encoding="utf-8-sig"), ".srt").units) == 10


def test_durable_artifacts_in_gui_agent_mcp_and_manifest(tmp_path, derived):
    import asyncio
    import sqlite3
    from nyx_ai_translator.agent.contracts import AgentAction, AgentRequest
    from nyx_ai_translator.agent.jobs import AgentJobManager
    from nyx_ai_translator.agent.mcp_server import build_server
    from nyx_ai_translator.agent.service import AgentService
    from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
    from nyx_ai_translator.gui.jobs import GuiJobService
    from phase31_support import estimate_guard

    source = tmp_path / "episode.sup"
    source.write_bytes(b"PG")
    database = tmp_path / "gui.db"
    review = tmp_path / "review.srt"
    retained = tmp_path / "episode.ocr.en.srt"
    output = tmp_path / "episode.ar.srt"
    for path in (review, retained, output):
        path.write_bytes(derived.content)

    def translate(*args, trace, **kwargs):
        trace.update(ocr={"artifacts": {"source_srt": str(retained), "cache_metadata": str(tmp_path / "gone")}},
                     best_review={"review_source": str(review)})
        return output

    def config():
        return derived.cfg

    def manager():
        return AgentJobManager(db_path=database, config_loader=config, worker_launcher=lambda *_: None)

    def service():
        return AgentService(config_loader=config, allowed_roots=[tmp_path], job_manager_factory=manager)

    folder = core.translate_folder
    with estimate_guard() as guard, pytest.MonkeyPatch.context() as patch:
        jobs = guard.manage_jobs(GuiJobService(config, db_path=database, translator=translate))
        spec = GuiJobSpec(input_path=str(source), provider="free", quality="fast")
        job = jobs.run_pending(jobs.submit(spec, enqueue=False).id)
        assert job.state in (JobState.COMPLETED, JobState.COMPLETED_WITH_WARNINGS), job.error
        assert job.artifacts["source-srt"] == retained and job.artifacts["review-source"] == review
        assert "cache-metadata" not in job.artifacts
        payload = {"job_id": job.id}
        result, code = service().execute(AgentRequest(AgentAction.ARTIFACTS, payload))
        assert code == 0 and {retained, review} <= {Path(a.path) for a in result.artifacts}

        async def artifacts():
            return await build_server(service).call_tool("nyx_list_artifacts", payload)

        listed = str(asyncio.run(artifacts()))
        assert review.name in listed and retained.name in listed and "cache-metadata" not in listed
        patch.setattr(core, "translate_input_file", translate)
        run = tmp_path / "run"
        results = folder(tmp_path, "en", "ar", "free", derived.cfg, include_paths=[source],
                         run_dir=run, skip_existing=False, overwrite_policy="overwrite")
        assert results[0].status.startswith("completed")
        with sqlite3.connect(run / "manifest.sqlite3") as db:
            saved = dict(db.execute("select kind,path from artifacts"))
        assert saved["ocr-source-srt"] == str(retained) and saved["review-source"] == str(review)
        assert "ocr-cache-metadata" not in saved
