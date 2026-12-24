#!/usr/bin/env python3
"""Build SubNyx's public repository staging tree from an explicit allowlist."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
from collections.abc import Iterator
from pathlib import Path


ROOT_FILES = (
    ".dockerignore",
    ".gitattributes",
    ".gitignore",
    "1 - Install SubNyx.cmd",
    "2 - Open SubNyx Web GUI.cmd",
    "3 - Open SubNyx CLI Menu.cmd",
    "1 - Install Nyx AI Translator.cmd",
    "2 - Open Nyx Web GUI.cmd",
    "3 - Open Nyx CLI Menu.cmd",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "KNOWN_LIMITATIONS.md",
    "LICENSE",
    "MANIFEST.in",
    "Nyx-AI-Translator.py",
    "SubNyx.py",
    "README.md",
    "SECURITY.md",
    "THIRD_PARTY_NOTICES.md",
    "WINDOWS_QUICK_START.md",
    "install-windows-full.ps1",
    "install-windows.ps1",
    "pyproject.toml",
    "requirements.txt",
    "run-gui-windows.bat",
    "run-windows.bat",
    "uninstall-windows-full.ps1",
    "windows-install-common.ps1",
)

ROOT_DIRECTORIES = (
    ".github",
    "agent-skills",
    "assets",
    "constraints",
    "docs",
    "examples",
    "nyx_ai_translator",
    "packaging",
    "scripts",
    "tests",
)

GENERATED_FILES = ("PUBLISH_ALLOWLIST.json", "PUBLISH_MANIFEST.sha256")

EXCLUDED_NAMES = {
    ".coverage",
    ".DS_Store",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "__pycache__",
    "Thumbs.db",
}

EXCLUDED_SUFFIXES = {".log", ".pyc", ".pyo", ".tmp"}


def _ignored(path: Path) -> bool:
    return any(part in EXCLUDED_NAMES for part in path.parts) or path.suffix.casefold() in EXCLUDED_SUFFIXES


def _check_entry(path: Path) -> bool:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("publish staging cannot use redirected entries")
    if stat.S_ISDIR(info.st_mode):
        return True
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("publish staging requires single-link regular files")
    return False


def _source_entries(source: Path, *, partial: bool = False) -> list[tuple[Path, bool]]:
    entries = []
    pending = [source / name for name in (*ROOT_FILES, *ROOT_DIRECTORIES)
               if not partial or os.path.lexists(source / name)]
    while pending:
        path = pending.pop()
        relative = path.relative_to(source)
        if _ignored(relative):
            continue
        directory = _check_entry(path)
        if path.parent == source and directory != (path.name in ROOT_DIRECTORIES):
            raise ValueError(f"wrong type for allowlisted entry: {path.name}")
        entries.append((relative, directory))
        if directory:
            pending.extend(path.iterdir())
    return entries


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def checked_root(path: Path) -> Path:
    path = path.expanduser().absolute()
    for part in (*reversed(path.parents), path):
        if part != part.parent and os.path.lexists(part) and not _check_entry(part):
            raise ValueError("expected a directory")
    return path.resolve()


def iter_public_source_files(source_root: Path, *, partial: bool = True) -> Iterator[Path]:
    source = checked_root(source_root)
    if not source.is_dir():
        raise ValueError("missing public source root")
    for relative, directory in _source_entries(source, partial=partial):
        if not directory:
            yield source / relative
    for name in GENERATED_FILES:
        path = source / name
        if os.path.lexists(path):
            if _check_entry(path):
                raise ValueError("expected a staging metadata file")
            yield path


def build_publish_staging(source_root: Path, destination: Path, *, replace: bool = False) -> list[Path]:
    source, target = checked_root(source_root), checked_root(destination)
    if not source.is_dir():
        raise ValueError(f"source root does not exist: {source}")
    if target == target.parent or target == source or source in target.parents or target in source.parents:
        raise ValueError("publish destination must be outside the source tree")
    if os.path.lexists(target):
        hint = " --replace cannot remove an existing tree." if replace else ""
        raise FileExistsError(f"publish destination already exists: {target}.{hint} Choose a fresh destination.")

    missing = [name for name in (*ROOT_FILES, *ROOT_DIRECTORIES) if not (source / name).exists()]
    if missing:
        raise FileNotFoundError("allowlisted source entries are missing: " + ", ".join(missing))

    entries = _source_entries(source)
    target.mkdir(parents=True)
    for relative, directory in entries:
        original, copy = source / relative, target / relative
        if _check_entry(original) != directory:
            raise ValueError("publish source changed during staging")
        if directory:
            copy.mkdir()
        else:
            with original.open("rb") as reader, copy.open("xb") as writer:
                shutil.copyfileobj(reader, writer)
            shutil.copystat(original, copy)

    allowlist = {
        "schema_version": 1,
        "root_files": list(ROOT_FILES),
        "root_directories": list(ROOT_DIRECTORIES),
        "generated_files": list(GENERATED_FILES),
    }
    with (target / "PUBLISH_ALLOWLIST.json").open("x", encoding="utf-8") as output:
        output.write(json.dumps(allowlist, indent=2, sort_keys=True) + "\n")
    files = sorted(path for path in target.rglob("*") if path.is_file())
    manifest_lines = [
        f"{_sha256(path)}  {path.relative_to(target).as_posix()}"
        for path in files
    ]
    with (target / "PUBLISH_MANIFEST.sha256").open("x", encoding="utf-8") as output:
        output.write("\n".join(manifest_lines) + "\n")
    return sorted(path for path in target.rglob("*") if path.is_file())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--replace", action="store_true", help="Compatibility flag. A fresh destination is required.")
    args = parser.parse_args()
    files = build_publish_staging(args.source_root, args.destination, replace=args.replace)
    print(f"PUBLISH_STAGING_OK files={len(files)} destination={args.destination.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
