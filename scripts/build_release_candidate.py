#!/usr/bin/env python3
"""Generate deterministic, non-publishing release-candidate metadata."""

from __future__ import annotations

import argparse
import base64
import configparser
import csv
from email.parser import BytesParser
from fnmatch import fnmatchcase
import hashlib
import json
import re
import shutil
import sys
import tomllib
import uuid
from io import StringIO
from pathlib import Path
from typing import Any

if __package__:
    from . import build_publish_staging as staging, scan_release_secrets as scanner
else:
    import build_publish_staging as staging
    import scan_release_secrets as scanner


SCHEMA_VERSION = 2
EXPECTED_SCRIPTS = {
    prefix + suffix: f"nyx_ai_translator.{module}:main"
    for prefix in ("subnyx", "nyx-translator")
    for suffix, module in (("", "cli"), ("-gui", "gui.launcher"), ("-mcp", "agent.mcp_server"))
}
METADATA_FILES = (
    "candidate-manifest.json",
    "sbom.cdx.json",
    "provenance.intoto.jsonl",
)


ReleaseCheckError = scanner.ReleaseCheckError
sha256_file = staging._sha256


def _json_bytes(payload: Any) -> bytes:
    return (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")


def _tree_digest(entries: list[dict[str, Any]]) -> str:
    canonical = json.dumps(entries, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _project_version(root: Path) -> str:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    if project["project"]["name"] != "nyx-ai-translator":
        raise ReleaseCheckError("wrong project")
    version = str(project["project"]["version"])
    distribution_names(version)
    core_text = (root / "nyx_ai_translator" / "core.py").read_text(encoding="utf-8")
    match = re.search(r'^VERSION\s*=\s*"([^"]+)"', core_text, re.MULTILINE)
    if not match or match.group(1) != version:
        raise ReleaseCheckError("pyproject.toml and core.VERSION do not match")
    return version


def _constraint_components(text: str) -> list[dict[str, Any]]:
    components = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        requirement, _, marker = line.partition(";")
        name, separator, version = requirement.partition("==")
        if not separator:
            raise ReleaseCheckError("release constraint is not exact")
        key = f"{name.casefold()}|{marker.strip()}"
        components[key] = {
            "type": "library",
            "name": name,
            "version": version,
            "purl": f"pkg:pypi/{name.casefold().replace('_', '-')}@{version}",
            **({"properties": [{"name": "nyx:marker", "value": marker.strip()}]} if marker.strip() else {}),
        }
    return [components[key] for key in sorted(components)]


def distribution_names(version: str) -> tuple[str, str]:
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2}", version):
        raise ReleaseCheckError("unexpected project version")
    stem = f"nyx_ai_translator-{version}"
    return stem + "-py3-none-any.whl", stem + ".tar.gz"


def inventory(paths: list[Path], root: Path) -> list[dict[str, Any]]:
    return [{"path": path.relative_to(root).as_posix(), "size": path.stat().st_size, "sha256": sha256_file(path)}
            for path in sorted(paths, key=lambda p: p.relative_to(root).as_posix())]


def public_inventory(root: Path) -> list[dict[str, Any]]:
    paths = list(staging.iter_public_source_files(root, partial=False))
    findings = scanner.scan_files(paths, root)
    if findings:
        raise ReleaseCheckError(f"source release scan failed ({findings[0].category})")
    return inventory(paths, root)


def _package_metadata(data: bytes, version: str) -> None:
    metadata = BytesParser().parsebytes(data, headersonly=True)
    if metadata.get_all("Name") != ["nyx-ai-translator"] or metadata.get_all("Version") != [version]:
        raise ReleaseCheckError("distribution identity mismatch")


def _check_entry_points(data: bytes, kind: str) -> None:
    scripts = configparser.ConfigParser(interpolation=None)
    scripts.optionxform = str
    scripts.read_string(data.decode())
    if (scripts.defaults() or scripts.sections() != ["console_scripts"]
            or dict(scripts["console_scripts"]) != EXPECTED_SCRIPTS):
        raise ReleaseCheckError(f"wrong {kind} entry points")


def _wheel_record(files: dict[str, bytes], record: str) -> None:
    remaining = set(files)
    for path, digest, size in csv.reader(StringIO(files[record].decode("utf-8"))):
        if path not in remaining:
            raise ReleaseCheckError("duplicate or unexpected wheel RECORD path")
        remaining.remove(path)
        data = files[path]
        encoded = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        expected = ("", "") if path == record else ("sha256=" + encoded, str(len(data)))
        if (digest, size) != expected:
            raise ReleaseCheckError("wheel RECORD mismatch")
    if remaining:
        raise ReleaseCheckError("incomplete wheel RECORD")


def _sdist_sources(source: set[str], manifest: bytes) -> set[str]:
    # SubNyx uses two MANIFEST.in directives in addition to setuptools defaults.
    required = {"pyproject.toml", "README.md", "MANIFEST.in", "LICENSE"}
    for line in manifest.decode().splitlines():
        words = line.split()
        if not words or words[0].startswith("#"):
            continue
        if words[0] == "include":
            required.update(words[1:])
        elif words[0] == "recursive-include" and len(words) >= 3:
            required.update(name for name in source if name.startswith(words[1] + "/")
                            and any(fnmatchcase(name.rsplit("/", 1)[-1], pattern) for pattern in words[2:]))
        else:
            raise ReleaseCheckError("review new MANIFEST.in directive before release")
    return required


def inspect_distributions(folder: Path, version: str, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    names = distribution_names(version)
    stem = names[1].removesuffix(".tar.gz")
    source = {r["path"]: r for r in entries}
    if (not source or len({scanner.safe_name(name) for name in source}) != len(entries)
            or list(source) != sorted(source)
            or any(type(r["size"]) is not int or r["size"] < 0 or not re.fullmatch("[0-9a-f]{64}", r["sha256"])
                   or set(r) != {"path", "size", "sha256"} for r in entries)):
        raise ReleaseCheckError("invalid source inventory")

    def read(name: str) -> dict[str, bytes]:
        path = folder / name
        files = dict(scanner.archive_files(path))
        for member, data in files.items():
            findings = scanner.scan_data(data, name + "!" + member)
            if findings:
                kind = "wheel" if name.endswith(".whl") else "sdist"
                raise ReleaseCheckError(f"{kind} archive release scan failed ({findings[0].category})")
        return files

    def match(name: str, data: bytes) -> None:
        if (name not in source or len(data) != source[name]["size"]
                or hashlib.sha256(data).hexdigest() != source[name]["sha256"]):
            raise ReleaseCheckError("distribution payload does not match source")

    package = {name for name in source if name.startswith("nyx_ai_translator/")}
    raw = read(names[1])
    if any(not name.startswith(stem + "/") for name in raw):
        raise ReleaseCheckError("wrong sdist root")
    sdist = {name[len(stem) + 1:]: data for name, data in raw.items()}
    generated = {"PKG-INFO", "setup.cfg"} | {
        "nyx_ai_translator.egg-info/" + name for name in
        ("PKG-INFO", "SOURCES.txt", "dependency_links.txt", "entry_points.txt", "requires.txt", "top_level.txt")
    }
    for name in sdist.keys() - generated:
        match(name, sdist[name])
    if not {"PKG-INFO", "pyproject.toml", "MANIFEST.in", "constraints/release.txt"} <= sdist.keys():
        raise ReleaseCheckError("missing sdist metadata")
    _package_metadata(sdist["PKG-INFO"], version)
    if "nyx_ai_translator.egg-info/PKG-INFO" in sdist:
        _package_metadata(sdist["nyx_ai_translator.egg-info/PKG-INFO"], version)
    if "setup.cfg" in sdist:
        cfg = configparser.ConfigParser()
        cfg.read_string(sdist["setup.cfg"].decode())
        if cfg.sections() != ["egg_info"] or dict(cfg["egg_info"]) != {"tag_build": "", "tag_date": "0"}:
            raise ReleaseCheckError("unexpected generated setup.cfg")
    project = tomllib.loads(sdist["pyproject.toml"].decode())
    if project["project"]["name"] != "nyx-ai-translator" or project["project"]["version"] != version:
        raise ReleaseCheckError("packaged project identity mismatch")
    if project["project"].get("scripts") != EXPECTED_SCRIPTS:
        raise ReleaseCheckError("wrong packaged console commands")
    _check_entry_points(sdist.get("nyx_ai_translator.egg-info/entry_points.txt", b""), "sdist")
    payload = {name: name for name in package}
    for dest, paths in project["tool"]["setuptools"]["data-files"].items():
        for path in paths:
            payload[f"{stem}.data/data/{dest}/{Path(path).name}"] = path
    required = set(payload.values()) | _sdist_sources(set(source), sdist["MANIFEST.in"])
    if not required <= sdist.keys():
        raise ReleaseCheckError("missing source or resource in sdist")

    wheel = read(names[0])
    info = stem + ".dist-info/"
    payload[info + "licenses/LICENSE"] = "LICENSE"
    metadata = {info + name for name in ("METADATA", "WHEEL", "entry_points.txt", "top_level.txt", "RECORD")}
    if set(wheel) != set(payload) | metadata:
        raise ReleaseCheckError("wheel contents differ from packaged sources and resources")
    for name, path in payload.items():
        match(path, wheel[name])
    _package_metadata(wheel[info + "METADATA"], version)
    header = BytesParser().parsebytes(wheel[info + "WHEEL"])
    if header.get_all("Tag") != ["py3-none-any"] or header.get("Root-Is-Purelib") != "true":
        raise ReleaseCheckError("wrong wheel target")
    _check_entry_points(wheel[info + "entry_points.txt"], "wheel")
    _wheel_record(wheel, info + "RECORD")
    return _constraint_components(sdist["constraints/release.txt"].decode())


def candidate_metadata(version, source_entries, artifact_entries, components):
    source_digest = _tree_digest(source_entries)
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "product": "SubNyx",
        "version": version,
        "source_tree_sha256": source_digest,
        "source_files": source_entries,
        "artifacts": artifact_entries,
        "publication": "disabled",
    }
    serial = uuid.uuid5(
        uuid.NAMESPACE_URL, f"https://nyx.local/{version}/{source_digest}"
    )
    sbom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{serial}",
        "version": 1,
        "metadata": {
            "component": {
                "type": "application",
                "name": "nyx-ai-translator",
                "version": version,
                "bom-ref": f"pkg:pypi/nyx-ai-translator@{version}",
            },
            "properties": [
                {"name": "nyx:source-tree-sha256", "value": source_digest},
                {"name": "nyx:publication", "value": "disabled"},
                {"name": "nyx:inventory", "value": "release constraints only, not installed dependencies"},
            ],
        },
        "components": components,
    }
    subjects = [
        {"name": item["path"], "digest": {"sha256": item["sha256"]}}
        for item in artifact_entries
    ]
    provenance = {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": subjects,
        "predicateType": "https://nyx.local/release-assembly/v1",
        "predicate": {
            "operation": "assembled supplied distributions and checked packaged content",
            "build_execution": "unobserved",
            "source_tree_sha256": source_digest,
            "version": version,
            "signature": "unsigned",
            "publication": "disabled",
        },
    }
    return manifest, sbom, provenance


def checksums(folder: Path, version: str) -> bytes:
    names = sorted((*distribution_names(version), *METADATA_FILES))
    return "".join(f"{sha256_file(folder / name)}  {name}\n" for name in names).encode("ascii")


def build_candidate(source_root: Path, dist_dir: Path, output_dir: Path) -> dict[str, Any]:
    root, distributions, output = map(staging.checked_root, (source_root, dist_dir, output_dir))
    if output.exists() and any(output.iterdir()):
        raise ReleaseCheckError("candidate output must be empty")
    sources = public_inventory(root)
    version = _project_version(root)
    paths = [distributions / name for name in distribution_names(version)]
    if any(staging._check_entry(path) for path in paths):
        raise ReleaseCheckError("distribution must be a file")
    artifacts = inventory(paths, distributions)
    components = inspect_distributions(distributions, version, sources)
    documents = candidate_metadata(version, sources, artifacts, components)
    output.mkdir(parents=True, exist_ok=True)
    for path, artifact in zip(paths, artifacts):
        with path.open("rb") as reader, (output / path.name).open("xb") as writer:
            shutil.copyfileobj(reader, writer)
        if sha256_file(output / path.name) != artifact["sha256"]:
            raise ReleaseCheckError("distribution changed during assembly")
    for name, data in zip(METADATA_FILES, documents):
        with (output / name).open("xb") as writer:
            if name.endswith(".jsonl"):
                writer.write((json.dumps(data, sort_keys=True) + "\n").encode())
            else:
                writer.write(_json_bytes(data))
    with (output / "SHA256SUMS").open("xb") as writer:
        writer.write(checksums(output, version))
    return documents[0]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--dist-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        manifest = build_candidate(args.source_root, args.dist_dir, args.output_dir)
    except (KeyError, OSError, RuntimeError, TypeError, ValueError, configparser.Error, csv.Error) as exc:
        reason = str(exc) if isinstance(exc, ReleaseCheckError) else type(exc).__name__
        print(f"candidate assembly failed ({reason})", file=sys.stderr)
        return 1
    print(
        "RELEASE_CANDIDATE_METADATA_OK "
        f"v{manifest['version']} {manifest['source_tree_sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
