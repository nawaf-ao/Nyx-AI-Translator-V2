"""Strict, explainable decoding for user-supplied subtitle text."""

from __future__ import annotations

import codecs
from functools import cache
import hashlib
import re
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any


MAX_SUBTITLE_BYTES = 64 * 1024 * 1024
ARABIC_RE = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff]")
LATIN_RE = re.compile(r"[A-Za-z\u00c0-\u024f]")
FORBIDDEN_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


class SubtitleEncodingError(ValueError):
    """Base class for input that cannot be decoded without data loss."""


class SubtitleEncodingUncertain(SubtitleEncodingError):
    choice_message = "Subtitle encoding is uncertain. Compare the samples and choose an encoding."

    def __init__(
        self,
        message: str,
        *,
        candidates: tuple[str, ...] = (),
        previews: tuple[dict[str, str], ...] = (),
    ):
        super().__init__(message + " Candidates: " + ", ".join(candidates) + ". Use --input-encoding.")
        self.candidates = candidates
        self.previews = previews
        self.preview = previews[0]["preview"] if previews else ""


@dataclass(frozen=True)
class EncodingDecision:
    text: str
    encoding: str
    confidence: float
    method: str
    bom: bool = False
    candidates: tuple[str, ...] = ()
    revision: str = field(default="", compare=False, repr=False)
    source_sha256: str = field(default="", compare=False, repr=False)

    def public(self, *, preview: bool = True) -> dict[str, Any]:
        value = asdict(self)
        value.pop("text")
        value.pop("source_sha256")
        value.pop("revision")
        if preview:
            value["preview"] = preview_text(self.text)
        return value


def preview_text(text: str, *, limit: int = 360) -> str:
    visible = " ".join(
        line.strip() for line in text.splitlines()
        if line.strip() and "-->" not in line
    )
    return visible[:limit]


def normalize_encoding(value: str) -> str:
    if not isinstance(value, str):
        raise SubtitleEncodingError("Choose a subtitle encoding name.")
    cleaned = value.strip().casefold().replace("_", "-")
    aliases = {
        "auto": "auto",
        "utf8": "utf-8",
        "utf8-sig": "utf-8-sig",
        "utf16": "utf-16",
        "utf16-le": "utf-16-le",
        "utf16-be": "utf-16-be",
        "windows-1252": "cp1252",
        "windows-1256": "cp1256",
        "arabic-windows": "cp1256",
    }
    cleaned = aliases.get(cleaned, cleaned)
    if cleaned == "auto":
        return cleaned
    try:
        name = codecs.lookup(cleaned).name
        b"".decode(name)
        return name
    except (LookupError, UnicodeError) as exc:
        raise SubtitleEncodingError(f"Unknown subtitle encoding: {value}") from exc


def _decode_strict(data: bytes, encoding: str) -> str:
    try:
        text = data.decode(encoding, errors="strict")
    except (UnicodeError, LookupError) as exc:
        raise SubtitleEncodingError(
            f"Subtitle is not valid {encoding}: byte {getattr(exc, 'start', 0)} cannot be decoded"
        ) from exc
    if not encoding.startswith("utf-") and re.search(r"[\x00-\x08\x0e-\x1b\x1f\x7f]", text):
        raise SubtitleEncodingError("Subtitle contains unexpected control bytes. Check the source encoding.")
    return text


def _decision(
    data: bytes,
    encoding: str,
    confidence: float,
    method: str,
    *,
    bom: bool = False,
    candidates: tuple[str, ...] = (),
) -> EncodingDecision:
    text = _decode_strict(data, encoding)
    if text.startswith("\ufeff"):
        text = text[1:]
    return EncodingDecision(
        text=text,
        encoding=encoding,
        confidence=confidence,
        method=method,
        bom=bom,
        candidates=candidates,
    )


def _utf_without_bom(data: bytes) -> EncodingDecision | None:
    if len(data) < 8:
        return None
    data_sample = data[:65536]
    even = data_sample[0::2]
    odd = data_sample[1::2]
    even_zeros = even.count(0) / max(1, len(even))
    odd_zeros = odd.count(0) / max(1, len(odd))
    if odd_zeros >= 0.35 and even_zeros <= 0.10:
        return _decision(data, "utf-16-le", 0.94, "utf16-null-pattern")
    if even_zeros >= 0.35 and odd_zeros <= 0.10:
        return _decision(data, "utf-16-be", 0.94, "utf16-null-pattern")
    if len(data) >= 16:
        groups = [data_sample[index::4] for index in range(4)]
        ratios = [group.count(0) / max(1, len(group)) for group in groups]
        if ratios[2] > 0.90 and ratios[3] > 0.90:
            return _decision(data, "utf-32-le", 0.97, "utf32-null-pattern")
        if ratios[0] > 0.90 and ratios[1] > 0.90:
            return _decision(data, "utf-32-be", 0.97, "utf32-null-pattern")
    return None


# Score dialogue on bounded, complete physical lines. Neither cue numbering
# nor the presence of a timestamp is evidence for a particular charset.
_SCRIPTS = {
    "cp1252": r"[À-ÖØ-öø-ÿŒœŠšŽžŸ]", "cp1256": r"[\u0621-\u0652،؛؟]",
    "cp1251": r"[\u0400-\u04ff]", "cp1253": r"[\u0370-\u03ff]", "cp1255": r"[\u0590-\u05ff]",
    "shift_jis": r"[\u3040-\u30ff]", "euc_kr": r"[\uac00-\ud7a3]",
    "gbk": r"[\u4e00-\u9fff]", "big5": r"[\u4e00-\u9fff]",
}


@cache
def _shared_bytes() -> bytes:
    """Load the Windows tables only on the first legacy input."""
    return bytes(
        value for value in range(256)
        if len({bytes([value]).decode(codec, "replace") for codec in _SCRIPTS if codec.startswith("cp")}) == 1
    )


_NEUTRAL = re.compile("[…–—“”‘’«»°£€©®±×÷]")


def _sample(data: bytes) -> bytes:
    if len(data) <= 16384:
        return data
    samples = []
    for start in (0, len(data) // 2, len(data) - 4096):
        block = data[start:start+4096].splitlines()
        samples.extend(block[int(start > 0):None if start + 4096 == len(data) else -1])
    return b"\n".join(samples) or data[:4096]


def _score(codec: str, sample: str) -> tuple[float, bool]:
    count = len(re.findall(_SCRIPTS[codec], sample))
    high = sum(ord(c) >= 128 for c in sample)
    share = count / max(1, high)
    if codec == "cp1252":
        # Accents integrated into Latin words, not runs of misread high bytes.
        # A currency or arithmetic sign next to a number is useful evidence.
        # A lone 0x80 could equally be a Cyrillic letter.
        numeric = re.search(r"[£€±×÷][ \t]*[0-9]|[0-9][ \t]*[£€±×÷]", sample)
        apostrophe = re.search("[a-zA-Z]’[a-zA-Z]", sample)
        sample = _NEUTRAL.sub(" ", sample)
        words = re.findall(r"[^\W\d_]+", sample)
        accented = [word for word in words if not word.isascii()]
        western = bool(accented) and all(re.search("[a-zA-Z]", w) for w in accented)
        strong = ((western and count > 0) or (count == 0 and bool(numeric or apostrophe))) and not re.search(
            r"[^\x00-\x7f]{3}|[ÃÂØÙ](?:[^\x00-\x7f]|\s|$)", sample)
        return (1.1 if strong else 0.1), strong
    if codec == "cp1256":
        letters = len(re.findall(r"[\u0621-\u063a\u0641-\u064a]", sample))
        # Accented Latin names can occur alongside Arabic dialogue.
        mixed = re.sub(r"[A-Za-z]+[À-ÿ]+[A-Za-z]*", "", sample)
        other = any(c.isalpha() and not c.isascii() and not ARABIC_RE.fullmatch(c) for c in mixed)
        strong = (letters >= 2 and not other and (letters >= 3 or "\u0627" in sample)
                  and not re.search(r"(?:^|\s)[\u064b-\u0652]|[\u064b-\u0652]{3}", sample))
        return (1.3 if strong else share * 0.8), strong
    if codec in {"shift_jis", "euc_kr"}:
        # Short Han-only strings often round-trip through several CJK codecs.
        clear = count >= 4 and share >= (0.90 if codec == "euc_kr" else 0.45)
        return (1.4 if clear else share), clear
    if codec in {"gbk", "big5"}:
        return (1.2 if count >= 3 and re.search("[，。？！]", sample) else share), False
    # Many single-byte alphabets can decode the very same bytes. Present
    # competing readings locally instead of treating script coverage as proof.
    return share, False


def _candidate_preview(text: str) -> str:
    # A long ASCII header is identical in every reading. Center the sample
    # on the first character that can distinguish the candidate.
    position = next((i for i, char in enumerate(text) if not char.isascii()), 0)
    return preview_text(text[max(0, position - 80):])


def _legacy_decision(data: bytes) -> EncodingDecision:
    if not data.translate(None, _shared_bytes()):
        shared = _decision(data, "cp1252", 0.91, "legacy-shared-bytes", candidates=("cp1252",))
        if not FORBIDDEN_CONTROL_RE.search(shared.text) and shared.text.encode("cp1252") == data:
            return shared
    sample = _sample(data)
    ranked = []
    seen = set()
    for codec in _SCRIPTS:
        try:
            text = sample.decode(codec)
        except UnicodeDecodeError:
            continue
        if text in seen or FORBIDDEN_CONTROL_RE.search(text):
            continue
        seen.add(text)
        score, strong = _score(codec, text)
        ranked.append((score, strong, codec, text))
    if not ranked:
        raise SubtitleEncodingError("Subtitle contains invalid bytes or forbidden controls")
    ranked.sort(key=lambda item: item[0], reverse=True)
    candidates = tuple(item[2] for item in ranked)
    _, strong, winner, _ = ranked[0]
    if strong and not any(item[1] for item in ranked[1:]):
        try:
            full = data.decode(winner)
            if not FORBIDDEN_CONTROL_RE.search(full) and full.encode(winner) == data:
                return EncodingDecision(full, winner, 0.91, "legacy-script-evidence", candidates=candidates)
        except UnicodeError:
            pass
    raise SubtitleEncodingUncertain(
        "Subtitle encoding is ambiguous. Choose the source encoding before "
        "translation; no provider request was made.",
        candidates=candidates,
        previews=tuple({"encoding": c, "preview": _candidate_preview(t)} for _, _, c, t in ranked[:3]),
    )


def decode_subtitle_bytes(
    data: bytes,
    *,
    override: str | None = None,
) -> EncodingDecision:
    if not data:
        raise SubtitleEncodingError("Subtitle file is empty")
    if len(data) > MAX_SUBTITLE_BYTES:
        raise SubtitleEncodingError(
            f"Subtitle exceeds the {MAX_SUBTITLE_BYTES // (1024 * 1024)} MB safety limit"
        )
    selected = normalize_encoding(override or "auto")
    if selected != "auto":
        return _decision(data, selected, 1.0, "user-override")

    bom_candidates = (
        (codecs.BOM_UTF8, "utf-8-sig"),
        (codecs.BOM_UTF32_LE, "utf-32"),
        (codecs.BOM_UTF32_BE, "utf-32"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
    )
    for marker, encoding in bom_candidates:
        if data.startswith(marker):
            return _decision(data, encoding, 1.0, "byte-order-mark", bom=True)

    # NUL-heavy UTF-16/32 without a BOM is also technically decodable as UTF-8.
    # Detect that byte structure before accepting a NUL-filled UTF-8 string.
    utf_guess = _utf_without_bom(data)
    if utf_guess is not None:
        return utf_guess
    try:
        return _decision(data, "utf-8", 1.0, "strict-utf8")
    except SubtitleEncodingError as exc:
        if not isinstance(exc.__cause__, UnicodeDecodeError):
            raise
    return _legacy_decision(data)


def read_subtitle_text(
    path: Path,
    *,
    override: str | None = None,
    fallback: bool = False,
) -> EncodingDecision:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise SubtitleEncodingError(
            f"Could not read subtitle file: {path.name}"
        ) from exc
    # Folders and extracted tracks can mix encodings. Resolve a choice against
    # the same bytes used for parsing and checkpoint identity.
    try:
        decision = decode_subtitle_bytes(data, override=None if fallback else override)
    except SubtitleEncodingUncertain:
        if not fallback or not override or override == "auto":
            raise
        decision = decode_subtitle_bytes(data, override=override)
    return replace(decision, source_sha256=hashlib.sha256(data).hexdigest(),
                   revision=_revision(data, decision))


def _revision(data: bytes, decision: EncodingDecision) -> str:
    """Keep Phase 34 keys for unchanged readings. Never use old guesses to decode input."""
    codec = decision.encoding
    if codec.startswith("utf-") or (data.isascii() and decision.text == data.decode("ascii")):
        return ""
    if codec in {"cp1252", "cp1256"}:
        # Phase 34 tested this script ratio first, then Windows-1252.
        arabic = data.decode("cp1256")
        count = sum(1 for _ in ARABIC_RE.finditer(arabic))
        old_arabic = count >= 3 and count / (count + sum(1 for _ in LATIN_RE.finditer(arabic))) >= 0.20
        if (codec == "cp1256") == old_arabic and (decision.method != "user-override" or not _valid_utf8(data)):
            return ""
    return ":decoded-" + hashlib.sha256(decision.text.encode()).hexdigest()


def _valid_utf8(data: bytes) -> bool:
    try:
        data.decode()
    except UnicodeDecodeError:
        return False
    return True


def embedded_encoding(path: Path, choice: str | None) -> str:
    """A deliberate choice can resolve ambiguity, never replace a confident reading."""
    if choice and choice != "auto":
        decision = read_subtitle_text(path, override=choice, fallback=True)
        if decision.method == "user-override":
            return choice
    return "auto"


def reading_config(cfg: dict, decision: EncodingDecision) -> dict:
    """Bind checkpoints to Auto when a folder fallback was unnecessary."""
    general = cfg.get("general") or {}
    if decision.method != "user-override" and general.get("input_encoding", "auto") != "auto":
        return {**cfg, "general": {**general, "input_encoding": "auto"}}
    return cfg


def with_choice(cfg: dict, choice: str) -> dict:
    return {**cfg, "general": {**cfg["general"], "input_encoding": choice},
            "_runtime": {**cfg.get("_runtime", {}), "encoding_choice": choice}}


def menu_translation(translate, path, source, target, provider, cfg, prompt, **kwargs):
    def run(settings):
        return translate(path, source, target, provider, settings, progress=lambda msg: print(msg, flush=True), **kwargs)
    try:
        return run(cfg)
    except SubtitleEncodingUncertain as exc:
        print("Choose the source encoding before translating:", ", ".join(exc.candidates))
        for item in exc.previews:
            print(item["encoding"], item["preview"])
        choice = normalize_encoding(prompt("Source encoding (blank to cancel)").strip() or "auto")
        if choice == "auto":
            raise
        return run(with_choice(cfg, choice))
