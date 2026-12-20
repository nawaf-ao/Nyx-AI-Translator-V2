"""ASS/SSA event parsing, placeholder protection, and safe rebuilding helpers."""

from __future__ import annotations

import ast
import json
from html.entities import html5
import re
import uuid

from nyx_ai_translator.models import SubtitleDocument, TranslationUnit


ASS_TAG_RE = re.compile(r"\{[^{}]*\}")
ASS_CONTROL_RE = re.compile(r"\\[Nnh]")
INLINE_TAG_RE = re.compile(
    r"<(?!TAG_\d+>|ASS_BREAK_\d+>|INLINE_TAG_\d+>|NYX_LITERAL_[0-9a-f]+_\d+>)"
    r"(?:/?[A-Za-z][^<>]*|\d{2}:\d{2}(?::\d{2})?[.,]\d{3})>"
)
STRAY_PLACEHOLDER_RE = re.compile(
    r"</?(?:TAG|ASS_BREAK|INLINE_TAG)_\d+>"
)
BIDI_PRESENTATION_CONTROL_RE = re.compile(r"[\u200e\u200f\u202A-\u202E\u2066-\u2069]")


def _protect_literal_placeholder_text(text: str) -> tuple[str, dict[str, str]]:
    """Protect user text that happens to look like a Nyx transport token."""
    literals: dict[str, str] = {}
    nonce = uuid.uuid4().hex

    def repl(match: re.Match[str]) -> str:
        key = f"<NYX_LITERAL_{nonce}_{len(literals) + 1}>"
        literals[key] = match.group(0)
        return key

    return STRAY_PLACEHOLDER_RE.sub(repl, text), literals


def physical_lines(text: str) -> list[str]:
    """Subtitle records end only at CR, LF or CRLF. Keep other separators in dialogue."""
    if not text:
        return []
    return text.replace("\r\n", "\n").replace("\r", "\n").removesuffix("\n").split("\n")


def set_ass_auto_base_direction(text: str) -> tuple[str, int]:
    """Set every style's Encoding to -1 (renderer picks the paragraph direction from the text).

    For RTL targets, libass can draw Encoding 1 styles with a left-to-right base, so an Arabic line
    with a Latin name or quote in the middle shows its words out of order even with boundary RLM marks.
    Only the Encoding value of Style lines changes; every other byte is kept.
    """
    lines = re.findall(r"[^\r\n]*(?:\r\n?|\n)|[^\r\n]+$", text)
    in_styles, fields, changed = False, None, 0
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        ending = line[len(body):]
        stripped = body.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_styles = stripped.casefold() in {"[v4+ styles]", "[v4 styles]"}
            fields = None
            continue
        if not in_styles:
            continue
        if stripped.casefold().startswith("format:"):
            fields = [f.strip().casefold() for f in stripped.split(":", 1)[1].split(",")]
            continue
        if not stripped.startswith("Style:") or not fields or "encoding" not in fields:
            continue
        position = fields.index("encoding")
        head, values = body.split(":", 1)
        parts = values.split(",", len(fields) - 1)
        if len(parts) != len(fields) or parts[position].strip() == "-1":
            continue
        parts[position] = "-1"
        lines[index] = f"{head}:{','.join(parts)}{ending}"
        changed += 1
    return "".join(lines), changed


def strip_bidi_presentation_controls(text: str) -> str:
    """Remove renderer-only direction controls from editable/provider text.

    Nyx adds bidi presentation markers only at the final render boundary. If a
    generated subtitle is later reopened, those invisible controls must not be
    sent to a provider, shown in an editor, or included in semantic QA.
    """
    return BIDI_PRESENTATION_CONTROL_RE.sub("", text)


def protect_inline_tags(text: str) -> tuple[str, dict[str, str]]:
    """Protect SRT/ASS HTML and WebVTT cue markup from translation providers."""
    text = strip_bidi_presentation_controls(text)
    text, tags = _protect_literal_placeholder_text(text)

    return _protect_inline_tags_core(text, tags)


def _protect_inline_tags_core(
    text: str, tags: dict[str, str] | None = None,
) -> tuple[str, dict[str, str]]:
    """Protect inline tags after any literal transport tokens are escaped."""
    tags = {} if tags is None else tags

    def repl(match: re.Match[str]) -> str:
        key = f"<INLINE_TAG_{len(tags) + 1}>"
        tags[key] = match.group(0)
        return key

    return INLINE_TAG_RE.sub(repl, text), tags


def _literal_call(text: str) -> bool:
    # A syntactically complete display/debug print with literal arguments;
    # never execute it or freeze ordinary parenthesized dialogue.
    if not re.match(r"^\s*print\s*\(", text):
        return False
    try:
        expr = ast.parse(text.strip(), mode="eval").body
        return (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == "print"
                and not expr.keywords and all(isinstance(arg, ast.Constant) for arg in expr.args))
    except (SyntaxError, ValueError, RecursionError):
        return False


def _protect_visible_literals(text: str, tags: dict[str, str]) -> str:
    def store(match):
        key = f"<INLINE_TAG_{len(tags) + 1}>"
        tags[key] = match.group()
        return key
    # The ASCII semicolon terminates an entity; Arabic punctuation rules
    # apply to dialogue, not to that delimiter.
    text = re.sub(r"&(?:[A-Za-z][A-Za-z0-9]+|#\d+|#[xX][\da-fA-F]+);",
                  lambda m: store(m) if m[0][1:] in html5 or m[0].startswith("&#") else m[0], text)
    # Preserve actual destinations, not an at-sign in an email or an HTML colour.
    # Keep trailing sentence punctuation outside addresses.
    text = re.sub(r"(?i)\b(?:https?://|www\.)[^\s<>()]+[^\s<>().,!?;:]|\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b", store, text)
    text = re.sub(r"(?<![\w@#./])[@#][\w]+", store, text)
    if re.match(r"(?i)^\s*(?:copy|type|spell|write)\b", text) and re.search(r"(?i)\b(?:exactly|verbatim)\b", text):
        # Non-Latin examples inside an explicit English verbatim instruction.
        text = re.sub(r"[^\W\d_a-zA-Z](?:[^\W\d_a-zA-Z]|\u200c|\u200d|[\u064b-\u065f])*", store, text)
    return text


def protect_inline_tags_and_linebreaks(text: str) -> tuple[str, dict[str, str]]:
    """Protect inline markup and exact physical cue breaks for SRT/WebVTT."""

    # A complete JSON object/array is on-screen code, not a sentence with braces.
    if _literal_call(text):
        return "", {"__verbatim__": text}
    if text.lstrip().startswith(("{", "[")):
        try:
            if isinstance(json.loads(text), (dict, list)):
                return "", {"__verbatim__": text}
        except (ValueError, RecursionError):
            pass
    # In a dictionary-style ruby example the lemma and its reading are the
    # subject being defined. Regular ruby dialogue remains translatable.
    ruby = re.match(r"^<ruby>[^<]+<rt>[^<]+</rt></ruby>[\u3400-\u9fff]*(?=\s+means\b)", text, re.I)
    if ruby:
        protected, tags = protect_inline_tags(text[ruby.end():])
        key = f"<INLINE_TAG_{len(tags) + 1}>"
        tags[key] = ruby.group()
        protected = key + protected
    else:
        protected, tags = protect_inline_tags(text)
    protected = _protect_visible_literals(protected, tags)
    def override(match: re.Match[str]) -> str:
        key = f"<TAG_{len(tags) + 1}>"
        tags[key] = match.group()
        return key
    protected = re.sub(r"\{\\[^{}\n]+\}", override, protected)
    leading = re.match(r"(?:<TAG_\d+>)+", protected)
    if leading:
        tags["__leading__"] = leading.group()
        protected = protected[leading.end():]
    counter = 1

    def break_repl(_match: re.Match[str]) -> str:
        nonlocal counter
        key = f"<ASS_BREAK_{counter}>"
        counter += 1
        tags[key] = "\n"
        return key

    return re.sub(r"\n", break_repl, protected), tags


def protect_ass_tags(text: str) -> tuple[str, dict[str, str]]:
    text = strip_bidi_presentation_controls(text)
    text, tags = _protect_literal_placeholder_text(text)
    counter = 1

    def repl(match: re.Match[str]) -> str:
        nonlocal counter
        key = f"<TAG_{counter}>"
        counter += 1
        tags[key] = match.group(0)
        return key

    protected = ASS_TAG_RE.sub(repl, text)

    def control_repl(match: re.Match[str]) -> str:
        nonlocal counter
        key = f"<ASS_BREAK_{counter}>"
        counter += 1
        tags[key] = match.group(0)
        return key

    protected = ASS_CONTROL_RE.sub(control_repl, protected)
    protected, inline_tags = _protect_inline_tags_core(protected)
    tags.update(inline_tags)
    protected = _protect_visible_literals(protected, tags)
    leading_keys: list[str] = []
    while True:
        match = re.match(r"^(<TAG_\d+>)", protected)
        if not match:
            break
        leading_keys.append(match.group(1))
        protected = protected[match.end():]
    if leading_keys:
        tags["__leading__"] = "".join(leading_keys)
    return protected, tags


def restore_tags(text: str, tags: dict[str, str]) -> str:
    if "__verbatim__" in tags:
        return tags["__verbatim__"]
    literal_values = [
        (key, value) for key, value in tags.items()
        if key.startswith("<NYX_LITERAL_")
    ]
    values = (
        (key, value) for key, value in tags.items()
        if not key.startswith("__") and not key.startswith("<NYX_LITERAL_")
    )
    for key, value in sorted(values, key=lambda item: len(item[0]), reverse=True):
        text = text.replace(key, value)
    # Weak local models sometimes invent XML-like variants such as
    # ``</TAG_1>`` or copy placeholder names into cues that never contained
    # them.  These are Nyx-internal transport tokens, never legitimate
    # subtitle presentation, so remove any token left after restoring the
    # exact placeholders that belonged to this cue.
    text = STRAY_PLACEHOLDER_RE.sub("", text)
    for key, value in literal_values:
        text = text.replace(key, value)
    return restore_leading(text, tags)


def restore_leading(text: str, tags: dict[str, str]) -> str:
    leading_keys = re.findall(r"<TAG_\d+>", tags.get("__leading__", ""))
    # These controls belong at the start, even when an identical override
    # occurs again inside the cue (e.g. two separately italicized words).
    # Searching the entire restored text used to mistake the later override
    # for the leading one and silently discard the first style transition.
    # Raw/original text may already contain the complete leading sequence;
    # keep that rebuild path idempotent, including renderer-only bidi marks.
    leading = "".join(tags[key] for key in leading_keys if key in tags)
    has_leading = strip_bidi_presentation_controls(text).startswith(leading)
    return leading + text if leading and not has_leading else text


def parse_ass_event_format(line: str) -> list[str] | None:
    stripped = line.strip()
    if not stripped.lower().startswith("format:"):
        return None
    return [part.strip() for part in stripped.split(":", 1)[1].split(",")]


def parse_ass_dialogue_parts(line: str, event_format: list[str] | None = None) -> tuple[str, str, str] | None:
    stripped = line.lstrip()
    if not stripped.startswith("Dialogue:"):
        return None
    body = stripped[len("Dialogue:"):].lstrip()
    fields = event_format or ["Layer", "Start", "End", "Style", "Name", "MarginL", "MarginR", "MarginV", "Effect", "Text"]
    text_index = next((index for index, field in enumerate(fields) if field.strip().lower() == "text"), len(fields) - 1)
    parts = body.split(",", text_index)
    if len(parts) > text_index and text_index < len(fields) - 1:
        parts[text_index:] = parts[text_index].rsplit(",", len(fields) - text_index - 1)
    if len(parts) != len(fields) or fields[text_index].casefold() != "text":
        return None
    prefix = line[:len(line) - len(body)] + (",".join(parts[:text_index]) + "," if text_index > 0 else "")
    text_value = parts[text_index]
    suffix = "," + ",".join(parts[text_index + 1:]) if text_index + 1 < len(parts) else ""
    return prefix, text_value, suffix


def parse_ass_dialogue_text(line: str) -> tuple[str, str] | None:
    parsed = parse_ass_dialogue_parts(line)
    if not parsed:
        return None
    prefix, text_value, _suffix = parsed
    return prefix, text_value


def ass_text_is_vector_drawing(text: str) -> bool:
    return bool(re.search(r"\{[^}]*\\p\s*0*[1-9][^}]*\}", text))


def _mixed_drawing(text: str) -> bool:
    drawing = False
    for part in re.split(r"(\{[^{}]*\})", text):
        if part.startswith("{"):
            for mode in re.findall(r"\\(?:p\s*(\d+)|r)", part):
                drawing = bool(mode.strip("0"))
        elif not drawing and ASS_CONTROL_RE.sub("", part).strip():
            return True
    return False


def _event_time(value: str) -> int | None:
    match = re.fullmatch(r"(\d{1,3}):([0-5]\d):([0-5]\d)\.(\d{1,3})", value)
    if match is None:
        return None
    h, m, s, f = match.groups()
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(f.ljust(3, "0"))


def parse_ass(text: str, ext: str) -> SubtitleDocument:
    lines = physical_lines(text)
    units: list[TranslationUnit] = []
    output_ext = ext if ext in {".ass", ".ssa"} else ".ass"
    doc = SubtitleDocument("ass", ext, output_ext, lines, units)
    event_format: list[str] | None = None
    in_events = False
    found_events = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.lower() == "[events]":
            in_events = found_events = True
            continue
        if in_events and stripped.startswith("[") and stripped.lower() != "[events]":
            in_events = False
        if in_events:
            maybe_format = parse_ass_event_format(line)
            if maybe_format:
                event_format = maybe_format
                continue
        if not in_events:
            continue
        if not stripped.startswith("Dialogue:"):
            continue
        parsed = parse_ass_dialogue_parts(line, event_format)
        if not parsed:
            doc.parse_warnings.append(f"ASS dialogue at line {index+1} does not match the event fields. Kept unchanged.")
            if event_format and line.startswith("Dialogue:"):
                # Older parsers accepted a missing suffix or fell back to field 10.
                # Isolate positional state only if they could have emitted a cue.
                text_index = next((i for i, name in enumerate(event_format) if name.casefold() == "text"),
                                  len(event_format) - 1)
                if line.count(",") >= min(text_index, 9):
                    doc.interpretation = ":ass-events-v1"
            continue
        prefix, dialogue_text, suffix = parsed
        fields = event_format or [
            "Layer", "Start", "End", "Style", "Name", "MarginL", "MarginR",
            "MarginV", "Effect", "Text",
        ]
        body_parts = prefix.lstrip()[len("Dialogue:"):].lstrip().split(",")[:-1] + [dialogue_text] + suffix.split(",")[1:]
        values = {field.strip().casefold(): value.strip() for field, value in zip(fields, body_parts)}
        start, end = _event_time(values.get("start", "")), _event_time(values.get("end", ""))
        if start is not None and start == end:
            doc.parse_warnings.append(f"ASS dialogue at line {index+1} has zero duration.")
        if ass_text_is_vector_drawing(dialogue_text):
            if line.startswith("Dialogue:") and not re.search(r"\{[^}]*\\p[1-9][^}]*\}", dialogue_text):
                doc.interpretation = ":ass-events-v1"
            if _mixed_drawing(dialogue_text):
                doc.parse_warnings.append(f"ASS line {index+1} mixes drawings and dialogue. Kept the whole event untranslated.")
            continue
        clean, tags = protect_ass_tags(dialogue_text)
        tags["__ass_prefix__"] = prefix
        tags["__ass_suffix__"] = suffix
        if clean.strip():
            if start is None or end is None or end < start:
                doc.parse_errors.append(f"Invalid ASS dialogue time range at line {index+1}")
            if not line.startswith("Dialogue:"):
                doc.interpretation = ":ass-events-v1"
            for field, tag_name in (
                ("start", "__start__"), ("end", "__end__"),
                ("name", "__speaker__"), ("actor", "__speaker__"),
                ("style", "__style__"), ("effect", "__effect__"),
            ):
                value = values.get(field, "")
                if value:
                    tags[tag_name] = value
            units.append(TranslationUnit(str(len(units) + 1), clean, dialogue_text, line_index=index, tags=tags))
    if not found_events:
        doc.parse_errors.append("ASS/SSA file has no [Events] section")
    return doc.with_line_endings(text)
