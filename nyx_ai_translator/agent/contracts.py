"""Stable, secret-free contracts shared by machine CLI and MCP adapters."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, fields
from enum import IntEnum, StrEnum
from importlib.resources import files as resource_files
from typing import Any, Mapping


AGENT_SCHEMA_VERSION = 1
AGENT_REQUEST_SCHEMA = "request.schema.json"
AGENT_RESULT_SCHEMA = "result.schema.json"
AGENT_EVENT_SCHEMA = "event.schema.json"
AGENT_MAX_REQUEST_BYTES = 1_048_576
AGENT_DEFAULT_PAYLOAD_FIELDS = 80
AGENT_MAX_RESULT_BYTES = 4_194_304
_ARTIFACT_KIND_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,95}$")


class AgentAction(StrEnum):
    CAPABILITIES = "capabilities"
    REQUIREMENTS = "requirements"
    INSPECT = "inspect"
    ESTIMATE = "estimate"
    PROVIDERS = "providers"
    PROVIDER_HEALTH = "provider-health"
    MODELS = "models"
    TRANSLATE = "translate"
    START = "start"
    STATUS = "status"
    WAIT = "wait"
    PAUSE = "pause"
    CONTINUE = "continue"
    CANCEL = "cancel"
    RETRY = "retry"
    ARTIFACTS = "artifacts"
    REPORT = "report"
    AGENT_BATCH = "agent-batch"
    SUBMIT_AGENT_BATCH = "submit-agent-batch"
    PROJECT_INSPECT = "project-inspect"
    PROJECT_TERMINOLOGY = "project-terminology"
    PROJECT_CONSISTENCY = "project-consistency"
    PROJECT_COMPARISONS = "project-comparisons"
    REVIEW_EDIT = "review-edit"
    MEMORY_SUGGEST = "memory-suggest"


class AgentStatus(StrEnum):
    COMPLETED = "completed"
    ACCEPTED = "accepted"
    RUNNING = "running"
    PAUSED = "paused"
    BLOCKED = "blocked"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AgentErrorCode(StrEnum):
    INVALID_REQUEST = "invalid_request"
    INVALID_INPUT = "invalid_input"
    UNSUPPORTED_FORMAT = "unsupported_format"
    OUTPUT_EXISTS = "output_exists"
    PROVIDER_NOT_CONFIGURED = "provider_not_configured"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    NEEDS_TRACK_SELECTION = "needs_track_selection"
    NEEDS_OCR = "needs_ocr"
    OCR_LANGUAGE_REQUIRED = "ocr_language_required"
    OCR_COMPONENT_MISSING = "ocr_component_missing"
    MEDIA_TOOL_MISSING = "media_tool_missing"
    RATE_LIMITED = "rate_limited"
    TRANSLATION_FAILED = "translation_failed"
    QA_FAILED = "qa_failed"
    JOB_NOT_FOUND = "job_not_found"
    JOB_PAUSED = "job_paused"
    JOB_CANCELLED = "job_cancelled"
    PATH_NOT_ALLOWED = "path_not_allowed"
    AGENT_ASSISTANCE_REQUIRED = "agent_assistance_required"
    INTERNAL_ERROR = "internal_error"


class AgentExitCode(IntEnum):
    SUCCESS = 0
    REQUEST_OR_INPUT = 2
    READINESS = 3
    TRANSIENT_PROVIDER = 4
    TRANSLATION_OR_QA = 5
    CANCELLED = 6
    INTERNAL = 70


def _strict_payload(cls: type[Any], value: Mapping[str, Any], label: str) -> dict[str, Any]:
    allowed = {item.name for item in fields(cls)}
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ValueError(f"unknown {label} field(s): " + ", ".join(unknown))
    return dict(value)


def _clean_identifier(value: str | None, label: str) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    if not cleaned:
        raise ValueError(f"{label} cannot be blank")
    if len(cleaned) > 128:
        raise ValueError(f"{label} cannot exceed 128 characters")
    if any(ord(character) < 32 for character in cleaned):
        raise ValueError(f"{label} cannot contain control characters")
    return cleaned


@dataclass(frozen=True)
class AgentRequest:
    action: AgentAction
    payload: dict[str, Any] = field(default_factory=dict)
    request_id: str | None = None
    idempotency_key: str | None = None
    schema_version: int = AGENT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != AGENT_SCHEMA_VERSION:
            raise ValueError(f"unsupported agent request schema: {self.schema_version}")
        object.__setattr__(self, "action", AgentAction(self.action))
        if not isinstance(self.payload, dict):
            raise ValueError("agent request payload must be an object")
        limit = AGENT_DEFAULT_PAYLOAD_FIELDS
        if self.action in {AgentAction.START, AgentAction.ESTIMATE, AgentAction.TRANSLATE}:
            from nyx_ai_translator.gui.contracts import GuiJobSpec
            limit = max(limit, len(fields(GuiJobSpec)))
        if len(self.payload) > limit:
            raise ValueError(f"agent request payload cannot exceed {limit} fields")
        object.__setattr__(self, "request_id", _clean_identifier(self.request_id, "request ID"))
        object.__setattr__(
            self,
            "idempotency_key",
            _clean_identifier(self.idempotency_key, "idempotency key"),
        )
        try:
            encoded = json.dumps(
                self.as_dict(),
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        except (TypeError, ValueError, RecursionError) as exc:
            raise ValueError("agent request must contain JSON-compatible values") from exc
        if len(encoded) > AGENT_MAX_REQUEST_BYTES:
            raise ValueError("agent request exceeds maximum encoded size")

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "AgentRequest":
        payload = _strict_payload(cls, value, "agent request")
        if "action" not in payload:
            raise ValueError("agent request action is required")
        return cls(**payload)

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["action"] = self.action.value
        return payload


@dataclass(frozen=True)
class AgentError:
    code: AgentErrorCode
    message: str
    recoverable: bool = False
    required_action: dict[str, Any] | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "code", AgentErrorCode(self.code))
        if not self.message.strip():
            raise ValueError("agent error message cannot be blank")
        if len(self.message) > 2000:
            raise ValueError("agent error message cannot exceed 2000 characters")
        if self.required_action is not None and not isinstance(self.required_action, dict):
            raise ValueError("required action must be an object or null")
        if not isinstance(self.details, dict):
            raise ValueError("agent error details must be an object")
        if len(self.details) > 200:
            raise ValueError("agent error details cannot exceed 200 fields")

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "AgentError":
        return cls(**_strict_payload(cls, value, "agent error"))

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["code"] = self.code.value
        return payload


@dataclass(frozen=True)
class AgentArtifact:
    kind: str
    path: str
    media_type: str | None = None
    size_bytes: int | None = None

    def __post_init__(self) -> None:
        normalized_kind = self.kind.strip().casefold()
        if not normalized_kind or not self.path.strip():
            raise ValueError("agent artifact kind and path are required")
        if not _ARTIFACT_KIND_RE.fullmatch(normalized_kind):
            raise ValueError("unsafe agent artifact kind")
        if any(ord(character) < 32 or ord(character) == 127 for character in self.path):
            raise ValueError("agent artifact path cannot contain control characters")
        if len(self.path) > 4096:
            raise ValueError("agent artifact path cannot exceed 4096 characters")
        if self.media_type is not None and len(self.media_type) > 255:
            raise ValueError("agent artifact media type cannot exceed 255 characters")
        object.__setattr__(self, "kind", normalized_kind)
        if self.size_bytes is not None and self.size_bytes < 0:
            raise ValueError("agent artifact size cannot be negative")

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "AgentArtifact":
        return cls(**_strict_payload(cls, value, "agent artifact"))

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AgentEnvelope:
    nyx_version: str
    status: AgentStatus
    request_id: str
    result: dict[str, Any] | None = None
    error: AgentError | None = None
    warnings: tuple[str, ...] = ()
    artifacts: tuple[AgentArtifact, ...] = ()
    usage: dict[str, Any] = field(default_factory=dict)
    schema_version: int = AGENT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != AGENT_SCHEMA_VERSION:
            raise ValueError(f"unsupported agent result schema: {self.schema_version}")
        object.__setattr__(self, "status", AgentStatus(self.status))
        object.__setattr__(self, "request_id", _clean_identifier(self.request_id, "request ID"))
        if not self.nyx_version.strip():
            raise ValueError("SubNyx version is required")
        if self.status in {AgentStatus.BLOCKED, AgentStatus.FAILED} and self.error is None:
            raise ValueError(f"{self.status.value} agent result requires an error")
        if self.status not in {AgentStatus.BLOCKED, AgentStatus.FAILED} and self.error is not None:
            raise ValueError(f"{self.status.value} agent result cannot include an error")
        if self.result is not None and not isinstance(self.result, dict):
            raise ValueError("agent result must be an object or null")
        if self.result is not None and len(self.result) > 200:
            raise ValueError("agent result cannot exceed 200 top-level fields")
        if not isinstance(self.usage, dict):
            raise ValueError("agent usage must be an object")
        if len(self.usage) > 200:
            raise ValueError("agent usage cannot exceed 200 fields")
        object.__setattr__(self, "warnings", tuple(str(item) for item in self.warnings))
        if len(self.warnings) > 100 or any(
            len(item) > 2000 for item in self.warnings
        ):
            raise ValueError("agent warnings exceed the result safety limits")
        object.__setattr__(
            self,
            "artifacts",
            tuple(
                item if isinstance(item, AgentArtifact) else AgentArtifact.from_mapping(item)
                for item in self.artifacts
            ),
        )
        if len(self.artifacts) > 200:
            raise ValueError("agent artifacts cannot exceed 200 items")

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "AgentEnvelope":
        payload = _strict_payload(cls, value, "agent result")
        if payload.get("error") is not None and not isinstance(payload["error"], AgentError):
            payload["error"] = AgentError.from_mapping(payload["error"])
        payload["warnings"] = tuple(payload.get("warnings") or ())
        payload["artifacts"] = tuple(payload.get("artifacts") or ())
        return cls(**payload)

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "nyx_version": self.nyx_version,
            "request_id": self.request_id,
            "status": self.status.value,
            "result": self.result,
            "error": self.error.as_dict() if self.error else None,
            "warnings": list(self.warnings),
            "artifacts": [item.as_dict() for item in self.artifacts],
            "usage": dict(self.usage),
        }

    def json_text(self) -> str:
        # ASCII escapes keep machine stdout valid even when a Windows parent
        # process supplies a legacy console encoding such as cp1252.
        encoded = json.dumps(self.as_dict(), ensure_ascii=True, sort_keys=True)
        if len(encoded.encode("utf-8")) > AGENT_MAX_RESULT_BYTES:
            raise ValueError("agent result exceeds maximum encoded size")
        return encoded


@dataclass(frozen=True)
class AgentEvent:
    request_id: str
    sequence: int
    kind: str
    state: str
    message: str
    timestamp: float
    job_id: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    schema_version: int = AGENT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != AGENT_SCHEMA_VERSION:
            raise ValueError(f"unsupported agent event schema: {self.schema_version}")
        object.__setattr__(self, "request_id", _clean_identifier(self.request_id, "request ID"))
        object.__setattr__(self, "job_id", _clean_identifier(self.job_id, "job ID"))
        if self.sequence < 0:
            raise ValueError("agent event sequence cannot be negative")
        if self.timestamp < 0:
            raise ValueError("agent event timestamp cannot be negative")
        if not self.kind.strip() or not self.state.strip() or not self.message.strip():
            raise ValueError("agent event kind, state, and message are required")
        if len(self.kind) > 64 or len(self.state) > 64:
            raise ValueError("agent event kind/state cannot exceed 64 characters")
        if len(self.message) > 2000:
            raise ValueError("agent event message cannot exceed 2000 characters")
        if not isinstance(self.details, dict):
            raise ValueError("agent event details must be an object")
        if len(self.details) > 200:
            raise ValueError("agent event details cannot exceed 200 fields")

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "AgentEvent":
        return cls(**_strict_payload(cls, value, "agent event"))

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def json_line(self) -> str:
        return json.dumps(self.as_dict(), ensure_ascii=True, sort_keys=True)


def load_agent_schema(name: str) -> dict[str, Any]:
    if name not in {AGENT_REQUEST_SCHEMA, AGENT_RESULT_SCHEMA, AGENT_EVENT_SCHEMA}:
        raise ValueError(f"unknown agent schema: {name}")
    resource = resource_files("nyx_ai_translator.agent").joinpath("schemas", name)
    return json.loads(resource.read_text(encoding="utf-8"))
