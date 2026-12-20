"""Structure-preserving subtitle parsers and rebuilders."""

from .ass import (
    ass_text_is_vector_drawing,
    parse_ass,
    parse_ass_dialogue_parts,
    parse_ass_dialogue_text,
    parse_ass_event_format,
    protect_ass_tags,
    protect_inline_tags,
    restore_tags,
    strip_bidi_presentation_controls,
)
from .common import parse_subtitle_text, rebuild_subtitle
from .srt import parse_srt, parse_srt_timestamp, srt_time_to_vtt
from .vtt import parse_vtt, vtt_time_to_srt
from .integrity import SubtitlePreflight, checked_document, subtitle_preflight

__all__ = [
    "ass_text_is_vector_drawing", "parse_ass", "parse_ass_dialogue_parts",
    "parse_ass_dialogue_text", "parse_ass_event_format", "protect_ass_tags", "protect_inline_tags",
    "restore_tags", "strip_bidi_presentation_controls", "parse_subtitle_text", "rebuild_subtitle", "parse_srt",
    "parse_srt_timestamp", "srt_time_to_vtt", "parse_vtt", "vtt_time_to_srt",
    "SubtitlePreflight", "checked_document", "subtitle_preflight",
]
