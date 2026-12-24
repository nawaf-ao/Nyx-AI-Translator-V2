"""Run the full installed-environment audit and enforce the SubNyx 0.22.0 exception."""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from datetime import UTC, date, datetime
from pathlib import Path

PROJECT = "nyx-ai-translator"
CVE = "CVE-2026-137940"
GHSA = "GHSA-rr9w-vmjp-9cg9"
EXPIRES = date(2027, 1, 23)


def _unique_fields(pairs: list[tuple]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field in pip-audit report")
    return fields


def check_audit(result: subprocess.CompletedProcess, version: str, today: date) -> None:
    report = json.loads(result.stdout, object_pairs_hook=_unique_fields)
    if not isinstance(report, dict) or report.get("fixes") != [] or not isinstance(report.get("dependencies"), list):
        raise ValueError("invalid pip-audit report")

    seen = set()
    findings = []
    for dep in report["dependencies"]:
        name = dep["name"]
        if not isinstance(name, str) or not name.strip() or name in seen:
            raise ValueError("invalid or duplicate dependency")
        seen.add(name)
        if "skip_reason" in dep:
            print("pip-audit skip:", json.dumps(dep))
            reason = f"Dependency not found on PyPI and could not be audited: {PROJECT} ({version})"
            if dep != {"name": PROJECT, "skip_reason": reason}:
                raise ValueError("unexpected skipped dependency")
            continue
        installed, vulns = dep["version"], dep["vulns"]
        if not isinstance(installed, str) or not installed.strip() or not isinstance(vulns, list):
            raise ValueError("invalid dependency record")
        if name == PROJECT and installed != version:
            raise ValueError("installed project version differs from pyproject.toml")
        for vuln in vulns:
            if not isinstance(vuln, dict):
                raise ValueError("invalid vulnerability record")
            details = {key: value for key, value in vuln.items() if key != "description"}
            print("pip-audit finding:", json.dumps([name, installed, details]))
            findings.append((name, installed, vuln))

    if not {PROJECT, "pillow"} <= seen:
        raise ValueError("audit missing SubNyx or Pillow")
    if result.returncode == 0 and not findings:
        return
    if result.returncode != 1 or len(findings) != 1:
        raise ValueError(f"pip-audit exit {result.returncode} with {len(findings)} findings")
    name, installed, vuln = findings[0]
    if (
        version != "0.22.0"
        or today >= EXPIRES
        or (name, installed) != ("pillow", "13.0.0")
        or vuln["fix_versions"] != []
        or (vuln["id"], vuln["aliases"]) not in ((CVE, [GHSA]), (GHSA, [CVE]))
    ):
        raise ValueError("finding outside the temporary SubNyx 0.22.0 exception")
    print(f"::warning::SubNyx 0.22.0 accepts Pillow 13.0.0 {CVE} ({GHSA}) only while "
          f"pip-audit lists no fix and before {EXPIRES} UTC.")


def main() -> int:
    result = subprocess.run(
        [sys.executable, "-m", "pip_audit", "--format", "json", "--aliases"],
        stdout=subprocess.PIPE, check=False,
    )
    project = Path(__file__).resolve().parents[1] / "pyproject.toml"
    version = tomllib.loads(project.read_text(encoding="utf-8"))["project"]["version"]
    try:
        check_audit(result, version, datetime.now(UTC).date())
    except (KeyError, TypeError, ValueError) as exc:
        print(f"Dependency audit failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
