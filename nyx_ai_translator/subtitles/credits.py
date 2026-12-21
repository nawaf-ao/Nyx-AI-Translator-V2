"""Recognize Nyx's actual opening event, not a mention of Nyx in dialogue."""
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path
import re
import threading

from nyx_ai_translator.models import SubtitleDocument

METADATA = "NYX-TRANSLATION: generated-by=Nyx AI Translator; schema=1"

DEFAULT_TRANSLATOR_NOTE = "Translated by SubNyx"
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
    if any(normalized.startswith(OPENING + label + "\n\n") or normalized.rstrip("\n") == OPENING + label
           for label in PORTABLE | {note}):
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


def has_authored_marker(text: str, subtitle_format: str) -> bool:
    """Match an actual comment/NOTE block, not these words inside dialogue."""
    fmt = subtitle_format.lower().lstrip(".")
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if fmt in {"ass", "ssa"}:
        return any(line.strip() == "; " + METADATA for line in text.split("\n"))
    if fmt in {"srt", "vtt", "webvtt"}:
        return any(block.strip() == "NOTE " + METADATA for block in re.split(r"\n[ \t]*\n", text))
    return False


def srt_label(doc: SubtitleDocument) -> str | None:
    if doc.format != "srt" or not doc.cues:
        return None
    cue = doc.cues[0]
    start = cue["timestamp_index"]
    if start < 1 or cue["number"] != "0":
        return None
    opening = "\n".join(doc.original_lines[start-1:cue["payload_end"]])
    return opening[len(OPENING):] if opening.startswith(OPENING) else None


def provenance(doc: SubtitleDocument) -> str | None:
    if doc.format == "srt":
        if srt_label(doc) in PORTABLE:
            return "portable"
        kind = receipt(doc.source_sha256)
        if kind == "off" or (kind == "custom" and srt_label(doc)):
            return kind
    return "marker" if has_authored_marker("\n".join(doc.original_lines), doc.format) else None


def authored_credit_id(doc: SubtitleDocument) -> str | None:
    if not doc.units:
        return None
    if doc.format == "srt":
        label = srt_label(doc)
        # Older writers put an exact standalone NOTE before localized credits.
        # A marker-free custom label still needs a matching publication digest.
        if label and label.strip() and provenance(doc) in {"portable", "custom", "marker"}:
            return doc.units[0].id
        return None
    if not has_authored_marker("\n".join(doc.original_lines), doc.format):
        return None
    u = doc.units[0]
    def milliseconds(value):
        m = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})", value)
        if not m:
            return None
        h, minute, second, fraction = m.groups()
        return ((int(h or 0)*60+int(minute))*60+int(second))*1000+int(fraction.ljust(3,"0"))
    if (milliseconds(u.tags.get("__start__", "")),milliseconds(u.tags.get("__end__", ""))) != (0,3000):
        return None
    if doc.format == "ass":
        effect = u.tags.get("__effect__") == "nyx-translator-credit"
        speaker = u.tags.get("__speaker__") == "Nyx Translator"
        # Some event formats omit Effect or Actor/Name. A portable label
        # plus the remaining field still identifies the default credit.
        if effect and speaker:
            return u.id
        if effect or speaker:
            for prefix in (r"{\an8}", ass_credit_override(doc.original_lines)):
                if u.original_text.startswith(prefix) and u.original_text[len(prefix):] in PORTABLE:
                    return u.id
        return None
    number = doc.cues[0].get("number") if doc.cues else None
    if doc.format == "vtt" and number == "nyx-translator-note":
        return u.id
    return None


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


def aligned_units(source: SubtitleDocument, output: SubtitleDocument):
    """Callers still check every remaining timing before accepting the pair."""
    if len(output.units) == len(source.units) + 1 and authored_credit_id(output) is not None:
        return output.units[1:]
    return output.units
