"""Synchronous, provider-neutral execution service for machine integrations."""

from __future__ import annotations

from contextlib import ExitStack
import dataclasses
import json
import mimetypes
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from nyx_ai_translator.storage import publication, recovery

from nyx_ai_translator import core
from nyx_ai_translator.agent.contracts import (
    AGENT_EVENT_SCHEMA,
    AGENT_MAX_RESULT_BYTES,
    AGENT_REQUEST_SCHEMA,
    AGENT_RESULT_SCHEMA,
    AgentAction,
    AgentArtifact,
    AgentEnvelope,
    AgentError,
    AgentErrorCode,
    AgentExitCode,
    AgentRequest,
    AgentStatus,
)
from nyx_ai_translator.agent.exchange import (
    AGENT_BATCH_MAX_TEXT_CHARACTERS,
    AgentTranslationBatch,
    AgentTranslationExchange,
    bounded_cue_notes,
)
from nyx_ai_translator.agent.security import (
    AGENT_FOLDER_FILE_LIMIT,
    AGENT_PUBLIC_STRING_LIMIT,
    AgentDialogueWithheld,
    AgentPathNotAllowedError,
    AgentPathPolicy,
    AgentUnsafePathError,
    bound_public_value,
    check_dialogue,
    validate_artifact_kind,
    withhold_guidance,
)
from nyx_ai_translator.gui.contracts import GuiJobSpec, InvalidJobOption, estimate_input_mode
from nyx_ai_translator.gui.contracts import JobState
from nyx_ai_translator.gui.jobs import GuiJobService, HistoricalJob
from nyx_ai_translator.gui.providers import public_routes
from nyx_ai_translator.models import ProviderError, ProviderUsage, failure_category
from nyx_ai_translator.pipeline.qa import summary_issues
from nyx_ai_translator.providers.discovery import discover_models, provider_health
from nyx_ai_translator.providers.http import json_get
from nyx_ai_translator.playback.discovery import discover_subtitles
from nyx_ai_translator.playback.proxy import choose_playback_route, probe_media
from nyx_ai_translator.media.tools import MissingFFprobe
from nyx_ai_translator.security import collect_secret_values, redact_text, redact_value
from nyx_ai_translator.diagnostics import (
    activate_diagnostic_context,
    new_run_id,
    record_event,
    record_exception,
)
from nyx_ai_translator.subtitles import checked_document
from nyx_ai_translator.subtitle_encoding import read_subtitle_text
from nyx_ai_translator.projects import (
    ComparisonManager,
    ConsistencyAuditor,
    ProjectError,
    ProjectStore,
    TerminologyManager,
)


ProgressCallback = Callable[[str], None]
ExchangeFactory = Callable[[], AgentTranslationExchange]


@dataclass
class _SaveFailure(Exception):
    """Carry this request's accounting to the normal error envelope."""
    error: OSError
    usage: ProviderUsage
    details: dict[str, Any]


@dataclass
class AgentDispatch:
    result: dict[str, Any]
    artifacts: list[AgentArtifact]
    usage: dict[str, Any]
    warnings: list[str]
    status: AgentStatus = AgentStatus.COMPLETED
    error: AgentError | None = None
    exit_code: AgentExitCode = AgentExitCode.SUCCESS
    path_policy: AgentPathPolicy | None = None
    pending_batch: AgentTranslationBatch | None = None


# Older clients could have seen a redacted version of this same pending row.
# Distinguish corrected presentations without touching the worker's replay key.
_CORRECTED_BATCH = "-v2"


def _exchange_id(batch: AgentTranslationBatch, policy: AgentPathPolicy, secrets: list[str]) -> str:
    corrected = False
    for unit_id, text in batch.units:
        if len(text) > AGENT_BATCH_MAX_TEXT_CHARACTERS:
            raise AgentDialogueWithheld("Batch withheld. A cue exceeds the exchange text limit.")
        corrected |= check_dialogue(text, secrets, policy)
        if policy.scrub_public_paths(text) != text or redact_text(unit_id, secrets) != unit_id:
            raise AgentDialogueWithheld("Batch withheld. A cue cannot be delivered intact.")
    return batch.batch_id + (_CORRECTED_BATCH if corrected else "")


def _public_batch(
    batch: AgentTranslationBatch, policy: AgentPathPolicy, cfg: dict[str, Any], warnings: list[str],
) -> dict[str, Any]:
    secrets = collect_secret_values(cfg, min_length=1)
    wire_id = _exchange_id(batch, policy, secrets)
    raw = batch.public()
    raw["batch_id"] = wire_id
    guidance = raw["guidance"]
    for key, value in guidance.items():
        if isinstance(value, str) and withhold_guidance(value, secrets, policy):
            guidance[key] = "{}" if key == "cue_notes" else "[REDACTED]"
    # Notes contain serialized structured metadata. Apply sensitive-key
    # redaction to the decoded fields before bounding complete JSON entries.
    if guidance.get("cue_notes"):
        notes = json.loads(guidance["cue_notes"])
        guidance["cue_notes"] = json.dumps(redact_value(notes, secrets), ensure_ascii=False, separators=(",", ":"))
    # Very short configured strings also apply to free text, but must not
    # rewrite generated identifiers, language codes or the response schema.
    raw["guidance"] = redact_value(guidance, secrets)
    public: dict[str, Any] = redact_value(policy.scrub_public_paths(raw), collect_secret_values(cfg))
    if public["batch_id"] != wire_id or public["job_id"] != batch.job_id:
        raise AgentDialogueWithheld("Batch withheld. Its identifiers cannot be delivered intact.")
    for unit, (_, text) in zip(public["units"], batch.units, strict=True):
        unit["text"] = text  # Only the individually checked dialogue gets its original wording.
    notes_text = public["guidance"].get("cue_notes")
    if notes_text:
        public["guidance"]["cue_notes"] = bounded_cue_notes(notes_text, AGENT_PUBLIC_STRING_LIMIT)
        if len(notes_text) > AGENT_PUBLIC_STRING_LIMIT:
            warnings.append("Cue notes were limited to complete entries for this batch.")
    return public


def _completed(
    result: dict[str, Any],
    artifacts: list[AgentArtifact] | None = None,
    usage: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
) -> AgentDispatch:
    return AgentDispatch(
        result=result,
        artifacts=artifacts or [],
        usage=usage or {},
        warnings=warnings or [],
    )


def _request_id(request: AgentRequest) -> str:
    return request.request_id or f"req-{uuid.uuid4().hex}"


def _artifact(
    kind: str,
    path: Path,
    path_policy: AgentPathPolicy,
) -> AgentArtifact:
    safe_kind = validate_artifact_kind(kind)
    resolved = path_policy.enforce_artifact_path(
        path,
        label=f"{safe_kind} artifact",
    )
    subtitle_media_types = {
        ".ass": "text/x-ssa",
        ".ssa": "text/x-ssa",
        ".srt": "application/x-subrip",
        ".vtt": "text/vtt",
        ".webvtt": "text/vtt",
        ".sup": "application/x-pgs",
    }
    media_type = subtitle_media_types.get(
        resolved.suffix.casefold(),
        mimetypes.guess_type(resolved.name)[0],
    )
    return AgentArtifact(
        kind=safe_kind,
        path=str(resolved),
        media_type=media_type,
        size_bytes=resolved.stat().st_size if resolved.is_file() else None,
    )


def _qa_warnings(trace: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    multilingual = trace.get("multilingual_qa") or {}
    if multilingual.get("status") == "warning":
        warnings.append("Multilingual QA reported a warning")
    for issue in summary_issues(trace):
        if str(issue.get("severity") or "warning").casefold() in {"warning", "error"}:
            warnings.append(str(issue.get("message") or issue.get("code") or "Professional QA warning"))
    return warnings


def _require_path(payload: dict[str, Any]) -> Path:
    raw = payload.get("input_path")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("input_path is required")
    path = Path(raw).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"input path does not exist: {path}")
    return path


def _reject_unknown(payload: dict[str, Any], allowed: set[str], action: AgentAction) -> None:
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise ValueError(
            f"unknown {action.value} option(s): " + ", ".join(unknown)
        )


def _classify_error(
    exc: BaseException, *, category: str | None = None, retry_after: float | None = None,
) -> tuple[AgentErrorCode, AgentExitCode, bool, dict[str, Any] | None]:
    message = str(exc).strip().casefold()
    if isinstance(exc, MissingFFprobe):
        return AgentErrorCode.MEDIA_TOOL_MISSING, AgentExitCode.READINESS, True, {
            "type": "locate_media_tool", "tool": "ffprobe",
        }
    if isinstance(exc, ProjectError) and message.startswith("project is busy"):
        return AgentErrorCode.INVALID_INPUT, AgentExitCode.REQUEST_OR_INPUT, True, {"type": "retry_later"}
    if message.startswith("ocr review required"):
        return AgentErrorCode.INVALID_INPUT, AgentExitCode.REQUEST_OR_INPUT, True, {"type": "correct_ocr_source"}
    if isinstance(exc, core.SubtitleEncodingUncertain):
        return AgentErrorCode.INVALID_INPUT, AgentExitCode.REQUEST_OR_INPUT, True, {
            "type": "choose_encoding", "candidates": list(exc.candidates),
        }
    if isinstance(exc, InvalidJobOption):
        return AgentErrorCode.INVALID_INPUT, AgentExitCode.REQUEST_OR_INPUT, False, None
    if isinstance(exc, AgentPathNotAllowedError):
        return AgentErrorCode.PATH_NOT_ALLOWED, AgentExitCode.REQUEST_OR_INPUT, False, {
            "type": "choose_allowed_path",
            "environment_variable": "NYX_AGENT_ALLOWED_ROOTS",
        }
    category = category or failure_category(exc)
    if category:
        if category == "source-track-mismatch":
            return AgentErrorCode.INVALID_INPUT, AgentExitCode.REQUEST_OR_INPUT, False, {"type": "choose_track"}
        if category == "qa":
            return AgentErrorCode.QA_FAILED, AgentExitCode.TRANSLATION_OR_QA, False, {"type": "review_qa_report"}
        if category == "rate-limit":
            return AgentErrorCode.RATE_LIMITED, AgentExitCode.TRANSIENT_PROVIDER, True, {
                "type": "retry_later",
                "retry_after_seconds": exc.retry_after if isinstance(exc, ProviderError) else retry_after,
            }
        if category in {"network", "provider-unavailable"}:
            return AgentErrorCode.PROVIDER_UNAVAILABLE, AgentExitCode.TRANSIENT_PROVIDER, True, {
                "type": "check_provider_or_retry",
            }
        if category in {"authentication", "configuration", "quota"}:
            return AgentErrorCode.PROVIDER_NOT_CONFIGURED, AgentExitCode.READINESS, False, {
                "type": "configure_provider",
            }
        if category in {"blocked", "request-size"}:
            action = "review_blocked_cues" if category == "blocked" else "reduce_request_size"
            return AgentErrorCode.TRANSLATION_FAILED, AgentExitCode.TRANSLATION_OR_QA, False, {"type": action}
        if category == "provider-http":
            return AgentErrorCode.TRANSLATION_FAILED, AgentExitCode.TRANSLATION_OR_QA, True, {
                "type": "retry_with_alternate_route",
                "options": [
                    "resume_from_checkpoint",
                    "choose_another_model",
                    "choose_another_provider",
                    "configure_fallback_model",
                ],
            }
        return AgentErrorCode.TRANSLATION_FAILED, AgentExitCode.TRANSLATION_OR_QA, False, None
    if "job not found" in message:
        return AgentErrorCode.JOB_NOT_FOUND, AgentExitCode.REQUEST_OR_INPUT, False, None
    if "job is paused" in message:
        return AgentErrorCode.JOB_PAUSED, AgentExitCode.READINESS, True, {
            "type": "continue_job",
        }
    if "job is cancelled" in message:
        return AgentErrorCode.JOB_CANCELLED, AgentExitCode.CANCELLED, False, None
    if "agent assistance required" in message or "connected agent required" in message:
        return (
            AgentErrorCode.AGENT_ASSISTANCE_REQUIRED,
            AgentExitCode.READINESS,
            True,
            {
                "type": "start_agent_assisted_job",
                "provider": "agent_assisted",
                "next_actions": ["agent-batch", "submit-agent-batch", "wait"],
            },
        )
    if isinstance(exc, FileExistsError) or "already exists" in message:
        return AgentErrorCode.OUTPUT_EXISTS, AgentExitCode.REQUEST_OR_INPUT, False, {
            "type": "choose_output_policy",
            "options": ["set overwrite=true", "choose another output path"],
        }
    if "needs-ocr" in message:
        return AgentErrorCode.NEEDS_OCR, AgentExitCode.READINESS, True, {
            "type": "enable_ocr",
            "fields": ["ocr.enabled", "ocr.language"],
        }
    if "ocr language" in message or ("identify" in message and "language" in message):
        return AgentErrorCode.OCR_LANGUAGE_REQUIRED, AgentExitCode.READINESS, True, {
            "type": "choose_ocr_language",
            "field": "ocr.language",
        }
    if "track" in message and any(term in message for term in ("choose", "select", "between")):
        return AgentErrorCode.NEEDS_TRACK_SELECTION, AgentExitCode.READINESS, True, {
            "type": "choose_subtitle_track",
            "field": "track",
        }
    if "tesseract" in message or (
        "ocr" in message
        and any(term in message for term in ("component", "runtime", "model", "missing"))
    ):
        return AgentErrorCode.OCR_COMPONENT_MISSING, AgentExitCode.READINESS, True, {
            "type": "repair_ocr_component",
        }
    if "qa failed" in message or "quality assurance failed" in message:
        return AgentErrorCode.QA_FAILED, AgentExitCode.TRANSLATION_OR_QA, False, {
            "type": "review_qa_report",
        }
    if any(term in message for term in ("api key is missing", "not configured", "provider is disabled")):
        return AgentErrorCode.PROVIDER_NOT_CONFIGURED, AgentExitCode.READINESS, False, {
            "type": "configure_provider",
        }
    if "rate limit" in message or "http 429" in message:
        return AgentErrorCode.RATE_LIMITED, AgentExitCode.TRANSIENT_PROVIDER, True, {
            "type": "retry_later",
        }
    if isinstance(
        exc,
        (AgentUnsafePathError, ValueError, TypeError, KeyError, FileNotFoundError),
    ):
        code = AgentErrorCode.UNSUPPORTED_FORMAT if "unsupported" in message else AgentErrorCode.INVALID_INPUT
        return code, AgentExitCode.REQUEST_OR_INPUT, False, None
    if any(term in message for term in ("provider", "translation", "validation")):
        return AgentErrorCode.TRANSLATION_FAILED, AgentExitCode.TRANSLATION_OR_QA, False, None
    return AgentErrorCode.INTERNAL_ERROR, AgentExitCode.INTERNAL, False, None


def _fit_artifact_page(envelope: AgentEnvelope) -> AgentEnvelope:
    """Account for ASCII escaping, the report and other metadata before filling the page."""
    payload = envelope.as_dict()
    items = payload["artifacts"]
    payload["artifacts"] = []
    result = dict(payload["result"])
    payload["result"] = result
    available = AGENT_MAX_RESULT_BYTES - len(json.dumps(payload))
    if available < sum(len(json.dumps(item)) + 2 for item in items):
        # The job snapshot can repeat the same long paths as the artifact list.
        result["job"] = dict(result["job"], artifacts={}, artifacts_truncated=True)
        available = AGENT_MAX_RESULT_BYTES - len(json.dumps(payload))
        for index, item in enumerate(items):
            available -= len(json.dumps(item)) + 2
            if available < 0:
                if not index:
                    raise ValueError("agent result exceeds maximum encoded size")
                result["has_more"] = True
                return dataclasses.replace(envelope, result=result, artifacts=envelope.artifacts[:index])
        return dataclasses.replace(envelope, result=result)
    return envelope


class AgentService:
    """Execute one strict request and return a stable envelope plus process code."""

    def __init__(
        self,
        *,
        config_loader: Callable[[], dict[str, Any]] = core.load_config,
        translator: Callable[..., Path] = core.translate_input_file,
        json_getter: Callable[..., Any] = json_get,
        job_manager_factory: Callable[[], Any] | None = None,
        exchange_factory: ExchangeFactory | None = None,
        allowed_roots: tuple[str | Path, ...] | list[str | Path] | None = None,
    ) -> None:
        self._config_loader = config_loader
        self._translator = translator
        self._json_getter = json_getter
        self._path_policy = AgentPathPolicy.from_roots(None)
        if allowed_roots is not None:
            self._path_policy = self._path_policy.intersect(AgentPathPolicy.from_roots(allowed_roots))
        self._custom_job_manager = job_manager_factory is not None
        if job_manager_factory is None:
            from nyx_ai_translator.agent.jobs import AgentJobManager

            self._job_manager_factory: Callable[[], Any] = AgentJobManager
        else:
            self._job_manager_factory = job_manager_factory
        self._exchange_factory = exchange_factory or (
            lambda: AgentTranslationExchange(
                core.config_dir() / "agent-assisted.sqlite3"
            )
        )

    @property
    def path_policy(self) -> AgentPathPolicy:
        return self._path_policy

    def execute(
        self,
        request: AgentRequest,
        *,
        progress: ProgressCallback | None = None,
    ) -> tuple[AgentEnvelope, AgentExitCode]:
        request_id = _request_id(request)
        activate_diagnostic_context(run_id=new_run_id(), request_id=request_id)
        record_event(
            "agent",
            "agent.action.started",
            stage="agent-action",
            status="started",
            action=request.action.value,
        )
        cfg: dict[str, Any] = {}
        try:
            cfg = self._config_loader()
            secrets = collect_secret_values(cfg)
            safe_progress = (
                (lambda message: progress(redact_text(message, secrets)[:2000]))
                if progress is not None
                else None
            )
            effective_request = dataclasses.replace(
                request,
                payload=self.prepare_payload(
                    request.action,
                    request.payload,
                ),
            )
            with self._path_policy.active():
                dispatched = self._dispatch(effective_request, cfg, safe_progress)
            policy = dispatched.path_policy or self._path_policy
            sanitized_error = None
            if dispatched.error is not None:
                sanitized_error = AgentError(
                    code=dispatched.error.code,
                    message=redact_text(policy.scrub_public_paths(dispatched.error.message, parent_key="error"), secrets)[:2000],
                    recoverable=dispatched.error.recoverable,
                    required_action=bound_public_value(
                        redact_value(dispatched.error.required_action, secrets)
                    )
                    if dispatched.error.required_action is not None
                    else None,
                    details=bound_public_value(
                        redact_value(dispatched.error.details, secrets)
                    ),
                )
            sanitized_artifacts = tuple(
                AgentArtifact(
                    kind=artifact.kind,
                    path=redact_text(artifact.path, secrets),
                    media_type=(
                        redact_text(artifact.media_type, secrets)
                        if artifact.media_type is not None
                        else None
                    ),
                    size_bytes=artifact.size_bytes,
                )
                for artifact in dispatched.artifacts
            )
            public = redact_value(policy.scrub_public_paths(dispatched.result), secrets)
            if request.action == AgentAction.AGENT_BATCH and dispatched.pending_batch is not None:
                public["batch"] = _public_batch(
                    dispatched.pending_batch, policy, cfg, dispatched.warnings,
                )
            envelope = AgentEnvelope(
                nyx_version=core.VERSION,
                status=dispatched.status,
                request_id=request_id,
                result=bound_public_value(public),
                error=sanitized_error,
                warnings=tuple(
                    redact_text(warning, secrets)[:2000]
                    for warning in dispatched.warnings[:100]
                ),
                artifacts=sanitized_artifacts,
                usage=bound_public_value(redact_value(policy.scrub_public_paths(dispatched.usage), secrets)),
            )
            if request.action in {AgentAction.ARTIFACTS, AgentAction.REPORT}:
                envelope = _fit_artifact_page(envelope)
            envelope.json_text()
            record_event(
                "agent",
                "agent.action.completed",
                stage="agent-action",
                status=envelope.status.value,
                action=request.action.value,
                exit_code=int(dispatched.exit_code),
                request_count=int(envelope.usage.get(
                    "request_count" if request.action == AgentAction.TRANSLATE else "provider_requests"
                ) or 0),
            )
            return envelope, dispatched.exit_code
        except Exception as exc:
            secrets = collect_secret_values(cfg)
            failed_usage: dict[str, Any] = {}
            details: dict[str, Any] = {}
            if isinstance(exc, _SaveFailure):
                public = self._path_policy.scrub_public_paths(
                    {"usage": exc.usage.as_dict(), "publication_failure": exc.details}
                )
                safe = bound_public_value(redact_value(public, secrets))
                failed_usage = safe["usage"]
                details["publication_failure"] = safe["publication_failure"]
                if exc.details["validation_passed"]:
                    message = "Translation passed validation but publication failed."
                else:
                    message = "Validation failed and the failed subtitle could not be published."
                if getattr(exc.error, "recovery_uncertain", False):
                    message += " " + recovery.UNCERTAIN
                elif exc.details["validation_passed"]:
                    message += " Check local recovery before retrying."
                exc = exc.error
                code, exit_code, recoverable, required_action = _classify_error(exc, category="publication-failed")
            else:
                message = str(exc).strip() or exc.__class__.__name__
                code, exit_code, recoverable, required_action = _classify_error(exc)
            from nyx_ai_translator.ocr.pipeline import OcrReviewRequired
            artifacts = []
            if isinstance(exc, OcrReviewRequired) and exc.review_path is not None:
                try:
                    artifacts.append(_artifact("ocr-review", exc.review_path, self._path_policy))
                except (AgentPathNotAllowedError, OSError, ValueError):
                    pass
            support_id, _summary = record_exception(
                "agent",
                "agent.action.failed",
                exc,
                stage="agent-action",
                action=request.action.value,
                exit_code=int(exit_code),
                **({"request_count": failed_usage["request_count"]} if failed_usage else {}),
            )
            error = AgentError(
                code=code,
                message=redact_text(self._path_policy.scrub_public_paths(message, parent_key="error"), secrets)[:2000],
                recoverable=recoverable,
                required_action=required_action,
                details={
                    "exception_type": exc.__class__.__name__,
                    "category": failure_category(exc) or code.value,
                    "support_id": support_id,
                    **details,
                },
            )
            status = AgentStatus.BLOCKED if exit_code in {
                AgentExitCode.READINESS,
                AgentExitCode.TRANSIENT_PROVIDER,
            } else AgentStatus.FAILED
            return (
                AgentEnvelope(
                    nyx_version=core.VERSION,
                    status=status,
                    request_id=request_id,
                    error=error,
                    warnings=(error.message,) if isinstance(exc, AgentDialogueWithheld) else (),
                    artifacts=tuple(artifacts),
                    usage=failed_usage,
                ),
                exit_code,
            )

    def _dispatch(
        self,
        request: AgentRequest,
        cfg: dict[str, Any],
        progress: ProgressCallback | None,
    ) -> AgentDispatch:
        action = request.action
        payload = request.payload
        if action == AgentAction.CAPABILITIES:
            _reject_unknown(payload, set(), action)
            return _completed(self._capabilities(), usage={"provider_requests": 0})
        if action == AgentAction.REQUIREMENTS:
            _reject_unknown(payload, set(), action)
            return _completed(
                core.check_requirements(),
                usage={"provider_requests": 0},
            )
        if action == AgentAction.INSPECT:
            _reject_unknown(payload, {"input_path", "recursive", "target_language", "existing_subtitles",
                                      "source_language", "input_encoding", "bilingual"}, action)
            if type(payload.get("bilingual", False)) is not bool:
                raise InvalidJobOption("bilingual must be a boolean")
            return _completed(self._inspect(payload), usage={"provider_requests": 0})
        if action in {AgentAction.REVIEW_EDIT, AgentAction.MEMORY_SUGGEST}:
            from nyx_ai_translator.reports.editing import agent_review_operation

            return _completed(agent_review_operation(action.value, payload, self._path_policy), usage={"provider_requests": 0})
        if action in {
            AgentAction.PROJECT_INSPECT,
            AgentAction.PROJECT_TERMINOLOGY,
            AgentAction.PROJECT_CONSISTENCY,
            AgentAction.PROJECT_COMPARISONS,
        }:
            return _completed(
                self._project_read(action, payload),
                usage={"provider_requests": 0},
            )
        if action == AgentAction.ESTIMATE:
            return _completed(
                self._estimate(payload, cfg, progress),
                usage={"provider_requests": 0},
            )
        if action == AgentAction.PROVIDERS:
            _reject_unknown(payload, set(), action)
            return _completed(
                {"providers": public_routes(cfg)},
                usage={"provider_requests": 0},
            )
        if action == AgentAction.PROVIDER_HEALTH:
            _reject_unknown(payload, {"provider"}, action)
            provider = self._provider_name(payload)
            health = provider_health(provider, cfg, json_get=self._json_getter)
            if isinstance(health.get("models"), list):
                health["models"] = health["models"][:50]
                health["models_truncated"] = health.get("model_count", 0) > 50
            return _completed(health, usage={"provider_requests": 0})
        if action == AgentAction.MODELS:
            _reject_unknown(payload, {"provider", "sort", "offset", "limit"}, action)
            provider = self._provider_name(payload)
            models = discover_models(
                provider,
                cfg,
                json_get=self._json_getter,
                sort=str(payload.get("sort") or "") or None,
            )
            offset = int(payload.get("offset", 0))
            limit = int(payload.get("limit", 50))
            if offset < 0 or not 1 <= limit <= 100:
                raise ValueError("model offset must be non-negative and limit must be between 1 and 100")
            page = models[offset:offset + limit]
            return _completed(
                {
                    "provider": provider,
                    "models": [model.as_dict() for model in page],
                    "count": len(models),
                    "offset": offset,
                    "limit": limit,
                    "has_more": offset + len(page) < len(models),
                },
                usage={"provider_requests": 0},
            )
        if action in {AgentAction.START, AgentAction.TRANSLATE} and payload.get("estimate_only") is not True:
            if "provider" in payload and not isinstance(payload["provider"], str):
                raise InvalidJobOption("provider must be a string")
            targets = payload.get("target_languages", ())
            if not isinstance(targets, str) and (
                not isinstance(targets, (tuple, list)) or any(not isinstance(t, str) for t in targets)
            ):
                raise InvalidJobOption("target_languages must contain language names or codes")
            if "provider" not in payload or "target_languages" not in payload:
                GuiJobSpec.from_mapping(payload)  # Invalid options still get their normal diagnostic.
                choice = "provider" if "provider" not in payload else "target"
                return AgentDispatch(
                    result={}, artifacts=[], usage={"provider_requests": 0}, warnings=[],
                    status=AgentStatus.BLOCKED, exit_code=AgentExitCode.REQUEST_OR_INPUT,
                    error=AgentError(
                        code=AgentErrorCode.INVALID_INPUT, message=f"Choose a translation {choice}.",
                        recoverable=True, required_action={"type": f"choose_{choice}"},
                    ),
                )
        if action == AgentAction.TRANSLATE:
            result, artifacts, usage, warnings = self._translate(payload, cfg, progress)
            return _completed(result, artifacts, usage, warnings)
        if action == AgentAction.AGENT_BATCH:
            return self._agent_batch(payload)
        if action == AgentAction.SUBMIT_AGENT_BATCH:
            return _completed(
                self._submit_agent_batch(payload, collect_secret_values(cfg, min_length=1)),
                usage={"provider_requests": 0},
            )
        if action in {
            AgentAction.START,
            AgentAction.STATUS,
            AgentAction.WAIT,
            AgentAction.PAUSE,
            AgentAction.CONTINUE,
            AgentAction.CANCEL,
            AgentAction.RETRY,
            AgentAction.ARTIFACTS,
            AgentAction.REPORT,
        }:
            return self._durable(request, cfg)
        raise ValueError(f"unsupported agent action: {action.value}")

    @staticmethod
    def _job_status(job: Any, secrets: list[str]) -> tuple[AgentStatus, AgentError | None, AgentExitCode]:
        state = JobState(job.state)
        if state in {JobState.COMPLETED, JobState.COMPLETED_WITH_WARNINGS}:
            return AgentStatus.COMPLETED, None, AgentExitCode.SUCCESS
        if state == JobState.PAUSED:
            return AgentStatus.PAUSED, None, AgentExitCode.SUCCESS
        if state in {JobState.STOPPED, JobState.CANCELLED}:
            return AgentStatus.CANCELLED, None, AgentExitCode.CANCELLED
        message = redact_text(job.error or job.message, secrets).strip() or "Job failed"
        if state == JobState.NEEDS_OCR:
            error = AgentError(
                code=AgentErrorCode.NEEDS_OCR,
                message=message[:2000],
                recoverable=True,
                required_action={
                    "type": "enable_ocr",
                    "fields": ["ocr.enabled", "ocr.language"],
                },
            )
            return AgentStatus.BLOCKED, error, AgentExitCode.READINESS
        if state == JobState.FAILED:
            event = job.events[-1] if job.events and isinstance(job.events[-1], dict) else {}
            category = event.get("error_category") if event.get("state") == state.value else None
            if not isinstance(category, str):
                category = None
            code, exit_code, recoverable, required_action = _classify_error(
                RuntimeError(message), category=category, retry_after=event.get("retry_after"),
            )
            error = AgentError(
                code=code, message=message[:2000], recoverable=recoverable,
                required_action=required_action, details={"category": category or code.value},
            )
            blocked = exit_code in {AgentExitCode.READINESS, AgentExitCode.TRANSIENT_PROVIDER}
            return AgentStatus.BLOCKED if blocked else AgentStatus.FAILED, error, exit_code
        return AgentStatus.RUNNING, None, AgentExitCode.SUCCESS

    def _durable(self, request: AgentRequest, cfg: dict[str, Any]) -> AgentDispatch:
        from nyx_ai_translator.agent.jobs import bounded_job_public

        action = request.action
        payload = request.payload
        with self._job_manager_factory() as manager, ExitStack() as scope:
            policy = self._path_policy
            reused = False
            if action == AgentAction.START:
                job, reused = manager.start(
                    payload,
                    idempotency_key=request.idempotency_key,
                )
            else:
                allowed = {"job_id"}
                if action in {AgentAction.ARTIFACTS, AgentAction.REPORT}:
                    allowed.update({"offset", "limit"})
                    offset, limit = payload.get("offset", 0), payload.get("limit", 200)
                    if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= 200:
                        raise ValueError("artifact offset must be non-negative and limit must be between 1 and 200")
                if action == AgentAction.WAIT:
                    allowed.add("timeout_seconds")
                if action == AgentAction.RETRY:
                    allowed.add("selected_inputs")
                _reject_unknown(payload, allowed, action)
                job_id = payload.get("job_id")
                if not isinstance(job_id, str) or not job_id.strip():
                    raise ValueError("job_id is required")
                owner = GuiJobService.stored_owner(manager.db_path, job_id)
                if owner is None:
                    raise ValueError("job not found")
                stored, run_id = owner
                policy = policy.for_owner(stored)
                scope.enter_context(policy.active())
                if action in {AgentAction.PAUSE, AgentAction.CONTINUE, AgentAction.CANCEL, AgentAction.RETRY}:
                    policy.check_job(stored, run_id=run_id)
                if action == AgentAction.STATUS:
                    job = manager.get(job_id)
                elif action == AgentAction.WAIT:
                    job = manager.wait(job_id, float(payload.get("timeout_seconds", 10.0)))
                elif action == AgentAction.PAUSE:
                    job = manager.pause(job_id)
                elif action == AgentAction.CONTINUE:
                    job = manager.continue_job(job_id)
                elif action == AgentAction.CANCEL:
                    job = manager.cancel(job_id)
                elif action == AgentAction.RETRY:
                    selected = payload.get("selected_inputs")
                    if selected is not None and not isinstance(selected, list):
                        raise ValueError("selected_inputs must be an array")
                    if selected:
                        source_root = policy.resolve(stored.get("input_path"), label="retry folder")
                        if not source_root.is_dir():
                            raise ValueError(
                                "selected input retry requires a folder job"
                            )
                        selected = [
                            str(
                                policy.resolve(
                                    item,
                                    label="selected retry input",
                                    base=source_root,
                                    must_exist=True,
                                )
                            )
                            for item in selected
                        ]
                        if any(not Path(item).is_relative_to(source_root) for item in selected):
                            raise AgentPathNotAllowedError("Selected retry input is outside the job folder")
                    job, reused = manager.retry(
                        job_id,
                        idempotency_key=request.idempotency_key,
                        selected_inputs=selected,
                    )
                elif action in {AgentAction.ARTIFACTS, AgentAction.REPORT}:
                    job = manager.get(job_id)
                else:
                    raise ValueError(f"unsupported durable action: {action.value}")

            historical = isinstance(job, HistoricalJob)
            if not historical:
                policy = policy.intersect(job._agent_policy)
            policy.resolve(
                job.input_path if historical else job.spec.input_path,
                label="stored job input path",
            )
            if historical:
                if action in {AgentAction.ARTIFACTS, AgentAction.REPORT}:
                    status, error, exit_code = AgentStatus.COMPLETED, None, AgentExitCode.SUCCESS
                else:
                    status, exit_code = AgentStatus.BLOCKED, AgentExitCode.REQUEST_OR_INPUT
                    error = AgentError(
                        code=AgentErrorCode.INVALID_INPUT, message=job.public()["message"],
                        recoverable=False, required_action={"type": "submit_new_job"},
                    )
            else:
                status, error, exit_code = self._job_status(job, collect_secret_values(cfg))
            if action in {
                AgentAction.START,
                AgentAction.PAUSE,
                AgentAction.CONTINUE,
                AgentAction.CANCEL,
                AgentAction.RETRY,
            } and status == AgentStatus.RUNNING:
                status = AgentStatus.ACCEPTED
            artifacts: list[AgentArtifact] = []
            result: dict[str, Any] = {
                "job": bounded_job_public(job),
                "idempotency_reused": reused,
            }
            if action in {AgentAction.ARTIFACTS, AgentAction.REPORT}:
                paths = manager.artifact_paths(job)
                skipped_artifacts: list[str] = []
                count = 0
                for name, path in paths.items():
                    try:
                        if policy.resolve(path, label="stored artifact").is_file():
                            if not isinstance(job, HistoricalJob) and not job.valid_artifact(name, path):
                                continue
                            if offset <= count < offset + limit:
                                artifacts.append(_artifact(name, path, policy))
                            count += 1
                    except AgentPathNotAllowedError:
                        skipped_artifacts.append(str(name))
                result.update(artifact_count=count, offset=offset, limit=limit, has_more=offset + limit < count)
                if skipped_artifacts:
                    result["artifacts_omitted_by_path_policy"] = sorted(
                        skipped_artifacts
                    )
            if action == AgentAction.REPORT:
                if job.report_path is None:
                    raise ValueError("job report is not available")
                policy.enforce_artifact_path(
                    job.report_path,
                    label="report artifact",
                )
                report_path, report = manager.read_report(job)
                result["report_path"] = str(report_path.resolve())
                result["report"] = report
            warnings = (
                ["Job completed with QA warnings"]
                if job.state == JobState.COMPLETED_WITH_WARNINGS
                else []
            )
            if not historical and action == AgentAction.RETRY and job._resume.get("warning"):
                warnings.append(job._resume["warning"])
            return AgentDispatch(
                result=result,
                artifacts=artifacts,
                usage={} if historical else dict(job.usage),
                warnings=[job.warning] if historical else warnings,
                path_policy=policy,
                status=status,
                error=error,
                exit_code=exit_code,
            )

    @staticmethod
    def _provider_name(payload: dict[str, Any]) -> str:
        provider = payload.get("provider")
        if not isinstance(provider, str) or not provider.strip():
            raise ValueError("provider is required")
        return provider.strip()

    def _capabilities(self) -> dict[str, Any]:
        return {
            "agent_schema_version": 1,
            "actions": [
                action.value for action in AgentAction
            ],
            "schemas": {
                "request": AGENT_REQUEST_SCHEMA,
                "result": AGENT_RESULT_SCHEMA,
                "event": AGENT_EVENT_SCHEMA,
            },
            "input_formats": sorted(core.SUPPORTED_SUBTITLES | core.IMAGE_SUBTITLE_EXTENSIONS | core.VIDEO_EXTENSIONS),
            "transport": {"stdout": "one JSON result", "progress": "stderr", "events": "optional JSONL"},
            "path_policy": self._path_policy.public_summary(),
            "agent_assisted": {
                "provider": "agent_assisted",
                "requires_provider_api_key": False,
                "requires_authenticated_agent_session": True,
                "nyx_reads_agent_credentials": False,
                "workflow": ["start", "agent-batch", "submit-agent-batch", "wait", "artifacts"],
            },
            "projects": {
                "job_field": "project_path",
                "read_only_actions": [
                    AgentAction.PROJECT_INSPECT.value,
                    AgentAction.PROJECT_TERMINOLOGY.value,
                    AgentAction.PROJECT_CONSISTENCY.value,
                    AgentAction.PROJECT_COMPARISONS.value,
                ],
                "agent_may_approve_terminology": False,
            },
        }

    def _project_store(self, payload: dict[str, Any], *, preview: bool = False) -> ProjectStore:
        raw = payload.get("project_path")
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("project_path is required")
        path = self._path_policy.resolve(
            raw, label="project path", must_exist=True,
        )
        self._path_policy.check_project(path)
        return ProjectStore.open(path, preview=preview)

    def prepare_payload(self, action: AgentAction, payload: dict[str, Any]) -> dict[str, Any]:
        """Bind explicit options first, then validate the paths the job will actually use."""
        result = self._path_policy.normalize_payload(action, payload)
        if action in {AgentAction.ESTIMATE, AgentAction.TRANSLATE, AgentAction.START}:
            if action == AgentAction.ESTIMATE and "target_language" in result:
                result.setdefault("target_languages", [result.pop("target_language")])
            if result.get("project_path"):
                preview = action == AgentAction.ESTIMATE or result.get("estimate_only") is True
                result = ProjectStore.open(Path(result["project_path"]), preview=preview).bind_job_payload(result)
                result = self._path_policy.normalize_payload(action, result)
            self._path_policy.check_databases(result)
        return result

    def _project_read(
        self, action: AgentAction, payload: dict[str, Any]
    ) -> dict[str, Any]:
        allowed = {"project_path", "kind", "status", "query", "limit"}
        _reject_unknown(payload, allowed, action)
        store = self._project_store(payload, preview=action == AgentAction.PROJECT_TERMINOLOGY)
        limit = int(payload.get("limit", 100))
        if not 1 <= limit <= 200:
            raise ValueError("project result limit must be between 1 and 200")
        if action == AgentAction.PROJECT_INSPECT:
            manifest = store.load()
            return {
                "project": manifest.as_dict(),
                "path": str(store.path),
                "doctor": store.doctor(),
                "jobs": store.jobs()[:limit],
                "jobs_truncated": len(store.jobs()) > limit,
            }
        if action == AgentAction.PROJECT_TERMINOLOGY:
            kind = str(payload.get("kind") or "glossary")
            manager = TerminologyManager(store)
            rows = (
                [entry.as_dict() for entry in manager.glossary_entries(
                    query=str(payload.get("query") or ""),
                    status=str(payload.get("status") or "") or None,
                )]
                if kind == "glossary"
                else manager.memory_entries(
                    query=str(payload.get("query") or ""),
                    status=str(payload.get("status") or "") or None,
                )
                if kind == "memory"
                else None
            )
            if rows is None:
                raise ValueError("project terminology kind must be glossary or memory")
            return {
                "kind": kind, "rows": rows[:limit],
                "truncated": len(rows) > limit,
                "read_only": True,
                "approval_requires_user": True,
            }
        if action == AgentAction.PROJECT_CONSISTENCY:
            rows = ConsistencyAuditor(store).findings(
                status=str(payload.get("status") or "") or None
            )
            return {"findings": rows[:limit], "truncated": len(rows) > limit}
        rows = ComparisonManager(store).get()
        return {"comparisons": rows[:min(limit, 50)], "truncated": len(rows) > min(limit, 50)}

    def _check_exchange_owner(self, job_id: str) -> tuple[bool, AgentPathPolicy]:
        """Only a single matching durable owner can authorize a restricted exchange."""
        from nyx_ai_translator.agent.jobs import default_agent_job_db

        if self._custom_job_manager:
            with self._job_manager_factory() as manager:
                database = manager.db_path
        else:
            database = default_agent_job_db()
        owners = {path: owner for path in {database, core.config_dir() / "gui-jobs.sqlite3"}
                  if (owner := GuiJobService.stored_owner(path, job_id)) is not None}
        restricted = self._path_policy.enabled or any("_agent_roots" in job for job, _ in owners.values())
        if len(owners) > 1 or (restricted and not owners):
            raise AgentPathNotAllowedError("No unique authorized job owns this exchange")
        policy = self._path_policy
        for payload, run_id in owners.values():
            policy = self._path_policy.for_owner(payload)
            policy.check_job(payload, run_id=run_id)
            try:
                spec, _, _, route = GuiJobService._decode_spec(payload)
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
                spec = None
            if spec is None or spec.estimate_only:
                if not policy.enabled:
                    with self._exchange_factory() as exchange:
                        exchange.cancel_registered_job(job_id)
                raise InvalidJobOption("This saved job cannot exchange dialogue. Submit a valid new job.")
            provider = (route or {}).get("provider", spec.provider)
            if core.normalize_provider_alias(provider) != "agent_assisted":
                raise AgentPathNotAllowedError("Job does not own an agent exchange")
        return database in owners, policy

    def _agent_batch(self, payload: dict[str, Any]) -> AgentDispatch:
        _reject_unknown(payload, {"job_id"}, AgentAction.AGENT_BATCH)
        job_id = payload.get("job_id")
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValueError("job_id is required")
        job_id = job_id.strip()
        wake, policy = self._check_exchange_owner(job_id)
        with self._exchange_factory() as exchange:
            batch = exchange.next_batch(job_id)
            summary = exchange.job_summary(job_id)
        if batch is None and wake and summary["submitted"] and summary["state"] == "active":
            with self._job_manager_factory() as manager:
                manager.wake_agent_assisted(job_id)
        if batch is None:
            exchange_state = summary["state"]
            if exchange_state == "completed":
                return _completed(
                    {"batch": None, "exchange": summary},
                    usage={"provider_requests": 0},
                )
            if exchange_state == "cancelled":
                return AgentDispatch(
                    result={"batch": None, "exchange": summary},
                    artifacts=[],
                    usage={"provider_requests": 0},
                    warnings=[],
                    status=AgentStatus.CANCELLED,
                    exit_code=AgentExitCode.CANCELLED,
                )
            if exchange_state == "failed":
                return AgentDispatch(
                    result={"batch": None, "exchange": summary},
                    artifacts=[],
                    usage={"provider_requests": 0},
                    warnings=[],
                    status=AgentStatus.FAILED,
                    error=AgentError(
                        code=AgentErrorCode.TRANSLATION_FAILED,
                        message="Agent-assisted job failed",
                        recoverable=True,
                        required_action={"type": "inspect_job_then_retry"},
                    ),
                    exit_code=AgentExitCode.TRANSLATION_OR_QA,
                )
            return AgentDispatch(
                result={
                    "batch": None,
                    "exchange": summary,
                    "retry_after_seconds": 0.5,
                },
                artifacts=[],
                usage={"provider_requests": 0},
                warnings=[],
                status=AgentStatus.RUNNING,
            )
        return AgentDispatch(
            result={"exchange": summary},
            pending_batch=batch,
            path_policy=policy,
            warnings=[],
            artifacts=[],
            usage={"provider_requests": 0},
        )

    def _submit_agent_batch(self, payload: dict[str, Any], secrets: list[str]) -> dict[str, Any]:
        _reject_unknown(
            payload,
            {"job_id", "batch_id", "translations"},
            AgentAction.SUBMIT_AGENT_BATCH,
        )
        job_id = payload.get("job_id")
        batch_id = payload.get("batch_id")
        translations = payload.get("translations")
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValueError("job_id is required")
        if not isinstance(batch_id, str) or not batch_id.strip():
            raise ValueError("batch_id is required")
        if not isinstance(translations, dict):
            raise ValueError("translations must be an object")
        job_id = job_id.strip()
        wake, policy = self._check_exchange_owner(job_id)
        wire_id = batch_id.strip()

        def check_batch(batch: AgentTranslationBatch) -> None:
            if _exchange_id(batch, policy, secrets) != wire_id:
                raise ValueError("Stale agent-assisted batch. Fetch the current batch before submitting.")

        with self._exchange_factory() as exchange:
            result = exchange.submit(
                job_id=job_id,
                batch_id=wire_id.removesuffix(_CORRECTED_BATCH),
                translations=translations,
                check_batch=check_batch,
            )
        result["batch_id"] = wire_id
        worker_relaunched = False
        if wake and self._check_exchange_owner(job_id)[0]:
            with self._job_manager_factory() as manager:
                worker_relaunched = manager.wake_agent_assisted(job_id)
        result["worker_relaunched"] = worker_relaunched
        return result

    @staticmethod
    def _inspect(payload: dict[str, Any]) -> dict[str, Any]:
        path = _require_path(payload)
        if path.is_dir():
            recursive = bool(payload.get("recursive", False))
            # One listing per directory (no per-file stat/resolve calls over SMB).
            index = core.FolderIndex(path, recursive)
            supported = core.SUPPORTED_SUBTITLES | core.IMAGE_SUBTITLE_EXTENSIONS | core.VIDEO_EXTENSIONS
            files = sorted(
                str(item)
                for item in index.all_files()
                if item.suffix.casefold() in supported
            )
            visible_files = files[:AGENT_FOLDER_FILE_LIMIT]
            result: dict[str, Any] = {
                "input_type": "folder",
                "path": str(path),
                "recursive": recursive,
                "supported_file_count": len(files),
                "files": visible_files,
                "files_truncated": len(files) > len(visible_files),
            }
            if payload.get("target_language"):
                # Same decision a folder job makes (core.translate_folder), file by file.
                target = str(payload["target_language"])
                policy = str(payload.get("existing_subtitles") or core.DEFAULT_EXISTING_SUBTITLE_POLICY)
                plan = core.plan_folder_inputs(
                    path, target, recursive=recursive,
                    source_language=str(payload.get("source_language") or "auto"), index=index,
                )
                not_queued = plan.not_queued()
                decisions = []
                for name in visible_files:
                    item = Path(name)
                    if core.is_translated_target_file(item, target):
                        continue
                    suffix = item.suffix.casefold()
                    ext = suffix if suffix in core.SUPPORTED_SUBTITLES else ".srt" if suffix in core.IMAGE_SUBTITLE_EXTENSIONS else None
                    decision = core.existing_subtitle_decision(
                        item, target, ext, policy, siblings=index.files_in(item.parent),
                        bilingual=payload.get("bilingual", False))
                    decisions.append({"path": name, "skip": decision.skip,
                                      "existing_path": str(decision.path) if decision.path else None,
                                      "reason": decision.reason,
                                      # One source per episode; pass selected_inputs to add another.
                                      "queued": item not in not_queued,
                                      "queue_reason": not_queued.get(item, "used for this episode")})
                # Not "files": the path scrubber treats that key as a list of bare paths.
                result["existing_subtitles"] = {"policy": policy, "target_language": target, "decisions": decisions}
            return result
        suffix = path.suffix.casefold()
        common = {"path": str(path), "extension": suffix, "size_bytes": path.stat().st_size}
        if suffix in core.SUPPORTED_SUBTITLES:
            decoded = read_subtitle_text(path, override=payload.get("input_encoding"))
            document = checked_document(decoded, suffix)
            return {
                **common,
                "input_type": "subtitle",
                "format": document.format,
                "cue_count": len(document.cues) or len(document.units),
                "text_unit_count": len(document.units),
                "warnings": document.parse_warnings,
                "replacement_character_count": decoded.text.count("\ufffd"),
                "requires_ocr": False,
            }
        if suffix in core.IMAGE_SUBTITLE_EXTENSIONS:
            return {
                **common,
                "input_type": "image-subtitle",
                "format": "pgs",
                "requires_ocr": True,
                "ocr_language_source": "user-confirmed",
            }
        if suffix in core.VIDEO_EXTENSIONS:
            tracks = core.ffprobe_subtitle_tracks(path)
            playback_probe = probe_media(path)
            discovery = discover_subtitles(
                path,
                preferred_languages=[str(payload["source_language"])] if payload.get("source_language") else None,
                probe_func=lambda _path: tracks,
            )
            return {
                **common,
                "input_type": "video",
                "subtitle_track_count": len(tracks),
                **core.media_probe.recommendation(tracks, str(payload.get("source_language") or "auto")),
                "tracks": [dataclasses.asdict(track) | {"kind": track.kind} for track in tracks],
                "requires_track_selection": len(tracks) > 1,
                "playback_review": {
                    "route": choose_playback_route(path, playback_probe),
                    "media": playback_probe.public(),
                    "discovery": discovery.public(),
                    "save_behavior": "separate-reviewed-copy",
                    "provider_requests": 0,
                },
            }
        raise ValueError(f"unsupported input format: {suffix or '(none)'}")

    def _estimate(
        self,
        payload: dict[str, Any],
        cfg: dict[str, Any],
        progress: ProgressCallback | None,
    ) -> dict[str, Any]:
        path = _require_path(payload)
        spec = GuiJobSpec.from_request(payload)
        estimate_input_mode(path, spec.input_mode)
        if spec.selected_inputs or spec.resume_run:
            raise ValueError("The estimate action accepts one file, not a folder batch.")
        configured = GuiJobService._configured_copy(spec, cfg)
        with core.prepare_estimate_input(
            path,
            configured,
            source_language=spec.source_language, track_choice=spec.track,
            preferred_languages=list(spec.subtitle_languages),
            progress=progress,
        ) as prepared:
            estimate = core.estimate_file(
                prepared.path,
                spec.price_input_per_million,
                spec.price_output_per_million,
                prepared.input_encoding,
                quality=spec.quality,
                batch_token_budget=spec.batch_tokens,
                cfg=core._ocr_input_config(configured, prepared) if prepared.origin == "ocr" else configured,
                provider=spec.provider, source_language=spec.source_language, targets=spec.target_languages,
                resume=spec.resume, checkpoint_dir=Path(spec.checkpoint_dir) if spec.checkpoint_dir else None,
                media_path=path, metadata_language=prepared.language,
            )
            temporary = prepared.workspace is not None
            estimate["prepared_input_temporary"] = temporary
            estimate["prepared_input_path"] = "" if temporary else str(prepared.path.resolve())
        return estimate

    def _translate(
        self,
        payload: dict[str, Any],
        cfg: dict[str, Any],
        progress: ProgressCallback | None,
    ) -> tuple[dict[str, Any], list[AgentArtifact], dict[str, Any], list[str]]:
        spec = GuiJobSpec.from_request(payload)
        if spec.estimate_only:
            raise ValueError("translate cannot run with estimate_only=true. Use the estimate action instead.")
        if core.provider_routing.resolve_provider(spec.provider, cfg) == "agent_assisted":
            raise RuntimeError(
                "agent assistance required: synchronous translate cannot wait for "
                "the same agent to fetch a batch; use durable start instead"
            )
        if spec.input_mode == "folder":
            raise ValueError("synchronous translate supports one file; use Gate 2 start for folders")
        path = _require_path(payload)
        usage = ProviderUsage()
        artifacts: list[AgentArtifact] = []
        target_results: list[dict[str, Any]] = []
        warnings: list[str] = []
        used_keys: set[str] = set()
        configured = GuiJobService._configured_copy(spec, cfg)
        configured = core.warn_legacy_pack(configured, progress or warnings.append)
        GuiJobService.preflight_targets(spec, path, configured, spec.provider, spec.target_languages)
        for target in spec.target_languages:
            target_cfg, target_usage = GuiJobService.target_context(spec, configured)
            key = publication.target_key(target, used_keys)
            trace: dict[str, Any] = {}
            review_csv: bool | Path = spec.review_csv
            if spec.review_csv and spec.artifact_directory:
                safe_target = re.sub(r"[^A-Za-z0-9._-]+", "-", target).strip("-.") or "target"
                review_csv = Path(spec.artifact_directory).expanduser().resolve() / (
                    f"{path.stem}.{safe_target}.review.csv"
                )
            try:
                with publication.collect(review_csv if isinstance(review_csv, Path) else None) as evidence:
                    output = self._translator(
                        path,
                        spec.source_language,
                        target,
                        spec.provider,
                        target_cfg,
                        track_choice=spec.track,
                        preferred_languages=list(spec.subtitle_languages),
                        overwrite=spec.overwrite,
                        resume=spec.resume,
                        checkpoint_dir=Path(spec.checkpoint_dir).expanduser().resolve() if spec.checkpoint_dir else None,
                        review_csv=review_csv,
                        progress=progress,
                        trace=trace,
                        usage=target_usage,
                    )
            except OSError as exc:
                failure = core._publication_failure(exc, trace.get("source_units"))
                if failure is None:
                    raise
                usage.merge(target_usage)
                raise _SaveFailure(exc, usage, {**failure, "target": target}) from exc
            usage.merge(target_usage)
            output_artifact = _artifact(
                f"subtitle-{key}",
                output,
                self._path_policy,
            )
            artifacts.append(output_artifact)
            for kind in ("review", "glossary"):
                if kind in evidence.paths:
                    try:
                        artifacts.append(_artifact(f"{kind}-{key}", evidence.paths[kind], self._path_policy))
                    except AgentPathNotAllowedError:
                        warnings.append(f"A {kind} artifact was omitted by the allowed-root policy")
            if trace.get("track_warning"):
                warnings.append(trace["track_warning"])
            retained = (trace.get("best_review") or {}).get("review_source")
            if retained and Path(retained).is_file() and Path(retained) != path:
                try:
                    artifacts.append(_artifact(f"review-source-{key}", Path(retained), self._path_policy))
                except AgentPathNotAllowedError:
                    warnings.append("A review source was omitted by the allowed-root policy")
            extracted = trace.get("extracted_path")
            if extracted and Path(str(extracted)).is_file():
                try:
                    artifacts.append(
                        _artifact(
                            "extracted-source",
                            Path(str(extracted)),
                            self._path_policy,
                        )
                    )
                except AgentPathNotAllowedError:
                    warnings.append(
                        "An internal extracted-source artifact was omitted by the allowed-root policy"
                    )
            for name, value in ((trace.get("ocr") or {}).get("artifacts") or {}).items():
                candidate = Path(str(value))
                if candidate.is_file():
                    try:
                        artifacts.append(
                            _artifact(
                                f"ocr-{str(name).replace('_', '-')}",
                                candidate,
                                self._path_policy,
                            )
                        )
                    except AgentPathNotAllowedError:
                        warnings.append(
                            "An internal OCR artifact was omitted by the allowed-root policy"
                        )
            target_warnings = list(dict.fromkeys(_qa_warnings(trace) + evidence.warnings))
            if review_notice := (trace.get("review_incomplete") or {}).get("message"):
                target_warnings = list(dict.fromkeys([review_notice, *target_warnings]))
                if review_notice not in warnings:
                    warnings.insert(0, review_notice)
            warnings.extend(item for item in target_warnings if item not in warnings)
            if notice := trace.get("checkpoint_notice"):
                target_warnings.insert(0, notice)
                if notice not in warnings:
                    warnings.insert(0, notice)  # Keep the charge notice ahead of the envelope's QA warning limit.
            target_results.append(
                {
                    "target_language": target,
                    "output_path": str(output.resolve()),
                    "trace": trace,
                    "warnings": target_warnings,
                }
            )
        return (
            {
                "input_path": str(path),
                "provider": spec.provider,
                "model": spec.model,
                "source_language": spec.source_language,
                "targets": target_results,
            },
            artifacts,
            usage.as_dict(),
            warnings,
        )
