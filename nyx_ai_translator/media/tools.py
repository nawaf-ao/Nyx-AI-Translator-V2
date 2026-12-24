"""Media executable discovery and subprocess execution."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path


class MissingFFprobe(RuntimeError):
    """The media probe executable could not be located."""


def find_executable(name: str) -> str | None:
    """Find a tool, preferring real media-tool installs over unrelated shims.

    On some Windows machines ImageMagick puts an ffmpeg.exe early in PATH. Prefer
    Scoop/normal FFmpeg paths when available so embedded extraction uses the
    expected binary.
    """
    candidates: list[str] = []
    path = shutil.which(name)
    if path:
        candidates.append(path)
    if platform.system().lower() == "windows" and name.lower() in {"mkvmerge", "mkvextract"}:
        program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        installed = program_files / "MKVToolNix" / f"{name}.exe"
        if installed.exists():
            candidates.append(str(installed))
    try:
        shell_cmd = ["where", name] if platform.system().lower() == "windows" else ["which", "-a", name]
        cp = subprocess.run(shell_cmd, text=True, capture_output=True, timeout=10, check=False)
        if cp.returncode == 0:
            candidates.extend([line.strip() for line in cp.stdout.splitlines() if line.strip()])
    except Exception:
        pass
    seen: set[str] = set()
    unique = []
    for candidate in candidates:
        key = candidate.lower()
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    if not unique:
        return None
    non_imagemagick = [p for p in unique if "imagemagick" not in p.lower()]
    return non_imagemagick[0] if non_imagemagick else unique[0]

def run_command(args: list[str], timeout: int = 120) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(args, capture_output=True, timeout=timeout, check=False)
    tool = Path(args[0]).stem.casefold()
    structured = tool == "ffprobe" or (tool == "mkvmerge" and "-J" in args)
    try:
        stdout = result.stdout.decode("utf-8-sig", errors="strict" if structured and result.returncode == 0 else "replace")
    except UnicodeDecodeError as exc:
        raise RuntimeError(f"{tool} returned invalid UTF-8 metadata; check the media tool installation.") from exc
    return subprocess.CompletedProcess(result.args, result.returncode, stdout, result.stderr.decode("utf-8", errors="replace"))
