"""Configuration for optional Standard Nyx OCR components."""

from __future__ import annotations

import math
import os
import platform
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


MANAGED_NAMESPACE = ".nyx-ocr-v1"
SUPPORTED_OCR_ENGINES = {"auto", "tesseract"}
OCR_CLEANUP_CHILDREN = {"ocr-cache": "cache", "ocr-downloads": "downloads"}


def default_component_dir() -> Path:
    """The managed installation root, independent of any OCR settings override."""
    if platform.system().lower() == "windows":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / "Nyx-AI-Translator" / "components" / "ocr"
    base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / "nyx-ai-translator" / "components" / "ocr"


@dataclass(frozen=True)
class OcrSettings:
    enabled: bool = False
    engine: str = "auto"
    language: str = "auto"
    components_dir: Path | None = None
    allow_download: bool = True
    install_confirmed: bool = False
    keep_intermediate: bool = True
    confidence_threshold: float = 65.0
    cue_timeout_seconds: float = 30.0
    max_workers: int = 1

    @staticmethod
    def field_errors(data: Mapping[str, Any]) -> dict[str, str]:
        """Validate optional OCR inputs without echoing their values."""
        errors: dict[str, str] = {}
        if "components_dir" in data:
            root = data["components_dir"]
            try:
                if not isinstance(root, (str, Path)) or not str(root).strip() or "\0" in str(root):
                    raise ValueError
                Path(root).expanduser()
            except (ValueError, RuntimeError, OSError):
                errors["components_dir"] = "must be a nonempty directory path"
        for key in ("confidence_threshold", "cue_timeout_seconds"):
            if key not in data:
                continue
            value = data[key]
            try:
                if type(value) not in (int, float) or not math.isfinite(value):
                    raise ValueError
            except (ValueError, OverflowError):
                errors[key] = "must be a finite number"
                continue
            if key == "confidence_threshold" and not 0 <= value <= 100:
                errors[key] = "must be between 0 and 100"
            if key == "cue_timeout_seconds" and value <= 0:
                errors[key] = "must be greater than zero"
        if "max_workers" in data:
            workers = data["max_workers"]
            if type(workers) is not int or workers < 1:
                errors["max_workers"] = "must be an integer of at least 1"
        return errors

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any] | None = None) -> "OcrSettings":
        if value is not None and not isinstance(value, Mapping):
            raise ValueError("OCR settings must be an object")
        data = dict(value or {})
        # In-process job options can inherit a directory by passing None.
        # Stored and transferable profiles use an omitted field for that.
        if data.get("components_dir") is None:
            data.pop("components_dir", None)
        engine = str(data.get("engine", "auto")).strip().lower()
        if engine not in SUPPORTED_OCR_ENGINES:
            raise ValueError(f"Unsupported OCR engine {engine!r}; choose auto or tesseract")
        for key, reason in cls.field_errors(data).items():
            raise ValueError(f"ocr.{key} {reason}")
        raw_dir = data.get("components_dir")
        return cls(
            enabled=data.get("enabled", False) is True,
            engine=engine,
            language=str(data.get("language", "auto")).strip() or "auto",
            components_dir=Path(raw_dir).expanduser() if raw_dir else default_component_dir(),
            allow_download=data.get("allow_download", True) is True,
            install_confirmed=data.get("install_confirmed", False) is True,
            keep_intermediate=data.get("keep_intermediate") is not False,
            confidence_threshold=float(data.get("confidence_threshold", cls.confidence_threshold)),
            cue_timeout_seconds=float(data.get("cue_timeout_seconds", cls.cue_timeout_seconds)),
            max_workers=data.get("max_workers", cls.max_workers),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "engine": self.engine,
            "language": self.language,
            "components_dir": str(self.components_dir or default_component_dir()),
            "allow_download": self.allow_download,
            "install_confirmed": self.install_confirmed,
            "keep_intermediate": self.keep_intermediate,
            "confidence_threshold": self.confidence_threshold,
            "cue_timeout_seconds": self.cue_timeout_seconds,
            "max_workers": self.max_workers,
        }
