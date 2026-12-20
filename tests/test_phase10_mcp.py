from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import jsonschema
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from nyx_ai_translator import core
from nyx_ai_translator.agent.contracts import AGENT_RESULT_SCHEMA, AgentAction, AgentEnvelope, AgentStatus, load_agent_schema
from nyx_ai_translator.agent.mcp_server import SERVER_INSTRUCTIONS, build_server


EXPECTED_TOOLS = {
    "nyx_review_edit",
    "nyx_memory_suggest",
    "nyx_check_requirements",
    "nyx_inspect_input",
    "nyx_estimate_translation",
    "nyx_list_providers",
    "nyx_check_provider",
    "nyx_list_models",
    "nyx_start_translation",
    "nyx_get_job",
    "nyx_wait_job",
    "nyx_pause_job",
    "nyx_resume_job",
    "nyx_cancel_job",
    "nyx_retry_job",
    "nyx_list_artifacts",
    "nyx_get_report",
    "nyx_get_agent_batch",
    "nyx_submit_agent_batch",
    "nyx_inspect_project",
    "nyx_list_project_terminology",
    "nyx_list_project_consistency",
    "nyx_list_project_comparisons",
}


class RecordingService:
    def __init__(self) -> None:
        self.calls: list[tuple[AgentAction, dict[str, Any], str | None]] = []

    def execute(self, request, *, progress=None):
        self.calls.append((request.action, request.payload, request.idempotency_key))
        return (
            AgentEnvelope(
                nyx_version=core.VERSION,
                status=AgentStatus.COMPLETED,
                request_id=request.request_id or "mcp-test",
                result={"action": request.action.value},
            ),
            0,
        )


def test_gate3_tool_catalogue_is_bounded_secret_free_and_stdio_oriented():
    async def inspect_tools():
        tools = await build_server().list_tools()
        assert {tool.name for tool in tools} == EXPECTED_TOOLS
        encoded = json.dumps(
            [tool.model_dump(by_alias=True) for tool in tools],
            ensure_ascii=False,
        )
        assert "api_key" not in encoded
        assert "password" not in encoded
        assert all(tool.outputSchema is not None for tool in tools)
        assert "untrusted" in SERVER_INSTRUCTIONS
        assert "API keys" in SERVER_INSTRUCTIONS

    asyncio.run(inspect_tools())


def test_gate3_tools_are_thin_mappings_over_agent_service():
    recording = RecordingService()

    async def exercise():
        server = build_server(lambda: recording)
        await server.call_tool(
            "nyx_inspect_input",
            {"input_path": "C:/media/example.srt", "recursive": False},
        )
        await server.call_tool(
            "nyx_start_translation",
            {
                "job": {"input_path": "C:/media/example.srt", "target_languages": ["ar"]},
                "idempotency_key": "one-spend",
            },
        )
        await server.call_tool("nyx_wait_job", {"job_id": "job-1", "timeout_seconds": 2})

    asyncio.run(exercise())
    assert recording.calls == [
        (
            AgentAction.INSPECT,
            {"input_path": "C:/media/example.srt", "recursive": False},
            None,
        ),
        (
            AgentAction.START,
            {"input_path": "C:/media/example.srt", "target_languages": ["ar"]},
            "one-spend",
        ),
        (
            AgentAction.WAIT,
            {"job_id": "job-1", "timeout_seconds": 2.0},
            None,
        ),
    ]


def test_gate3_official_stdio_client_initializes_discovers_calls_and_reconnects():
    async def one_session() -> tuple[set[str], dict[str, Any]]:
        parameters = StdioServerParameters(
            command=sys.executable,
            args=["-m", "nyx_ai_translator.agent.mcp_server"],
            cwd=Path(__file__).parents[1],
        )
        async with stdio_client(parameters) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                initialized = await session.initialize()
                assert initialized.serverInfo.name == "Nyx AI Translator"
                assert initialized.serverInfo.version == core.VERSION
                tools = await session.list_tools()
                result = await session.call_tool(
                    "nyx_inspect_input",
                    {"input_path": str((Path(__file__).parent / "fixtures" / "gui" / "tiny.en.srt").resolve())},
                )
                assert result.isError is False
                assert result.structuredContent is not None
                return {tool.name for tool in tools.tools}, result.structuredContent

    first_tools, first = asyncio.run(one_session())
    second_tools, second = asyncio.run(one_session())
    assert first_tools == second_tools == EXPECTED_TOOLS
    for payload in (first, second):
        jsonschema.validate(payload, load_agent_schema(AGENT_RESULT_SCHEMA))
        assert payload["status"] == "completed"
        assert payload["result"]["cue_count"] == 3
        assert payload["usage"]["provider_requests"] == 0
