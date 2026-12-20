"""Strict JSON command line interface for local agents and automation."""

from __future__ import annotations

import argparse
from contextlib import nullcontext
from dataclasses import replace
import json
from pathlib import Path
import re
import sys
import threading
import time
import uuid
from typing import Any, ContextManager, Never, Sequence, TextIO

from nyx_ai_translator import core
from nyx_ai_translator.storage.publication import event_stream
from nyx_ai_translator.agent.contracts import (
    AGENT_MAX_REQUEST_BYTES,
    AgentAction,
    AgentEnvelope,
    AgentError,
    AgentErrorCode,
    AgentExitCode,
    AgentRequest,
    AgentStatus,
    AgentEvent,
)
from nyx_ai_translator.agent.security import (
    AgentEventsExistError,
    AgentPathNotAllowedError,
    AgentPathPolicy,
    AgentUnsafePathError,
)
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.diagnostics import configure_diagnostics, default_log_directory
from nyx_ai_translator.security import collect_secret_values, redact_text
from nyx_ai_translator.subtitle_encoding import read_subtitle_text


class AgentCliError(ValueError):
    """Argument or request decoding error that must become a JSON envelope."""


class _InvalidInput(ValueError):
    """Invalid action input detected before preparing an event stream."""


_IDENTITY = ("request_id", "idempotency_key", "events_jsonl")


def _single_value(name: str, values: Sequence[str | None]) -> str | None:
    supplied = {v.strip() for v in values if v is not None}
    if len(supplied) > 1:
        raise AgentCliError(f"conflicting values for --{name.replace('_', '-')}")
    return next(iter(supplied), None)


class _Parser(argparse.ArgumentParser):
    def parse_args(self, args=None, namespace=None):
        parsed = super().parse_args(args, namespace)
        # Subparsers populate a separate namespace. Keep both sets until all
        # occurrences have been checked, including repeats on the same side.
        values = vars(parsed)
        for key in _IDENTITY:
            before = values.pop("parent_" + key, None) or []
            values[key] = _single_value(key, before + (values.get(key) or []))
        parsed.request = _single_value("request", parsed.request or [])
        return parsed

    def error(self, message: str) -> Never:
        raise AgentCliError(message)

    def exit(self, status: int = 0, message: str | None = None) -> Never:
        raise AgentCliError((message or "help requested").strip())


def _add_identity(parser: argparse.ArgumentParser, *, parent: bool = False) -> None:
    for key in _IDENTITY:
        parser.add_argument("--" + key.replace("_", "-"), action="append",
                            dest=("parent_" if parent else "") + key)


def _add_input(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input", dest="input_path", required=True)
    parser.add_argument("--recursive", action="store_true")


def _add_job_options(parser: argparse.ArgumentParser, *, translation: bool) -> None:
    _add_input(parser)
    parser.add_argument("--project", dest="project_path")
    parser.add_argument("--input-mode", choices=("auto", "subtitle", "video", "folder"), default="auto")
    parser.add_argument("--from", dest="source_language")
    parser.add_argument("--to", dest="target_languages", action="append")
    parser.add_argument("--provider",
                        help="translation route, e.g. openrouter, agent:codex or agent:claude "
                             "(Claude Code: tested on Windows; other platforms not tested)")
    parser.add_argument("--model")
    parser.add_argument("--track", default="auto")
    parser.add_argument("--subtitle-lang", dest="subtitle_languages", action="append")
    parser.add_argument("--quality", choices=("fast", "balanced", "refined", "best"))
    parser.add_argument("--rtl-inline-style-cleanup", choices=core.RTL_INLINE_STYLE_CLEANUP_MODES)
    parser.add_argument("--best-review-model", default="", help="explicit OpenRouter reviewer ID; no automatic upgrade")
    parser.add_argument("--full-review", action="store_true",
                        help="second opinion on every cue by an OpenRouter reviewer after translating (extra cost; "
                             "suggestions only)")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--ocr", action="store_true")
    parser.add_argument("--ocr-language", default="auto")
    parser.add_argument("--artifact-directory")
    if translation:
        parser.add_argument("--existing-subtitles", choices=("nyx-only", "any-valid", "never-skip"))
        parser.add_argument("--resume", action="store_true")
        parser.add_argument("--review-csv", action="store_true")
        parser.add_argument("--report-json", action="store_true")


def _parser() -> _Parser:
    parser = _Parser(prog="nyx-translator agent", add_help=False)
    parser.add_argument("--request", action="append", help="read a complete request JSON object from a file or '-' for stdin")
    _add_identity(parser, parent=True)
    subparsers = parser.add_subparsers(dest="action")
    edit = subparsers.add_parser("review-edit", add_help=False)
    _add_identity(edit)
    edit.add_argument("--input-path", required=True)
    edit.add_argument("--operation", choices=("preview", "apply"), default="preview")
    edit.add_argument("--find", required=True)
    edit.add_argument("--replacement", required=True)
    edit.add_argument("--cue-id", dest="cue_ids", action="append", required=True)
    edit.add_argument("--whole-word", action="store_true")
    edit.add_argument("--expected-preview")
    edit.add_argument("--output-path")
    suggest = subparsers.add_parser("memory-suggest", add_help=False)
    _add_identity(suggest)
    suggest.add_argument("--memory-path", required=True)
    suggest.add_argument("--source-text", required=True)
    suggest.add_argument("--source-language", required=True)
    suggest.add_argument("--target-language", required=True)
    for action in ("capabilities", "requirements", "providers"):
        child = subparsers.add_parser(action, add_help=False)
        _add_identity(child)
    inspect = subparsers.add_parser("inspect", add_help=False)
    _add_identity(inspect)
    _add_input(inspect)
    inspect.add_argument("--to", dest="target_language")
    inspect.add_argument("--existing-subtitles", choices=("nyx-only", "any-valid", "never-skip"))
    estimate = subparsers.add_parser("estimate", add_help=False)
    _add_identity(estimate)
    _add_job_options(estimate, translation=False)
    translate = subparsers.add_parser("translate", add_help=False)
    _add_identity(translate)
    _add_job_options(translate, translation=True)
    start = subparsers.add_parser("start", add_help=False)
    _add_identity(start)
    _add_job_options(start, translation=True)
    for action in ("status", "pause", "continue", "cancel", "artifacts", "report"):
        child = subparsers.add_parser(action, add_help=False)
        _add_identity(child)
        child.add_argument("--job-id", required=True)
        if action in {"artifacts", "report"}:
            child.add_argument("--offset", type=int, default=0)
            child.add_argument("--limit", type=int, default=200)
    wait = subparsers.add_parser("wait", add_help=False)
    _add_identity(wait)
    wait.add_argument("--job-id", required=True)
    wait.add_argument("--timeout-seconds", type=float, default=10.0)
    retry = subparsers.add_parser("retry", add_help=False)
    _add_identity(retry)
    retry.add_argument("--job-id", required=True)
    retry.add_argument("--selected-input", dest="selected_inputs", action="append")
    agent_batch = subparsers.add_parser("agent-batch", add_help=False)
    _add_identity(agent_batch)
    agent_batch.add_argument("--job-id", required=True)
    submit_agent_batch = subparsers.add_parser("submit-agent-batch", add_help=False)
    _add_identity(submit_agent_batch)
    submit_agent_batch.add_argument("--job-id", required=True)
    submit_agent_batch.add_argument("--batch-id", required=True)
    submit_agent_batch.add_argument(
        "--translations-json",
        required=True,
        help="inline JSON object or UTF-8 JSON file mapping every requested cue ID to its translated string",
    )
    for action in ("provider-health", "models"):
        child = subparsers.add_parser(action, add_help=False)
        _add_identity(child)
        child.add_argument("--provider", required=True,
                           help="translation route, e.g. openrouter or agent:claude "
                                "(Claude Code: tested on Windows; other platforms not tested)")
        if action == "models":
            child.add_argument("--sort")
            child.add_argument("--offset", type=int, default=0)
            child.add_argument("--limit", type=int, default=50)
    project_inspect = subparsers.add_parser("project-inspect", add_help=False)
    _add_identity(project_inspect)
    project_inspect.add_argument("--project", dest="project_path", required=True)
    for action in ("project-terminology", "project-consistency", "project-comparisons"):
        child = subparsers.add_parser(action, add_help=False)
        _add_identity(child)
        child.add_argument("--project", dest="project_path", required=True)
        child.add_argument("--status")
        child.add_argument("--limit", type=int, default=100)
        if action == "project-terminology":
            child.add_argument("--kind", choices=("glossary", "memory"), default="glossary")
            child.add_argument("--query")
    return parser


def _request_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Do not let JSON's last-key-wins behavior silently change an identity."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result and json.dumps(result[key], sort_keys=True) != json.dumps(value, sort_keys=True):
            label = key if key in ("request_id", "idempotency_key") else "duplicate JSON field"
            raise AgentCliError(f"conflicting values for {label}")
        result[key] = value
    return result


def _read_request(
    source: str,
    stdin: TextIO,
    path_policy: AgentPathPolicy,
) -> AgentRequest:
    if source == "-":
        text = stdin.read(AGENT_MAX_REQUEST_BYTES + 1)
    else:
        path = path_policy.resolve(
            source,
            label="agent request file",
            must_exist=True,
        )
        if path.stat().st_size > AGENT_MAX_REQUEST_BYTES:
            raise AgentCliError("agent request exceeds maximum encoded size")
        text = read_subtitle_text(path).text
    if len(text.encode("utf-8")) > AGENT_MAX_REQUEST_BYTES:
        raise AgentCliError("agent request exceeds maximum encoded size")
    try:
        value = json.loads(text, object_pairs_hook=_request_object)
    except json.JSONDecodeError as exc:
        raise AgentCliError(f"invalid request JSON: {exc.msg}") from exc
    if not isinstance(value, dict):
        raise AgentCliError("agent request JSON must be an object")
    return AgentRequest.from_mapping(value)


def _parse_translations_json(
    raw_value: str,
    path_policy: AgentPathPolicy,
) -> dict[str, object]:
    candidate = str(raw_value).strip()
    if not candidate:
        raise AgentCliError("translations JSON is required")
    if candidate.startswith("{"):
        text = candidate
    else:
        source = candidate[1:] if candidate.startswith("@") else candidate
        path = path_policy.resolve(
            source,
            label="translations JSON file",
            must_exist=True,
        )
        if path.stat().st_size > AGENT_MAX_REQUEST_BYTES:
            raise AgentCliError("translations JSON exceeds maximum encoded size")
        text = read_subtitle_text(path).text
    if len(text.encode("utf-8")) > AGENT_MAX_REQUEST_BYTES:
        raise AgentCliError("translations JSON exceeds maximum encoded size")
    try:
        translations = json.loads(text, object_pairs_hook=_request_object)
    except json.JSONDecodeError as exc:
        raise AgentCliError(f"invalid translations JSON: {exc.msg}") from exc
    if not isinstance(translations, dict):
        raise AgentCliError("translations JSON must be an object")
    return translations


def _request_from_args(
    namespace: argparse.Namespace,
    path_policy: AgentPathPolicy,
) -> AgentRequest:
    values = vars(namespace).copy()
    action = values.pop("action", None)
    values.pop("request", None)
    request_id = values.pop("request_id", None)
    idempotency_key = values.pop("idempotency_key", None)
    values.pop("events_jsonl", None)
    if not action:
        raise AgentCliError("an action or --request is required")
    payload = {key: value for key, value in values.items()
               if value is not None and value is not False and value != []}
    if action == "submit-agent-batch":
        translations_json = payload.pop("translations_json")
        payload["translations"] = _parse_translations_json(
            translations_json,
            path_policy,
        )
    if action in {"estimate", "translate", "start"}:
        payload["ocr"] = {
            "enabled": bool(values.get("ocr")),
            "language": values.get("ocr_language") or "auto",
        }
        payload.pop("ocr_language", None)
        if action != "start":
            payload.pop("recursive", None)
    return AgentRequest(
        action=AgentAction(action),
        payload=payload,
        request_id=request_id,
        idempotency_key=idempotency_key,
    )


def _check_event_output(events: Path, action: AgentAction, payload: dict[str, Any]) -> None:
    """Keep a fresh event file separate from outputs planned by this invocation."""
    from nyx_ai_translator.gui.contracts import GuiJobSpec

    def reserve(path: Path) -> None:
        if events.is_relative_to(path.expanduser().resolve()):
            raise AgentUnsafePathError("Choose an events path separate from the planned job output.")

    if action == AgentAction.REVIEW_EDIT and payload.get("output_path"):
        reserve(Path(payload["output_path"]))
    if action not in (AgentAction.TRANSLATE, AgentAction.START):
        return
    # A normal JSONL name outside a potential output needs no job planning.
    suffixes = core.SUPPORTED_SUBTITLES | {".json", ".csv", ".html", ".sqlite3", ".sqlite3-wal", ".sqlite3-shm", ".sqlite3-journal"}
    if not any(part.suffix.lower() in suffixes for part in (events, *events.parents)):
        return
    spec = GuiJobSpec.from_mapping(payload)
    source = Path(spec.input_path)
    artifacts = Path(spec.artifact_directory) if spec.artifact_directory else None
    if spec.project_path and "artifact_directory" not in payload:
        artifacts = Path(spec.project_path) / "reports"
    if spec.estimate_only:
        reserve((artifacts or source.parent) / f"{source.stem}.nyx-estimate.json")
        return
    if spec.input_mode == "folder":
        # Folder inputs and run IDs are chosen later. Don't probe media or
        # create a subtitle-looking file in the folder before discovery.
        if events.is_relative_to(source) and (events.suffix.lower() in core.SUPPORTED_SUBTITLES
                                              or (spec.review_csv and events.name.lower().endswith(".review.csv"))):
            raise AgentUnsafePathError("Choose an events path separate from folder subtitles and reviews.")
        run_root = Path(spec.run_dir) if spec.run_dir else artifacts or source / ".nyx-runs"
        for suffix in ("", "-wal", "-shm", "-journal"):
            reserve(run_root / ("manifest.sqlite3" + suffix))
        if spec.resume_run:
            for suffix in (".report.json", ".review.html", ".jobs.csv"):
                reserve(run_root / f"run-{spec.resume_run}{suffix}")
        return

    # Embedded tracks may produce different subtitle formats. Check only
    # potential filenames, without inspecting media or invoking a provider.
    ext = source.suffix.lower()
    extensions = core.SUPPORTED_SUBTITLES if ext in core.VIDEO_EXTENSIONS else {
        ext if ext in core.SUPPORTED_SUBTITLES else ".srt"
    }
    for index, target in enumerate(spec.target_languages):
        if spec.review_csv and artifacts:
            safe_target = re.sub(r"[^A-Za-z0-9._-]+", "-", target).strip("-.") or "target"
            reserve(artifacts / f"{source.stem}.{safe_target}.review.csv")
        for extension in extensions:
            output = core.make_output_path(source, target, extension, spec.overwrite)
            failed = core.make_output_path(source, target, ".failed" + extension, spec.overwrite)
            reserve(output)
            reserve(failed)
            reserve(output.with_suffix(".glossary.json"))
            reserve(failed.with_suffix(".glossary.json"))
            if spec.review_csv and not artifacts:
                reserve(output.with_suffix(".review.csv"))
                reserve(failed.with_suffix(".review.csv"))
            if spec.report_json and index == 0:
                reserve(artifacts / f"{source.stem}.nyx-report.json" if artifacts
                        else output.with_suffix(".nyx-report.json"))


def _failure(request_id: str | None, exc: BaseException, secrets: list[str]) -> AgentEnvelope:
    details = {"exception_type": exc.__class__.__name__}
    message = redact_text(str(exc).strip() or exc.__class__.__name__, secrets)[:2000]
    if isinstance(exc, AgentEventsExistError):
        code = AgentErrorCode.OUTPUT_EXISTS
        message = "The events file already exists. Choose a new events path."
        required_action = {"type": "choose_new_events_path"}
        details = {}
    elif isinstance(exc, AgentPathNotAllowedError):
        code = AgentErrorCode.PATH_NOT_ALLOWED
        required_action = {
            "type": "choose_allowed_path",
            "environment_variable": "NYX_AGENT_ALLOWED_ROOTS",
        }
    elif isinstance(exc, (AgentUnsafePathError, _InvalidInput, FileNotFoundError)):
        code = AgentErrorCode.INVALID_INPUT
        required_action = None
    else:
        code = AgentErrorCode.INVALID_REQUEST
        required_action = None
    return AgentEnvelope(
        nyx_version=core.VERSION,
        status=AgentStatus.FAILED,
        request_id=redact_text(request_id or "request-invalid", secrets)[:128],
        error=AgentError(
            code=code,
            message=message,
            recoverable=False,
            required_action=required_action,
            details=details,
        ),
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    service: AgentService | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    stdin: TextIO | None = None,
) -> int:
    """Execute one action, writing exactly one JSON envelope to stdout."""
    output = stdout or sys.stdout
    errors = stderr or sys.stderr
    input_stream = stdin or sys.stdin
    request: AgentRequest | None = None
    secrets: list[str] = []
    try:
        if service is None:
            cfg = core.load_config()
            secrets = collect_secret_values(cfg)
            if stdout is None and stderr is None:
                configure_diagnostics(default_log_directory(core.config_dir()), cfg)
            active_service = AgentService(config_loader=lambda: cfg)
        else:
            active_service = service
            # Injected services can supply credentials independently of the
            # default configuration. Cover CLI errors outside execute() too.
            loader = getattr(service, "_config_loader", None)
            if loader is not None:
                secrets = collect_secret_values(loader())
        arguments = list(argv) if argv is not None else list(sys.argv[1:])
        # Keep stdout machine-readable: conventional help requests return the
        # successful capabilities envelope instead of argparse prose or an
        # error envelope.
        if arguments in (["--help"], ["-h"]):
            arguments = ["capabilities"]
        namespace = _parser().parse_args(arguments)
        policy = active_service.path_policy
        if namespace.request is not None:
            if namespace.action is not None:
                raise AgentCliError("choose either an action or --request")
            request = _read_request(namespace.request, input_stream, policy)
            request = replace(
                request,
                request_id=_single_value("request_id", [request.request_id, namespace.request_id]),
                idempotency_key=_single_value("idempotency_key", [request.idempotency_key, namespace.idempotency_key]),
            )
        else:
            request = _request_from_args(namespace, policy)
        if request.request_id is None:
            request = replace(request, request_id=f"req-{uuid.uuid4().hex}")
        active_request_id = request.request_id
        if active_request_id is None:
            raise AgentCliError("request ID generation failed")
        action = request.action
        sequence = 0
        lock = threading.Lock()
        stream: ContextManager[TextIO | None] = nullcontext(None)
        if namespace.events_jsonl is not None:
            # Run the existing path preflight before a new event stream can
            # accidentally turn a missing input into an empty source file.
            payload = active_service.prepare_payload(action, request.payload)
            if request.action == AgentAction.WAIT:
                from nyx_ai_translator.agent.jobs import AGENT_WAIT_MAX_SECONDS
                if not 0 <= float(request.payload.get("timeout_seconds", 10)) <= AGENT_WAIT_MAX_SECONDS:
                    raise _InvalidInput(f"wait timeout must be between 0 and {AGENT_WAIT_MAX_SECONDS:g} seconds")
            stream = policy.open_events(
                namespace.events_jsonl,
                check_output=lambda path: _check_event_output(path, action, payload),
            )
        with stream as handle, event_stream(Path(handle.name) if handle is not None else None):
            def progress(message: str) -> None:
                nonlocal sequence
                with lock:
                    safe = redact_text(message, secrets)[:2000]
                    print(safe, file=errors, flush=True)
                    if handle is not None:
                        sequence += 1
                        event = AgentEvent(
                            request_id=active_request_id,
                            sequence=sequence,
                            kind="progress",
                            state="running",
                            message=safe,
                            timestamp=time.time(),
                        )
                        handle.write(event.json_line() + "\n")
                        handle.flush()

            envelope, exit_code = active_service.execute(request, progress=progress)
    except Exception as exc:
        envelope = _failure(request.request_id if request else None, exc, secrets)
        exit_code = AgentExitCode.REQUEST_OR_INPUT
    try:
        encoded = envelope.json_text()
    except Exception as exc:
        encoded = _failure(request.request_id if request else None, exc, secrets).json_text()
        exit_code = AgentExitCode.INTERNAL
    output.write(encoded + "\n")
    output.flush()
    return int(exit_code)


__all__ = ["main"]
