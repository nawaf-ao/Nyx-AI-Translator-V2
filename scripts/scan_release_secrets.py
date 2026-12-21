#!/usr/bin/env python3
"""Scan public SubNyx source and distribution archives for release-blocking data."""

from __future__ import annotations

import argparse
import math
import re
import stat
import tarfile
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

if __package__:
    from .build_publish_staging import iter_public_source_files
else:
    from build_publish_staging import iter_public_source_files


MAX_TEXT_BYTES = 8 * 1024 * 1024
PLACEHOLDER_MARKERS = {
    "dummy",
    "example",
    "fake",
    "gate",
    "canary",
    "placeholder",
    "phase3",
    "private",
    "replace",
    "sample",
    "synthetic",
    "test",
    "your",
}


class ReleaseCheckError(ValueError):
    """A check description safe for the CLI. Never include input values or paths."""


@dataclass(frozen=True)
class Finding:
    location: str
    category: str
    preview: str = "[redacted]"


PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("openai-key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("google-api-key", re.compile(r"\bAIza[A-Za-z0-9_-]{24,}\b")),
    ("gemini-key", re.compile(r"\bAQ\.[A-Za-z0-9_-]{20,}\b")),
    (
        "deepl-key",
        re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}:fx\b"),
    ),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b")),
    (
        "literal-secret",
        re.compile(
            r"""(?ix)
            \b(?:api[_-]?key|access[_-]?token|auth[_-]?token|password|secret)\b
            \s*[:=]\s*["']([^"'\r\n]{16,})["']
            """
        ),
    ),
    (
        "private-windows-path",
        re.compile(r"\b[A-Za-z]:\\Users\\[A-Za-z0-9._'-]+\\"),
    ),
    (
        "private-macos-path",
        re.compile(r"(?<![A-Za-z0-9_])/Users/[A-Za-z0-9._'-]+/"),
    ),
    (
        "private-linux-path",
        re.compile(r"(?<![A-Za-z0-9_])/home/(?!libretranslate/)[A-Za-z0-9._'-]+/"),
    ),
    (
        "personal-email",
        re.compile(
            r"\b[A-Z0-9._%+-]+@(?!example\.(?:com|org|net|test)\b)"
            r"(?!users\.noreply\.github\.com\b)[A-Z0-9.-]+\.[A-Z]{2,}\b",
            re.IGNORECASE,
        ),
    ),
)
HIGH_ENTROPY_TOKEN = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z0-9_+/=-]{32,256}(?![A-Za-z0-9_])")
VENDORED_LEGAL_NOTICE_SUFFIXES = (
    "nyx_ai_translator/gui/static/vendor/jassub/COPYRIGHT",
)


def _shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    counts = {character: value.count(character) for character in set(value)}
    length = len(value)
    return -sum(
        (count / length) * math.log2(count / length)
        for count in counts.values()
    )


def _is_placeholder(value: str) -> bool:
    lowered = value.casefold()
    return any(marker in lowered for marker in PLACEHOLDER_MARKERS)


def scan_text(text: str, location: str, *, path: bool = False) -> list[Finding]:
    findings: list[Finding] = []
    normalized_location = location.replace("\\", "/")
    vendored_legal_notice = normalized_location.endswith(VENDORED_LEGAL_NOTICE_SUFFIXES)
    for category, pattern in PATTERNS:
        for match in pattern.finditer(text):
            value = match.group(1) if match.lastindex else match.group(0)
            if vendored_legal_notice and category == "personal-email":
                continue
            if category != "private-key" and _is_placeholder(value):
                continue
            findings.append(Finding(location, category))
    # Slashes can be base64 in file contents but separate path components in names.
    tokens = text.replace("/", " ") if path else text
    for match in HIGH_ENTROPY_TOKEN.finditer(tokens):
        value = match.group(0)
        if (
            _is_placeholder(value)
            or vendored_legal_notice
            or (
                value.startswith("sha512-")
                and "npm integrity" in text[max(0, match.start() - 40):match.start()].casefold()
            )
            or (
                location.replace("\\", "/").endswith(".dist-info/RECORD")
                and value.startswith("sha256=")
            )
            or re.fullmatch(r"[0-9a-fA-F]{32,}", value)
            or not any(character.isalpha() for character in value)
            or not any(character.isdigit() for character in value)
            or _shannon_entropy(value) < 4.35
        ):
            continue
        if any(match.start() >= existing.start() and match.end() <= existing.end() for _, pattern in PATTERNS for existing in pattern.finditer(text)):
            continue
        findings.append(Finding(location, "high-entropy-token"))
    return findings


def _decode_text(data: bytes) -> str | None:
    if not data or len(data) > MAX_TEXT_BYTES or b"\0" in data[:4096]:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def scan_data(data: bytes, location: str) -> list[Finding]:
    unsafe = scan_text(location, "[redacted path]", path=True)
    text = _decode_text(data)
    if text is not None:
        return unsafe + scan_text(text, "[redacted path]" if unsafe else location)
    return unsafe


def scan_files(paths: Iterable[Path], root: Path | None = None) -> list[Finding]:
    findings: list[Finding] = []
    base = root.resolve() if root else None
    for path in paths:
        location = path.name
        if base:
            try:
                location = path.resolve().relative_to(base).as_posix()
            except ValueError:
                location = path.name
        findings.extend(scan_data(path.read_bytes(), location))
    return findings


def safe_name(name: str) -> str:
    if ("\\" in name or ":" in name or not name.isprintable()
            or any(not part or part.endswith((" ", ".")) for part in name.split("/"))):
        raise ReleaseCheckError("unsafe release path")
    return name.casefold()


def archive_files(path: Path) -> Iterator[tuple[str, bytes]]:
    """Read only regular members. Never extract onto the filesystem."""
    seen: set[str] = set()

    def check(name: str, directory: bool) -> None:
        key = safe_name(name.removesuffix("/") if directory else name)
        if key in seen:
            raise ReleaseCheckError("duplicate archive path")
        seen.add(key)

    try:
        if path.suffix in {".whl", ".zip"}:
            with zipfile.ZipFile(path) as wheel:
                for entry in wheel.infolist():
                    check(entry.orig_filename, entry.is_dir())
                    kind = stat.S_IFMT(entry.external_attr >> 16)
                    if (kind and kind != (stat.S_IFDIR if entry.is_dir() else stat.S_IFREG)) or entry.flag_bits & 1:
                        raise ReleaseCheckError("unsupported wheel member")
                    if not entry.is_dir():
                        yield entry.filename, wheel.read(entry)
        elif path.name.endswith(".tar.gz"):
            with tarfile.open(path, "r:gz") as source:
                for member in source:
                    check(member.name, member.isdir())
                    if member.isdir():
                        continue
                    if not member.isfile():
                        raise ReleaseCheckError("unsupported sdist member")
                    handle = source.extractfile(member)
                    if handle is None:
                        raise ReleaseCheckError("unreadable sdist member")
                    yield member.name, handle.read()
        else:
            raise ReleaseCheckError("unsupported distribution format")
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, zlib.error) as exc:
        raise ReleaseCheckError("invalid distribution archive") from exc


def scan_archive(path: Path) -> list[Finding]:
    findings: list[Finding] = []
    for name, data in archive_files(path):
        findings.extend(scan_data(data, f"{path.name}!{name}"))
    return findings


def format_findings(findings: Iterable[Finding]) -> str:
    return "\n".join(
        f"{item.location}: {item.category}: {item.preview}" for item in findings
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path)
    parser.add_argument("--archive", type=Path, action="append", default=[])
    args = parser.parse_args()
    findings: list[Finding] = []
    try:
        if args.source_root:
            root = args.source_root
            findings.extend(scan_files(iter_public_source_files(root), root))
        for archive in args.archive:
            findings.extend(scan_archive(archive.resolve()))
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"release scan failed ({type(exc).__name__})")
        return 1
    if findings:
        print(format_findings(findings))
        return 1
    print("RELEASE_SECRET_SCAN_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
