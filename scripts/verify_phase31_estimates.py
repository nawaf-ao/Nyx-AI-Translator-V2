"""Offline Phase 31 SRT qualification. Run from a development checkout with test extras."""
from __future__ import annotations

import argparse
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import platform
import shutil
import sys
import tempfile
from time import perf_counter
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from phase31_support import cue_signature, estimate_guard, inventory, source_hash

from nyx_ai_translator import cli, core, diagnostics
from nyx_ai_translator.agent.cli import main as agent_main
from nyx_ai_translator.agent.contracts import AgentAction, AgentRequest
from nyx_ai_translator.agent.jobs import AgentJobManager
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.jobs import GuiJobService


ROOT = Path(__file__).resolve().parents[1]


class VerificationError(Exception):
    """Only fixed check labels may leave the offline harness."""


def check(ok, label):
    # Keep checks active under python -O as well.
    if not ok:
        raise VerificationError(label)


def fingerprint(path):
    import re
    signature = cue_signature(path)
    lines = path.read_text(encoding="utf-8-sig")
    pairs = re.findall(r"(?m)^(\d+)[ \t]*\n([^\n]*-->[^\n]*)$", lines)
    check(len(pairs) == len(signature), "independent cue count")
    return {"sha256": source_hash(path), "cues": len(signature),
            "physical_sha256": sha256(json.dumps(pairs).encode()).hexdigest(),
            "signature_sha256": sha256(json.dumps(signature).encode()).hexdigest()}


def _agent(service, args, request=None, expected=0):
    stream = io.StringIO()
    code = agent_main(args, service=service, stdout=stream, stderr=io.StringIO(),
                      stdin=io.StringIO(json.dumps(request.as_dict()) if request else ""))
    check(code == expected and stream.getvalue().count("\n") == 1, "agent envelope")
    response = json.loads(stream.getvalue())
    check(response.get("usage", {}).get("provider_requests", 0) == 0, "agent usage")
    return response


def _exercise(source, work, guard, deny, cues):
    reports = work / "estimates"
    events = work / "events"
    reports.mkdir()
    events.mkdir()
    output = io.StringIO()
    with redirect_stdout(output):
        code = cli.main(["--subtitle", str(source), "--to", "ar", "--estimate-only"])
    check(code == 0 and output.getvalue().startswith("estimate: "), "human estimate")
    human = json.loads(output.getvalue().removeprefix("estimate: "))
    check(human["units"] == cues, "human count")
    try:
        cli.main(["--folder", str(source.parent), "--estimate-only", "--to", "ar"])
    except SystemExit as exc:
        check(exc.code == 2, "folder CLI exit")
    else:
        raise VerificationError("folder CLI accepted")

    launches = []
    db = work / "jobs.sqlite3"
    options = dict(config_loader=core.default_config, translator=deny, folder_translator=deny)

    def launch(path, job_id):
        check(path == db, "worker database")
        launches.append(job_id)
        return os.getpid()  # No subprocess. Run the reserved job synchronously below.

    def manager():
        return AgentJobManager(**options, db_path=db, worker_launcher=launch)

    service = AgentService(config_loader=core.default_config, translator=deny, json_getter=deny,
                           allowed_roots=[work], job_manager_factory=manager)
    opts = ["estimate", "--input", str(source), "--to", "ar"]
    dedicated = _agent(service, ["--request-id", "local", *opts])
    check(dedicated["request_id"] == "local" and dedicated["usage"]["provider_requests"] == 0,
          "dedicated identity")
    result = dedicated["result"]
    counts = ("estimated_requests", "estimated_input_tokens", "estimated_output_tokens")
    check(result["units"] == cues and all(result[k] == human[k] for k in counts), "agent counts")
    check(result["prepared_input_path"] == str(source) and result["prepared_input_temporary"] is False,
          "original input")
    payload = dict(input_path=str(source), target_languages=["ar"], estimate_only=True,
                   artifact_directory=str(reports))
    folder = dict(payload, input_path=str(source.parent), input_mode="folder")
    refusal = _agent(service, ["--request", "-"], AgentRequest(AgentAction.START, folder), 2)
    check(refusal["error"]["code"] == "invalid_input" and not launches, "durable folder rejection")

    def start(key, event, expected=0):
        request = AgentRequest(AgentAction.START, payload, request_id=key, idempotency_key=key)
        return _agent(service, ["--request", "-", "--events-jsonl", str(event)], request, expected)

    worker = guard.manage_jobs(GuiJobService(**options, db_path=db, recover_interrupted=False))
    first_event = events / "first.jsonl"
    first = start("one", first_event)
    job_id = first["result"]["job"]["id"]
    retry = start("one", events / "retry.jsonl")
    check(first["request_id"] == retry["request_id"] == "one" and not first["result"]["idempotency_reused"]
          and retry["result"]["idempotency_reused"] and retry["result"]["job"]["id"] == job_id,
          "stable identity")
    # Estimate starts may emit zero progress events. Use a nonempty sentinel
    # so truncation cannot pass a byte-for-byte comparison by accident.
    occupied_path = work / "occupied.jsonl"
    occupied_path.write_bytes(b'{"prior":true}\n')
    occupied = source_hash(occupied_path)
    collision = start("blocked", occupied_path, 2)["error"]
    check(collision["code"] == "output_exists" and collision["required_action"]["type"] == "choose_new_events_path"
          and source_hash(occupied_path) == occupied and launches == [job_id], "occupied events")
    prior = {}
    states = ["created", "queued", "scanning", "validating", "completed"]
    for index, suffix in enumerate(("", ".2")):
        if index:
            job_id = start("two", events / "second.jsonl")["result"]["job"]["id"]
        check(len(launches) == index + 1 and launches[-1] == job_id, "worker count")
        job = worker.run_pending(job_id)
        saved = reports / f"{source.stem}.nyx-estimate{suffix}.json"
        check([e["state"] for e in job.public()["events"]] == states and job.output_path is None,
              "estimate states")
        check(job.report_path == saved == job.artifacts["estimate"], "report name")
        estimate = json.loads(saved.read_bytes())
        check(estimate["units"] == cues and estimate["target_count"] == 1
              and all(estimate[k] == human[k] for k in counts), "report counts")
        prior[saved] = source_hash(saved)
        check(all(source_hash(p) == digest for p, digest in prior.items()), "prior report")
        wait = _agent(service, ["wait", "--job-id", job_id, "--timeout-seconds", "0", "--request-id", "poll"])
        check(wait["request_id"] == "poll" and wait["result"]["job"]["state"] == "completed", "reload")
    reopened = guard.manage_jobs(GuiJobService(**options, db_path=db, recover_interrupted=False))
    for identifier, path in zip(launches, prior, strict=True):
        check(reopened.artifact(identifier, "estimate") == path, "reopened report association")
    check(set(reports.iterdir()) == set(prior) and len(set(launches)) == 2, "publication inventory")
    check(len(list(events.iterdir())) == 3, "event inventory")
    for name, key in (("first", "one"), ("retry", "one"), ("second", "two")):
        for seq, line in enumerate((events / f"{name}.jsonl").read_text(encoding="utf-8").splitlines(), 1):
            event = json.loads(line)
            check(event["request_id"] == key and event["sequence"] == seq, "event identity")

    app = create_app(**options, job_db_path=work / "preview.sqlite3")
    previews = {}
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/").raise_for_status()
        for mode, path in (("subtitle", source), ("folder", source.parent)):
            response = client.post("/api/estimate", json={
                "input_path": str(path), "input_mode": mode, "target_languages": ["ar"],
            })
            check(response.status_code == 200, "GUI preview")
            preview = response.json()
            check(preview["cues"] == cues and preview["files"] == 1 and preview["unavailable_files"] == 0,
                  "GUI count")
            previews[mode] = {k: preview[k] for k in counts}
    return {"cli_agent_durable": {k: human[k] for k in (*counts, "characters", "estimated_cost")},
            "gui": previews, "states": states, "durable_jobs": len(launches),
            "retry_reused": True, "occupied_event": "output_exists", "folder_refusals": ["cli", "durable"]}


def _privacy(source, files):
    doc = core.parse_subtitle_text(source.read_text(encoding="utf-8-sig"), ".srt")
    lines = {line.strip() for u in doc.units for line in u.text.splitlines() if len(line.strip()) >= 10}
    check(bool(lines), "dialogue checks unavailable")
    for file in files:
        data = file.read_text(encoding="utf-8-sig")
        check('"preview"' not in data and all(line not in data and json.dumps(line)[1:-1] not in data
                                               for line in lines), "dialogue in persisted evidence")


def _run(source, work, before):
    scratch = work / "scratch"
    scratch.mkdir()
    deny = Mock(side_effect=VerificationError("unexpected dispatch"))
    platform.system()
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(work)
        for name in ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "HOME", "USERPROFILE"):
            patch.setenv(name, str(work / "profile"))
        for name in ("TMP", "TEMP", "TMPDIR"):
            patch.setenv(name, str(scratch))
        patch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.fail.Keyring")
        patch.setattr(tempfile, "tempdir", str(scratch))
        patch.setattr(core, "config_dir", lambda: work / "profile")
        patch.setattr(core, "load_config", core.default_config)
        patch.setattr(core, "interactive", deny)
        patch.setattr(core, "provider_setup_status", deny)
        if sys.platform == "win32":
            import _winapi
            patch.setattr(_winapi, "CreateProcess", deny)
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()), estimate_guard() as guard:
            try:
                summary = _exercise(source, work, guard, deny, before["cues"])
            finally:
                diagnostics.close_diagnostics()
        check(not deny.called, "swallowed dispatch")
    check(not inventory(scratch), "abandoned workspace")
    check(inventory(source.parent) == {source.name: before["sha256"]} and fingerprint(source) == before,
          "working source changed")
    check(not any(p.name.startswith(("manifest.", ".nyx-runs", "nyx-estimate-", "agent-assisted."))
                  or p.suffix.lower() in core.SUPPORTED_SUBTITLES and p != source for p in work.rglob("*")),
          "unexpected output")
    files = [*work.glob("estimates/*"), *work.glob("events/*")]
    check(set(work.glob("**/*.nyx-estimate*.json")) == set(work.glob("estimates/*.json")),
          "unexpected preview report")
    logs = [p for p in (work / "profile").rglob("*") if p.is_file() and p.suffix in {".log", ".jsonl"}]
    check(any(p.stat().st_size for p in logs), "diagnostics missing")
    _privacy(source, files + logs)
    summary["diagnostic_files_checked"] = len(logs)
    summary["attempts_basis"] = "Zero attempts enforced by guard. Any forbidden attempt fails qualification."
    summary["attempts"] = dict.fromkeys(("translation", "inference", "review", "glossary", "discovery",
                                         "health", "exchange", "network", "process", "acquisition"), 0)
    return summary, files


def source_directory(path: Path):
    return {p.name: (p.lstat().st_size, p.lstat().st_mtime_ns) for p in path.parent.iterdir()}


def qualify(original: Path, parent: Path, *, local_run: bool = False):
    started = perf_counter()
    original = original.resolve(strict=True)
    check(original.suffix.lower() == ".srt" and original.is_file(), "SRT input required")
    base = parent.resolve() if local_run else Path(tempfile.gettempdir()).resolve()
    if local_run:
        check(base.is_relative_to(ROOT / ".orchestrator") and not base.is_relative_to(original.parent),
              "isolated run folder required")
        base.mkdir(parents=True, exist_ok=True)
    else:
        check(not base.is_relative_to(ROOT) and not base.is_relative_to(original.parent), "external temp required")
    listing = source_directory(original)
    before = fingerprint(original)
    check(before["cues"] > 0, "empty input")
    run = parent / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    if run.exists():
        raise FileExistsError("Qualification directory already exists")
    with tempfile.TemporaryDirectory(prefix="nyx-qualification-", dir=base) as tmp:
        work = Path(tmp).resolve()
        source = work / "source" / "input.en.srt"
        source.parent.mkdir()
        shutil.copyfile(original, source)
        check(fingerprint(source) == before, "copy mismatch")
        try:
            summary, files = _run(source, work, before)
        finally:
            after = fingerprint(original)
            check(after == before and listing == source_directory(original), "original changed")
        evidence = {} if local_run else {file.name: file.read_bytes() for file in files}
    # Reserve exclusively after all checks and scratch cleanup have succeeded.
    run.mkdir(parents=True, exist_ok=False)
    for name in ("estimates", "evidence"):
        (run / name).mkdir()
    for name, data in evidence.items():
        folder = "estimates" if name.endswith(".json") else "evidence"
        with (run / folder / name).open("xb") as out:
            out.write(data)
    summary.update(before=before, after=after, elapsed_seconds=round(perf_counter() - started, 3),
                   inventory=inventory(run), run=run.name)
    with (run / "TEST_REPORT.md").open("x", encoding="utf-8", newline="\n") as report:
        report.write("# Phase 31 local estimate\n\nNo provider or model. Cost $0.00. "
                     "Working copy removed. Both GUI previews and the dedicated estimate passed.\n\n")
        report.write("    " + json.dumps(summary, indent=2).replace("\n", "\n    ") + "\n")
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--deny-provider-calls", action="store_true", required=True)
    args = parser.parse_args(argv)
    try:
        parent = ROOT / ".orchestrator/2026-12-15-phase31b/qualification/estimates"
        summary = qualify(args.input, parent, local_run=True)
    except VerificationError as exc:
        print(f"Qualification failed at {exc}", file=sys.stderr)
        return 1
    except (Exception, SystemExit) as exc:
        print(f"Qualification failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
