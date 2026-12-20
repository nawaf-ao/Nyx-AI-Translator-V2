from __future__ import annotations

import io
import json
from pathlib import Path

from nyx_ai_translator import core
from nyx_ai_translator.agent.cli import main as agent_main
from nyx_ai_translator.agent.contracts import AgentAction, AgentRequest, AgentStatus
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.projects import ProjectStore, TerminologyManager


def project_fixture(tmp_path: Path) -> ProjectStore:
    store = ProjectStore.create(tmp_path, "One Piece")
    TerminologyManager(store).upsert_glossary({
        "source_term": "Luffy", "target_term": "لوفي",
        "status": "approved", "target_language": "ar",
    })
    return store


def test_agent_project_reads_are_bounded_provider_free_and_read_only(tmp_path: Path) -> None:
    store = project_fixture(tmp_path)
    calls: list[str] = []

    def forbidden(*_args, **_kwargs):
        calls.append("provider")
        raise AssertionError("provider call not allowed")

    service = AgentService(
        allowed_roots=[tmp_path],
        config_loader=core.default_config,
        translator=forbidden,
    )
    inspected, code = service.execute(AgentRequest(
        action=AgentAction.PROJECT_INSPECT,
        payload={"project_path": str(store.path), "limit": 10},
    ))
    assert code == 0
    assert inspected.status == AgentStatus.COMPLETED
    assert inspected.result["project"]["name"] == "One Piece"
    terms, code = service.execute(AgentRequest(
        action=AgentAction.PROJECT_TERMINOLOGY,
        payload={"project_path": str(store.path), "kind": "glossary", "limit": 10},
    ))
    assert code == 0
    assert terms.result["rows"][0]["target_term"] == "لوفي"
    assert terms.result["approval_requires_user"] is True
    assert calls == []

    denied, code = service.execute(AgentRequest(
        action=AgentAction.PROJECT_TERMINOLOGY,
        payload={
            "project_path": str(store.path), "kind": "glossary",
            "action": "approve",
        },
    ))
    assert code == 2
    assert denied.status == AgentStatus.FAILED
    assert TerminologyManager(store).glossary_entries()[0].status == "approved"


def test_machine_cli_project_inspect_and_project_job_field(tmp_path: Path) -> None:
    store = project_fixture(tmp_path)
    output = io.StringIO()
    errors = io.StringIO()
    service = AgentService(
        allowed_roots=[tmp_path],
        config_loader=core.default_config,
    )
    exit_code = agent_main(
        ["project-inspect", "--project", str(store.path)],
        service=service,
        stdout=output,
        stderr=errors,
    )
    envelope = json.loads(output.getvalue())
    assert exit_code == 0
    assert envelope["result"]["project"]["project_id"] == store.load().project_id
    assert envelope["usage"]["provider_requests"] == 0


def test_project_capability_explicitly_forbids_agent_approval(tmp_path: Path) -> None:
    service = AgentService(allowed_roots=[tmp_path], config_loader=core.default_config)
    envelope, code = service.execute(AgentRequest(
        action=AgentAction.CAPABILITIES,
        payload={},
    ))
    assert code == 0
    assert envelope.result["projects"]["agent_may_approve_terminology"] is False
    assert "project-inspect" in envelope.result["projects"]["read_only_actions"]
