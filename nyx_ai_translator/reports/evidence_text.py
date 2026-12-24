"""Lossless, cue-local reconciliation between visible text and subtitle markup."""
from dataclasses import dataclass
import re
import unicodedata

from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.subtitles.integrity import ANGLE_LITERAL
from nyx_ai_translator.subtitles.vtt import VTT_ENTITY, visible_entity
from nyx_ai_translator.subtitles.ass import (
    ASS_CONTROL_RE, ASS_TAG_RE, BIDI_PRESENTATION_CONTROL_RE, INLINE_TAG_RE,
    STRAY_PLACEHOLDER_RE, ass_text_is_vector_drawing, markup_view,
)


_BREAK = re.compile(r"<ASS_BREAK_\d+>")
_ASS_FORMAT = re.compile(r"\{(?:\\(?:[1-4]?c&H[0-9a-fA-F]{1,8}&|[ibu][01]|an[1-9]|pos\(-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?\)))+\}")
_INLINE = re.compile(r"</?[ibu]>", re.IGNORECASE)
_NO_SIMPLE_EDIT = re.compile(r"[<>{}\[\]♪♫♬\\\r\n]|(?:^|\s)[-–—]\s")
_INLINE_OVERRIDE = re.compile(r"\{\\[^{}\n]+\}")


@dataclass(frozen=True)
class VisibleSource:
    """Only text crosses the review boundary. Spans index the original local cue."""

    text: str
    spans: tuple[tuple[int, int], ...]


def project_source(unit: TranslationUnit, fmt: str, *, legacy: bool = False) -> VisibleSource:
    """Project presentation syntax, never arbitrary protected literal tokens."""
    ass = fmt in ("ass", "ssa")
    if not ass and fmt not in ("srt", "vtt", "webvtt"):
        raise ValueError("Unsupported review source format")
    raw = unit.original_text
    # The parsers remove presentation controls before recognizing markup.
    offsets = [i for i, c in enumerate(raw) if not BIDI_PRESENTATION_CONTROL_RE.fullmatch(c)]
    clean = "".join(raw[i] for i in offsets)
    hidden = bytearray(len(clean))
    patterns: tuple[re.Pattern[str], ...]
    if ass:
        if ass_text_is_vector_drawing(clean):
            return VisibleSource("", ())
        # Nested or incomplete blocks cannot be safely interpreted as dialogue.
        if re.search(r"[{}]", ASS_TAG_RE.sub("", clean)):
            raise ValueError("Ambiguous ASS review source markup")
        if re.search(r"\{[^}]*\\p\s*0*[1-9]", clean, re.IGNORECASE):
            # Noncanonical drawing switches can survive the event parser.
            # Never guess which coordinates could instead be words.
            raise ValueError("Ambiguous ASS drawing in review source")
        patterns = (ASS_TAG_RE,)
    elif "__verbatim__" in unit.tags:
        patterns = ()
    else:
        patterns = (INLINE_TAG_RE, _INLINE_OVERRIDE)
    view = markup_view(clean) if fmt == "srt" and not legacy else clean
    for pattern in patterns:
        for match in pattern.finditer(view):
            if not legacy and ANGLE_LITERAL.fullmatch(match[0]):
                continue
            if not STRAY_PLACEHOLDER_RE.fullmatch(match[0]):
                if any(hidden[match.start():match.end()]):
                    raise ValueError("Overlapping review source markup")
                hidden[match.start():match.end()] = b"\x01" * len(match[0])
                if not legacy and fmt in ("vtt", "webvtt") and match[0].lower() in ("<rt>", "</rt>"):
                    hidden[match.start()] = 2

    letters: list[str] = []
    spans: list[tuple[int, int]] = []
    p = 0
    while p < len(clean):
        if hidden[p]:
            if hidden[p] == 2 and letters and letters[-1] != " ":
                letters.append(" ")
                spans.append((offsets[p], offsets[p] + 1))
            p += 1
            continue
        start = offsets[p]
        control = ASS_CONTROL_RE.match(clean, p) if ass else None
        entity = VTT_ENTITY.match(clean, p) if not legacy and fmt in ("vtt", "webvtt") else None
        decoded = visible_entity(entity[0]) if entity else ""
        if entity and len(decoded) == 1:
            char = " " if decoded.isspace() else decoded
            p = entity.end()
        else:
            char = " " if control or clean[p].isspace() else clean[p]
            p = control.end() if control else p + 1
        end = offsets[p - 1] + 1
        if char == " " and (not letters or letters[-1] == " "):
            if letters:
                spans[-1] = (spans[-1][0], end)
            continue
        letters.append(char)
        spans.append((start, end))
    if letters and letters[-1] == " ":
        letters.pop()
        spans.pop()
    return VisibleSource("".join(letters), tuple(spans))


def _canonical(text: str, spans: tuple[tuple[int, int], ...]) -> VisibleSource:
    """Keep the complete original span of each canonically equivalent cluster."""
    parts = []
    mapped = []
    start = 0
    for end in range(1, len(text) + 1):
        if end < len(text) and unicodedata.combining(text[end]):
            continue
        part = unicodedata.normalize("NFC", text[start:end])
        parts.append(part)
        mapped.extend([(spans[start][0], spans[end - 1][1])] * len(part))
        start = end
    return VisibleSource("".join(parts), tuple(mapped))


def projected_quote(quote: object, unit: TranslationUnit, fmt: str, *, legacy: bool = False) -> str | None:
    """Find the first contiguous visible match, without parsing markup in the reply."""
    if not isinstance(quote, str) or not quote.strip() or len(quote) > 4000:
        return None
    visible = project_source(unit, fmt, legacy=legacy)
    if not legacy:
        visible = _canonical(visible.text, visible.spans)
        quote = unicodedata.normalize("NFC", BIDI_PRESENTATION_CONTROL_RE.sub("", quote))
    needle = " ".join(quote.split())
    if not needle:
        return None
    pos = visible.text.find(needle)
    while pos >= 0 and not legacy:
        stop = pos + len(needle)
        if (not pos or visible.spans[pos - 1] != visible.spans[pos]) and (
                stop == len(visible.text) or visible.spans[stop - 1] != visible.spans[stop]):
            break
        pos = visible.text.find(needle, pos + 1)
    if pos < 0:
        return None
    start = visible.spans[pos][0]
    end = visible.spans[pos + len(needle) - 1][1]
    return unit.original_text[start:end]


def exact_visible_quote(quote, unit, fmt):
    """Historical v1–3 receipt semantics, including exact raw substrings. Local replay only."""
    raw = unit.original_text
    if not isinstance(quote, str) or not quote.strip() or len(quote) > 4000:
        return None
    if quote in raw:
        return quote
    # Only parser-owned, non-linguistic styling may be invisible. A VTT voice
    # annotation, arbitrary brace comment, drawing or karaoke cue is not elided.
    pattern = _ASS_FORMAT if fmt == "ass" else _INLINE
    known = {v for k,v in unit.tags.items() if k.startswith(("<TAG_", "<INLINE_TAG_"))}
    skip = {m.start(): m.end() for m in pattern.finditer(raw) if m[0] in known}
    letters, spans = [], []
    p = 0
    while p < len(raw):
        if p in skip:
            p = skip[p]
            continue
        start = p
        if fmt == "ass" and raw[p:p+2] in (r"\N", r"\n"):
            char = " "
            p += 2
        else:
            char = raw[p]
            p += 1
        if char.isspace():
            char = " "
            if letters and letters[-1] == " ":
                spans[-1] = (spans[-1][0], p)
                continue
        letters.append(char)
        spans.append((start, p))
    needle = " ".join(quote.split())
    pos = "".join(letters).find(needle)
    if pos < 0:
        return None
    return raw[spans[pos][0]:spans[pos+len(needle)-1][1]]


def preserve_one_word_edit(unit, replacement):
    """Restore missing plain breaks by editing the original token in place, never rewrapping."""
    if not isinstance(replacement, str) or len(replacement) > 8000 or _NO_SIMPLE_EDIT.search(replacement):
        return replacement
    original = unit.text
    marks = list(_BREAK.finditer(original))
    if not marks or any(unit.tags.get(m[0]) not in ("\n", r"\N", r"\n") for m in marks):
        return replacement
    # Replace each marker with the same number of spaces just for finding token
    # offsets; copy the final edit into the unmodified, still-marked original.
    visible = _BREAK.sub(lambda m: " " * len(m[0]), original)
    if _NO_SIMPLE_EDIT.search(visible):
        return replacement
    old = list(re.finditer(r"\S+", visible))
    new = replacement.split()
    if len(old) < 4 or len(old) != len(new):
        return replacement
    changed = [i for i, m in enumerate(old) if m[0] != new[i]]
    if len(changed) != 1:
        return replacement
    i = changed[0]
    if not (any(c.isalpha() for c in old[i][0]) and any(c.isalpha() for c in new[i])):
        return replacement
    return original[:old[i].start()] + new[i] + original[old[i].end():]
