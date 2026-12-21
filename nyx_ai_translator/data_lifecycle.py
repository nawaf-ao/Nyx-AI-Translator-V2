"""Content-free local-data inventory and narrowly scoped cache cleanup."""

from __future__ import annotations

import os
from hashlib import sha256
import re
import stat
from pathlib import Path
from typing import Any, Iterable

from nyx_ai_translator.diagnostics import default_log_directory, inactive_application_logs
from nyx_ai_translator.ocr import managed as ocr_storage
from nyx_ai_translator.ocr.config import OCR_CLEANUP_CHILDREN, default_component_dir
from nyx_ai_translator.playback import default_playback_cache_root
from nyx_ai_translator.playback.sessions import playback_directory_info
from nyx_ai_translator.storage import abandoned, leases, ownership, removal
from nyx_ai_translator.storage.leases import lease


MAX_INVENTORY_FILES = 20_000
LOG_BLOCKED = "No verified inactive application logs are available in the default log folder."
LOG_NOTE = "Only inactive rotations with matching local records can be removed."
RESUME_NOTE = "Checkpoints and run manifests are protected because other jobs may still need them."
PLAYBACK_NOTE = "Clean sessions release their files when closed. Unsaved drafts are protected."
OCR_CLEANUP_BLOCKED = (
    "OCR cleanup is unavailable. Only verified default storage or a newly registered SubNyx folder can be cleaned. "
    "Existing custom files are protected."
)
OCR_MANAGED = "Cleanup covers only registered SubNyx files here. Legacy folders, installed runtime and models are excluded."
OCR_EMPTY = "Nothing is stored here yet."
OCR_SCAN_LIMIT = "OCR cleanup is unavailable because this folder exceeds the safety scan limit."


BUSY = "This resource is in use. Try again when the operation finishes."
UNSUPPORTED = "Safe removal is unavailable on this filesystem."
PARTIAL = "Cleanup stopped after removing some verified items. Remaining items were preserved."
CHANGED = "The selected data changed. Refresh the inventory and confirm again."
UNKNOWN = "OCR cleanup is unavailable because this folder contains unrecognized items."


class CleanupError(ValueError):
    def __init__(self, status: str, message: str):
        self.status = status
        super().__init__(message)


def _check_ocr_entry(path: Path, info: os.stat_result) -> None:
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (os.name != "nt" and stat.S_ISDIR(info.st_mode) and os.path.ismount(path))):
        raise ValueError(OCR_CLEANUP_BLOCKED)
    if not stat.S_ISDIR(info.st_mode) and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise ValueError(OCR_CLEANUP_BLOCKED)


def _ocr_target(
    category: str, components: Path, config_root: Path, cfg: dict[str, Any], database: Path,
) -> Path:
    """Fail closed on ambiguous ownership, before measuring or deleting a tree."""
    managed = default_component_dir().expanduser()
    selected = components.expanduser()
    configured = (cfg.get("ocr") or {}).get("components_dir")
    custom = selected != managed
    if (not selected.is_absolute() or ".." in selected.parts or selected.parent == selected
            or selected == Path.home() or (configured and Path(configured).expanduser() != selected)):
        raise ValueError(OCR_CLEANUP_BLOCKED)
    child = OCR_CLEANUP_CHILDREN[category]
    target = ocr_storage.location(selected, child) if custom else managed / child
    managed = selected
    # Resolving first would hide a junction into a sibling such as tessdata.
    for part in (*reversed(target.parents), target):
        if part == part.parent:
            continue
        try:
            info = part.lstat()
        except FileNotFoundError:
            break
        _check_ocr_entry(part, info)
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(OCR_CLEANUP_BLOCKED)
    if target.resolve() != target or config_root.is_relative_to(target) or managed == config_root:
        raise ValueError(OCR_CLEANUP_BLOCKED)

    general = cfg.get("general") or {}
    protected = [
        managed / "runtime", managed / "tessdata",
        *(managed / child for key, child in OCR_CLEANUP_CHILDREN.items() if key != category),
        database, config_root / "config.json", config_root / "config.json.bak",
        config_root / "agent-jobs.sqlite3", config_root / "agent-assisted.sqlite3",
        *((cfg.get("projects") or {}).get("recent") or []),
        *(general.get(key) for key in (
            "project_path", "glossary", "translation_memory", "cast_file", "context_file",
            "default_artifact_directory",
        )),
    ]
    if custom and (managed.is_relative_to(config_root) or config_root.is_relative_to(managed)):
        raise ValueError(OCR_CLEANUP_BLOCKED)
    for value in protected:
        if value:
            path = Path(value).expanduser().resolve()
            if (path.is_relative_to(target) or target.is_relative_to(path)
                    or (custom and managed.is_relative_to(path))):
                raise ValueError(OCR_CLEANUP_BLOCKED)

    return target


def _expected_ocr_entries(category: str, plan: ownership.Plan, *, execute: bool = False) -> bool:
    from nyx_ai_translator.ocr.components import WINDOWS_7ZIP_X64, WINDOWS_TESSERACT, verify_component

    custom = plan.root.parent != default_component_dir()
    old_partials = {Path(spec.url).name + ".part" for spec in (WINDOWS_7ZIP_X64, WINDOWS_TESSERACT)}
    ordinary = set()
    for path, info in plan.entries.items():
        if not info.directory and (re.fullmatch(r"\.nyx-[a-f0-9]{32}\.part", path.name)
                                   or category == "ocr-downloads" and path.name in old_partials):
            if not ocr_storage.proven(path, info, "partial", verify_bytes=execute):
                return False
            continue
        if (custom or ocr_storage.recorded(path)) and not ocr_storage.proven(
            path, info, "cache-dir" if info.directory else "completed",
        ):
            return False
        ordinary.add(path)
    if category == "ocr-cache":
        for path in ordinary:
            info = plan.entries[path]
            parts = path.relative_to(plan.root).parts
            if parts[0] != "pgs":
                return False
            if len(parts) >= 2 and not re.fullmatch("[0-9a-f]{2}", parts[1]):
                return False
            if info.directory:
                if len(parts) > 2:
                    return False
                continue
            if (len(parts) != 3 or not re.fullmatch("[0-9a-f]{64}", path.stem)
                    or path.stem[:2] != parts[1] or path.suffix not in (".srt", ".json")):
                return False
            if not {path.with_suffix(".srt"), path.with_suffix(".json")} <= ordinary:
                if not ocr_storage.proven(path, info, "completed"):
                    return False
        return True

    recognized = set()
    for spec in (WINDOWS_7ZIP_X64, WINDOWS_TESSERACT):
        installer = plan.root / Path(spec.url).name
        metadata = installer.with_name(installer.name + ".component.json")
        if installer in ordinary and plan.entries[installer].size == spec.size:
            if execute:
                verify_component(installer, spec)
            recognized.add(installer)
            if metadata in ordinary and not plan.entries[metadata].directory:
                recognized.add(metadata)
    return recognized == ordinary


def _preserved(category: str, plan: ownership.Plan, *, execute: bool = False) -> frozenset[Path]:
    """In mixed trees require creation evidence even for ordinary default files."""
    if _expected_ocr_entries(category, plan, execute=execute):
        return frozenset()
    keep: set[Path] = set()
    for path, info in plan.entries.items():
        role = "cache-dir" if info.directory else "completed"
        if ocr_storage.proven(path, info, role) or (
            not info.directory and ocr_storage.proven(path, info, "partial", verify_bytes=execute)
        ):
            continue
        keep.add(path)
    # Never enter an unproven subdirectory to collect its descendants.
    unknown = keep.copy()
    for path in plan.entries:
        if any(parent in unknown for parent in path.parents):
            keep.add(path)
    for path in list(keep):
        keep.update(parent for parent in path.parents if parent in plan.entries)
    return frozenset(keep)


def _approximate_size(paths: Iterable[Path]) -> tuple[int, int, bool]:
    total = files = visited = 0
    pending = list(paths)
    while pending:
        path = pending.pop()
        try:
            info = path.lstat()
            if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                continue
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
                files += 1
            elif stat.S_ISDIR(info.st_mode):
                with os.scandir(path) as children:
                    for child in children:
                        if visited >= MAX_INVENTORY_FILES:
                            return total, files, True
                        visited += 1
                        pending.append(Path(child.path))
        except OSError:
            continue
    return total, files, False


def _entry(
    identifier: str,
    label: str,
    paths: list[Path],
    retention: str,
    *,
    cleanup_allowed: bool,
    protected: bool,
    note: str,
    measure: bool = True,
) -> dict[str, Any]:
    size, files, truncated = _approximate_size(paths) if measure else (None, None, False)
    return {
        "id": identifier,
        "label": label,
        "locations": [str(path) for path in paths],
        "size_bytes": size,
        "file_count": files,
        "size_truncated": truncated,
        "retention": retention,
        "cleanup_allowed": cleanup_allowed,
        "protected_user_data": protected,
        "note": note,
    }


def _playback_usage(root: Path) -> tuple[int | None, int | None, bool]:
    """Count ordinary files only. The scan budget includes directories and links."""
    try:
        playback_directory_info(root.parent)
        playback_directory_info(root)
    except FileNotFoundError:
        return 0, 0, False
    except (ValueError, OSError):
        return None, None, False
    total = files = visited = 0
    pending = [root]
    incomplete = False
    while pending:
        directory = pending.pop()
        try:
            playback_directory_info(directory)
            with os.scandir(directory) as entries:
                for entry in entries:
                    if visited >= MAX_INVENTORY_FILES:
                        return total, files, True
                    visited += 1
                    info = entry.stat(follow_symlinks=False)
                    if (stat.S_ISLNK(info.st_mode)
                            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(Path(entry.path))
                    elif stat.S_ISREG(info.st_mode):
                        total += info.st_size
                        files += 1
        except (ValueError, OSError):
            incomplete = True
    return total, files, incomplete


def _playback_inventory() -> dict[str, Any]:
    try:
        root = default_playback_cache_root()
    except (OSError, RuntimeError):
        locations: list[Path] = []
        size, files, partial = None, None, False
    else:
        locations = [root]
        size, files, partial = _playback_usage(root)
    entry = _entry(
        "playback-review-cache", "Playback review cache", locations,
        "Managed per playback session.",
        cleanup_allowed=False, protected=False, measure=False, note=PLAYBACK_NOTE,
    )
    entry.update(size_bytes=size, file_count=files, size_truncated=partial)
    return entry


def _revision(plan: ownership.Plan) -> str:
    digest = sha256(repr((str(plan.root), plan.parents)).encode("utf-8", "surrogatepass"))
    for path, info in sorted(plan.entries.items()):
        digest.update(repr((str(path), info)).encode("utf-8", "surrogatepass"))
    return digest.hexdigest()


def _empty_storage() -> dict[str, Any]:
    return {"cleanup_allowed": False, "cleanup_status": "empty", "kept_files": 0,
            "revision": None, "file_count": 0, "size_bytes": 0, "note": OCR_EMPTY}


def _managed_action(category: str, config_root: Path, components: Path, cfg: dict[str, Any],
                    database: Path, *, execute: bool = False, revision: str | None = None,
                    hook: ownership.Hook = ownership.noop) -> dict[str, Any]:
    """Inventory shares read access. Only confirmed cleanup can exclude users."""
    logs = category == "diagnostic-logs"
    blocked = LOG_BLOCKED if logs else OCR_CLEANUP_BLOCKED
    result = removal.Outcome()
    token = None
    kept = 0
    size = files = None
    target = config_root.expanduser().absolute() / "logs" if logs else components / OCR_CLEANUP_CHILDREN[category]
    try:
        if not removal.supported():
            raise NotImplementedError
        if logs:
            if os.environ.get("NYX_LOG_DIR", "").strip() or default_log_directory(config_root) != target:
                raise ValueError
        else:
            target = _ocr_target(category, components, config_root.expanduser().resolve(), cfg, database)
        with lease(target, exclusive=execute, wait=False) as held:
            if logs:
                plan = ownership.Plan.at(target)
                for path, info in inactive_application_logs(target).items():
                    plan.add(path, ownership.stamp(info))
                if not plan.entries:
                    raise ValueError
            else:
                if not execute and components == default_component_dir():
                    try:
                        target.lstat()
                    except FileNotFoundError:
                        return _empty_storage()
                plan = ownership.scan(target, MAX_INVENTORY_FILES, hook=hook, check=_check_ocr_entry)
                if not execute and components == default_component_dir() and not plan.entries:
                    return _empty_storage()

            if not execute:
                # A complete, safe scan can measure even an unrecognized layout.
                files = sum(1 for info in plan.entries.values() if not info.directory)
                size = sum(info.size for info in plan.entries.values())
            keep: frozenset[Path] = frozenset() if logs else _preserved(category, plan)
            kept = sum(not plan.entries[path].directory for path in keep)
            if keep and not any(not entry.directory and path not in keep for path, entry in plan.entries.items()):
                blocked = UNKNOWN
                raise ValueError
            token = _revision(plan)
            if keep:
                token = sha256((token + repr(sorted(map(str, keep)))).encode("utf-8", "surrogatepass")).hexdigest()
                if execute and not revision:
                    raise ValueError(CHANGED)
            if revision is not None and token != revision:
                blocked = CHANGED
                raise ValueError
            hook("inventory", target)
            if execute:
                if not logs:
                    current = _ocr_target(category, components, config_root.expanduser().resolve(), cfg, database)
                    if (current != target or ownership.scan(target, MAX_INVENTORY_FILES) != plan
                            or _preserved(category, plan, execute=True) != keep):
                        raise ValueError
                result = removal.remove(plan, delete_root=False, verify=held.check,
                                        hook=hook, empty_root=not logs and not keep, keep=keep)
                if not logs and result.status in ("ok", "partial"):
                    for path in plan.entries.keys() - keep:
                        ocr_storage.forget(path)
    except ownership.ScanLimit:
        result.status = "blocked"
        blocked = OCR_SCAN_LIMIT
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        result.failed(exc)

    error = {"busy": BUSY, "unsupported": UNSUPPORTED, "partial": PARTIAL}.get(result.status, blocked)
    if execute:
        if result.status not in ("ok", "partial"):
            raise CleanupError(result.status, error)
        return {"category": category, "removed_files": result.files, "status": result.status, "kept_files": kept,
                "freed_bytes_approximate": result.size, "target": str(target),
                "note": PARTIAL if result.status == "partial" else ""}
    allowed = result.status == "ok"
    return {"cleanup_allowed": allowed, "cleanup_status": result.status, "kept_files": kept,
            "revision": token if allowed else None,
            "file_count": files, "size_bytes": size,
            **({"locations": [str(target)], "note": OCR_MANAGED}
               if allowed and not logs and components != default_component_dir()
               else {} if allowed else {"note": error})}


def inventory(
    config_root: Path,
    cfg: dict[str, Any],
    *,
    job_database: Path | None = None,
) -> dict[str, Any]:
    """Inventory only locations and sizes; never read private file contents."""
    root = config_root.expanduser().resolve()
    ocr_root = Path(
        (cfg.get("ocr") or {}).get("components_dir") or default_component_dir()
    ).expanduser()
    log_root = default_log_directory(root)

    recent_projects = [
        Path(str(item)).expanduser().resolve()
        for item in ((cfg.get("projects") or {}).get("recent") or [])
        if str(item).strip()
    ]
    general = cfg.get("general") or {}
    glossaries = [
        Path(str(general.get("glossary"))).expanduser().resolve()
    ] if str(general.get("glossary") or "").strip() else []
    memories = [
        Path(str(general.get("translation_memory"))).expanduser().resolve()
    ] if str(general.get("translation_memory") or "").strip() else []
    database = (job_database or (root / "gui-jobs.sqlite3")).resolve()
    actions = {
        category: _managed_action(category, config_root, ocr_root, cfg, database)
        for category in ("diagnostic-logs", *OCR_CLEANUP_CHILDREN)
    }
    entries = [
        _entry(
            "configuration", "Configuration and backups",
            [root / "config.json", root / "config.json.bak"],
            "Retained until explicit settings reset or data-removing uninstall.",
            cleanup_allowed=False, protected=True,
            note="May contain preferences and vault references; provider keys are excluded.",
        ),
        {
            "id": "credentials",
            "label": "Provider keys",
            "locations": ["Your computer's secure key store and session memory"],
            "size_bytes": None,
            "file_count": None,
            "size_truncated": False,
            "retention": "Controlled per provider in Provider Center.",
            "cleanup_allowed": False,
            "protected_user_data": True,
            "note": "Key values are never listed or shown.",
        },
        {**_entry(
            "diagnostic-logs", "Diagnostic logs", [log_root],
            "Eligible rotations only.",
            cleanup_allowed=False, protected=False, measure=False, note=LOG_NOTE,
        ), **actions["diagnostic-logs"]},
        _entry(
            "job-history", "GUI job history", [database],
            "Terminal jobs: 90 days and at most 2,000 records by default.",
            cleanup_allowed=False, protected=False,
            note="Use archive and stale-history controls; active jobs are never removed.",
        ),
        _entry(
            "agent-exchanges", "Agent job and handoff records",
            [root / "agent-jobs.sqlite3", root / "agent-assisted.sqlite3"],
            "Stale terminal exchanges are eligible for bounded retention.",
            cleanup_allowed=False, protected=False,
            note="Contains job details and limited handoff state, not agent keys.",
        ),
        _entry(
            "ocr-components", "OCR runtime and language models", [ocr_root],
            "Retained for reuse until explicit component removal.",
            cleanup_allowed=False, protected=False, measure=ocr_root == default_component_dir() and all(actions[c]["cleanup_allowed"] for c in OCR_CLEANUP_CHILDREN),
            note="Downloaded executable/model components; not subtitle content.",
        ),
        {**_entry(
            "ocr-cache", "OCR recognition cache", [ocr_root / "cache"],
            "Reusable derived text; removable without uninstalling OCR.",
            cleanup_allowed=False, protected=False, measure=False,
            note="Removing it causes future image subtitles to be recognized again.",
        ), **actions["ocr-cache"]},
        {**_entry(
            "ocr-downloads", "OCR installer downloads", [ocr_root / "downloads"],
            "Temporary verified downloads; removable after installation.",
            cleanup_allowed=False, protected=False, measure=False,
            note="Installed runtime and language models are not removed.",
        ), **actions["ocr-downloads"]},
        _entry(
            "translation-recovery", "Translation recovery",
            [root / "recovery"], "Kept until you handle the recovered translation.",
            cleanup_allowed=False, protected=True, measure=False,
            note="Recovery files and records are protected. Also check the subtitle output folder.",
        ),
        _entry(
            "central-checkpoints", "SubNyx-managed checkpoints",
            [root / "checkpoints"],
            "Retained for resume.",
            cleanup_allowed=False, protected=True, measure=False, note=RESUME_NOTE,
        ),
        _entry(
            "central-run-manifests", "SubNyx-managed run manifests",
            [root / "run-manifests"],
            "Retained for resume.",
            cleanup_allowed=False, protected=True, measure=False, note=RESUME_NOTE,
        ),
        _playback_inventory(),
        _entry("playback-drafts", "Playback drafts", [leases.state_root() / "drafts"],
               "Kept until saved or discarded.", cleanup_allowed=False, protected=True, measure=False,
               note="Reopen the same media and track to recover edits."),
        _entry(
            "projects", "Project workspaces", recent_projects,
            "User-owned; retained until the user manages the project folder.",
            cleanup_allowed=False, protected=True,
            note="Generic cleanup never removes projects or their episode history.",
        ),
        _entry(
            "glossaries", "User glossaries", glossaries,
            "User-owned and never removed by generic cleanup.",
            cleanup_allowed=False, protected=True,
            note="Contents are not inspected by this inventory.",
        ),
        _entry(
            "translation-memory", "Translation memory databases", memories,
            "User-owned and never removed by generic cleanup.",
            cleanup_allowed=False, protected=True,
            note="Contents are not inspected by this inventory.",
        ),
    ]
    try:
        items = abandoned.available(strict=True) if removal.supported() else []
    except ownership.ScanLimit:
        items = []
        entries.append(_entry("abandoned-workspaces", "Interrupted workspaces", [],
                              "Interrupted workspace inventory exceeds the safety scan limit.",
                              cleanup_allowed=False, protected=True, measure=False, note=""))
    if items:
        entry = _entry("abandoned-workspaces", "Interrupted workspaces", [],
                       "Remove only verified, inactive temporary files.",
                       cleanup_allowed=True, protected=False, measure=False,
                       note="Playback drafts, checkpoints and retained subtitles are excluded.")
        entry.update(revision=abandoned.revision(items), cleanup_status="ok", workspace_count=len(items))
        entries.append(entry)
    return {
        "schema_version": 1,
        "content_inspected": False,
        "entries": entries,
        "total_known_bytes": sum(
            int(item["size_bytes"] or 0) for item in entries
        ),
    }


def cleanup(
    category: str,
    *,
    confirmed: bool,
    config_root: Path,
    components_root: Path,
    cfg: dict[str, Any] | None = None,
    job_database: Path | None = None,
    revision: str | None = None,
    _hook: ownership.Hook = ownership.noop,
) -> dict[str, Any]:
    """Remove only eligible OCR data or verified inactive log files."""
    if confirmed is not True:
        raise ValueError("cleanup requires explicit confirmation")
    root = config_root.expanduser().resolve()
    if category == "abandoned-workspaces":
        items = abandoned.available()
        if not items or revision != abandoned.revision(items):
            raise CleanupError("blocked", CHANGED)
        outcomes = [abandoned.collect(item) for item in items]
        statuses = {outcome.status for outcome in outcomes}
        files = sum(outcome.files for outcome in outcomes)
        if "ok" not in statuses and "partial" not in statuses:
            raise CleanupError("busy" if "busy" in statuses else "blocked", BUSY if "busy" in statuses else CHANGED)
        partial = statuses != {"ok"}
        return {"category": category, "removed_files": files, "status": "partial" if partial else "ok",
                "freed_bytes_approximate": sum(item.size for item in outcomes),
                "note": PARTIAL if partial else ""}
    if category in OCR_CLEANUP_CHILDREN or category == "diagnostic-logs":
        return _managed_action(category, config_root, components_root, cfg or {},
                               job_database or root / "gui-jobs.sqlite3", execute=True,
                               revision=revision, hook=_hook)
    if category in {"central-checkpoints", "central-run-manifests"}:
        raise ValueError(RESUME_NOTE)
    if category == "playback-review-cache":
        raise ValueError(PLAYBACK_NOTE)
    raise ValueError("this data category cannot be removed by generic cleanup")
