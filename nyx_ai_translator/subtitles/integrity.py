"""Preflight checks for recoverable and unsafe subtitle input."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from nyx_ai_translator.models import SubtitleDocument, TranslationUnit
from nyx_ai_translator.subtitle_encoding import EncodingDecision
from nyx_ai_translator.subtitles.ass import ASS_TAG_RE, INLINE_TAG_RE, markup_view
from nyx_ai_translator.subtitles.srt import parse_srt_timestamp


@dataclass(frozen=True)
class SubtitlePreflight:
    ok: bool
    errors: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)


def payload(doc: SubtitleDocument, unit: TranslationUnit) -> str:
    """Use actual payload lines, including whitespace trimmed for the provider."""
    if unit.cue_index is None:
        return unit.original_text
    cue = doc.cues[unit.cue_index]
    return "\n".join(doc.original_lines[cue["payload_start"]:cue["payload_end"]])


def _shell(doc: SubtitleDocument) -> list[str]:
    """All non-dialogue lines, including metadata and any stranded text."""
    if doc.format == "ass":
        events = {u.line_index for u in doc.units}
        return [line for i, line in enumerate(doc.original_lines) if i not in events]
    lines = []
    start = 0
    for cue in doc.cues:
        lines.extend(doc.original_lines[start:cue["payload_start"]])
        start = cue["payload_end"]
    lines.extend(doc.original_lines[start:])
    return lines


_MARKUP = re.compile(r"\{\\[^{}]*\}|" + INLINE_TAG_RE.pattern)
_ASS_MARKUP = re.compile(ASS_TAG_RE.pattern + "|" + INLINE_TAG_RE.pattern)
# A plain address or paired inequality is dialogue. Never expose attributes,
# voice labels, timestamp tags or unknown metadata as a side effect.
ANGLE_LITERAL = re.compile(
    r"<[\w.+-]+@[\w.-]+\.[a-z]{2,}>|<https?://[^\s<>{}]+>"
    r"|<(?!(?:i|u|b|s|c|v|lang|font|ruby|rt)\s)\w+ +(?:and|or) +\w+>", re.I,
)


def review_markup(text: str, fmt: str) -> list[str]:
    """Ordered control sequence, excluding literal addresses in angle brackets."""
    pattern = _ASS_MARKUP if fmt == "ass" else _MARKUP
    view = markup_view(text) if fmt in ("ass", "ssa", "srt") else text
    return [token for token in pattern.findall(view) if not ANGLE_LITERAL.fullmatch(token)]


def structure_errors(source: SubtitleDocument, actual: SubtitleDocument,
                     expected: dict[str, str] | None = None, *, preserve_markup: bool = False) -> list[str]:
    """Compare the local subtitle shell and, when provided, the intended rendered edits."""
    if len(actual.units) != len(source.units):
        return [f"cue/event count changed: input={len(source.units)} output={len(actual.units)}"]
    errors = []
    if ([u.id for u in source.units] != [u.id for u in actual.units]
            or [c["number"] for c in source.cues] != [c["number"] for c in actual.cues]):
        errors.append("cue/event identifiers or ordering changed")
    if any(a.tags.get(key) != b.tags.get(key) for a, b in zip(source.units, actual.units)
           for key in ("__start__", "__end__")) or any(
            source.original_lines[a["timestamp_index"]] != actual.original_lines[b["timestamp_index"]]
            for a, b in zip(source.cues, actual.cues)):
        errors.append("cue timings changed")
    if any(a.tags.get(key) != b.tags.get(key) for a, b in zip(source.units, actual.units)
           for key in ("__ass_prefix__", "__ass_suffix__")):
        errors.append("ASS event fields changed")
    if expected is not None:
        damaged = [a.id for a, b in zip(source.units, actual.units)
                   if expected.get(a.id, payload(source, a)) != payload(actual, b)]
        if damaged:
            errors.append("did not preserve complete edited cue payload(s): " + ", ".join(damaged[:10]))
    if preserve_markup and any(review_markup(a.original_text, source.format) != review_markup(b.original_text, source.format)
                               for a, b in zip(source.units, actual.units)):
        errors.append("review must preserve subtitle markup and styling")
    if _shell(source) != _shell(actual):
        errors.append("subtitle metadata changed or text stranded outside a cue")
    return errors


def _timestamp_seconds(value: str) -> float | None:
    match = re.fullmatch(r"(\d{1,3}):(\d{2}):(\d{2})(?:[.,](\d{1,3}))?", value.strip())
    if not match:
        # WebVTT permits MM:SS.mmm when the hour component is zero.
        short = re.fullmatch(r"(\d{1,2}):(\d{2})[.,](\d{1,3})", value.strip())
        if not short:
            return None
        minutes, seconds, fraction = short.groups()
        if int(minutes) >= 60 or int(seconds) >= 60:
            return None
        return int(minutes) * 60 + int(seconds) + int(fraction.ljust(3, "0")) / 1000
    hours, minutes, seconds, fraction = match.groups()
    if int(minutes) >= 60 or int(seconds) >= 60:
        return None
    return (
        int(hours) * 3600
        + int(minutes) * 60
        + int(seconds)
        + int((fraction or "0").ljust(3, "0")) / 1000
    )


def _srt_orphan_text_lines(doc: SubtitleDocument) -> int:
    """Count text lines outside every parsed cue (e.g. after a stray blank line)."""
    covered: set[int] = set()
    for cue in doc.cues:
        try:
            timing = int(cue["timestamp_index"])
            if timing and doc.original_lines[timing - 1].strip().isdigit():
                covered.add(timing - 1)
            covered.update({timing}, range(int(cue["payload_start"]), int(cue["payload_end"])))
        except (KeyError, TypeError, ValueError):
            return 0
    # Only historical SRT outputs have this standalone NOTE.
    from .credits import METADATA
    return sum(
        1 for index, line in enumerate(doc.original_lines)
        if line.strip() and index not in covered
        and line.lstrip("\ufeff").strip() != "NOTE " + METADATA
    )


def subtitle_preflight(text: str, doc: SubtitleDocument) -> SubtitlePreflight:
    errors = list(doc.parse_errors)
    warnings = list(doc.parse_warnings)
    if not text.strip():
        errors.append("subtitle input is empty")
    if re.search(r"[\x00-\x08\x0e-\x1b\x1f\x7f]", text):
        warnings.append("Input contains control characters. Check the original file.")
    if "\ufffd" in text:
        ids = [u.id for u in doc.units if "\ufffd" in u.original_text]
        location = "cue(s) " + ", ".join(ids[:10]) if ids else "metadata"
        warnings.append(f"Input contains Unicode replacement characters in {location}. Check the original file.")
    if doc.format in {"srt", "vtt"}:
        lines = doc.original_lines
        if doc.format == "vtt" and (not lines or not re.match(r"^WEBVTT(?:\s|$)", lines[0])):
            warnings.append("Missing WEBVTT header. Add one for player compatibility.")
        accounted = {cue["timestamp_index"] for cue in doc.cues}
        comma = False
        for index, line in enumerate(lines):
            if "-->" not in line:
                if doc.format == "vtt" and re.match(r"^\s*(?:\d+:)?\d\d:\d\d[.,]\d+\s+[-=]+>\s*\d+:", line):
                    errors.append(f"invalid timestamp separator at line {index+1}. Use --> between times.")
                continue
            timing = parse_srt_timestamp(line)
            if timing and index not in accounted:
                errors.append(f"Unparsed timing at line {index+1}. Separate cues with a blank line.")
            elif (not timing or line.count("-->") > 1) and re.search(r"\d{1,3}:\d{2}", line):
                errors.append(f"invalid timestamp at line {index+1}. Check both times and the separator.")
            elif timing and doc.format == "vtt":
                comma |= any("," in token for token in timing)
            if len(errors) >= 10:
                break
        if comma:
            warnings.append("WebVTT timestamps use commas. Use decimal points for player compatibility.")
        if text.strip() and not doc.units:
            errors.append("no translatable subtitle cues were found")
        if doc.format == "srt" and "\n\n" not in text.replace("\r\n", "\n") and len(doc.units) > 1:
            warnings.append("recovered SRT cues with missing blank separators")
        if doc.format == "srt":
            orphans = _srt_orphan_text_lines(doc)
            if orphans:
                warnings.append(
                    f"{orphans} SRT text line(s) belong to no cue (usually text after a stray blank line "
                    "inside a cue); they are kept unchanged and are not translated"
                )
        for unit in doc.units:
            start = _timestamp_seconds(unit.tags.get("__start__", ""))
            end = _timestamp_seconds(unit.tags.get("__end__", ""))
            if start is None or end is None:
                errors.append(f"cue {unit.id} has an invalid timestamp")
            elif end == start and doc.format == "srt":
                warnings.append(f"cue {unit.id} has zero duration; kept unchanged")
            elif end <= start:
                errors.append(f"cue {unit.id} end time is not after its start time")
    return SubtitlePreflight(not errors, tuple(errors), tuple(warnings))


def checked_document(decision: EncodingDecision, ext: str, *, encoding_bound: bool = False) -> SubtitleDocument:
    """One input boundary for translation, estimates, inspection and editing."""
    from .common import parse_subtitle_text

    doc = parse_subtitle_text(decision.text, ext)
    doc.source_sha256 = decision.source_sha256
    report = subtitle_preflight(decision.text, doc)
    if not report.ok:
        raise ValueError("Subtitle preflight failed: " + "; ".join(report.errors[:10]))
    doc.parse_warnings = list(report.warnings[:10])
    # Translation fingerprints the effective per-file encoding (Auto for
    # confident folder reads). Reviews and drafts only knew the raw digest.
    if not encoding_bound or decision.method != "user-override":
        doc.interpretation += decision.revision
    return doc
