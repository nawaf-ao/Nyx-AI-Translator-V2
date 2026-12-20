"""Offline playback selection, preparation and concurrency regressions."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
import subprocess
import threading
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.playback import proxy
from phase31b_gate5_support import process_volume, root as root


def inspect_media(tmp_path, monkeypatch, *streams):
    path = tmp_path / "synthetic.mkv"
    path.write_bytes(b"synthetic")
    monkeypatch.setattr(proxy, "find_executable", lambda name: name)
    result = SimpleNamespace(returncode=0, stdout=json.dumps(dict(streams=streams, format={"duration": "NaN"})))
    monkeypatch.setattr(proxy, "run_command", lambda *a, **k: result)
    return proxy.probe_media(path)


def stream(index, codec, kind="audio", **extra):
    return dict(index=index, codec_type=kind, codec_name=codec, **extra)


VIDEO = stream(2, "h264", "video", width=64, height=64, pix_fmt="yuv420p")
COVER = stream(0, "mjpeg", "video", disposition={"attached_pic": 1})


@pytest.mark.parametrize("audio", ["dts", "ac3", "flac"])
def test_selected_streams_and_audio_only_conversion(tmp_path, monkeypatch, audio):
    probe = inspect_media(tmp_path, monkeypatch, COVER, VIDEO, stream(3, "aac"),
                          stream(5, audio, disposition={"default": 1}))
    assert (probe.video_codec, probe.audio_codec) == ("h264", audio)
    prep = proxy.PlaybackPreparation(tmp_path / "x.mkv", probe, tmp_path)
    assert prep.route == "audio"
    cmd = prep._command(tmp_path / "stage")
    assert [cmd[i+1] for i, arg in enumerate(cmd) if arg == "-map"] == ["0:2", "0:5"]
    assert cmd[cmd.index("-c:v")+1] == "copy" and cmd[cmd.index("-c:a")+1] == "aac"
    assert probe.duration_seconds == 0


@pytest.mark.parametrize("extra", [{"profile": "High 10"}, {"pix_fmt": "yuv422p"}, {"pix_fmt": "yuv420p10le"}])
def test_unsupported_h264_is_converted(tmp_path, monkeypatch, extra):
    probe = inspect_media(tmp_path, monkeypatch, dict(VIDEO, **extra), stream(4, "unknown"))
    prep = proxy.PlaybackPreparation(tmp_path / "movie.mp4", probe, tmp_path)
    assert prep.route == "proxy"
    cmd = prep._command(tmp_path / "stage")
    assert "-an" in cmd and cmd.count("-map") == 1


def test_bad_metadata_and_silent_video(tmp_path, monkeypatch):
    for bad in [(COVER,), (None,), (dict(VIDEO, index=-1),), (dict(VIDEO, width="bad"),)]:
        with pytest.raises((ValueError, RuntimeError)):
            inspect_media(tmp_path, monkeypatch, *bad)
    probe = inspect_media(tmp_path, monkeypatch, VIDEO)
    assert proxy.choose_playback_route(tmp_path / "x.mp4", probe) == "direct"
    fallback = inspect_media(tmp_path, monkeypatch, VIDEO, stream(3, "aac"),
                             stream(5, "ac3", channels=0, disposition={"default": 1}))
    assert fallback.audio_index == 3
    assert proxy.choose_playback_route(tmp_path / "x.mp4", fallback) == "direct"
    later_video = inspect_media(tmp_path, monkeypatch, stream(0, "unknown", "video"), VIDEO)
    assert proxy.choose_playback_route(tmp_path / "x.mp4", later_video) == "remux"
    voice = inspect_media(tmp_path, monkeypatch, VIDEO, stream(1, "aac"), stream(4, "aac", disposition={"default": 1}))
    assert proxy.choose_playback_route(tmp_path / "x.mp4", voice) == "remux"


@pytest.mark.parametrize("codec,audio,prepared,expected", [
    ("av1", "mp3", "mp3", "ready"), ("h264", "aac", "none", "failed"),
    ("h264", "ac3", "aac", "ready"), ("h264", "ac3", "ac3", "failed"),
    ("h264", "aac", "aac", "cancelled"),
])
def test_validate_actual_output(tmp_path, monkeypatch, codec, audio, prepared, expected):
    probe = inspect_media(tmp_path, monkeypatch, dict(VIDEO, codec_name=codec), stream(3, audio))
    prep = proxy.PlaybackPreparation(tmp_path / "x.mkv", probe, tmp_path / "cache")
    proc = SimpleNamespace(stdout=(), wait=lambda: 0, poll=lambda: 0)
    monkeypatch.setattr(proxy.subprocess, "Popen", lambda *a, **k: proc)

    def inspect(path):
        if expected == "cancelled":
            prep.cancel()
        return replace(probe, audio_codec=prepared)

    monkeypatch.setattr(proxy, "probe_media", inspect)
    prep._run()
    assert prep.snapshot().state == expected
    if expected != "ready":
        assert not list(prep.cache_root.iterdir())


def test_renderer_read_does_not_block_unrelated_session(monkeypatch):
    app = create_app(session_token="test", config_loader=core.default_config)
    registry = app.state.nyx_runtime.playbacks
    entered, release = threading.Event(), threading.Event()
    lock = threading.RLock()

    def content():
        with lock:
            entered.set()
            return {"released": release.wait(3)}

    session = SimpleNamespace(document=lambda _: SimpleNamespace(content=content), public=lambda: {"ok": True})
    monkeypatch.setattr(registry, "get", lambda key: session)
    with TestClient(app, base_url="http://127.0.0.1") as client, ThreadPoolExecutor(1) as executor:
        client.get("/")
        url = "/api/playback/a/tracks/t/content"
        pending = executor.submit(client.get, url)
        try:
            assert entered.wait(3)
            assert client.get("/api/playback/other").json()["ok"]
            assert not pending.done()
        finally:
            release.set()
        assert pending.result().json()["released"]
        assert lock.acquire(timeout=1)
        lock.release()
        assert client.get(url).json()["released"]


@pytest.mark.slow
@process_volume
def test_real_audio_preparation(root):
    ffmpeg, ffprobe = map(proxy.find_executable, ("ffmpeg", "ffprobe"))
    if not ffmpeg or not ffprobe:
        pytest.skip("requires FFmpeg and ffprobe")

    def run(*args):
        return subprocess.run(args, capture_output=True, timeout=25, check=True).stdout

    clip = root / "multi.mkv"
    run(ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x64:r=10:d=1",
        "-f", "lavfi", "-i", "sine=d=1", "-map", "0:v", "-map", "1:a", "-map", "1:a",
        "-c:v", "libx264", "-c:a:0", "aac", "-c:a:1", "flac", "-disposition:a:0", "0",
        "-disposition:a:1", "default", str(clip))
    original = hashlib.sha256(clip.read_bytes()).digest()
    prep = proxy.PlaybackPreparation(clip, proxy.probe_media(clip), root / "cache")
    assert prep.route == "audio" and prep.probe.audio_index == 2
    prep.start()
    try:
        prep.join()
        assert prep.ready_path, prep.snapshot().error
        result = proxy.probe_media(prep.ready_path)
        assert result.audio_codec == "aac" and abs(result.duration_seconds - prep.probe.duration_seconds) < .15

        def packets(path):
            return run(ffprobe, "-v", "error", "-select_streams", "v:0", "-show_packets", "-show_data_hash",
                       "sha256", "-show_entries", "packet=data_hash", "-of", "csv=p=0", str(path))

        before = packets(clip)
        assert before and before == packets(prep.ready_path)
        assert run(ffmpeg, "-v", "error", "-ss", "0.5", "-i", str(prep.ready_path), "-frames:v", "1",
                   "-f", "rawvideo", "-")
    finally:
        prep.close()
    assert hashlib.sha256(clip.read_bytes()).digest() == original


@pytest.mark.parametrize("extension,streams", [
    ("mp4", [COVER, VIDEO, stream(3, "aac")]),
    ("mp4", [VIDEO, stream(3, "aac", disposition={"default": 1}), stream(4, "aac")]),
    ("webm", [dict(VIDEO, codec_name="vp9"), stream(3, "opus", disposition={"default": 1}), stream(4, "opus")]),
])
def test_direct_with_cover_or_extra_audio(tmp_path, monkeypatch, extension, streams):
    probe = inspect_media(tmp_path, monkeypatch, *streams)
    assert proxy.choose_playback_route(tmp_path / ("movie." + extension), probe) == "direct"
    assert (probe.video_index, probe.audio_index) == (2, 3)


@pytest.mark.parametrize("metadata", [{}, {"width": 0, "height": 0}])
def test_unknown_dimensions_still_open(tmp_path, monkeypatch, metadata):
    probe = inspect_media(tmp_path, monkeypatch, stream(0, "h264", "video", **metadata))
    assert (probe.width, probe.height) == (0, 0)
    assert proxy.choose_playback_route(tmp_path / "movie.mp4", probe) == "direct"


@pytest.mark.slow
@process_volume
def test_cancel_live_ffmpeg(root, monkeypatch):
    if not all(map(proxy.find_executable, ("ffmpeg", "ffprobe"))):
        pytest.skip("requires FFmpeg and ffprobe")
    clip = root / "cancel.y4m"
    original = b"YUV4MPEG2 W64 H64 F10:1 Ip A1:1 C420jpeg\n" + (b"FRAME\n" + bytes(6144)) * 30
    clip.write_bytes(original)
    prep = proxy.PlaybackPreparation(clip, proxy.probe_media(clip), root / "cache")
    command = prep._command

    def paced(partial):
        # Read at native speed so the small input cannot finish before we cancel.
        args = command(partial)
        args.insert(args.index("-i"), "-re")
        return args

    monkeypatch.setattr(prep, "_command", paced)
    prep.start()
    try:
        deadline = time.monotonic() + 10
        while prep.is_alive() and not prep.snapshot().progress and time.monotonic() < deadline:
            time.sleep(.02)
        process = prep._process
        assert prep.snapshot().progress > 0 and process and process.poll() is None, prep.snapshot()
        prep.cancel()
        process.wait(timeout=5)
        prep.join()
        assert prep.snapshot().state == "cancelled" and prep.ready_path is None
        assert not list(prep.cache_root.iterdir())
        assert clip.read_bytes() == original
    finally:
        prep.close()
