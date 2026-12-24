"""Recognize Nyx's actual opening event, not a mention of Nyx in dialogue."""
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path
import re
import threading
import unicodedata

from nyx_ai_translator.models import SubtitleDocument, TranslationUnit

METADATA = "NYX-TRANSLATION: generated-by=Nyx AI Translator; schema=1"
SUBNYX_METADATA = "SUBNYX: generated-by=SubNyx; schema=1"
MARKERS = (METADATA, SUBNYX_METADATA)

DEFAULT_TRANSLATOR_NOTE = "Translated by SubNyx"
CONTRIBUTOR_PREFIX = "Contributor — "
CONTRIBUTOR_COLUMNS = 24
CONTRIBUTOR_BYTES = 96
VTT_TIMING = "00:00:00.000 --> 00:00:03.000 line:5% position:50% align:center"
# Shipped labels are also permanent, case-sensitive signatures in existing files.
LEGACY_DEFAULT_TRANSLATOR_NOTES = frozenset({
    "Translated by Nyx-AI-Translator",
    "Translated By Nyx-AI-Translator",
    "Translated By Nyx Translator",
})
PORTABLE = LEGACY_DEFAULT_TRANSLATOR_NOTES | {DEFAULT_TRANSLATOR_NOTE}
OPENING = "0\n00:00:00,000 --> 00:00:03,000\n" + r"{\an8}"
RECEIPT_LIMIT = 2048
# Concurrent first opens on DrivePool can admit two threads to the same update.
# Serialize local writers before opening the shared cross-process lease.
_RECEIPT_WRITE_LOCK = threading.Lock()


def validate_contributor(name: str) -> str:
    """One optional, literal name. Never include the submitted name in diagnostics."""
    if not isinstance(name, str) or len(name) > CONTRIBUTOR_BYTES:
        raise ValueError("Invalid translator credit contributor")
    columns = 0
    for ch in name:
        if ch in "\u200c\u200d":  # Joining in Persian and Indic scripts.
            continue
        category = unicodedata.category(ch)
        # Hangul fillers have a letter category despite displaying as a blank.
        if (ch in "{}<>\\" or ch in "\u115f\u1160\u3164\uffa0\u2800"
                or category.startswith("C") or category in {"Zl", "Zp"}):
            raise ValueError("The translator credit contributor must be a single plain-text name")
        if not category.startswith("M"):
            columns += 2 if unicodedata.east_asian_width(ch) in {"F", "W"} else 1
    if columns > CONTRIBUTOR_COLUMNS or len(name.encode("utf-8")) > CONTRIBUTOR_BYTES:
        raise ValueError("The translator credit contributor exceeds 24 display columns or 96 UTF-8 bytes")
    name = name.strip()
    if not name:
        return ""
    # Reject encoded markup and direction controls even on players that decode entities.
    if re.search(r"&(?:#[xX]?[0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);", name):
        raise ValueError("Use plain text in the translator credit contributor")
    key = "".join(ch for ch in unicodedata.normalize("NFKD", name).casefold() if ch.isalnum())
    if not key or re.fullmatch(r"(?:translatedby)?(?:sub)?nyx(?:ai)?(?:translator)?", key):
        raise ValueError("Use a personal name for the translator credit contributor")
    return name


def export_credit(general: dict) -> tuple[bool, str]:
    """Resolve a job-local export to visibility and the complete plain-text cue."""
    visible = bool(general.get("add_translator_note"))
    if "_credit_contributor" in general:
        name = validate_contributor(general["_credit_contributor"])
        if not visible and name:
            raise ValueError("A hidden translator credit cannot have a contributor")
        note = DEFAULT_TRANSLATOR_NOTE + ("\n" + CONTRIBUTOR_PREFIX + name if name else "")
        return visible, note if visible else ""
    # Compatibility for callers of the original low-level library API.
    return visible, general.get("translator_note_text", DEFAULT_TRANSLATOR_NOTE) if visible else ""


def portable_label(label: str | None) -> bool:
    if label in PORTABLE:
        return True
    prefix = DEFAULT_TRANSLATOR_NOTE + "\n" + CONTRIBUTOR_PREFIX
    if not label or not label.startswith(prefix):
        return False
    name = label[len(prefix):]
    try:
        return bool(name) and validate_contributor(name) == name
    except ValueError:
        return False


def saved_credit_text(text: str) -> str:
    """Resolve a saved preference only. Explicit job labels are always literal."""
    return DEFAULT_TRANSLATOR_NOTE if isinstance(text, str) and text.strip() in PORTABLE else text


def receipt_path() -> Path:
    from nyx_ai_translator.storage import leases

    return leases.state_root() / "srt-receipts.json"


def _book(path: Path) -> dict[str, str]:
    try:
        with path.open("rb") as stream:
            raw = stream.read(196609)
        if len(raw) > 196608:
            return {}
        items = json.loads(raw)
        if isinstance(items, dict) and len(items) <= RECEIPT_LIMIT and all(
            re.fullmatch("[0-9a-f]{64}", key) and value in ("custom", "off")
            for key, value in items.items()
        ):
            return items
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def receipt(digest: str) -> str | None:
    return _book(receipt_path()).get(digest) if digest else None


def remember(digest: str, kind: str) -> None:
    from nyx_ai_translator.storage import leases, publication

    path = receipt_path()
    lock = leases.state_directory() / "srt-receipts.lock"
    with _RECEIPT_WRITE_LOCK, closing(leases.Lease(lock, exclusive=True, create=True, queue_writer=True)):
        version = publication.Destination.capture(path)
        items = _book(path)
        if items.get(digest) == kind and next(reversed(items)) == digest:
            return
        items.pop(digest, None)
        items[digest] = kind
        while len(items) > RECEIPT_LIMIT:
            del items[next(iter(items))]
        publication.publish(json.dumps(items).encode(), [path], replacement=version)


def without_marker(text: str) -> str:
    """Only a standalone, exact legacy SRT NOTE block is metadata."""
    if METADATA not in text:
        return text
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"(\n[ \t]*\n)", text)
    return "".join(block + separator for block, separator in zip(blocks[::2], blocks[1::2] + [""])
                   if block.strip() != "NOTE " + METADATA)


def decorate_srt(text: str, note: str) -> str:
    body = without_marker(text)
    if not note:
        return body
    normalized = body.replace("\r\n", "\n").replace("\r", "\n")
    if normalized.startswith(OPENING):
        label = normalized[len(OPENING):].partition("\n\n")[0].rstrip("\n")
        if portable_label(label) or label == note:
            return body
    return OPENING + note + "\n\n" + body


def ass_credit_override(lines: list[str]) -> str:
    """Scale only the credit, inheriting Default's aspect ratio and other styling."""
    in_styles = False
    fields: list[str] = []
    size = ""
    for line in lines:
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            in_styles = line.casefold() in {"[v4+ styles]", "[v4 styles]"}
            fields = []
        elif in_styles and line.casefold().startswith("format:"):
            fields = [part.strip().casefold() for part in line.split(":", 1)[1].split(",")]
        elif in_styles and line.casefold().startswith("style:"):
            values = [part.strip() for part in line.split(":", 1)[1].split(",")]
            style = dict(zip(fields, values))
            # libass resolves duplicate style names to the last definition.
            if style.get("name") == "Default":
                size = style.get("fontsize", "") if len(values) == len(fields) else ""
    if re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,10})?", size) and Decimal(size) > 0:
        scaled = format(Decimal(size) * Decimal("0.7"), "f").rstrip("0").rstrip(".")
        return rf"{{\an8\fs{scaled}}}"
    return r"{\an8\fscx70\fscy70}"


def authored_markers(text: str, subtitle_format: str) -> set[str]:
    """Match an actual comment/NOTE block, not these words inside dialogue."""
    fmt = subtitle_format.lower().lstrip(".")
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if fmt in {"ass", "ssa"}:
        lines = {line.strip() for line in text.split("\n") if line.lstrip().startswith(";")}
        return {marker for marker in MARKERS if "; " + marker in lines}
    if fmt in {"srt", "vtt", "webvtt"}:
        blocks = {block.strip() for block in re.split(r"\n[ \t]*\n", text) if block.lstrip().startswith("NOTE ")}
        candidates = (METADATA,) if fmt == "srt" else MARKERS
        return {marker for marker in candidates if "NOTE " + marker in blocks}
    return set()


def has_authored_marker(text: str, subtitle_format: str) -> bool:
    return bool(authored_markers(text, subtitle_format))


def srt_label(doc: SubtitleDocument) -> str | None:
    if doc.format != "srt" or not doc.cues:
        return None
    cue = doc.cues[0]
    start = cue["timestamp_index"]
    if start < 1 or cue["number"] != "0":
        return None
    before = "\n".join(doc.original_lines[:start-1]).removeprefix("\ufeff")
    if before and without_marker(before + "\n").strip():
        return None
    end = cue["payload_end"]
    if end < len(doc.original_lines) and doc.original_lines[end] != "":
        return None
    opening = "\n".join(doc.original_lines[start-1:end]).removeprefix("\ufeff")
    return opening[len(OPENING):] if opening.startswith(OPENING) else None


def provenance(doc: SubtitleDocument) -> str | None:
    if doc.format == "srt":
        if portable_label(srt_label(doc)):
            return "portable"
        kind = receipt(doc.source_sha256)
        if kind == "off" or (kind == "custom" and srt_label(doc)):
            return kind
    return "marker" if has_authored_marker("\n".join(doc.original_lines), doc.format) else None


def ass_credit_event(lines: list[str], payload: str) -> tuple[int, str]:
    """Match the active event fields, including SSA and abbreviated event formats."""
    from .ass import parse_ass_event_format

    fields = ["Layer", "Start", "End", "Style", "Name", "MarginL", "MarginR", "MarginV", "Effect", "Text"]
    in_events = False
    insert_at = len(lines)
    for i, line in enumerate(lines):
        stripped = line.strip().casefold()
        if stripped == "[events]":
            in_events = True
        elif in_events:
            if stripped.startswith(("dialogue:", "[")):
                insert_at = i
                break
            fields = parse_ass_event_format(line) or fields
    values = {
        "layer": "0", "marked": "Marked=0", "start": "0:00:00.00", "end": "0:00:03.00",
        "style": "Default", "name": "Nyx Translator", "actor": "Nyx Translator",
        "marginl": "0", "marginr": "0", "marginv": "0", "effect": "nyx-translator-credit",
        "text": payload,
    }
    return insert_at, "Dialogue: " + ",".join(values.get(field.casefold(), "") for field in fields)


def _vtt_credit_class(doc: SubtitleDocument) -> str | None:
    match = re.fullmatch(r"<c\.(nyx-translator-credit(?:-[0-9]+)?)>.*</c>", doc.units[0].original_text, re.S)
    return match[1] if match else None


def authored_credit_id(doc: SubtitleDocument, *, portable_only: bool = False) -> str | None:
    if not doc.units:
        return None
    if doc.format == "srt":
        label = srt_label(doc)
        # Older writers put an exact standalone NOTE before localized credits.
        # A marker-free custom label still needs a matching publication digest.
        if label and label.strip() and (portable_label(label) or (
                not portable_only and "\n" not in label and provenance(doc) in {"custom", "marker"})):
            return doc.units[0].id
        return None
    markers = authored_markers("\n".join(doc.original_lines), doc.format)
    if not markers:
        return None
    u = doc.units[0]
    if doc.format == "ass":
        index, expected = ass_credit_event(doc.original_lines, u.original_text)
        if index != u.line_index or doc.original_lines[index] != expected:
            return None
        for prefix in (ass_credit_override(doc.original_lines), r"{\an8}"):
            if u.original_text.startswith(prefix):
                label = u.original_text[len(prefix):].replace(r"\N", "\n")
                if portable_label(label):
                    return u.id
                if (not portable_only and SUBNYX_METADATA not in markers and "\n" not in label
                        and u.tags.get("__effect__") == "nyx-translator-credit"
                        and u.tags.get("__speaker__") == "Nyx Translator"):
                    return u.id
        return None
    if doc.format == "vtt" and doc.cues:
        cue = doc.cues[0]
        i = cue["timestamp_index"]
        if not i or doc.original_lines[i-1:i+1] != ["nyx-translator-note", VTT_TIMING]:
            return None
        label = "\n".join(doc.original_lines[i+1:cue["payload_end"]])
        if name := _vtt_credit_class(doc):
            label = label.removeprefix(f"<c.{name}>").removesuffix("</c>")
        if portable_label(label.replace("&amp;", "&")) or (
                not portable_only and SUBNYX_METADATA not in markers and "\n" not in label):
            return u.id
    return None


def dialogue_document(doc: SubtitleDocument, *, translating: bool = False) -> SubtitleDocument:
    """Remove only an identified opening on a fresh copy, then reindex the dialogue."""
    from .common import parse_subtitle_text

    if not authored_credit_id(doc):
        if translating and doc.units:
            first = doc.units[0]
            ambiguous = (doc.format == "srt" and srt_label(doc) and receipt(doc.source_sha256) != "off"
                         or doc.format == "vtt" and doc.cues and doc.cues[0]["number"] == "nyx-translator-note"
                         or doc.format == "ass" and first.tags.get("__effect__") == "nyx-translator-credit")
            if ambiguous:
                raise ValueError("Ambiguous opening translator credit. Check the first cue before translating.")
        return doc
    lines = list(doc.original_lines)
    if doc.format == "ass":
        index = doc.units[0].line_index
        assert index is not None
        del lines[index]
    else:
        cue = doc.cues[0]
        start, end = cue["timestamp_index"] - 1, cue["payload_end"]
        if doc.format == "vtt" and (name := _vtt_credit_class(doc)):
            style = ["STYLE", f"::cue(.{name}) {{ font-size: 70%; }}", ""]
            if start >= 3 and lines[start-3:start] == style:
                start -= 3
        if end < len(lines) and not lines[end]:
            end += 1
        del lines[start:end]
    clean = parse_subtitle_text("\n".join(lines) + "\n", doc.input_ext)
    if clean.parse_errors or len(clean.units) != len(doc.units) - 1:
        raise ValueError("Could not separate the translator credit from the subtitle dialogue")
    clean.output_ext = doc.output_ext
    clean.newline, clean.final_newline = doc.newline, doc.final_newline
    clean.source_sha256, clean.interpretation = doc.source_sha256, doc.interpretation
    clean.parse_warnings = list(doc.parse_warnings)
    return clean


def existing_document(path: Path) -> SubtitleDocument | None:
    from nyx_ai_translator.subtitle_encoding import read_subtitle_text
    from nyx_ai_translator.subtitles import checked_document

    try:
        return checked_document(read_subtitle_text(path), path.suffix.lower())
    except (ValueError, OSError):
        return None


def file_provenance(path: Path) -> str | None:
    doc = existing_document(path)
    return provenance(doc) if doc else None


def source_for_alignment(source: SubtitleDocument, output: SubtitleDocument) -> SubtitleDocument:
    """Earlier jobs could translate the opening as speech. Keep that pair intact."""
    if authored_credit_id(source) is None:
        return source
    # A translated opening retained by an older writer is an ordinary target
    # row. Callers still verify the IDs and timing of every pair.
    if len(output.units) - int(authored_credit_id(output) is not None) == len(source.units):
        return source
    return dialogue_document(source)


def aligned_units(source: SubtitleDocument, output: SubtitleDocument):
    """Callers still check every remaining timing before accepting the pair."""
    from .ass import paired_dialogue

    targets = output.units
    if len(targets) == len(source.units) + 1 and authored_credit_id(output) is not None:
        targets = targets[1:]
    if (source.format == output.format and source.format in {"srt", "ass"}
            and ":dialogue-delimiters-v1" in source.interpretation and len(targets) == len(source.units)):
        return [
            paired_dialogue(src, dst) if all(src.tags.get(k) == dst.tags.get(k) for k in ("__start__", "__end__"))
            else dst for src, dst in zip(source.units, targets)
        ]
    return targets


def bilingual_targets(source: SubtitleDocument, output: SubtitleDocument,
                      aligned: list[TranslationUnit]) -> list[TranslationUnit] | None:
    """Return the target halves, [] for damaged pairs or None for no paired layout.

    Compare visible text across wrapped lines, requiring a real line boundary
    after the entire source. Parser-aware display retains literals and removes
    renderer-only direction marks and presentation tags.
    """
    from nyx_ai_translator.reports.review_layout import display_text

    if not any("<ASS_BREAK_" in dst.text for dst in aligned):
        return None
    targets = []
    ordinary = 0
    paired_phrase = truncated_phrase = False
    for src, dst in zip(source.units, aligned, strict=True):
        expected = " ".join(display_text(src, source.format).split())
        visible = "\n".join(" ".join(line.split()) for line in display_text(dst, output.format).split("\n"))
        end = len(expected)
        if not expected or visible[:end].replace("\n", " ") != expected or visible[end:end+1] != "\n":
            # A source-only cue is not evidence for a monolingual translation.
            plain = visible.replace("\n", " ").strip()
            if plain != expected:
                ordinary += 1
                if " " in plain and expected.startswith(plain + " "):
                    truncated_phrase = True
            continue
        target = visible[end+1:].strip()
        if not target:
            return []
        targets.append(TranslationUnit(src.id, target, target))
        if " " in expected:
            paired_phrase = True
    # An exact paired phrase and a separate unfinished source phrase indicate
    # damage even if most cues otherwise look like ordinary translations.
    if paired_phrase and truncated_phrase:
        return []
    # A single apparent pair can be a wrapped name. Repeated exact pairs
    # are evidence of a damaged layout even in a tie with ordinary cues.
    if not targets or len(targets) < ordinary or len(targets) == ordinary == 1:
        return None
    return targets if len(targets) == len(source.units) else []
