"""SRT parsing and timestamp helpers."""

from __future__ import annotations

import re
from typing import Any

from nyx_ai_translator.models import SubtitleDocument, TranslationUnit
from nyx_ai_translator.subtitles.ass import bind_dialogue_revision, physical_lines, protect_inline_tags_and_linebreaks


TIMESTAMP_TOKEN = r"(?:\d+:)?\d{2}:\d{2}[,.]\d{1,3}"
TIMESTAMP_LINE_RE = re.compile(
    rf"^\s*(?P<start>{TIMESTAMP_TOKEN})\s*-->\s*"
    rf"(?P<end>{TIMESTAMP_TOKEN})(?:\s+.*)?$"
)


def srt_time_to_vtt(value: str) -> str:
    return value.replace(",", ".")


def parse_srt_timestamp(line: str) -> tuple[str, str] | None:
    match = TIMESTAMP_LINE_RE.fullmatch(line)
    if match is None:
        return None
    return match.group("start"), match.group("end")


def parse_srt(text: str, ext: str) -> SubtitleDocument:
    lines = physical_lines(text)
    units: list[TranslationUnit] = []
    cues: list[dict[str, Any]] = []
    index = 0
    while index < len(lines):
        parsed_timestamp = parse_srt_timestamp(lines[index])
        if parsed_timestamp is None:
            index += 1
            continue
        timestamp_index = index
        number = lines[index - 1].strip() if index > 0 and lines[index - 1].strip().isdigit() else str(len(cues) + 1)
        start, end = parsed_timestamp
        index += 1
        payload_start = index
        payload: list[str] = []
        while index < len(lines):
            if not lines[index].strip():
                index += 1
                break
            if parse_srt_timestamp(lines[index]) is not None:
                break
            if (
                index + 1 < len(lines)
                and lines[index].strip().isdigit()
                and parse_srt_timestamp(lines[index + 1]) is not None
            ):
                break
            payload.append(lines[index])
            index += 1
        original_text = "\n".join(payload).strip()
        cue_text, tags = protect_inline_tags_and_linebreaks(original_text, srt=True)
        tags.update({"__start__": start, "__end__": end})
        unit_id = str(len(units) + 1)
        cues.append({
            "number": number, "start": start, "end": end, "unit_id": unit_id,
            "timestamp_index": timestamp_index, "payload_start": payload_start,
            "payload_end": payload_start + len(payload),
        })
        units.append(TranslationUnit(unit_id, cue_text, original_text, cue_index=len(cues) - 1, tags=tags))
    doc = SubtitleDocument("srt", ext, ".srt", lines, units, cues)
    return bind_dialogue_revision(doc).with_line_endings(text)
