"""Subtitle format dispatch and structure-preserving rebuild."""

from __future__ import annotations

from typing import Callable, Mapping

from nyx_ai_translator.models import SubtitleDocument
from nyx_ai_translator.subtitles.ass import parse_ass, parse_ass_dialogue_text, physical_lines, restore_tags
from nyx_ai_translator.subtitles.srt import parse_srt
from nyx_ai_translator.subtitles.vtt import escape_visible, parse_vtt


def parse_subtitle_text(text: str, ext: str) -> SubtitleDocument:
    ext = ext.lower()
    if ext in {".ass", ".ssa"}:
        return parse_ass(text, ext)
    if ext == ".srt":
        return parse_srt(text, ext)
    if ext in {".vtt", ".webvtt"}:
        return parse_vtt(text, ext)
    raise ValueError(f"Unsupported subtitle format: {ext}")


def rendered_payloads(doc: SubtitleDocument, translations: Mapping[str, str], *, raw: bool = False) -> dict[str, str]:
    """Return only changed payloads. Review values already contain the actual markup."""
    payloads = {}
    for unit in doc.units:
        value = translations.get(unit.id)
        if value is None or value == unit.original_text or (not raw and value == unit.text):
            continue
        vtt = doc.format == "vtt" and doc.output_ext in {".vtt", ".webvtt"}
        if vtt:
            value = escape_visible(value, raw=raw)
        restored = value if raw else restore_tags(value, unit.tags)
        payloads[unit.id] = restored.replace("-->", "--&gt;") if vtt else restored
    return payloads


def rebuild_subtitle(doc: SubtitleDocument, translations: Mapping[str, str], *, raw: bool = False,
                     transform: Callable[[str], str] | None = None,
                     expected: dict[str, str] | None = None) -> str:
    payloads = rendered_payloads(doc, translations, raw=raw)
    if transform:
        payloads = {key: transform(value) for key, value in payloads.items()}
    if expected is not None:
        expected.update(payloads)
    lines = list(doc.original_lines)
    if doc.format == "ass":
        for unit in doc.units:
            if unit.id not in payloads or unit.line_index is None:
                continue
            prefix = unit.tags.get("__ass_prefix__")
            suffix = unit.tags.get("__ass_suffix__", "")
            if not prefix:
                parsed = parse_ass_dialogue_text(lines[unit.line_index])
                if not parsed:
                    continue
                prefix, _old_text = parsed
            lines[unit.line_index] = prefix + payloads[unit.id] + suffix
        return "\n".join(lines) + ("\n" if lines else "")
    if doc.format == "srt" or (doc.format == "vtt" and doc.output_ext in {".vtt", ".webvtt"}):
        for cue in reversed(doc.cues):
            if cue["unit_id"] in payloads:
                lines[cue["payload_start"]:cue["payload_end"]] = physical_lines(payloads[cue["unit_id"]])
        return "\n".join(lines) + ("\n" if lines else "")
    if doc.format == "vtt":
        units_by_id = {unit.id: unit for unit in doc.units}
        blocks = []
        for cue in doc.cues:
            unit_id = cue["unit_id"]
            text = payloads.get(unit_id, units_by_id[unit_id].original_text)
            blocks.append(f"{cue['number']}\n{cue['start']} --> {cue['end']}\n{text}")
        return "\n\n".join(blocks) + ("\n" if blocks else "")
    raise ValueError(f"Unsupported doc format: {doc.format}")
