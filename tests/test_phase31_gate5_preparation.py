"""Estimate preparation owns only its working files, including during cancellation."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import platform
import shutil
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import cli, core
from nyx_ai_translator.agent.contracts import AgentAction, AgentRequest
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui import app as gui
from nyx_ai_translator.models import SubtitleTrack
from nyx_ai_translator.ocr import pipeline
from phase31_support import FIXTURES, estimate_guard, source_hash


ARABIC = "\n\n".join(f"{i}\n00:00:{i:02},000 --> 00:00:{i:02},500\nأين القطار؟" for i in range(1, 11))
MIXED = "مَرْحَبًا Café 日本語"
TEN = (FIXTURES / "ten.srt").read_text(encoding="utf-8").replace("Beacon-SRT-1 ", MIXED + " ")


@pytest.fixture
def media(tmp_path, monkeypatch):
    platform.system()
    root = tmp_path / "الموسم 日本語"
    root.mkdir()
    video = root / "Movie.mkv"
    video.write_bytes(b"synthetic media")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(core.tempfile, "tempdir", str(scratch))
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "settings")
    cfg = core.default_config()
    cfg["general"]["input_encoding"] = "windows-1256"
    cfg["ocr"].update(enabled=True, language="English", components_dir=str(tmp_path / "components"),
                      allow_download=False, install_confirmed=False, keep_intermediate=True)
    monkeypatch.setattr(core, "load_config", lambda: cfg)
    track = SubtitleTrack(3, 0, 4, "subrip", "eng")
    monkeypatch.setattr(core, "ensure_embedded_dependencies", lambda **_: None)
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _: [track])

    sample = SimpleNamespace(video=video, cfg=cfg, scratch=scratch, root=root, track_bytes=TEN.encode("utf-8-sig"))

    def select(_video, tracks, folder, _preferred):
        core.ownership.write_output(folder / "sample.srt", sample.track_bytes)
        return SimpleNamespace(selected=tracks[0], explanation=lambda: "synthetic selection")

    def extract(_video, _track, folder, *, choice=None):
        path = folder / "extracted.srt"
        core.ownership.write_output(path, sample.track_bytes)
        return path

    monkeypatch.setattr(core, "auto_select_subtitle_track", select)
    monkeypatch.setattr(core, "extract_embedded_subtitle", extract)
    yield sample
    assert video.read_bytes() == b"synthetic media"
    assert not list(scratch.glob("nyx-estimate-*"))


def test_external_override_and_inspection_remain_available(media):
    path = media.video.with_suffix(".srt")
    text = "\n\n".join(f"{i}\n00:00:{i:02},000 --> 00:00:{i:02},500\nمرحبا" for i in range(1, 11))
    path.write_bytes(text.encode("cp1256"))
    before = source_hash(path)
    with estimate_guard(), core.prepare_estimate_input(path, media.cfg) as item:
        assert item.workspace is None and item.path == path and item.origin == "external"
        assert item.input_encoding == "windows-1256"
        result = core.estimate_file(item.path, input_encoding=item.input_encoding)
        assert result["units"] == 10 and result["input_encoding"]["encoding"] == "cp1256"
        assert "preview" not in result["input_encoding"]
        assert "مرحبا" in core.read_subtitle_text(path, override=item.input_encoding).public()["preview"]
    assert source_hash(path) == before


def test_embedded_cp1256_without_override(media):
    media.cfg["general"]["input_encoding"] = "auto"
    media.track_bytes = ARABIC.encode("cp1256")
    with estimate_guard(), core.prepare_estimate_input(media.video, media.cfg) as item:
        result = core.estimate_file(item.path, input_encoding=item.input_encoding)
        assert result["units"] == 10 and result["input_encoding"]["encoding"] == "cp1256"
        assert core.read_subtitle_text(item.path, override=item.input_encoding).text == ARABIC
    assert not item.workspace.exists()


@pytest.mark.parametrize("choice", ["auto", "0"])
@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-8"])
def test_embedded_utf8_and_selection_samples_are_scoped(media, choice, encoding):
    media.track_bytes = TEN.encode(encoding)
    with estimate_guard(), core.prepare_estimate_input(media.video, media.cfg, track_choice=choice) as item:
        assert item.origin == "embedded" and item.path.parent == item.workspace
        assert (item.workspace / "sample.srt").exists() is (choice == "auto")
        assert core.read_subtitle_text(item.path, override=item.input_encoding).text == TEN
        assert core.estimate_file(item.path, input_encoding=item.input_encoding)["units"] == 10
    assert not item.workspace.exists()


@pytest.mark.parametrize("failure", ["missing", "bad-index", "unknown", "selection", "extract", "parse"])
def test_preparation_failures_remove_only_owned_files(media, monkeypatch, failure):
    sentinel = media.root / "sample.srt"
    sentinel.write_bytes(b"earlier file")
    if failure == "missing":
        monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _: [])
    if failure == "unknown":
        monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _: [SimpleNamespace(kind="unknown", codec="bad")])

    def broken(_source, _tracks, folder, *_args):
        path = folder / "partial.srt"
        core.ownership.write_output(path, b"invalid")
        if failure == "parse":
            return path
        raise OSError("simulated extraction error")

    if failure == "selection":
        monkeypatch.setattr(core, "auto_select_subtitle_track", broken)
    if failure in {"extract", "parse"}:
        monkeypatch.setattr(core, "extract_embedded_subtitle", broken)
    with estimate_guard(), pytest.raises((OSError, ValueError, RuntimeError)):
        with core.prepare_estimate_input(media.video, media.cfg, track_choice="5" if failure == "bad-index" else "auto") as item:
            core.estimate_file(item.path, input_encoding=item.input_encoding)
    assert sentinel.read_bytes() == b"earlier file"


def test_cleanup_retries_a_transient_lock(media, monkeypatch):
    attempts = []

    original = core._collect_workspace

    def remove(work):
        attempts.append(work.plan.root)
        if len(attempts) == 1:
            raise PermissionError("sharing violation")
        return original(work)

    monkeypatch.setattr(core, "_collect_workspace", remove)
    with estimate_guard(), core.prepare_estimate_input(media.video, media.cfg) as item:
        assert core.estimate_file(item.path, input_encoding=item.input_encoding)["units"] == 10
    assert attempts == [item.workspace, item.workspace] and not item.workspace.exists()


@pytest.mark.parametrize("failed", [False, True])
def test_persistent_lock_preserves_result_or_original_error(media, monkeypatch, failed):
    locked = Mock(side_effect=PermissionError("private lock detail"))
    events = Mock()
    monkeypatch.setattr(core, "_collect_workspace", locked)
    monkeypatch.setattr(core, "record_event", events)

    def estimate():
        with core.prepare_estimate_input(media.video, media.cfg) as item:
            if failed:
                raise ValueError("original parse failure")
            return core.estimate_file(item.path, input_encoding=item.input_encoding)

    with estimate_guard():
        if failed:
            with pytest.raises(ValueError, match="original parse failure"):
                estimate()
        else:
            assert estimate()["units"] == 10
    assert locked.call_count == 3
    events.assert_called_once()
    assert events.call_args.args[1] == "estimate.cleanup.failed"
    assert "private lock detail" not in str(events.call_args) and "nyx-estimate-" not in str(events.call_args)
    workspace = locked.call_args.args[0].plan.root
    assert workspace.parent == media.scratch
    shutil.rmtree(workspace)


def test_retry_does_not_remove_replaced_workspace(media, monkeypatch):
    moved = media.scratch / "moved"

    def replace(work):
        folder = work.plan.root
        folder.rename(moved)
        folder.mkdir()
        (folder / "other.txt").write_bytes(b"unrelated")
        raise PermissionError("sharing violation")

    remove = Mock(side_effect=replace)
    monkeypatch.setattr(core, "_collect_workspace", remove)
    with estimate_guard(), core.prepare_estimate_input(media.video, media.cfg) as item:
        assert item.path.exists()
    remove.assert_called_once()
    assert (item.workspace / "other.txt").read_bytes() == b"unrelated"
    shutil.rmtree(item.workspace)


def test_simultaneous_preparations_have_distinct_lifetimes(media):
    both = threading.Barrier(2, timeout=5)
    finished = threading.Event()

    def consume(first):
        with core.prepare_estimate_input(media.video, media.cfg) as item:
            both.wait()
            if not first:
                assert finished.wait(5)
            assert core.read_subtitle_text(item.path, override=item.input_encoding).text == TEN
        if first:
            finished.set()
        return item.workspace

    with estimate_guard(), ThreadPoolExecutor(max_workers=2) as pool:
        paths = list(pool.map(consume, [True, False]))
    assert len(set(paths)) == 2 and not any(path.exists() for path in paths)


@pytest.mark.parametrize("legacy", [False, True])
def test_cli_agent_and_gui_consume_embedded_text_before_cleanup(media, monkeypatch, capsys, legacy):
    expected, marker = (ARABIC, "أين القطار") if legacy else (TEN, MIXED)
    if legacy:
        media.track_bytes = ARABIC.encode("cp1256")
        media.cfg["general"]["input_encoding"] = "auto"
    reads = []
    original = core.read_subtitle_text

    def read(path, **kwargs):
        decision = original(path, **kwargs)
        assert decision.text == expected
        reads.append(path)
        return decision

    monkeypatch.setattr(core, "read_subtitle_text", read)
    monkeypatch.setattr(gui, "read_subtitle_text", read)
    payload = {"input_path": str(media.video)}
    args = ["--video", str(media.video), "--estimate-only"]
    if not legacy:
        payload["input_encoding"] = "windows-1256"
        args.extend(["--input-encoding", "windows-1256"])
    with estimate_guard():
        assert cli.main(args) == 0
        out = capsys.readouterr()
        assert "nyx-estimate-" not in out.out + out.err and marker not in out.out
        service = AgentService(config_loader=lambda: media.cfg, allowed_roots=[media.root])
        response, code = service.execute(AgentRequest(AgentAction.ESTIMATE, payload))
        assert code == 0 and response.result["units"] == 10
        assert response.result["prepared_input_path"] == ""
        assert response.result["prepared_input_temporary"] is True
        assert "nyx-estimate-" not in response.json_text()
        app = gui.create_app(config_loader=lambda: media.cfg, job_db_path=media.root / "jobs.db")
        with TestClient(app, base_url="http://127.0.0.1") as client:
            client.get("/")
            result = client.post("/api/estimate", json=dict(payload, prepare_embedded=True))
            assert result.status_code == 200 and result.json()["cues"] == 10
            assert marker not in result.text
    assert len(reads) == 3 and all(not path.exists() for path in reads)
    assert not list(media.root.glob("*.json"))


def test_cancelled_gui_task_leaves_parser_in_charge_of_cleanup(media, monkeypatch):
    started, release, consumed = threading.Event(), threading.Event(), threading.Event()
    observed = []
    original = core.read_subtitle_text

    def blocked(path, **kwargs):
        observed.append(path)
        started.set()
        assert release.wait(5)
        result = original(path, **kwargs)
        assert result.text == TEN
        consumed.set()
        return result

    monkeypatch.setattr(core, "read_subtitle_text", blocked)
    app = gui.create_app(config_loader=lambda: media.cfg, job_db_path=media.root / "jobs.db")
    endpoint = next(route.endpoint for route in app.routes if route.path == "/api/estimate")
    request = SimpleNamespace(json=AsyncMock(return_value=dict(input_path=str(media.video), prepare_embedded=True)))

    async def cancel():
        task = asyncio.create_task(endpoint(request))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert observed[0].exists()
        finally:
            release.set()

    with estimate_guard() as guard:
        guard.manage_jobs(app.state.nyx_runtime.jobs)
        asyncio.run(cancel())  # joins the executor after cancelling the HTTP task
    assert consumed.is_set() and not observed[0].parent.exists()


def test_estimate_cost_passes_original_video_to_translation(media, monkeypatch):
    def translate(path, *args, **kw):
        assert path == media.video and path.is_file()
        assert not list(media.scratch.iterdir())
        return media.root / "synthetic.ar.srt"

    injected = Mock(side_effect=translate)
    with estimate_guard(), monkeypatch.context() as patch:
        patch.setattr(core, "translate_input_file", injected)
        assert cli.main(["--video", str(media.video), "--estimate-cost", "--track", "auto", "--to", "ar"]) == 0
        injected.assert_called_once()


@pytest.mark.parametrize("embedded", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
def test_estimate_cache_miss_hit_then_translation_reuses_recognition(media, monkeypatch, embedded, legacy):
    source = media.video if embedded else media.video.with_suffix(".sup")
    if embedded:
        track = SubtitleTrack(3, 0, 4, "hdmv_pgs_subtitle", "eng")
        monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _: [track])

        def extract(_video, _track, folder):
            path = folder / "track.sup"
            core.ownership.write_output(path, b"PG")
            return path

        monkeypatch.setattr(core, "extract_embedded_subtitle", extract)
    else:
        source.write_bytes(b"PG")
    before = source_hash(source)
    sentinel = media.root / "Movie.ocr.en.srt"
    sentinel.write_bytes(b"corrected by user")
    root = Path(media.cfg["ocr"]["components_dir"])
    root.mkdir()
    unrelated = root / "other.cache"
    unrelated.write_bytes(b"keep")
    runtime = SimpleNamespace(version="5.5")
    model = SimpleNamespace(sha256="synthetic", spec=SimpleNamespace(name="eng"), path=root / "eng.traineddata")
    monkeypatch.setattr(pipeline, "ensure_tesseract_runtime", lambda *a, **kw: runtime)
    monkeypatch.setattr(pipeline, "resolve_language_model", lambda *a, **kw: model)
    monkeypatch.setattr(pipeline, "ocr_timeline", lambda *_: ([], None))
    box = SimpleNamespace(x=2, y=3, width=4, height=5)
    recognized = Mock(return_value=[
        SimpleNamespace(index=i, start_ms=i*1000, end_ms=i*1000+500, text=MIXED, confidence=95,
                        position=box, forced=False, variant="original", warnings=[])
        for i in range(1, 11)
    ])
    monkeypatch.setattr(pipeline, "recognize_rendered_cues", recognized)
    messages = []
    with estimate_guard():
        for first in (True, False):
            with core.prepare_estimate_input(source, media.cfg, progress=messages.append) as item:
                assert item.origin == "ocr" and item.path.parent == item.workspace
                assert item.input_encoding == "utf-8-sig"
                assert MIXED in core.read_subtitle_text(item.path, override=item.input_encoding).text
                assert core.estimate_file(item.path, input_encoding=item.input_encoding)["units"] == 10
            assert not item.workspace.exists() and sentinel.read_bytes() == b"corrected by user"
            recognized.assert_called_once()
            metadata, = root.rglob("*.json")
            assert metadata.is_relative_to(root / ".nyx-ocr-v1" / "cache")
            payload = json.loads(metadata.read_text(encoding="utf-8"))
            assert payload["cues"][0]["text"] == MIXED and metadata.with_suffix(".srt").exists()
            assert "nyx-estimate-" not in str(messages)
            if first:
                assert "nyx-estimate-" not in str(payload)
                assert "source_path" not in payload and "artifacts" not in payload
                assert all("image_path" not in cue for cue in payload["cues"])
                if legacy:
                    payload.update(source_path=str(item.path), artifacts={"source_srt": str(item.path)})
                    metadata.write_text(json.dumps(payload), encoding="utf-8")
    # Cache restoration must preserve the corrected file in this very directory.
    translated = source
    trace = {}
    local = core.translate_video_file if embedded else core.translate_external_image_subtitle
    with estimate_guard(), monkeypatch.context() as patch:
        def translate(working, *args, **kwargs):
            assert working.is_relative_to(media.scratch) and working.name == sentinel.name
            assert MIXED in working.read_text(encoding="utf-8")
            return translated.with_suffix(".ar.srt")

        fake = Mock(side_effect=translate)
        patch.setattr(core, "translate_subtitle_file", fake)
        options = {"track_choice": "0"} if embedded else {}
        local(translated, "en", "ar", "openrouter", media.cfg, trace=trace, **options)
        assert trace["ocr"]["cache_hit"] is True
        restored = fake.call_args.args[0]
        assert not restored.exists()
        retained = media.root / "Movie.ocr.en.2.srt"
        assert trace["ocr"]["artifacts"]["source_srt"] == str(retained)
        assert MIXED in retained.read_text(encoding="utf-8")
    recognized.assert_called_once()
    assert source_hash(source) == before and unrelated.read_bytes() == b"keep"
    assert sentinel.read_bytes() == b"corrected by user"


def test_recognition_failure_cleans_private_output(media, monkeypatch):
    source = media.video.with_suffix(".sup")
    source.write_bytes(b"PG")
    sentinel = media.root / "Movie.ocr.en.srt"
    sentinel.write_bytes(b"user")

    def fail(_source, output_base, *_args, **_kwargs):
        assert output_base.parent != source.parent
        core.ownership.write_output(output_base.with_suffix(".ocr.en.srt"), b"incomplete")
        raise RuntimeError("failed recognition")

    monkeypatch.setattr(pipeline, "run_native_pgs_ocr", fail)
    with estimate_guard(), pytest.raises(RuntimeError, match="failed recognition"):
        with core.prepare_estimate_input(source, media.cfg):
            pytest.fail("unexpected OCR success")
    assert sentinel.read_bytes() == b"user"


@pytest.mark.parametrize("encoding", ["utf-8", "cp1256"])
def test_embedded_translation_ignores_external_encoding(media, monkeypatch, encoding):
    media.cfg["general"].update(input_encoding="cp1252", default_quality="fast")
    media.track_bytes = ARABIC.encode(encoding)
    sent = []

    def reply(units, *args, **kwargs):
        sent.extend(u.text for u in units)
        return {u.id: "Où est le train ?" for u in units}

    monkeypatch.setattr(core, "translate_units", reply)
    core.translate_video_file(media.video, "ar", "fr", "free", media.cfg, track_choice="0")
    assert sent and set(sent) == {"أين القطار؟"}
    assert media.cfg["general"]["input_encoding"] == "cp1252"


def test_uncertain_track_requires_current_choice(media, monkeypatch):
    from nyx_ai_translator.subtitle_encoding import SubtitleEncodingUncertain, with_choice

    source = "1\n00:00:01,000 --> 00:00:02,000\nPrice: €\n"
    media.track_bytes = source.encode("cp1252")
    with pytest.raises(SubtitleEncodingUncertain):
        core.translate_video_file(media.video, "en", "fr", "free", media.cfg)
    cfg = with_choice(media.cfg, "cp1252")
    with core.prepare_estimate_input(media.video, cfg) as item:
        assert core.estimate_file(item.path, input_encoding=item.input_encoding)["input_encoding"]["encoding"] == "cp1252"
    sent = []

    def translate(units, *a, **kw):
        sent.extend(u.text for u in units)
        return {"1": "Prix : €"}

    monkeypatch.setattr(core, "translate_units", translate)
    core.translate_video_file(media.video, "en", "fr", "free", cfg)
    assert sent == ["Price: €"]
    assert media.cfg["general"]["input_encoding"] == "windows-1256"
