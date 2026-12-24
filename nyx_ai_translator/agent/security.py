"""Filesystem and response hardening for Nyx machine integrations."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import copy
import io
import os
import re
import stat
from dataclasses import dataclass
from itertools import accumulate
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence, TextIO

from nyx_ai_translator.agent.contracts import AgentAction
from nyx_ai_translator.security import SENSITIVE_CONFIG_KEYS, is_sensitive_key, redact_text


AGENT_ALLOWED_ROOTS_ENV = "NYX_AGENT_ALLOWED_ROOTS"
AGENT_FOLDER_FILE_LIMIT = 200
AGENT_PUBLIC_COLLECTION_LIMIT = 200
AGENT_PUBLIC_DEPTH_LIMIT = 12
AGENT_PUBLIC_STRING_LIMIT = 16_384
AGENT_PATH_CHARACTER_LIMIT = 4096

_URI_RE = re.compile(r"^(?:[A-Za-z][A-Za-z0-9+.-]*://|file:)", re.IGNORECASE)
_SHELL_FRAGMENT_RE = re.compile(
    r"(?:\|\||[|<>`]|\$\(|"
    r"(?:;|&&)\s*(?:rm|del|erase|rmdir|remove-item|invoke-expression|iex)\b|"
    r"(?:^|\s|&&)(?:cmd(?:\.exe)?|powershell(?:\.exe)?|pwsh|bash|sh)(?:\s|$))",
    re.IGNORECASE,
)
_SAFE_ARTIFACT_KIND_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,95}$")
_ALLOWED_ARTIFACT_KIND_RE = re.compile(
    r"^(?:"
    r"output|report|estimate|extracted-source|source-srt|language-model|cache-metadata|"
    r"batch-(?:results|manifest|report|review|jobs)|"
    r"(?:subtitle|target|review|glossary|ocr)-[a-z0-9._-]{1,64}|"
    r"(?:translated|failed)-output-[0-9]{1,6}"
    r")$"
)
_PUBLIC_PATH_KEYS = {
    "path",
    "input_path",
    "output_path",
    "report_path",
    "source_path",
    "prepared_input_path",
    "extracted_path",
}
_PUBLIC_PATH_LIST_KEYS = {"files", "selected_inputs"}
_DIAGNOSTIC_PATH = re.compile(r"""[a-zA-Z]:[\\/]|\\\\|(?<![^\s'"])/(?=[^/\s])""")

# Dialogue can contain slashes between words. Don't resolve a drive or network
# share mentioned in untrusted text just to decide whether it can be shared.
_EXCHANGE_PATH = re.compile(r"""\b[a-zA-Z]:[\\/]|\\\\|(?:^|[\s'"(=])/{1,2}(?=[^/\s])""")
_CUE_MARKER = re.compile(r"<(?:TAG|INLINE_TAG|ASS_BREAK)_\d+>")
_SPACE_AUTH = re.compile(r"(?i)bearer|deepl-auth-key")
_LABEL_WORDS = 1 + max(key.count("_") for key in SENSITIVE_CONFIG_KEYS)
_LABEL_PART = re.compile(r"\s+([\w-]+)")
_SEPARATOR = r"(?:\s|<ASS_BREAK_\d+>)+"
# Require a complete alphabetic word through any adjacent wraps or styling.
# Punctuation inside a token and a marker before a suffix are not word ends.
_PROSE_WORD = rf"[^\W\d_](?:[^\W\d_]|{_CUE_MARKER.pattern}|[\r\n])*[.!?,…]*(?=[ \t]|\Z)"
_PROSE_BEARER = re.compile(
    rf"(?<![\w-])(?i:bearer)(?={_SEPARATOR}(?:[A-Z]?[a-z]{{1,12}}|[A-Z]{{1,12}}){_SEPARATOR}{_PROSE_WORD})"
)
_SPOKEN_STATUS = re.compile(r"(?i:authorization):[ \t]+[a-z]{3,10}ed[.!?]?")


class AgentDialogueWithheld(ValueError):
    """The complete batch cannot be exchanged without altering a cue."""


def _exchange_views(text: str) -> Iterator[str]:
    """Check for sensitive text both across and adjacent to protected markers."""
    yield text
    if _CUE_MARKER.search(text):
        parts = _CUE_MARKER.split(text)
        yield " ".join(parts)
        joined = "".join(parts)
        yield joined
        if len(parts) > 2:
            # Styling can divide a label's letters while a line break divides its words.
            yield _CUE_MARKER.sub(lambda m: " " if m[0].startswith("<ASS_BREAK_") else "", text)
            # A marker can divide the scheme itself, while another separates
            # the value. Restore only those boundaries in one linear pass.
            boundaries = set(accumulate(map(len, parts[:-1])))
            yield _SPACE_AUTH.sub(
                lambda m: (" " if m.start() in boundaries else "") + m[0]
                + (" " if m.end() in boundaries else ""), joined,
            )


def _restricted_exchange_text(text: str, policy: AgentPathPolicy) -> bool:
    if policy.enabled and _EXCHANGE_PATH.search(text):
        return True
    # Check each possible field ending, bounded by the longest configured
    # label. The value itself can appear later in the sentence.
    for scheme in re.finditer(r"(?i)\bbearer\b", text):
        offset = scheme.end()
        words: list[str] = []
        for _ in range(_LABEL_WORDS):
            word = _LABEL_PART.match(text, offset)
            if not word:
                break
            words.append(word[1])
            if is_sensitive_key("_".join(words)):
                return True
            offset = word.end()
    return False


def withhold_guidance(text: str, secrets: list[str], policy: AgentPathPolicy) -> bool:
    # Raw fields still go through the shared sanitizer. If a secret only
    # emerges across markers, there is no safe substring to replace in place.
    return any(
        _restricted_exchange_text(view, policy)
        or (view != text and redact_text(view, secrets) != view)
        for view in _exchange_views(text)
    )


def check_dialogue(text: str, secrets: list[str], policy: AgentPathPolicy) -> bool:
    """Return whether an authorized cue differs from its diagnostic rendering."""
    if len(text) > AGENT_PUBLIC_STRING_LIMIT:
        raise AgentDialogueWithheld("Batch withheld. Shorten the oversized cue in a separate source file.")
    if not any(
        _restricted_exchange_text(view, policy) or any(secret in view for secret in secrets)
        for view in _exchange_views(text)
    ):
        # For a comparison only, neutralize the introducer in continuous speech
        # or a whole status utterance with a lowercase past participle. Leave
        # every potential value in place for the other shared credential checks.
        probe = _PROSE_BEARER.sub("b_arer", text)
        if _SPOKEN_STATUS.fullmatch(probe):
            probe = probe.replace(":", " ", 1)
        if all(redact_text(view) == view for view in _exchange_views(probe)):
            return redact_text(text) != text
    raise AgentDialogueWithheld(
        "Batch withheld because a cue may contain credentials or a private path. "
        "Review the local source and start a new job with a safe copy."
    )


class AgentUnsafePathError(ValueError):
    """A path string is not valid for local agent use."""


class AgentPathNotAllowedError(PermissionError):
    """A canonical path escapes the configured agent filesystem roots."""


class AgentEventsExistError(FileExistsError):
    """Only a collision at the requested event filename has this remedy."""


def validate_path_text(value: Any, label: str = "path") -> str:
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if not isinstance(value, str) or not value.strip():
        raise AgentUnsafePathError(f"{label} must be a non-empty local filesystem path")
    raw = value.strip()
    if len(raw) > AGENT_PATH_CHARACTER_LIMIT:
        raise AgentUnsafePathError(
            f"{label} exceeds the {AGENT_PATH_CHARACTER_LIMIT}-character safety limit"
        )
    if any(ord(character) < 32 or ord(character) == 127 for character in raw):
        raise AgentUnsafePathError(f"{label} cannot contain control characters")
    if _URI_RE.match(raw):
        raise AgentUnsafePathError(
            f"{label} must be a local filesystem path, not a URI"
        )
    if _SHELL_FRAGMENT_RE.search(raw):
        raise AgentUnsafePathError(f"{label} contains a shell-like fragment")
    return raw


def validate_artifact_kind(kind: Any) -> str:
    normalized = str(kind).strip().casefold()
    if not _SAFE_ARTIFACT_KIND_RE.fullmatch(normalized):
        raise ValueError("unsafe agent artifact kind")
    if not _ALLOWED_ARTIFACT_KIND_RE.fullmatch(normalized):
        raise ValueError(f"unsupported agent artifact kind: {normalized}")
    return normalized


def bound_public_value(
    value: Any,
    *,
    depth: int = 0,
) -> Any:
    """Bound untrusted job/report data before it reaches CLI or MCP serializers."""
    if depth >= AGENT_PUBLIC_DEPTH_LIMIT:
        return "[truncated: depth limit]"
    if isinstance(value, Mapping):
        items = list(value.items())
        bounded = {
            str(key)[:256]: bound_public_value(item, depth=depth + 1)
            for key, item in items[:AGENT_PUBLIC_COLLECTION_LIMIT]
        }
        if len(items) > AGENT_PUBLIC_COLLECTION_LIMIT:
            bounded["_truncated_items"] = len(items) - AGENT_PUBLIC_COLLECTION_LIMIT
        return bounded
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        bounded_items = [
            bound_public_value(item, depth=depth + 1)
            for item in items[:AGENT_PUBLIC_COLLECTION_LIMIT]
        ]
        if len(items) > AGENT_PUBLIC_COLLECTION_LIMIT:
            bounded_items.append(
                {
                    "_truncated_items": (
                        len(items) - AGENT_PUBLIC_COLLECTION_LIMIT
                    )
                }
            )
        return bounded_items
    if isinstance(value, str) and len(value) > AGENT_PUBLIC_STRING_LIMIT:
        return (
            value[:AGENT_PUBLIC_STRING_LIMIT]
            + f"[truncated {len(value) - AGENT_PUBLIC_STRING_LIMIT} characters]"
        )
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)[:AGENT_PUBLIC_STRING_LIMIT]


@dataclass(frozen=True)
class AgentPathPolicy:
    """Canonical local-path policy shared by the machine CLI and MCP adapter."""

    allowed_roots: tuple[Path, ...] = ()

    @classmethod
    def from_roots(
        cls,
        roots: Sequence[str | Path] | None,
    ) -> "AgentPathPolicy":
        if roots is None:
            raw = os.environ.get(AGENT_ALLOWED_ROOTS_ENV, "")
            roots = [item for item in raw.split(os.pathsep) if item.strip()]
        canonical: list[Path] = []
        for index, root in enumerate(roots):
            text = validate_path_text(str(root), f"allowed root {index + 1}")
            resolved = Path(text).expanduser().resolve(strict=False)
            if resolved not in canonical:
                canonical.append(resolved)
        return cls(tuple(canonical))

    def intersect(self, other: "AgentPathPolicy") -> "AgentPathPolicy":
        if not self.enabled:
            return other
        if not other.enabled:
            return self
        roots = [a if a.is_relative_to(b) else b for a in self.allowed_roots for b in other.allowed_roots
                 if a.is_relative_to(b) or b.is_relative_to(a)]
        if not roots:
            raise AgentPathNotAllowedError("Job and caller have no common allowed root")
        return AgentPathPolicy(tuple(dict.fromkeys(roots)))

    @classmethod
    def from_stored(cls, payload: Mapping[str, Any]) -> "AgentPathPolicy":
        roots = payload.get("_agent_roots", [])
        if not isinstance(roots, list) or any(
            not isinstance(root, str) or not Path(root).is_absolute() or ".." in Path(root).parts for root in roots
        ):
            raise AgentUnsafePathError("Invalid stored job restrictions")
        # Never resolve a saved root again: a redirected directory must not move the boundary.
        return cls(tuple(Path(root) for root in roots))

    def for_owner(self, payload: Mapping[str, Any]) -> "AgentPathPolicy":
        policy = self.intersect(self.from_stored(payload))
        if policy.enabled:
            policy.resolve(payload.get("input_path"), label="stored job input path")
        return policy

    @contextmanager
    def active(self) -> Iterator[None]:
        token = _current_policy.set(self.intersect(current_policy()))
        try:
            yield
        finally:
            _current_policy.reset(token)

    def check_project(self, path: Path) -> None:
        if not self.enabled:
            return
        # ProjectStore.open can recover a lock and open databases before binding.
        for name in ("project.json", "project.json.bak", ".nyx.lock", "glossary.json",
                     "glossary.json.bak", "cast.json", "cast.json.bak", "reports"):
            self.resolve(path / name, label="project file")
        for name in ("translation-memory.sqlite3", "project-history.sqlite3", "benchmarks.sqlite3"):
            self.check_database(path / name)

    def check_database(self, path: Path) -> None:
        for suffix in ("", "-wal", "-shm", "-journal"):
            self.resolve(str(path) + suffix, label="database path")

    def check_job(self, payload: Mapping[str, Any], *, run_id: str | None = None) -> None:
        """Check stored execution paths without requiring historical files to exist."""
        if not self.enabled:
            return
        checked = self.normalize_payload(AgentAction.START, payload, stored=True)
        self.check_databases(checked, run_id=run_id)

    def check_databases(self, checked: Mapping[str, Any], *, run_id: str | None = None) -> None:
        if not self.enabled:
            return
        if checked.get("translation_memory"):
            self.check_database(Path(checked["translation_memory"]))
        if checked.get("input_mode") == "folder":
            from nyx_ai_translator.reports.manifest import BatchManifest

            root = checked.get("run_dir") or checked.get("artifact_directory")
            database = (Path(root) if root else Path(checked["input_path"]) / ".nyx-runs") / "manifest.sqlite3"
            self.check_database(database)
            resume = checked.get("resume_run") or run_id
            if resume:
                if not re.fullmatch(r"[A-Za-z0-9_-]+", str(resume)):
                    raise AgentUnsafePathError("Invalid run identifier")
                BatchManifest.check_resume_inputs(database, resume, self)

    @property
    def enabled(self) -> bool:
        return bool(self.allowed_roots)

    def public_summary(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "root_count": len(self.allowed_roots),
            "environment_variable": AGENT_ALLOWED_ROOTS_ENV,
        }

    def resolve(
        self,
        value: Any,
        *,
        label: str,
        base: Path | None = None,
        must_exist: bool = False,
    ) -> Path:
        raw = validate_path_text(value, label)
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute() and base is not None:
            candidate = base / candidate
        resolved = candidate.resolve(strict=False)
        if self.enabled and not any(
            resolved == root or resolved.is_relative_to(root)
            for root in self.allowed_roots
        ):
            raise AgentPathNotAllowedError(
                f"{label} is outside the configured agent allowed roots"
            )
        if must_exist and not resolved.exists():
            raise FileNotFoundError(f"{label} does not exist")
        return resolved

    def normalize_payload(
        self,
        action: AgentAction,
        payload: Mapping[str, Any],
        *,
        stored: bool = False,
    ) -> dict[str, Any]:
        normalized = copy.deepcopy(dict(payload))
        if action == AgentAction.INSPECT:
            normalized["input_path"] = str(
                self.resolve(
                    normalized.get("input_path"),
                    label="input path",
                    must_exist=not stored,
                )
            )
            return normalized
        if action not in {
            AgentAction.ESTIMATE,
            AgentAction.TRANSLATE,
            AgentAction.START,
        }:
            return normalized

        input_path = self.resolve(
            normalized.get("input_path"),
            label="input path",
            must_exist=not stored,
        )
        normalized["input_path"] = str(input_path)
        if normalized.get("project_path"):
            project = self.resolve(normalized["project_path"], label="project path", must_exist=not stored)
            self.check_project(project)
            normalized["project_path"] = str(project)
        # Command-line and MCP path arguments follow normal process semantics:
        # relative paths are resolved from the caller's working directory.  In
        # particular, resolving an artifact directory relative to the media
        # parent can silently duplicate a caller-supplied path such as
        # ``Media test/results`` underneath that media directory.
        base = Path.cwd()

        required_files = ("context_file", "glossary", "cast_file")
        optional_paths = (
            "translation_memory",
            "run_dir",
            "checkpoint_dir",
            "artifact_directory",
        )
        for field_name in required_files:
            if normalized.get(field_name):
                normalized[field_name] = str(
                    self.resolve(
                        normalized[field_name],
                        label=field_name.replace("_", " "),
                        base=base,
                        must_exist=not stored,
                    )
                )
        for field_name in optional_paths:
            if normalized.get(field_name):
                normalized[field_name] = str(
                    self.resolve(
                        normalized[field_name],
                        label=field_name.replace("_", " "),
                        base=base,
                    )
                )

        ocr = normalized.get("ocr")
        if isinstance(ocr, Mapping) and ocr.get("components_dir"):
            normalized["ocr"] = dict(ocr)
            normalized["ocr"]["components_dir"] = str(
                self.resolve(
                    ocr["components_dir"],
                    label="OCR components directory",
                    base=base,
                )
            )

        selected = normalized.get("selected_inputs")
        if selected is not None:
            if not isinstance(selected, (list, tuple)):
                raise AgentUnsafePathError("selected inputs must be an array")
            normalized["selected_inputs"] = [
                str(
                    self.resolve(
                        item,
                        label="selected input",
                        base=base,
                        must_exist=not stored,
                    )
                )
                for item in selected
            ]
        return normalized

    def open_events(self, value: str, *, check_output: Callable[[Path], None] | None = None) -> TextIO:
        """Authorize the canonical parent, but never follow a link at the final name."""
        label = "events JSONL path"
        raw = validate_path_text(value, label)
        try:
            candidate = Path(raw).expanduser().absolute()
            if os.name == "nt" and (
                str(candidate).startswith(("\\\\?\\", "\\\\.\\"))
                or ":" in candidate.as_posix()[len(candidate.drive):]
                or candidate.is_reserved()
            ):
                raise AgentUnsafePathError("events JSONL requires an ordinary file path")
            # Parent aliases (including short names and system temp directories)
            # are safe when their destination is authorized. Preserve the leaf
            # for exclusive creation even if it is a dangling link.
            authorized = self.resolve(candidate, label=label)
            resolved = candidate.parent.resolve() / candidate.name
            try:
                info = resolved.lstat()
            except FileNotFoundError:
                pass
            else:
                if (stat.S_ISLNK(info.st_mode)
                        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise AgentUnsafePathError("events JSONL cannot use a redirected path")
                if stat.S_ISDIR(info.st_mode):
                    raise AgentUnsafePathError("events JSONL requires a file, not a directory")
                raise AgentEventsExistError()
            if authorized != resolved:
                raise AgentUnsafePathError("events JSONL destination changed during preparation")
            if check_output is not None:
                check_output(resolved)
            resolved.parent.mkdir(parents=True, exist_ok=True)
            parent = resolved.parent.lstat()
            if self.resolve(candidate, label=label) != resolved:
                raise AgentUnsafePathError("events JSONL destination changed during preparation")
            try:
                if os.name == "nt":
                    from nyx_ai_translator.storage import windows

                    handle = windows.pin(resolved.parent, deleting=False, directory=True)
                    try:
                        pinned = windows.inspect(handle)
                        if not pinned.directory or (pinned.device, pinned.inode) != (parent.st_dev, parent.st_ino):
                            raise AgentUnsafePathError("events JSONL directory changed")
                        return io.open(resolved, "x", encoding="utf-8", newline="\n")
                    finally:
                        windows.close(handle)
                flags = os.O_RDONLY | getattr(os, "O_DIRECTORY") | getattr(os, "O_NOFOLLOW")
                directory = os.open(resolved.parent, flags)
                try:
                    if not os.path.samestat(os.fstat(directory), parent):
                        raise AgentUnsafePathError("events JSONL directory changed")
                    return io.open(resolved, "x", encoding="utf-8", newline="\n",
                                   opener=lambda _, flags: os.open(resolved.name, flags, dir_fd=directory))
                finally:
                    os.close(directory)
            except FileExistsError as exc:
                # A concurrent creator won after validation.
                raise AgentEventsExistError() from exc
        except (AgentPathNotAllowedError, AgentEventsExistError):
            raise
        except (OSError, RuntimeError) as exc:
            raise AgentUnsafePathError("Cannot create the events JSONL file. Check its path and permissions.") from exc

    def enforce_artifact_path(self, value: str | Path, *, label: str) -> Path:
        return self.resolve(str(value), label=label, must_exist=True)

    def scrub_public_paths(
        self,
        value: Any,
        *,
        parent_key: str = "",
    ) -> Any:
        """Prevent stored/tampered job data from disclosing paths outside roots."""
        if not self.enabled:
            return value
        if isinstance(value, Mapping):
            result = {}
            for key, item in value.items():
                if key == "prepared_input_path" and item == "" and value.get("prepared_input_temporary") is True:
                    result[key] = ""
                    continue
                field = "artifacts" if parent_key == "artifacts" else str(key).casefold()
                result[str(key)] = self.scrub_public_paths(item, parent_key=field)
            return result
        if isinstance(value, (list, tuple)):
            return [self.scrub_public_paths(item, parent_key=parent_key) for item in value]
        if isinstance(value, str) and parent_key in {"error", "message", "warning", "detail", "error_message"}:
            # Keep the reason. Treat a single trailing filename like a structured
            # path, but don't try to reconstruct ambiguous multi-path messages.
            match = _DIAGNOSTIC_PATH.search(value)
            if match:
                reason, path = value[:match.start()], value[match.start():]
                # Don't probe unrelated drives or shares named in untrusted text.
                candidate = Path(path)
                if (_DIAGNOSTIC_PATH.search(value, match.end()) or ".." in candidate.parts
                        or not any(candidate.is_relative_to(root) for root in self.allowed_roots)):
                    return reason + "[omitted by allowed-root policy]"
                return reason + self.scrub_public_paths(path, parent_key="path")
        if isinstance(value, str) and (
            parent_key in _PUBLIC_PATH_KEYS or parent_key in _PUBLIC_PATH_LIST_KEYS
            or parent_key == "artifacts" or parent_key.endswith(("_path", "_dir", "_directory"))
            or Path(value).is_absolute()
        ):
            try:
                return str(self.resolve(value, label="stored path"))
            except (AgentPathNotAllowedError, AgentUnsafePathError, OSError, RuntimeError):
                return "[omitted by allowed-root policy]"
        return value


_current_policy: ContextVar[AgentPathPolicy | None] = ContextVar("agent_path_policy", default=None)


def in_agent_request() -> bool:
    return _current_policy.get() is not None


def current_policy() -> AgentPathPolicy:
    return _current_policy.get() or AgentPathPolicy()


__all__ = [
    "AGENT_ALLOWED_ROOTS_ENV",
    "AGENT_FOLDER_FILE_LIMIT",
    "AGENT_PATH_CHARACTER_LIMIT",
    "AGENT_PUBLIC_COLLECTION_LIMIT",
    "AGENT_PUBLIC_DEPTH_LIMIT",
    "AGENT_PUBLIC_STRING_LIMIT",
    "AgentPathNotAllowedError",
    "AgentEventsExistError",
    "AgentPathPolicy",
    "AgentUnsafePathError",
    "bound_public_value",
    "validate_artifact_kind",
    "validate_path_text",
]
