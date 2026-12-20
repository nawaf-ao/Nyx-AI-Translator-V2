"""Internal detached worker for one durable agent job."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from nyx_ai_translator import core
from nyx_ai_translator.agent.security import AgentPathNotAllowedError, AgentPathPolicy
from nyx_ai_translator.gui.jobs import GuiJobService


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--db", required=True)
    parser.add_argument("--job-id", required=True)
    arguments = parser.parse_args(argv)
    database = Path(arguments.db).expanduser().resolve()
    owner = GuiJobService.stored_owner(database, arguments.job_id)
    if owner is None:
        return 2
    try:
        payload, run_id = owner
        policy = AgentPathPolicy.from_roots(None).for_owner(payload)
        policy.check_job(payload, run_id=run_id)
        with policy.active():
            return _run(database, arguments.job_id)
    except (AgentPathNotAllowedError, ValueError):
        return 2


def _run(database: Path, job_id: str) -> int:
    service = GuiJobService(
        core.load_config,
        db_path=database,
        recover_interrupted=False,
        park_agent_wait=True,
    )
    try:
        if service.refresh(job_id) is None:
            # No recovery write or unhandled traceback for a display-only row.
            return 2
        service.run_pending(job_id, token=os.environ.pop("NYX_WORKER_TOKEN", None))
        return 0
    finally:
        service.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
