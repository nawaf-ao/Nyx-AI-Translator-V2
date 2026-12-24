"""Preview-first text corrections. No provider calls or automatic memory reuse."""

from __future__ import annotations

import errno
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from nyx_ai_translator.storage import publication
from nyx_ai_translator.subtitles.common import rendered_payloads

# Treat markup, transport tokens, ASS controls and physical breaks as immutable.
PROTECTED = re.compile(r"\{[^{}]*\}|<[^<>]*>|\\[Nnh]|\r\n?|\n")


def publish_estimate_report(requested: Path, estimate: dict[str, Any]) -> Path:
    """Publish a completed UTF-8 report under a free generated name."""
    try:
        return publication.artifact("estimate", requested, json.dumps(estimate, ensure_ascii=False, indent=2).encode())
    except OSError as exc:
        if publication.sys.platform != "win32" and exc.errno in {
            errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS,
        }:
            raise OSError(
                "Cannot safely publish the estimate report in this folder. "
                "Choose another artifacts folder that allows hard links."
            ) from None
        raise


def publish_translation_no_clobber(temporary: Path, destination: Path) -> bool | None:
    """Compatibility entry point for the private OCR retention stage."""
    return publication._publish_no_clobber(temporary, destination)


def edit_fingerprint(edits: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(edits, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def validate_payload(before: str, after: str, *, ass: bool = False) -> str:
    from nyx_ai_translator.pipeline.qa import added_forbidden_controls

    if not isinstance(after, str) or not after.strip():
        raise ValueError("edited cue cannot be empty")
    after = after.replace("\r\n", "\n").replace("\r", "\n")
    if ass and "\n" in after:
        raise ValueError(r"ASS events must stay on one physical line. Use \N for a line break.")
    lines = after.split("\n")
    if any(not line for line in lines) or not lines[0].strip() or not lines[-1].strip():
        raise ValueError("remove empty lines inside the edited cue")
    # Parsed WebVTT may have authored layout between occupied lines. A text
    # correction must keep each such line at its original index, byte for byte.
    original_gaps = [(i, line) for i, line in enumerate(before.split("\n")) if line.isspace()]
    edited_gaps = [(i, line) for i, line in enumerate(lines) if line.isspace()]
    if edited_gaps != original_gaps:
        raise ValueError("preserve the original whitespace-only lines inside the edited cue")
    if added_forbidden_controls(before, after):
        raise ValueError("text correction contains a control character")
    try:
        after.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("edited cue contains invalid Unicode") from None
    return after


def validate_text_change(before: str, after: str) -> None:
    validate_payload(before, after)
    if len(after.encode("utf-8")) > 65536:
        raise ValueError("edited cue is too large")
    if PROTECTED.findall(before) != PROTECTED.findall(after):
        raise ValueError("text correction must preserve markup and line breaks")


def preview_replacement(edits: dict[str, str], find: Any, replacement: Any,
                        cue_ids: Any, *, whole_word: bool = False) -> dict[str, Any]:
    if not isinstance(find, str) or not find or len(find) > 1000:
        raise ValueError("find text must contain 1–1000 characters")
    if not isinstance(replacement, str) or len(replacement) > 4000:
        raise ValueError("replacement must be text of at most 4000 characters")
    if PROTECTED.search(find) or PROTECTED.search(replacement):
        raise ValueError("bulk correction accepts text only, not markup or line breaks")
    if not isinstance(cue_ids, list) or not cue_ids or not all(isinstance(item, str) for item in cue_ids) or len(set(cue_ids)) != len(cue_ids):
        raise ValueError("select one or more unique cue IDs")
    if set(cue_ids) - edits.keys():
        raise ValueError("unknown cue ID in correction")
    expression = re.escape(find)
    if whole_word:
        expression = r"(?<!\w)" + expression + r"(?!\w)"
    pattern = re.compile(expression)
    changes = []
    for cue_id in cue_ids:
        before = edits[cue_id]
        # Replacements never cross a formatting boundary or touch tag attributes.
        parts: list[str] = []
        offset = 0
        for match in PROTECTED.finditer(before):
            parts.extend((pattern.sub(lambda _: replacement, before[offset:match.start()]), match.group()))
            offset = match.end()
        parts.append(pattern.sub(lambda _: replacement, before[offset:]))
        after = "".join(parts)
        if before != after:
            validate_text_change(before, after)
            changes.append({"id": cue_id, "before": before, "after": after})
    return {"fingerprint": edit_fingerprint(edits), "changes": changes,
            "matched_cues": len(changes), "selected_cues": len(cue_ids)}


def apply_preview(edits: dict[str, str], preview: dict[str, Any], *, undo: bool = False) -> dict[str, str]:
    expected = preview.get("after_fingerprint" if undo else "fingerprint")
    if edit_fingerprint(edits) != expected:
        raise ValueError("subtitle changed since preview; preview again before applying or undoing")
    result = dict(edits)
    for change in preview["changes"]:
        cue_id = change["id"]
        before, after = (change["after"], change["before"]) if undo else (change["before"], change["after"])
        if cue_id not in edits or edits[cue_id] != before:
            raise ValueError("stale or unknown cue in correction")
        validate_text_change(before, after)
        result[cue_id] = after
    return result


def validate_preset(preset: Any) -> dict[str, Any]:
    """Portable data only; rule order is significant and no regex is executed."""
    if not isinstance(preset, dict) or set(preset) != {"version", "name", "rules"}:
        raise ValueError("preset requires version, name and rules only")
    if type(preset["version"]) is not int or preset["version"] != 1:
        raise ValueError("unsupported preset version")
    if not isinstance(preset["name"], str) or not preset["name"].strip() or len(preset["name"]) > 80:
        raise ValueError("preset name must contain 1–80 characters")
    rules = preset["rules"]
    if not isinstance(rules, list) or not 1 <= len(rules) <= 50:
        raise ValueError("preset requires 1–50 rules")
    for rule in rules:
        if not isinstance(rule, dict) or set(rule) != {"find", "replacement", "whole_word"} or type(rule["whole_word"]) is not bool:
            raise ValueError("each rule requires find, replacement and boolean whole_word")
        preview_replacement({"1": "validation"}, rule["find"], rule["replacement"], ["1"], whole_word=rule["whole_word"])
    return json.loads(json.dumps(preset, ensure_ascii=False))


def preview_preset(edits: dict[str, str], preset: Any, cue_ids: Any) -> dict[str, Any]:
    preset = validate_preset(preset)
    current = dict(edits)
    counts = []
    for rule in preset["rules"]:
        step = preview_replacement(current, rule["find"], rule["replacement"], cue_ids, whole_word=rule["whole_word"])
        current = apply_preview(current, step)
        counts.append(step["matched_cues"])
    changes = [{"id": key, "before": edits[key], "after": current[key]} for key in cue_ids if edits[key] != current[key]]
    return {"fingerprint": edit_fingerprint(edits), "changes": changes,
            "matched_cues": len(changes), "selected_cues": len(cue_ids),
            "preset": preset, "rule_matches": counts}


def agent_review_operation(action: str, payload: dict[str, Any], path_policy: Any) -> dict[str, Any]:
    """Machine CLI/API counterpart; no network and no overwriting input/output."""
    from nyx_ai_translator.pipeline.memory import TranslationMemory
    from nyx_ai_translator.subtitle_encoding import read_subtitle_text
    from nyx_ai_translator.subtitles import checked_document, rebuild_subtitle

    allowed = ({"memory_path", "source_text", "source_language", "target_language"} if action == "memory-suggest"
               else {"input_path", "operation", "find", "replacement", "cue_ids", "whole_word", "expected_preview", "output_path", "preset"})
    if set(payload) - allowed:
        raise ValueError("unknown review operation field")
    if action == "memory-suggest":
        memory_path = path_policy.resolve(payload.get("memory_path"), label="translation memory", must_exist=True)
        with TranslationMemory(memory_path, read_only=True) as memory:
            return {"suggestions": memory.suggest(str(payload.get("source_text", "")),
                str(payload.get("source_language", "")), str(payload.get("target_language", "")))}
    source = path_policy.resolve(payload.get("input_path"), label="subtitle input", must_exist=True)
    fingerprint = hashlib.sha256(source.read_bytes()).hexdigest()
    doc = checked_document(read_subtitle_text(source), source.suffix)

    def recheck() -> None:
        if hashlib.sha256(source.read_bytes()).hexdigest() != fingerprint:
            raise ValueError("subtitle changed since preview; request a fresh preview")

    recheck()
    doc.output_ext = source.suffix.lower()
    mapping = {unit.id: unit.original_text for unit in doc.units}
    ids = payload.get("cue_ids")
    if not isinstance(ids, list) or len(ids) > 100:
        raise ValueError("select at most 100 cue IDs per automation correction")
    if any(len(mapping.get(cue_id, "")) > 4000 for cue_id in ids if isinstance(cue_id, str)):
        raise ValueError("automation correction supports cues of at most 4000 characters")
    preview = (preview_preset(mapping, payload["preset"], ids) if "preset" in payload else
               preview_replacement(mapping, payload.get("find"), payload.get("replacement"), ids,
                                   whole_word=payload.get("whole_word") is True))
    for change in preview["changes"]:
        validate_payload(change["before"], change["after"], ass=doc.format == "ass")
    # Bind confirmation to both the file bytes (including styles/timing) and exact changes.
    preview["file_sha256"] = fingerprint
    preview_id = hashlib.sha256(json.dumps(preview, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    preview["preview_id"] = preview_id
    operation = payload.get("operation", "preview")
    if operation == "preview":
        return {"preview": preview, "saved": False}
    if operation != "apply" or payload.get("expected_preview") != preview_id:
        raise ValueError("apply requires the matching expected_preview from a fresh preview")
    destination = path_policy.resolve(payload.get("output_path"), label="reviewed output")
    if destination == source or destination.suffix.lower() != source.suffix.lower():
        raise ValueError("choose a separate output with the same subtitle format")
    if destination.exists():
        raise FileExistsError("reviewed output already exists; choose a new path")
    edits = apply_preview(mapping, preview)
    text = rebuild_subtitle(doc, edits, raw=True)
    publication.reviewed(doc, text, [destination], protected=(source,), recheck=recheck,
                         expected=rendered_payloads(doc, edits, raw=True))
    return {"saved": True, "output_path": str(destination), "changed_cues": preview["matched_cues"],
            "undo": "Original input is unchanged; discard the reviewed copy to undo."}
