"""Validated, secret-free persistent Web GUI defaults."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import Any, Mapping

from nyx_ai_translator.gui.contracts import InlineStyleCleanup, validate_switches
from nyx_ai_translator.pipeline.qa import RTL_INLINE_STYLE_CLEANUP_MODES
from nyx_ai_translator.providers.routing import normalize_provider_alias
from nyx_ai_translator.subtitles.credits import DEFAULT_TRANSLATOR_NOTE, saved_credit_text


QUALITY_CHOICES = {"fast", "balanced", "refined", "best"}
BATCH_CHOICES = {"scene", "fixed", "packed"}
OCR_ENGINES = {"auto", "tesseract"}


@dataclass(frozen=True)
class GuiDefaults:
    default_provider: str = "free"
    default_model: str = ""
    source_language: str = "auto"
    target_language: str = "ar"
    quality: str = "balanced"
    overwrite: bool = False
    translator_note: bool = True
    character_name_style: str = "auto"
    rtl_inline_style_cleanup: InlineStyleCleanup = "remove"
    rtl_ass_auto_direction: bool = True
    translator_note_text: str = DEFAULT_TRANSLATOR_NOTE
    review_csv: bool = False
    review_html: bool = False
    report_json: bool = True
    parallel: int = 1
    request_interval: float = 0.0
    batch_mode: str = "scene"
    batch_tokens: int = 900
    scene_gap_seconds: float = 2.0
    artifact_directory: str = ""
    ocr_language: str = "auto"
    ocr_engine: str = "auto"
    ocr_allow_download: bool = True
    ocr_install_runtime: bool = False
    ocr_keep_intermediate: bool = True

    def __post_init__(self) -> None:
        validate_switches(self)
        if self.rtl_inline_style_cleanup not in RTL_INLINE_STYLE_CLEANUP_MODES:
            raise ValueError("invalid inline emphasis default")
        if self.character_name_style not in {"auto","off","quotes","parentheses","model-quotes","model-parentheses"}:
            raise ValueError("invalid character name formatting default")
        if not isinstance(self.default_model, str) or not isinstance(self.default_provider, str):
            raise ValueError("default provider and model must be strings")
        if not self.default_provider.strip():
            raise ValueError("default provider cannot be blank")
        if not self.source_language.strip() or not self.target_language.strip():
            raise ValueError("default source and target languages cannot be blank")
        if self.quality not in QUALITY_CHOICES:
            raise ValueError("invalid default quality")
        if self.batch_mode not in BATCH_CHOICES:
            raise ValueError("invalid default batching mode")
        if self.ocr_engine not in OCR_ENGINES:
            raise ValueError("invalid default OCR engine")
        if not self.ocr_language.strip():
            raise ValueError("default OCR language cannot be blank")
        if not 1 <= self.parallel <= 32:
            raise ValueError("default parallel workers must be between 1 and 32")
        if self.request_interval < 0:
            raise ValueError("default request interval cannot be negative")
        if self.batch_tokens < 100:
            raise ValueError("default batch token budget must be at least 100")
        if not 0.1 <= self.scene_gap_seconds <= 30.0:
            raise ValueError("default scene boundary gap must be between 0.1 and 30 seconds")
        if len(self.translator_note_text) > 500:
            raise ValueError("default translator note is too long")

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "GuiDefaults":
        if not isinstance(value, Mapping):
            raise ValueError("default settings must be an object")
        allowed = {item.name for item in fields(cls)}
        unknown = sorted(set(value) - allowed)
        if unknown:
            raise ValueError("unknown default setting(s): " + ", ".join(unknown))
        if any("key" in name.casefold() or "secret" in name.casefold() for name in value):
            raise ValueError("credentials do not belong in GUI defaults")
        return cls(**dict(value))

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> "GuiDefaults":
        general = cfg.get("general", {})
        if not isinstance(general, Mapping):
            general = {}
        ocr = cfg.get("ocr", {})
        if not isinstance(ocr, Mapping):
            ocr = {"allow_download": False}
        provider = normalize_provider_alias(str(general.get("default_provider") or "free"))
        provider_cfg = dict((cfg.get("providers") or {}).get(provider) or {})
        return cls(
            default_provider=provider,
            default_model=str(provider_cfg.get("model") or ""),
            source_language=str(general.get("default_source_language") or "auto"),
            target_language=str(general.get("default_target_language") or "ar"),
            quality=str(general.get("default_quality") or "balanced"),
            overwrite=general.get("overwrite_existing", False) is True,
            translator_note=general.get("add_translator_note") is not False,
            character_name_style=str(general.get("character_name_style", "auto")),
            rtl_inline_style_cleanup=general.get("rtl_inline_style_cleanup", "remove"),
            rtl_ass_auto_direction=general.get("rtl_ass_auto_direction") is not False,
            translator_note_text=saved_credit_text(str(general.get("translator_note_text") or DEFAULT_TRANSLATOR_NOTE)),
            review_csv=general.get("default_review_csv", False) is True,
            review_html=general.get("default_review_html", False) is True,
            report_json=general.get("default_report_json") is not False,
            parallel=int(general.get("parallel", 1)),
            request_interval=float(general.get("request_interval", 0.0)),
            batch_mode="packed" if general.get("batch_mode") == "packed" else ("scene" if general.get("scene_aware_batching") is not False else "fixed"),
            batch_tokens=int(general.get("batch_token_budget", 900)),
            scene_gap_seconds=float(general.get("scene_hard_gap_seconds", 2.0)),
            artifact_directory=str(general.get("default_artifact_directory") or ""),
            ocr_language=_display_language(str(ocr.get("language") or "auto")),
            ocr_engine=str(ocr.get("engine") or "auto"),
            ocr_allow_download=ocr.get("allow_download", True) is True,
            ocr_install_runtime=ocr.get("install_confirmed", False) is True,
            ocr_keep_intermediate=ocr.get("keep_intermediate") is not False,
        )

    def apply(self, cfg: dict[str, Any], *, update_credit_text: bool = True) -> dict[str, Any]:
        general = cfg.setdefault("general", {})
        if update_credit_text:
            general["translator_note_text"] = self.translator_note_text
        general.update({
            "default_provider": self.default_provider,
            "default_source_language": self.source_language,
            "default_target_language": self.target_language,
            "default_quality": self.quality,
            "overwrite_existing": self.overwrite,
            "add_translator_note": self.translator_note,
            "character_name_style": self.character_name_style,
            "rtl_inline_style_cleanup": self.rtl_inline_style_cleanup,
            "rtl_ass_auto_direction": self.rtl_ass_auto_direction,
            "default_review_csv": self.review_csv,
            "default_review_html": self.review_html,
            "default_report_json": self.report_json,
            "parallel": self.parallel,
            "request_interval": self.request_interval,
            "batch_mode": self.batch_mode,
            "scene_aware_batching": self.batch_mode == "scene",
            "batch_token_budget": self.batch_tokens,
            "scene_hard_gap_seconds": self.scene_gap_seconds,
            "default_artifact_directory": self.artifact_directory.strip(),
        })
        ocr = cfg.setdefault("ocr", {})
        ocr.update({
            "language": self.ocr_language,
            "engine": self.ocr_engine,
            "allow_download": self.ocr_allow_download,
            "install_confirmed": self.ocr_install_runtime,
            "keep_intermediate": self.ocr_keep_intermediate,
        })
        provider = cfg.setdefault("providers", {}).setdefault(self.default_provider, {})
        if self.default_model.strip() or "model" in provider:
            provider["model"] = self.default_model.strip()
        return cfg


def _display_language(value: str) -> str:
    from nyx_ai_translator.ocr.languages import OcrLanguageError, resolve_ocr_language
    try:
        return resolve_ocr_language(value).display_name
    except OcrLanguageError:
        return "auto" if value.lower() in {"auto", "detect", "detected"} else value
