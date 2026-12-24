"""Lossless WebVTT parsing that changes cue payload text only."""

from __future__ import annotations

from html import unescape
import re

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


def _timing_index(lines: list[str], index: int) -> int | None:
    """A cue starts with a timing line, optionally preceded by one identifier."""
    if parse_srt_timestamp(lines[index]):
        return index
    if ("-->" not in lines[index] and index + 1 < len(lines)
            and parse_srt_timestamp(lines[index + 1])):
        return index + 1
    return None


def _metadata(line: str) -> bool:
    return bool(re.match(r"^(?:NOTE(?:[ \t]|$)|(?:STYLE|REGION)[ \t]*$)", line))


def _block_end(lines: list[str], index: int, *, header: bool = False) -> int:
    """A true blank ends a block. Spaces alone require evidence of a boundary."""
    while index < len(lines) and lines[index]:
        if lines[index].strip():
            # Keep the first cue even when its separator after WEBVTT is missing.
            if header and _timing_index(lines, index) is not None:
                return index
            index += 1
            continue
        gap = index
        while index < len(lines) and lines[index].isspace():
            index += 1
        if index == len(lines) or not lines[index] or _timing_index(lines, index) is not None:
            return gap
        # A standalone word such as NOTE can be the last line of a speech.
        if _metadata(lines[index]) and (
            lines[index].strip() not in {"NOTE", "STYLE", "REGION"}
            or (index + 1 < len(lines) and lines[index + 1].strip())
        ):
            return gap
    return index


def _protect_payload(text: str) -> tuple[str, dict[str, str]]:
    if not text:
        # Retain the physical cue and its ID for validation and review. Existing
        # verbatim handling excludes it from dispatch, retries and memory.
        return "", {"__verbatim__": ""}
    protected, tags = protect_inline_tags_and_linebreaks(text)

    def local_layout(match: re.Match[str]) -> str:
        # One protected boundary between occupied lines. Keep the exact space
        # and tab runs local, even when the provider normalizes whitespace.
        key = match[1]
        tags[key] = re.sub(r"<ASS_BREAK_\d+>", lambda m: tags.pop(m[0]), match[0])
        return key

    protected = re.sub(r"(<ASS_BREAK_\d+>)(?:\s+<ASS_BREAK_\d+>)+", local_layout, protected)
    return protected, tags


def parse_vtt(text: str, ext: str) -> SubtitleDocument:
    lines = physical_lines(text)
    output_ext = ext if ext in {".vtt", ".webvtt"} else ".vtt"
    doc = SubtitleDocument("vtt", ext, output_ext, lines, [])
    index = 0
    if lines and re.match(r"^\ufeff?WEBVTT(?:[ \t]|$)", lines[0]):
        index = _block_end(lines, 1, header=True)
    while index < len(lines):
        if not lines[index].strip():
            index += 1
            continue
        # A line such as NOTE 1 immediately before timing is a cue identifier.
        timestamp_index = _timing_index(lines, index)
        if timestamp_index is None:
            if _metadata(lines[index]):
                index = _block_end(lines, index + 1)
                continue
            if len(doc.parse_errors) < 10:
                doc.parse_errors.append(
                    f"WebVTT text outside a cue at line {index + 1}. "
                    "Remove a stray empty line or add a cue timing line."
                )
            index += 1
            continue
        identifier = lines[index].strip() if index != timestamp_index else ""
        start_raw, end_raw = lines[timestamp_index].split("-->", 1)
        start, end = vtt_time_to_srt(start_raw), vtt_time_to_srt(end_raw)
        payload_start = timestamp_index + 1
        index = _block_end(lines, payload_start)
        # Leading layout stays in the local shell outside the editable range.
        while payload_start < index and not lines[payload_start].strip():
            payload_start += 1
        payload = lines[payload_start:index]
        if not payload or payload_start != timestamp_index + 1 or any(not line.strip() for line in payload):
            doc.interpretation = ":vtt-payload-v1"
        original_text = "\n".join(payload).strip()
        cue_text, tags = _protect_payload(original_text)
        tags.update({"__start__": start, "__end__": end})
        voice = re.search(r"<v(?:\.[^ >]+)*\s+([^>]+)>", original_text, re.IGNORECASE)
        if voice and voice.group(1).strip():
            tags["__speaker__"] = voice.group(1).strip()
        unit_id = str(len(doc.units) + 1)
        doc.cues.append({
            "number": identifier or unit_id, "start": start, "end": end, "unit_id": unit_id,
            "timestamp_index": timestamp_index, "payload_start": payload_start, "payload_end": index,
        })
        doc.units.append(TranslationUnit(unit_id, cue_text, original_text, cue_index=len(doc.cues) - 1, tags=tags))
    return doc.with_line_endings(text)
