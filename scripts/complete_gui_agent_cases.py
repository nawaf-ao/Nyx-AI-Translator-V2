#!/usr/bin/env python3
"""Complete pending GUI certification cases through the agent exchange."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.run_gui_certification_matrix import TERMINAL_STATES, record_job, wait_for_state, write_progress  # noqa: E402
from nyx_ai_translator.gui.certification import CORE_CERTIFICATION_INPUTS, sha256  # noqa: E402


def run_agent(executable: Path, arguments: list[str]) -> dict[str, Any]:
    completed = subprocess.run(
        [str(executable), "agent", *arguments],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    payload = json.loads(completed.stdout)
    if completed.returncode != 0 or payload.get("status") != "completed":
        raise RuntimeError("Agent command failed")
    return payload


def mapping_path(translations: Path, input_slug: str) -> Path:
    if "pgs" in input_slug:
        name = "agent-pgs-translations.json"
    elif input_slug.endswith("ass"):
        name = "agent-ass-translations.json"
    elif input_slug.endswith("ssa"):
        name = "agent-ssa-translations.json"
    else:
        name = "agent-simple-translations.json"
    path = translations / name
    if not path.is_file():
        raise FileNotFoundError(path)
    return path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:18793")
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--translations", type=Path, required=True)
    parser.add_argument("--executable", type=Path)
    parser.add_argument("--timeout", type=float, default=900.0)
    args = parser.parse_args()

    results_path = args.results.expanduser().resolve()
    translations = args.translations.expanduser().resolve()
    executable = (
        args.executable.expanduser().resolve()
        if args.executable
        else Path(sys.executable).with_name("nyx-translator.exe")
    )
    document = json.loads(results_path.read_text(encoding="utf-8"))
    rows = list(document["rows"])
    import requests
    session = requests.Session()
    base_url = args.base_url.rstrip("/")
    session.get(f"{base_url}/", timeout=30).raise_for_status()

    if document["schema"] != 2 or document["count"] != len(rows) or len({r["case_id"] for r in rows}) != len(rows):
        raise ValueError("Expected unique recorded attempts")
    for row in rows:
        if row.get("status") != "waiting-agent" or row.get("resolved_provider") != "agent_assisted":
            continue
        spec = next(i for i in CORE_CERTIFICATION_INPUTS if i.slug == row["input"]["slug"])
        if row["case_id"] != f"{spec.slug}__{row['provider_slug']}" or row["provider_slug"] not in {
            "agent-assisted", "agent-claude", "automatic",
        }:
            raise ValueError("Invalid agent case")
        source = results_path.parent / "cases" / row["case_id"] / spec.fixture
        if sha256(source) != row["fixture_sha256"]:
            raise ValueError("Agent fixture changed")
        job_id = row["job_id"]
        master = json.loads(mapping_path(translations, spec.slug).read_text(encoding="utf-8"))
        deadline = time.monotonic() + args.timeout
        while True:
            job = wait_for_state(session, base_url, job_id, deadline - time.monotonic(), allow_waiting_agent=True)
            if job["route_signature"] != row["route_signature"] or job["summary"]["resolved_provider"] != "agent_assisted":
                raise ValueError("Agent route changed")
            record_job(row, job, source)
            if job["state"] in TERMINAL_STATES:
                break
            batch = run_agent(executable, ["agent-batch", "--job-id", job_id])["result"].get("batch")
            if batch is None:
                time.sleep(0.25)
                continue
            required = batch["required_response"]["translations"]["required_ids"]
            with TemporaryDirectory() as folder:
                batch_file = Path(folder) / "translations.json"
                batch_file.write_text(json.dumps({key: master[key] for key in required}), encoding="utf-8")
                run_agent(executable, ["submit-agent-batch", "--job-id", job_id, "--batch-id",
                                       str(batch["batch_id"]), "--translations-json", str(batch_file)])
        row["agent_source"] = "supplied-mapping"
        write_progress(results_path, rows)
        print(f"{row['case_id']}: {row['status']}", flush=True)
        if row["status"] not in {"completed", "completed-with-warnings"}:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
