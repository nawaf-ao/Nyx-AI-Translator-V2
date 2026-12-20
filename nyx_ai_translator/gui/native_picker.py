"""Native file/folder picker subprocess used by the localhost GUI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


PICKER_KINDS = frozenset({
    "subtitle", "media", "folder", "context", "glossary", "memory", "cast",
    "review-csv", "checkpoint", "run-directory", "output-directory",
    "terminology", "terminology-export", "diagnostic-export", "support-export",
    "settings-import", "settings-export", "spelling-dictionary", "preset-export",
})


@dataclass(frozen=True)
class PickerResult:
    path: str | None
    cancelled: bool = False


class NativePicker:
    """Open a native picker outside the web-server process."""

    def pick(self, kind: str) -> PickerResult:
        if kind not in PICKER_KINDS:
            raise ValueError(f"unsupported picker kind: {kind}")
        environment = os.environ.copy()
        environment["PYTHONUTF8"] = "1"
        completed = subprocess.run(
            [sys.executable, "-m", "nyx_ai_translator.gui.picker_process", kind],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=environment, timeout=300, check=False,
        )
        if completed.returncode != 0:
            detail = completed.stderr.strip() or "native picker failed"
            raise RuntimeError(detail)
        payload = json.loads(completed.stdout or "{}")
        selected = str(payload.get("path") or "").strip()
        return PickerResult(str(Path(selected).resolve()) if selected else None, not bool(selected))
