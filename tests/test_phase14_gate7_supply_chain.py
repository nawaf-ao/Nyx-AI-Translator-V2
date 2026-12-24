from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from datetime import date
from io import BytesIO
from pathlib import Path

import pytest

from phase31b_gate5_support import root as root


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))


def load_script(name: str):
    path = SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


staging = load_script("build_publish_staging")
audit = load_script("audit_dependencies")
scanner = load_script("scan_release_secrets")
builder = load_script("build_release_candidate")
verifier = load_script("verify_release_candidate")


def project_version() -> str:
    payload = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(payload["project"]["version"])


def sample_source(folder):
    folder.mkdir(parents=True)
    for name in staging.ROOT_DIRECTORIES:
        (folder / name).mkdir()
    for name in staging.ROOT_FILES:
        (folder / name).write_bytes((ROOT / name).read_bytes() if name == "pyproject.toml" else b"sample")
    (folder / "MANIFEST.in").write_text("include THIRD_PARTY_NOTICES.md\nrecursive-include constraints *.txt\n")
    (folder / "constraints/release.txt").write_bytes((ROOT / "constraints/release.txt").read_bytes())
    for name in ("nyx_ai_translator/__init__.py", "nyx_ai_translator/core.py",
                 "nyx_ai_translator/gui/static/locales/ar.json", "nyx_ai_translator/agent/schemas/event.schema.json",
                 "nyx_ai_translator/gui/static/vendor/jassub/jassub-worker.wasm",
                 "docs/AGENT_INTEGRATION.md", "docs/DIAGNOSTICS_AND_SUPPORT.md",
                 "agent-skills/nyx-translate-subtitles/SKILL.md", "agent-skills/nyx-translate-subtitles/agents/openai.yaml"):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((f'VERSION = "{project_version()}"\n' if name.endswith("core.py") else "sample").encode())
    return folder


def fake_distributions(folder, source, defect=""):
    version = project_version()
    stem = f"nyx_ai_translator-{version}"
    info = stem + ".dist-info/"
    metadata = f"Metadata-Version: 2.4\nName: nyx-ai-translator\nVersion: {version}\n".encode()
    project = tomllib.loads((source / "pyproject.toml").read_text())
    entry = "[console_scripts]\n" + "".join(f"{k} = {v}\n" for k, v in project["project"]["scripts"].items())
    files = {p.relative_to(source).as_posix(): p.read_bytes() for p in source.rglob("*") if p.is_file()}
    wheel = {k: v for k, v in files.items() if k.startswith("nyx_ai_translator/")}
    for dest, paths in project["tool"]["setuptools"]["data-files"].items():
        for path in paths:
            wheel[f"{stem}.data/data/{dest}/{Path(path).name}"] = files[path]
    wheel.update({info + "METADATA": metadata, info + "licenses/LICENSE": files["LICENSE"],
                  info + "WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
                  info + "entry_points.txt": entry.encode(), info + "top_level.txt": b"nyx_ai_translator\n"})
    sdist = {k: v for k, v in files.items() if k.startswith(("nyx_ai_translator/", "agent-skills/", "docs/", "constraints/"))
             or k in {"LICENSE", "README.md", "pyproject.toml", "THIRD_PARTY_NOTICES.md", "MANIFEST.in"}}
    sdist["PKG-INFO"] = metadata
    sdist["nyx_ai_translator.egg-info/entry_points.txt"] = entry.encode()
    sdist["nyx_ai_translator.egg-info/PKG-INFO"] = metadata
    sdist["setup.cfg"] = b"[egg_info]\ntag_build = \ntag_date = 0\n"
    if defect == "wheel":
        wheel["nyx_ai_translator/core.py"] = b"unrelated"
    elif defect == "sdist":
        sdist["nyx_ai_translator/core.py"] = b"unrelated"
    elif defect == "metadata":
        wheel[info + "METADATA"] = metadata.replace(b"nyx-ai-translator", b"other-project")
    elif defect == "entry":
        wheel[info + "entry_points.txt"] = b"[console_scripts]\n"
    elif defect == "sdist-entry":
        sdist["nyx_ai_translator.egg-info/entry_points.txt"] = entry.replace("subnyx-gui", "other-gui").encode()
    elif defect == "legacy-entry":
        wheel[info + "entry_points.txt"] = entry.replace("nyx-translator-mcp", "other-mcp").encode()
    elif defect == "escape":
        wheel["../outside"] = b"unexpected"
    elif defect == "extra":
        sdist["setup.py"] = b"unexpected"
    elif defect == "link":
        sdist["link"] = b""
    elif defect in {"ar.json", "SKILL.md", "THIRD_PARTY_NOTICES.md", "event.schema.json", "jassub-worker.wasm"}:
        del wheel[next(k for k in wheel if k.endswith("/" + defect))]
    elif defect == "missing-source":
        del sdist["nyx_ai_translator/gui/static/locales/ar.json"]
    record = ""
    for k, data in wheel.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        record += f"{k},sha256={digest},{len(data)}\n"
    wheel[info + "RECORD"] = (record + info + "RECORD,,\n").encode() if defect != "record" else b""
    with zipfile.ZipFile(folder / f"{stem}-py3-none-any.whl", "w") as archive:
        for k, data in wheel.items():
            archive.writestr(k, data)
        if defect == "duplicate":
            with pytest.warns(UserWarning):
                archive.writestr("nyx_ai_translator/core.py", b"other")
    with tarfile.open(folder / f"{stem}.tar.gz", "w:gz") as archive:
        for k, data in sdist.items():
            member = tarfile.TarInfo(stem + "/" + k)
            if k == "link":
                member.type = tarfile.SYMTYPE
                member.linkname = "README.md"
            member.size = len(data)
            archive.addfile(member, BytesIO(data))


def constrained_names() -> set[str]:
    result = set()
    for raw in (ROOT / "constraints" / "release.txt").read_text(
        encoding="utf-8"
    ).splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            result.add(line.partition(";")[0].partition("==")[0].casefold())
    return result


def dependency_names() -> set[str]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"
    ]
    values = list(project["dependencies"])
    for dependencies in project["optional-dependencies"].values():
        values.extend(dependencies)
    return {
        value.partition(";")[0]
        .partition("[")[0]
        .split("<", 1)[0]
        .split(">", 1)[0]
        .split("=", 1)[0]
        .strip()
        .casefold()
        for value in values
    }


def test_release_constraints_cover_all_declared_dependencies() -> None:
    missing = dependency_names() - constrained_names()
    assert missing == set()
    for raw in (ROOT / "constraints" / "release.txt").read_text(
        encoding="utf-8"
    ).splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            assert "==" in line.partition(";")[0]


def test_public_ci_matrix_covers_windows_linux_and_representative_macos() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    assert "ubuntu-latest" in workflow
    assert "windows-latest" in workflow
    assert "macos-latest" in workflow
    assert '- os: macos-latest\n            python: "3.12"' in workflow
    for version in ("3.11", "3.12", "3.13"):
        assert f'"{version}"' in workflow
    for command in (
        "pytest -q",
        "ruff check",
        "mypy nyx_ai_translator",
        "bandit -q",
        "scripts/audit_dependencies.py",
        "scan_release_secrets.py",
        "node --check",
        "twine check",
        "build_release_candidate.py",
        "verify_release_candidate.py",
    ):
        assert command in workflow


def test_ci_matrix_stops_on_failed_commands_including_dependency_audit() -> None:
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    matrix = workflow.split("\n  test:\n", 1)[1].split("\n  package:\n", 1)[0]
    defaults, steps = matrix.split("\n    steps:\n", 1)
    assert "    defaults:\n      run:\n        shell: bash\n" in defaults
    assert (
        "          python -m bandit -q -r nyx_ai_translator -lll\n"
        "          python scripts/audit_dependencies.py\n"
        "          python scripts/scan_release_secrets.py --source-root .\n"
    ) in steps
    assert "continue-on-error: true" not in matrix
    for step in steps.split("      - ")[1:]:
        if "run: |" in step:
            shell = next((line.split(":", 1)[1].strip() for line in step.splitlines()
                          if line.startswith("        shell:")), "bash")
            assert shell == ("powershell" if "::ParseFile(" in step else "bash")


def audit_report(version="0.22.0"):
    skipped = f"Dependency not found on PyPI and could not be audited: nyx-ai-translator ({version})"
    advisory = {"id": "CVE-2026-137940", "aliases": ["GHSA-rr9w-vmjp-9cg9"], "fix_versions": []}
    return {"fixes": [], "dependencies": [
        {"name": "nyx-ai-translator", "skip_reason": skipped},
        {"name": "pillow", "version": "13.0.0", "vulns": [advisory]},
        {"name": "certifi", "version": "2026.11.20", "vulns": []},
    ]}


def test_audit_invokes_unfiltered_scanner_and_checks_status(monkeypatch, capsys):
    report = audit_report(project_version())
    report["dependencies"][1]["vulns"].clear()
    result = subprocess.CompletedProcess([], 0, json.dumps(report).encode())

    def run(command, *, stdout, check):
        assert command == [sys.executable, "-m", "pip_audit", "--format", "json", "--aliases"]
        assert stdout == subprocess.PIPE and check is False
        return result

    monkeypatch.setattr(audit.subprocess, "run", run)
    assert audit.main() == 0
    assert "::warning::" not in capsys.readouterr().out
    result.returncode = 1
    assert audit.main() == 1
    result.returncode = 0
    duplicate = result.stdout.replace(b'"fixes":', b'"fixes":[],"fixes":')
    for invalid in (b"", b"not json", b"{}", b'{"dependencies":[],"fixes":[]}', duplicate):
        result.stdout = invalid
        assert audit.main() == 1


def test_audit_warns_for_only_the_approved_exception(capsys):
    result = subprocess.CompletedProcess([], 1, json.dumps(audit_report()))
    audit.check_audit(result, "0.22.0", date(2027, 1, 22))
    warning = capsys.readouterr().out.split("::warning::")[1]
    for detail in ("0.22.0", "Pillow 13.0.0", "CVE-2026-137940", "GHSA-rr9w-vmjp-9cg9", "2027-01-23 UTC"):
        assert detail in warning


@pytest.mark.parametrize("defect", [
    "expired", "release", "package", "version", "fix", "missing fix", "alias", "other CVE",
    "second CVE", "other dependency", "skip", "wrong local skip", "missing vulns", "duplicate",
    "success with findings", "scanner failure",
])
def test_audit_rejects_any_deviation_from_exception(defect, capsys):
    version = "0.22.1" if defect == "release" else "0.22.0"
    today = date(2027, 1, 23 if defect == "expired" else 22)
    status = {"success with findings": 0, "scanner failure": 2}.get(defect, 1)
    report = audit_report(version)
    local, pillow, other = report["dependencies"]
    vuln = pillow["vulns"][0]
    second = {"id": "CVE-2026-999999", "aliases": [], "fix_versions": []}
    if defect == "package":
        pillow["name"], other["name"] = other["name"], "pillow"
    elif defect == "version":
        pillow["version"] = "13.0.1"
    elif defect == "fix":
        vuln["fix_versions"] = ["13.0.1"]
    elif defect == "missing fix":
        del vuln["fix_versions"]
    elif defect == "alias":
        vuln["aliases"].append(second["id"])
    elif defect == "other CVE":
        vuln["id"] = second["id"]
    elif defect == "second CVE":
        pillow["vulns"].append(second)
    elif defect == "other dependency":
        other["vulns"].append(second)
    elif defect == "skip":
        report["dependencies"].append({"name": "unavailable", "skip_reason": "not found"})
    elif defect == "wrong local skip":
        local["skip_reason"] = "network failure"
    elif defect == "missing vulns":
        del other["vulns"]
    elif defect == "duplicate":
        report["dependencies"].append(other)
    with pytest.raises((KeyError, ValueError)):
        audit.check_audit(subprocess.CompletedProcess([], status, json.dumps(report)), version, today)
    output = capsys.readouterr().out
    assert "::warning::" not in output
    if defect in {"second CVE", "other dependency"}:
        assert second["id"] in output


def test_release_candidate_workflow_cannot_publish_or_upload() -> None:
    workflow = (
        ROOT / ".github" / "workflows" / "release-candidate.yml"
    ).read_text(encoding="utf-8")
    lowered = workflow.casefold()
    assert "workflow_dispatch" in workflow
    assert "contents: read" in workflow
    assert "pypa/gh-action-pypi-publish" not in lowered
    assert "actions/upload-artifact" not in lowered
    assert "actions/attest" not in lowered
    assert "release create" not in lowered


@pytest.mark.parametrize("name", ["ci.yml", "release-candidate.yml"])
def test_package_workflow_checks_the_staged_build(name):
    workflow = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
    assert "build_publish_staging.py --destination ../nyx-stage" in workflow
    assert "python -m build ../nyx-stage --outdir .candidate-dist" in workflow
    assert "build_release_candidate.py --source-root ../nyx-stage" in workflow
    assert "verify_release_candidate.py --candidate .candidate --source-root ../nyx-stage" in workflow


def test_dependency_review_and_security_policy_exist() -> None:
    review = (
        ROOT / ".github" / "workflows" / "dependency-review.yml"
    ).read_text(encoding="utf-8")
    policy = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "actions/dependency-review-action@v5" in review
    assert "fail-on-severity: high" in review
    assert "Report a vulnerability" in policy
    assert "Do not post credentials" in policy
    assert "support bundle" in policy.casefold()


def test_secret_scanner_accepts_public_tree() -> None:
    paths = list(scanner.iter_public_source_files(ROOT))
    assert paths
    assert scanner.scan_files(paths, ROOT) == []


def test_secret_scanner_detects_realistic_key_and_private_paths(tmp_path: Path) -> None:
    secret = "sk-" + "livecredentialmaterial123456789"
    private_path = "C:\\Users" + "\\Alice\\movie.srt"
    email = "alice" + "@corp-domain.invalid"
    path = tmp_path / "unsafe.txt"
    path.write_text(
        f"token={secret}\ninput={private_path}\ncontact={email}\n",
        encoding="utf-8",
    )
    categories = {item.category for item in scanner.scan_files([path], tmp_path)}
    assert {"openai-key", "private-windows-path", "personal-email"} <= categories


def test_secret_scanner_detects_unknown_high_entropy_credential(tmp_path: Path) -> None:
    path = tmp_path / "unsafe.txt"
    credential = "K8vQ2xLm9Pz7Ra4W" + "c1Yt6Bn3Hs5Jf0De"
    path.write_text(
        f"credential={credential}",
        encoding="utf-8",
    )

    categories = {item.category for item in scanner.scan_files([path], tmp_path)}

    assert "high-entropy-token" in categories


def test_secret_scanner_ignores_standard_wheel_record_hashes() -> None:
    wheel_hash = "94tgjs3whNJURAVY5v5UI9yU" + "B84A2lLQH3u0k4Kk"
    findings = scanner.scan_text(
        f"nyx_ai_translator/core.py,sha256={wheel_hash},100",
        "nyx_ai_translator-0.15.0.dist-info/RECORD",
    )
    assert findings == []


def test_secret_scanner_inspects_archives(tmp_path: Path) -> None:
    archive_path = tmp_path / "unsafe.whl"
    secret = "AQ." + "unsafecredentialmaterial123456789"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("package/data.txt", secret)
    findings = scanner.scan_archive(archive_path)
    assert any(item.category == "gemini-key" for item in findings)


def test_candidate_metadata_is_deterministic_and_verifiable(root: Path) -> None:
    tmp_path = root
    dist = tmp_path / "dist"
    dist.mkdir()
    source = sample_source(tmp_path / "src")
    fake_distributions(dist, source)
    first = tmp_path / "first"
    second = tmp_path / "second"
    first_manifest = builder.build_candidate(source, dist, first)
    second_manifest = builder.build_candidate(source, dist, second)
    assert first_manifest == second_manifest
    assert first_manifest["product"] == "SubNyx"
    component = json.loads((first / "sbom.cdx.json").read_bytes())["metadata"]["component"]
    assert component["name"] == "nyx-ai-translator"
    assert component["bom-ref"] == f"pkg:pypi/nyx-ai-translator@{project_version()}"
    for name in (
        "candidate-manifest.json",
        "sbom.cdx.json",
        "provenance.intoto.jsonl",
        "SHA256SUMS",
    ):
        assert (first / name).read_bytes() == (second / name).read_bytes()
    result = verifier.verify_candidate(first, source)
    assert result["version"] == project_version()
    assert result["artifacts"] == 2
    assert result["constraints"] >= len(constrained_names())
    assert result["files"] == 6
    assert result["source_verified"] is True
    assert verifier.verify_candidate(first)["source_verified"] is False
    statement = (first / "provenance.intoto.jsonl").read_text()
    assert "unobserved" in statement and "python -m build" not in statement and "SOURCE_DATE_EPOCH" not in statement
    assert len(statement.splitlines()) == 1
    for artifact in first_manifest["artifacts"]:
        assert (first / artifact["path"]).read_bytes() == (dist / artifact["path"]).read_bytes()


def test_candidate_verification_rejects_tampering(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    source = sample_source(tmp_path / "src")
    fake_distributions(dist, source)
    candidate = tmp_path / "candidate"
    builder.build_candidate(source, dist, candidate)
    wheel = next(candidate.glob("*.whl"))
    wheel.write_bytes(wheel.read_bytes() + b"tamper")
    with pytest.raises(RuntimeError, match="hash mismatch"):
        verifier.verify_candidate(candidate, source)


@pytest.mark.parametrize("parent", ["build", "dist"])
def test_relative_scan(tmp_path, parent):
    source = sample_source(tmp_path / parent / "repo")
    nested = source / "docs/extra.md"
    nested.write_text("sk-" + "livecredentialmaterial123456789")
    assert "openai-key" in {x.category for x in scanner.scan_files(scanner.iter_public_source_files(source), source)}


def test_no_secret_fragment():
    marker = "sk-" + "livecredentialmaterial123456789"
    findings = scanner.scan_text(marker, "file.txt")
    assert findings
    assert not any(fragment in scanner.format_findings(findings) for fragment in (marker[:6], marker[-4:]))


def test_sensitive_member_name_is_not_disclosed(tmp_path):
    archive = tmp_path / "private.zip"
    marker = "sk-" + "livecredentialmaterial123456789"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr(marker + ".txt", "safe content")
    findings = scanner.scan_archive(archive)
    assert findings
    assert marker not in scanner.format_findings(findings)


def test_versioned_sdist_with_vendored_notices(tmp_path):
    source = sample_source(tmp_path / "src")
    vendor = source / "nyx_ai_translator/gui/static/vendor/jassub"
    for name in ("COPYRIGHT", "LICENSE-JASSUB", "LICENSE-NOTO-SANS-ARABIC", "README-NYX.md"):
        (vendor / name).write_bytes((ROOT / vendor.relative_to(source) / name).read_bytes())
    fake_distributions(tmp_path, source)
    out = tmp_path / "candidate"
    builder.build_candidate(source, tmp_path, out)
    assert verifier.verify_candidate(out, source)["source_verified"]


def test_scan_sensitive_path_components_and_contents():
    fragment = "K8vQ2xLm9Pz7Ra4W" + "c1Yt6Bn3Hs5Jf0De"
    location = f"package.tar.gz!sample/{fragment}/file"
    findings = scanner.scan_data(b"sk-" + b"livecredentialmaterial123456789", location)
    assert {f.category for f in findings} == {"high-entropy-token", "openai-key"}
    assert fragment not in scanner.format_findings(findings)
    assert scanner.scan_data(b"", "/" + "home/username/file")[0].category == "private-linux-path"


@pytest.mark.parametrize("defect,check", [("wheel", "payload"), ("record", "RECORD"), ("escape", "unsafe release path"),
                                           ("secret", "archive release scan failed")])
def test_assembly_error_names_check_only(tmp_path, monkeypatch, capsys, defect, check):
    source = sample_source(tmp_path / "src")
    fake_distributions(tmp_path, source, defect)
    if defect == "secret":
        with zipfile.ZipFile(next(tmp_path.glob("*.whl")), "a") as wheel:
            wheel.writestr("private-name", "sk-" + "livecredentialmaterial123456789")
    monkeypatch.setattr(sys, "argv", ["assemble", "--source-root", str(source), "--dist-dir", str(tmp_path),
                                     "--output-dir", str(tmp_path / "candidate")])
    assert builder.main() == 1
    message = capsys.readouterr().err
    assert check in message
    assert all(value not in message for value in (str(tmp_path), "private-name", "livecredential"))


@pytest.mark.parametrize("defect", ["wheel", "sdist", "metadata", "entry", "escape", "extra", "duplicate", "link",
                                    "ar.json", "event.schema.json", "SKILL.md", "THIRD_PARTY_NOTICES.md",
                                    "jassub-worker.wasm", "missing-source", "record", "sdist-entry", "legacy-entry"])
def test_unrelated_package(tmp_path, defect):
    source = sample_source(tmp_path / "src")
    fake_distributions(tmp_path, source, defect)
    with pytest.raises((RuntimeError, ValueError)):
        builder.build_candidate(source, tmp_path, tmp_path / "candidate")


def test_matching_archives_cannot_remove_the_new_command_family(tmp_path):
    source = sample_source(tmp_path / "src")
    project = source / "pyproject.toml"
    project.write_text(project.read_text().replace("subnyx =", "other ="))
    fake_distributions(tmp_path, source)
    with pytest.raises(builder.ReleaseCheckError, match="console commands"):
        builder.build_candidate(source, tmp_path, tmp_path / "candidate")


def rehash(candidate):
    names = sorted(p for p in candidate.iterdir() if p.name != "SHA256SUMS" and p.is_file())
    (candidate / "SHA256SUMS").write_bytes("".join(f"{builder.sha256_file(p)}  {p.name}\n" for p in names).encode())


@pytest.mark.parametrize("defect", ["added", "omitted", "duplicate", "escape", "sbom", "provenance",
                                    "product", "publication", "extra-file", "extra-dir", "package"])
def test_recomputed_checksums(tmp_path, defect):
    source = sample_source(tmp_path / "src")
    fake_distributions(tmp_path, source)
    out = tmp_path / "candidate"
    builder.build_candidate(source, tmp_path, out)
    manifest, sbom, provenance = [out / name for name in builder.METADATA_FILES]
    data = json.loads(manifest.read_bytes())
    if defect == "added":
        (source / "docs/added.md").touch()
    elif defect in {"omitted", "duplicate", "escape"}:
        rows = data["source_files"]
        if defect == "omitted":
            rows.pop()
        elif defect == "duplicate":
            rows.append(rows[0])
        else:
            rows[0]["path"] = "../src/" + rows[0]["path"]
        data["source_tree_sha256"] = builder._tree_digest(rows)
    elif defect == "package":
        fake_distributions(out, source, "wheel")
        for item in data["artifacts"]:
            path = out / item["path"]
            item.update(size=path.stat().st_size, sha256=builder.sha256_file(path))
        doc = json.loads(provenance.read_bytes())
        for item in doc["subject"]:
            item["digest"]["sha256"] = builder.sha256_file(out / item["name"])
        provenance.write_text(json.dumps(doc))
    elif defect == "sbom":
        doc = json.loads(sbom.read_bytes())
        doc["components"][0]["version"] = "0"
        sbom.write_text(json.dumps(doc))
    elif defect == "provenance":
        doc = json.loads(provenance.read_bytes())
        doc["predicate"]["observed"] = True
        provenance.write_text(json.dumps(doc))
    elif defect == "extra-file":
        (out / "unexpected").touch()
    elif defect == "extra-dir":
        (out / "unexpected").mkdir()
    else:
        data[defect] = "incorrect"
    manifest.write_text(json.dumps(data))
    rehash(out)
    with pytest.raises((ValueError, RuntimeError)):
        verifier.verify_candidate(out, source)


@pytest.mark.slow
@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell parser")
def test_windows_installers_parse_after_constraint_integration() -> None:
    command = (
        "$failed=$false; "
        "Get-ChildItem -Path . -Filter *.ps1 | ForEach-Object {"
        "$t=$null;$e=$null;"
        "[void][System.Management.Automation.Language.Parser]::ParseFile("
        "$_.FullName,[ref]$t,[ref]$e);"
        "if($e.Count){$failed=$true;$e|ForEach-Object{Write-Error $_}}};"
        "if($failed){exit 1}"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_windows_installer_uses_reviewed_constraints() -> None:
    installer = (ROOT / "install-windows-full.ps1").read_text(encoding="utf-8")
    assert 'Join-Path $PSScriptRoot "constraints"' in installer
    assert '"--constraint"' in installer
    assert 'Join-Path $BuildSource "constraints\\release.txt"' in installer
