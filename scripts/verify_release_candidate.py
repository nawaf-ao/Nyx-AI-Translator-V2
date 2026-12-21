#!/usr/bin/env python3
"""Verify a SubNyx candidate's hashes, source identity, content, and provenance."""

from __future__ import annotations

import argparse
import configparser
import csv
import json
import sys
from pathlib import Path
from typing import Any

if __package__:
    from . import build_release_candidate as builder
else:
    import build_release_candidate as builder


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate metadata field")
    return result


def verify_candidate(candidate: Path, source_root: Path | None = None) -> dict[str, Any]:
    folder = builder.staging.checked_root(candidate)
    files = list(folder.iterdir())
    if any(builder.staging._check_entry(p) for p in files):
        raise RuntimeError("unexpected candidate directory")
    docs = [folder / name for name in builder.METADATA_FILES]
    if len(docs[2].read_bytes().splitlines()) != 1:
        raise ValueError("expected one provenance record")
    actual = [json.loads(p.read_bytes(), object_pairs_hook=_unique) for p in docs]
    manifest = actual[0]
    version = manifest["version"]
    names = builder.distribution_names(version)
    if {p.name for p in files} != {*names, *builder.METADATA_FILES, "SHA256SUMS"}:
        raise RuntimeError("candidate file set mismatch")
    sums = folder / "SHA256SUMS"
    if sums.read_bytes() != builder.checksums(folder, version):
        raise RuntimeError("candidate hash mismatch")
    if builder.scanner.scan_files([*docs, sums], folder):
        raise RuntimeError("candidate metadata scan failed")

    sources = manifest["source_files"]
    if source_root is not None:
        root = builder.staging.checked_root(source_root)
        if builder.public_inventory(root) != sources or builder._project_version(root) != version:
            raise RuntimeError("source version or public inventory mismatch")
    components = builder.inspect_distributions(folder, version, sources)
    artifacts = builder.inventory([folder / name for name in names], folder)
    expected = builder.candidate_metadata(version, sources, artifacts, components)
    for path, document, reference in zip(docs, actual, expected):
        if builder._json_bytes(document) != builder._json_bytes(reference):
            raise RuntimeError(f"candidate metadata mismatch: {path.name}")
    return {
        "version": version,
        "source_tree_sha256": manifest["source_tree_sha256"],
        "source_verified": source_root is not None,
        "artifacts": len(artifacts),
        "constraints": len(components),
        "files": len(files),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--source-root", type=Path)
    args = parser.parse_args()
    try:
        result = verify_candidate(args.candidate, args.source_root)
    except (KeyError, OSError, RuntimeError, TypeError, ValueError, configparser.Error, csv.Error) as exc:
        reason = str(exc) if isinstance(exc, builder.ReleaseCheckError) else type(exc).__name__
        print(f"candidate verification failed ({reason})", file=sys.stderr)
        return 1
    print(
        ("RELEASE_CANDIDATE_VERIFIED " if result["source_verified"] else "INVENTORY_ONLY source=unverified ")
        + "build=unobserved unsigned publication=disabled "
        f"v{result['version']} files={result['files']} "
        f"constraints={result['constraints']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
