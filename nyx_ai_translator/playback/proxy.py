"""Media probing and cancellable local playback preparation."""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import threading
import secrets
from contextlib import contextmanager
from collections.abc import Iterator
from nyx_ai_translator.storage.ownership import Workspace
from nyx_ai_translator.storage.publication import Stage
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nyx_ai_translator.media.tools import MissingFFprobe, find_executable, run_command
from nyx_ai_translator.playback.contracts import PreparationSnapshot


@dataclass(frozen=True)
class MediaProbe:
    format_name: str
    duration_seconds: float
    size_bytes: int
    video_codec: str
    audio_codec: str
    width: int
    height: int
    video_index: int = 0
    audio_index: int | None = 1
    profile: str = ""
    pixel_format: str = ""
    requires_mapping: bool = False

    def public(self) -> dict[str, Any]:
        return {
            "format": self.format_name,
            "duration_seconds": round(self.duration_seconds, 3),
            "size_bytes": self.size_bytes,
            "video_codec": self.video_codec,
            "audio_codec": self.audio_codec,
            "width": self.width,
            "height": self.height,
        }


def probe_media(path: Path) -> MediaProbe:
    path = path.expanduser().resolve()
    ffprobe = find_executable("ffprobe")
    if not ffprobe:
        raise MissingFFprobe("ffprobe is required for playback review")
    completed = run_command([
        ffprobe, "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ], timeout=120)
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or "ffprobe could not inspect the media")
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("ffprobe returned invalid media metadata") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("streams"), list):
        raise ValueError("Invalid media streams")
    videos, audios = [], []
    first_video_index = None
    seen: set[int] = set()
    for stream in payload["streams"]:
        if not isinstance(stream, dict):
            raise ValueError("Invalid media stream")
        if stream.get("codec_type") not in ("video", "audio"):
            continue
        index = stream.get("index")
        disposition = stream.get("disposition", {})
        if type(index) is not int or index < 0 or index in seen or not isinstance(disposition, dict):
            raise ValueError("Invalid media stream metadata")
        seen.add(index)
        if stream["codec_type"] == "video":
            if disposition.get("attached_pic") in (1, "1"):
                continue
            if first_video_index is None:
                first_video_index = index
        codec = stream.get("codec_name")
        if not isinstance(codec, str) or codec.casefold() in {"", "none", "unknown"}:
            continue
        if stream["codec_type"] == "audio":
            if stream.get("channels", 1) and stream.get("sample_rate", "1") not in ("0", 0):
                audios.append(stream)
        else:
            videos.append(stream)
    if not videos:
        raise ValueError("playback review requires a video stream")
    video = videos[0]
    audio = next((s for s in audios if s.get("disposition", {}).get("default") in (1, "1")),
                 audios[0] if audios else {})
    format_data = payload.get("format", {})
    if not isinstance(format_data, dict) or any(
        value is not None and (type(value) is not int or value < 0)
        for value in (video.get("width"), video.get("height"))
    ):
        raise ValueError("Invalid media dimensions or format")
    try:
        duration = float(format_data.get("duration") or video.get("duration") or 0.0)
    except (OverflowError, TypeError, ValueError):
        duration = 0.0
    return MediaProbe(
        format_name=str(format_data.get("format_name") or path.suffix.lstrip(".")),
        duration_seconds=max(0.0, duration) if math.isfinite(duration) else 0.0,
        video_index=video["index"], audio_index=audio.get("index"),
        profile=str(video.get("profile") or "").casefold(),
        pixel_format=str(video.get("pix_fmt") or "").casefold(),
        requires_mapping=video["index"] != first_video_index or (bool(audios) and audio is not audios[0]),
        size_bytes=path.stat().st_size,
        video_codec=str(video.get("codec_name") or "unknown").casefold(),
        audio_codec=str(audio.get("codec_name") or "none").casefold(),
        width=int(video.get("width") or 0),
        height=int(video.get("height") or 0),
    )


def choose_playback_route(path: Path, probe: MediaProbe) -> str:
    suffix = path.suffix.casefold()
    if (not probe.requires_mapping and suffix == ".webm" and probe.video_codec in {"vp8", "vp9", "av1"}
            and probe.audio_codec in {"opus", "vorbis", "none"}):
        return "direct"
    if probe.video_codec in {"h264", "av1"}:
        if probe.video_codec == "h264" and (
            probe.pixel_format not in {"", "yuv420p", "yuvj420p"}
            or any(tag in probe.profile.casefold() for tag in ("10", "4:2:2", "4:4:4"))
        ):
            return "proxy"
        if probe.audio_codec not in {"aac", "mp3", "none"}:
            return "audio"
        if not probe.requires_mapping and suffix in {".mp4", ".m4v", ".mov"}:
            return "direct"
        return "remux"
    return "proxy"


def media_fingerprint(path: Path) -> str:
    stat = path.stat()
    identity = f"{path.resolve()}\0{stat.st_size}\0{stat.st_mtime_ns}"
    return hashlib.sha256(identity.encode("utf-8", errors="surrogatepass")).hexdigest()[:24]


class PlaybackPreparation:
    """Prepare a seekable local playback file without blocking the GUI."""

    def __init__(self, media: Path, probe: MediaProbe, cache_root: Path, workspace: Workspace | None = None) -> None:
        self._workspace = workspace
        self.media = media.expanduser().resolve()
        self.probe = probe
        self.route = choose_playback_route(self.media, probe)
        self.cache_root = cache_root.expanduser().resolve()
        self.cache_root.mkdir(parents=True, exist_ok=True)
        self.output_path = (
            self.media if self.route == "direct"
            else self.cache_root / f"{secrets.token_hex(16)}.{self.route}.mp4"
        )
        self._state = "ready" if self.route == "direct" else "pending"
        self._progress = 1.0 if self.route == "direct" else 0.0
        self._message = "Direct browser playback is ready." if self.route == "direct" else "Playback preparation is required."
        self._error = ""
        self._process: subprocess.Popen[str] | None = None
        self._thread: threading.Thread | None = None
        self._closed = False
        self._cancel = threading.Event()
        self._lock = threading.RLock()

    @property
    def ready_path(self) -> Path | None:
        with self._lock:
            return self.output_path if self._state == "ready" and self.output_path.is_file() else None

    def snapshot(self) -> PreparationSnapshot:
        with self._lock:
            estimate = None if self.route == "direct" else max(8 * 1024 * 1024, self.probe.size_bytes)
            return PreparationSnapshot(
                route=self.route,
                state=self._state,
                progress=self._progress,
                message=self._message,
                ready=self._state == "ready",
                cancellable=self._state == "running",
                estimated_bytes=estimate,
                error=self._error,
            )

    def start(self) -> PreparationSnapshot:
        with self._lock:
            if self._closed:
                raise ValueError("playback review closed")
            if self._state in {"ready", "running"}:
                return self.snapshot()
            self._cancel.clear()
            self._state = "running"
            self._message = (
                "Losslessly remuxing media..."
                if self.route == "remux"
                else "Creating a local review proxy..."
            )
            self._thread = threading.Thread(target=self._run, name="nyx-playback-preparation", daemon=True)
            self._thread.start()
            return self.snapshot()

    def _command(self, partial: Path) -> list[str]:
        ffmpeg = find_executable("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("ffmpeg is required for playback preparation")
        command = [
            ffmpeg, "-y", "-v", "error", "-i", str(self.media),
            "-map", f"0:{self.probe.video_index}", "-sn",
        ]
        if self.probe.audio_codec == "none":
            command.append("-an")
        else:
            command.extend(["-map", f"0:{self.probe.audio_index}"])
        if self.route == "remux":
            command.extend(["-c", "copy"])
        elif self.route == "audio":
            command.extend(["-c:v", "copy", "-c:a", "aac", "-b:a", "160k"])
        else:
            command.extend([
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
                "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
            ])
        command.extend([
            "-movflags", "+faststart", "-progress", "pipe:1", "-nostats",
            "-f", "mp4", str(partial),
        ])
        return command

    @contextmanager
    def _reserve(self, path: Path) -> Iterator[os.stat_result]:
        if self._workspace:
            with self._workspace.producing(path) as initial:
                yield initial
            return
        with path.open("xb") as stream:
            initial = os.fstat(stream.fileno())
        try:
            yield initial
        except BaseException:
            Stage(path, initial, path.parent.stat()).retire()
            raise

    def _run(self) -> None:
        partial = self.cache_root / f"{secrets.token_hex(16)}.{self.route}.mp4"
        try:
            with self._reserve(partial) as initial:
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                process = subprocess.Popen(  # noqa: S603
                    self._command(partial), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace", creationflags=flags,
                )
                with self._lock:
                    self._process = process
                    if self._cancel.is_set() and process.poll() is None:
                        process.terminate()
                assert process.stdout is not None
                diagnostic_tail: deque[str] = deque(maxlen=30)
                try:
                    for raw in process.stdout:
                        if self._cancel.is_set():
                            process.terminate()
                            break
                        key, _, value = raw.strip().partition("=")
                        if key in {"out_time_ms", "out_time_us"} and self.probe.duration_seconds > 0:
                            try:
                                seconds = int(value) / 1_000_000
                            except ValueError:
                                continue
                            with self._lock:
                                self._progress = min(0.99, seconds / self.probe.duration_seconds)
                        elif raw.strip():
                            diagnostic_tail.append(raw.strip())
                finally:
                    # A failed output reader must not release a live producer's lease.
                    if hasattr(process.stdout, "close"):
                        process.stdout.close()
                    return_code = process.wait()
                if self._cancel.is_set():
                    raise InterruptedError("playback preparation was cancelled")
                if return_code != 0:
                    detail = "\n".join(diagnostic_tail).strip()
                    raise RuntimeError((detail or f"ffmpeg exited {return_code}")[-1200:])
                prepared = probe_media(partial)
                expected_video = "h264" if self.route == "proxy" else self.probe.video_codec
                expected_audio = self.probe.audio_codec
                if self.route != "remux" and expected_audio != "none":
                    expected_audio = "aac"
                if (prepared.video_codec != expected_video or prepared.audio_codec != expected_audio
                        or choose_playback_route(partial, prepared) != "direct"):
                    raise RuntimeError("Prepared media did not match the selected playback streams")
                identity = partial.lstat()
                if not os.path.samestat(initial, identity):
                    raise ValueError("Playback proxy changed")
            with self._lock:
                # A cancel can arrive during ffprobe or workspace registration.
                if self._cancel.is_set() or self._closed:
                    if not self._workspace:
                        Stage(partial, identity, partial.parent.stat()).retire()
                    raise InterruptedError("playback preparation was cancelled")
                self.output_path = partial
                self._state, self._progress = "ready", 1.0
                self._message = "Playback media is ready."
                self._error = ""
        except InterruptedError:
            with self._lock:
                self._state, self._progress = "cancelled", 0.0
                self._message = "Playback preparation was cancelled."
                self._error = ""
        except (OSError, RuntimeError, ValueError) as exc:
            with self._lock:
                self._state, self._progress = "failed", 0.0
                self._message = "Playback preparation failed."
                error = str(exc)
                for sensitive in sorted(
                    {self.media, self.media.parent, self.cache_root, self.output_path, partial},
                    key=lambda item: len(str(item)),
                    reverse=True,
                ):
                    error = error.replace(str(sensitive), "<local-path>")
                self._error = error[:1200]
        finally:
            with self._lock:
                self._process = None

    def cancel(self) -> PreparationSnapshot:
        with self._lock:
            self._cancel.set()
            if self._process is not None and self._process.poll() is None:
                self._process.terminate()
        return self.snapshot()

    def close(self) -> None:
        with self._lock:
            self._closed = True
        self.cancel()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=3)

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def join(self) -> None:
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join()
