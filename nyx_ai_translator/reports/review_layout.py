"""Review-only display and inverse layout mapping. Subtitle syntax stays local."""
from __future__ import annotations

from dataclasses import replace
from difflib import SequenceMatcher
import re
from typing import Any

from nyx_ai_translator.pipeline.qa import (
    RIGHT_TO_LEFT_EMBEDDING, RIGHT_TO_LEFT_MARK, anchor_rtl_lines, stabilize_rtl_bidi_presentation,
)
from nyx_ai_translator.subtitles.ass import (
    INLINE_TAG_RE, STRAY_PLACEHOLDER_RE, physical_lines, protect_ass_tags,
    protect_inline_tags_and_linebreaks, restore_tags, strip_bidi_presentation_controls,
)
from nyx_ai_translator.subtitles.integrity import ANGLE_LITERAL, review_markup
from nyx_ai_translator.subtitles.vtt import VTT_ENTITY, escape_visible, visible_entity

PRESENTATION_TOKEN_RE = re.compile(r"<(?:TAG|ASS_BREAK|INLINE_TAG)_\d+>")
ASS_OVERRIDE_RE = re.compile(r"\{[^{}]*\}")


def _expand_visible(text: str, tags: dict[str, str], vtt: bool, legacy: bool = False) -> str:
    """Keep literal dialogue such as addresses and entities visible during layout."""
    def expand(match):
        value = tags.get(match[0], "")
        if value == r"\h":
            return "\u00a0"
        if not legacy and (value == "<" or ANGLE_LITERAL.fullmatch(value)):
            return value
        if match[0].startswith("<INLINE_TAG_") and value and not value.startswith("<"):
            return "&" if legacy and vtt and value == "&amp;" else value
        return match[0]

    return PRESENTATION_TOKEN_RE.sub(expand, text)


def _ruby_prefix(unit: Any) -> str:
    # Parser-protected dictionary definitions keep the entire lemma as one token.
    first = PRESENTATION_TOKEN_RE.match(unit.text)
    value = unit.tags.get(first[0], "") if first else ""
    if value.lower().startswith("<ruby>") and "</ruby>" in value.lower():
        return INLINE_TAG_RE.sub("", value)
    return ""


def display_text(unit: Any, fmt: str, *, legacy: bool = False) -> str:
    tags = unit.tags
    if not legacy and "__verbatim__" in tags:
        raw = strip_bidi_presentation_controls(unit.original_text)
        return VTT_ENTITY.sub(lambda m: visible_entity(m[0]), raw) if fmt == "vtt" else raw
    visible = PRESENTATION_TOKEN_RE.sub(
        lambda match: "\n" if match.group(0).startswith("<ASS_BREAK_") else "",
        _expand_visible(unit.text, tags, fmt == "vtt", legacy),
    )
    for key, value in tags.items():
        if key.startswith("<NYX_LITERAL_"):
            visible = visible.replace(key, value)
    if legacy:
        visible = ASS_OVERRIDE_RE.sub("", visible)
    else:
        visible = _ruby_prefix(unit) + visible
        if fmt == "vtt":
            # Decode after removing actual markers. Escaped <TAG_1> is dialogue.
            visible = VTT_ENTITY.sub(lambda m: visible_entity(m[0]), visible)
    return strip_bidi_presentation_controls(visible)


def stabilize_edit(original: str, value: str, language: str = "", *, ass: bool = True) -> str:
    if language:
        stabilized = stabilize_rtl_bidi_presentation(value, language, ass=ass)
        if stabilized != value:
            return stabilized
    if RIGHT_TO_LEFT_EMBEDDING in original:
        return anchor_rtl_lines(value, ass=ass)
    if RIGHT_TO_LEFT_MARK in original:
        return anchor_rtl_lines(value, marks="rlm", ass=ass)
    return value


def _mapped_boundary(
    matcher: SequenceMatcher, source_position: int, target_length: int,
) -> int:
    for tag, source_start, source_end, edit_start, edit_end in matcher.get_opcodes():
        if source_start <= source_position <= source_end:
            if tag == "equal":
                return edit_start + min(source_position - source_start, edit_end - edit_start)
            if source_end == source_start:
                return edit_start
            ratio = (source_position - source_start) / (source_end - source_start)
            return edit_start + round(ratio * (edit_end - edit_start))
    return target_length


def _place_on_word_edge(text: str, position: int, edges: set[int], before: str, after: str) -> int:
    """Move a proportional position out of a word, keeping the tag on the same side of its word as in the source.

    ``edges`` are line-break positions (they separate words). ``before``/``after`` are the source characters
    around the tag ("" at the ends of the cue).
    """
    def inside(at: int) -> bool:
        return 0 < at < len(text) and at not in edges and text[at - 1].isalnum() and text[at].isalnum()

    if inside(position):
        left = right = position
        while inside(left):
            left -= 1
        while inside(right):
            right += 1
        position = left if position - left <= right - position else right
    closes_word = bool(before) and not before.isspace() and (not after or after.isspace())
    opens_word = bool(after) and not after.isspace() and (not before or before.isspace())
    if closes_word:
        while position > 0 and position not in edges and text[position - 1].isspace():
            position -= 1
    elif opens_word:
        while position < len(text) and text[position].isspace():
            position += 1
    return position


def restore_protected_layout(unit: Any, edited_visible: str, *, ass_breaks: bool = True,
                             vtt: bool = False) -> str:
    """Reapply every structural token hidden by playback review.

    Cue text remains pleasant to edit, while ASS overrides and inline HTML/VTT markup survive even when the
    styled words change. Line breaks follow the edited text: each typed line break reuses the cue's original
    break in order, an added one becomes a native break (\\N in ASS), and a removed one is dropped. Raw newlines
    never reach the file, where an ASS line would be cut and its rest silently lost.
    """
    if "__verbatim__" in unit.tags:
        return escape_visible(edited_visible.replace("&", "&amp;")) if vtt else edited_visible
    prefix = _ruby_prefix(unit)
    if prefix and not edited_visible.startswith(prefix):
        raise ValueError(f"Edit the protected ruby annotation in Text Review (cue {unit.id})")
    edited_visible = edited_visible[len(prefix):]
    protected = _expand_visible(unit.text, unit.tags, vtt)
    literals = {value: key for key, value in unit.tags.items() if key.startswith("<NYX_LITERAL_")}
    if vtt:
        edited_visible = edited_visible.replace("&", "&amp;")
        for token in STRAY_PLACEHOLDER_RE.findall(edited_visible):
            escaped = "&lt;" + token[1:-1] + "&gt;"
            if escaped in protected:
                if token in literals:
                    raise ValueError(f"Use Text Review to distinguish duplicate literals in cue {unit.id}")
                literals[token] = escaped
    if any(token not in literals for token in STRAY_PLACEHOLDER_RE.findall(edited_visible)):
        raise ValueError("unexpected subtitle placeholder in edit")
    edited_visible = STRAY_PLACEHOLDER_RE.sub(lambda m: literals[m[0]], edited_visible)
    lines = physical_lines(edited_visible)
    flat = "".join(lines)
    newline_positions: list[int] = []
    position = 0
    for line in lines[:-1]:
        position += len(line)
        newline_positions.append(position)
    markers = list(PRESENTATION_TOKEN_RE.finditer(protected))
    break_tokens = [m.group(0) for m in markers if m.group(0).startswith("<ASS_BREAK_")]
    style_markers = [m for m in markers if not m.group(0).startswith("<ASS_BREAK_")]

    insertions: dict[int, list[str]] = {}
    if style_markers:
        source_flat = PRESENTATION_TOKEN_RE.sub("", protected)
        matcher = SequenceMatcher(None, source_flat, flat, autojunk=False)
        # A rewritten line has no reliable character alignment: place styling by proportion, on word edges.
        rewritten = matcher.ratio() < 0.5
        visible_position = 0
        cursor = 0
        for marker in markers:
            visible_position += len(PRESENTATION_TOKEN_RE.sub("", protected[cursor:marker.start()]))
            cursor = marker.end()
            if marker.group(0).startswith("<ASS_BREAK_"):
                continue
            if rewritten:
                share = visible_position / len(source_flat) if source_flat else 0.0
                at = _place_on_word_edge(
                    flat, round(share * len(flat)), set(newline_positions),
                    source_flat[visible_position - 1] if visible_position > 0 else "",
                    source_flat[visible_position] if visible_position < len(source_flat) else "",
                )
            else:
                at = _mapped_boundary(matcher, visible_position, len(flat))
            insertions.setdefault(max(0, min(len(flat), at)), []).append(marker.group(0))
    native_break = "\\N" if ass_breaks else "\n"
    for index, at in enumerate(newline_positions):
        insertions.setdefault(at, []).append(break_tokens[index] if index < len(break_tokens) else native_break)

    pieces: list[str] = []
    for at in range(len(flat) + 1):
        pieces.extend(insertions.get(at, ()))
        if at < len(flat):
            pieces.append(flat[at])
    result = "".join(pieces)
    if ass_breaks:
        result = result.replace("\u00a0", r"\h")
    if vtt:
        # Escape visible text before expanding markup.
        result = escape_visible(result)
        if "&gt;" in unit.original_text:
            result = re.sub(r"<[^<>]+>|>", lambda m: "&gt;" if m[0] == ">" else m[0], result)
    restored = restore_tags(result, unit.tags)
    if "<ruby" in unit.original_text.lower():
        ruby = re.compile(r"<ruby>.*?</ruby>", re.I | re.S)
        if ruby.findall(unit.original_text) != ruby.findall(restored):
            raise ValueError(f"Edit the protected ruby annotation in Text Review (cue {unit.id})")
    return restored


def verify_visible(unit: Any, fmt: str, value: str, rendered: str) -> None:
    if review_markup(rendered, fmt) != review_markup(unit.original_text, fmt):
        raise ValueError(f"Review must preserve subtitle markup for cue {unit.id}")
    text, tags = protect_ass_tags(rendered) if fmt == "ass" else protect_inline_tags_and_linebreaks(
        rendered, srt=fmt == "srt",
    )
    projected = display_text(replace(unit, original_text=rendered, text=text, tags=tags), fmt)
    if projected != strip_bidi_presentation_controls(value):
        raise ValueError(f"Cannot preserve visible text for cue {unit.id}. Check markup in Text Review.")



def raw_correction(unit: Any, value: str, fmt: str) -> str:
    """Raw edits own their markup. Keep placement on plain ASS sign corrections."""
    original = unit.original_text
    if fmt == "ass" and "{\\" not in value:
        leading = re.match(r"(?:\{\\[^{}]*\})+", original)
        if leading:
            positions = []
            for block in ASS_OVERRIDE_RE.findall(leading[0]):
                placement = re.findall(r"\\(?:an[1-9]|(?:pos|move)\([^{}\\]*\))", block)
                if placement:
                    positions.append("{" + "".join(placement) + "}")
            value = "".join(positions) + value
    return stabilize_edit(original, value, ass=fmt == "ass")
