"""Versioned, secret-free contracts for Nyx project directories."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Mapping


PROJECT_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class ProjectDefaults:
    source_language: str = "auto"
    target_languages: tuple[str, ...] = ("ar",)
    provider: str = "auto"
    model: str | None = None
    quality: str = "balanced"
    translation_style: str = "natural"
    target_profile: str = "auto"
    qa_mode: str = "normal"
    context_memory: str = "smart"
    context: str = ""
    bilingual: bool = False
    review_csv: bool = True
    review_html: bool = False
    report_json: bool = True

    def __post_init__(self) -> None:
        if not self.target_languages or any(not str(item).strip() for item in self.target_languages):
            raise ValueError("project requires at least one target language")
        allowed = {
            "quality": {"fast", "balanced", "refined", "best"},
            "translation_style": {"natural", "formal", "anime", "literal"},
            "target_profile": {"auto", "universal", "arabic-media"},
            "qa_mode": {"relaxed", "normal", "pro"},
            "context_memory": {"none", "nearby", "smart", "full"},
        }
        for name, choices in allowed.items():
            if getattr(self, name) not in choices:
                raise ValueError(f"invalid project {name.replace('_', ' ')}")
        if not self.provider.strip():
            raise ValueError("project provider cannot be blank")

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any] | None) -> "ProjectDefaults":
        payload = dict(value or {})
        if "target_languages" in payload and not isinstance(payload["target_languages"], tuple):
            raw = payload["target_languages"]
            payload["target_languages"] = tuple(raw if isinstance(raw, list) else str(raw).split(","))
        return cls(**payload)


@dataclass(frozen=True)
class ProjectManifest:
    project_id: str
    name: str
    kind: str = "series"
    season: str = ""
    status: str = "active"
    defaults: ProjectDefaults = field(default_factory=ProjectDefaults)
    notes: str = ""
    created_at: str = ""
    updated_at: str = ""
    archived_at: str | None = None
    deleted_at: str | None = None
    schema_version: int = PROJECT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != PROJECT_SCHEMA_VERSION:
            raise ValueError(f"unsupported project schema: {self.schema_version}")
        if not self.project_id.strip() or not self.name.strip():
            raise ValueError("project id and name are required")
        if self.kind not in {"movie", "series", "season", "other"}:
            raise ValueError("invalid project kind")
        if self.status not in {"active", "archived", "deleted"}:
            raise ValueError("invalid project status")

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "ProjectManifest":
        payload = dict(value)
        version = int(payload.get("schema_version", 1))
        if version > PROJECT_SCHEMA_VERSION:
            raise ValueError(
                f"project schema {version} is newer than this SubNyx version supports "
                f"({PROJECT_SCHEMA_VERSION})"
            )
        if version < 1:
            raise ValueError("invalid project schema")
        payload["schema_version"] = PROJECT_SCHEMA_VERSION
        if not isinstance(payload.get("defaults"), ProjectDefaults):
            payload["defaults"] = ProjectDefaults.from_mapping(payload.get("defaults"))
        return cls(**payload)
