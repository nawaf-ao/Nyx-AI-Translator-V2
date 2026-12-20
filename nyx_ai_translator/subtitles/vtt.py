"""Lossless WebVTT parsing that changes cue payload text only."""

from __future__ import annotations

from html import unescape
import re
from typing import Any

from nyx_ai_translator.models import SubtitleDocument, TranslationUnit
from nyx_ai_translator.subtitles.ass import physical_lines, protect_inline_tags_and_linebreaks
from nyx_ai_translator.subtitles.srt import parse_srt_timestamp


VTT_ENTITY = re.compile(r"&(?:amp|lt|gt|nbsp|#\d{1,8}|#[xX][\da-fA-F]{1,8});")


def visible_entity(value: str) -> str:
    """Decode one complete cue escape, never partial HTML names or nested escapes."""
    if VTT_ENTITY.fullmatch(value):
        decoded = unescape(value)
        if (len(decoded) == 1 and decoded.isprintable()) or decoded == "\u00a0":
            return decoded
    return value


def escape_visible(text: str, *, raw: bool = False) -> str:
    """Escape dialogue, leaving protected substitutions and existing entities intact."""
    from .ass import INLINE_TAG_RE, STRAY_PLACEHOLDER_RE

    tokens = r"<NYX_LITERAL_[0-9a-f]+_\d+>|" + STRAY_PLACEHOLDER_RE.pattern
    if raw:
        tokens += "|" + INLINE_TAG_RE.pattern

    def escape(match: re.Match[str]) -> str:
        return {"<": "&lt;", "&": "&amp;", "-->": "--&gt;"}.get(match[0], match[0])
    return re.sub(tokens + r"|&(?!(?:[A-Za-z][A-Za-z0-9]+|#\d+|#[xX][\da-fA-F]+);)|<|-->", escape, text)


def vtt_time_to_srt(value: str) -> str:
    token = value.split()[0].replace(".", ",")
    return "00:" + token if token.count(":") == 1 else token


def parse_vtt(text: str, ext: str) -> SubtitleDocument:
    original_lines = physical_lines(text)
    units: list[TranslationUnit] = []
    cues: list[dict[str, Any]] = []
    index = 0
    while index < len(original_lines):
        if parse_srt_timestamp(original_lines[index]) is None:
            index += 1
            continue
        timestamp_index = index
        identifier_index = index - 1 if index > 0 and original_lines[index - 1].strip() else None
        start_raw, end_raw = original_lines[index].split("-->", 1)
        end_token = end_raw.strip().split()[0]
        start, end = vtt_time_to_srt(start_raw.strip()), vtt_time_to_srt(end_token)
        index += 1
        payload_start = index
        while index < len(original_lines) and original_lines[index].strip():
            index += 1
        payload_end = index
        original_text = "\n".join(original_lines[payload_start:payload_end]).strip()
        cue_text, tags = protect_inline_tags_and_linebreaks(original_text)
        tags.update({"__start__": start, "__end__": end})
        voice = re.search(r"<v(?:\.[^ >]+)*\s+([^>]+)>", original_text, re.IGNORECASE)
        if voice and voice.group(1).strip():
            tags["__speaker__"] = voice.group(1).strip()
        unit_id = str(len(units) + 1)
        identifier = original_lines[identifier_index].strip() if identifier_index is not None else ""
        cues.append({"number": identifier or str(len(cues) + 1), "start": start, "end": end, "unit_id": unit_id, "timestamp_index": timestamp_index, "payload_start": payload_start, "payload_end": payload_end})
        units.append(TranslationUnit(unit_id, cue_text, original_text, cue_index=len(cues) - 1, tags=tags))
    output_ext = ext if ext in {".vtt", ".webvtt"} else ".vtt"
    return SubtitleDocument("vtt", ext, output_ext, original_lines, units, cues).with_line_endings(text)
