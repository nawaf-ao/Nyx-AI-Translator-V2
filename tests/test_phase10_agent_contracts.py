import json
from pathlib import Path

import jsonschema
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent import (
    AGENT_EVENT_SCHEMA,
    AGENT_REQUEST_SCHEMA,
    AGENT_RESULT_SCHEMA,
    AgentEnvelope,
    AgentError,
    AgentErrorCode,
    AgentEvent,
    AgentExitCode,
    AgentRequest,
    AgentStatus,
    load_agent_schema,
)


FIXTURES = Path(__file__).parent / "fixtures" / "agent"


@pytest.mark.parametrize(
    ("schema_name", "fixture_name"),
    [
        (AGENT_REQUEST_SCHEMA, "request.inspect.json"),
        (AGENT_RESULT_SCHEMA, "result.completed.json"),
        (AGENT_RESULT_SCHEMA, "result.blocked.json"),
        (AGENT_EVENT_SCHEMA, "event.progress.json"),
    ],
)
def test_gate0_schemas_validate_golden_fixtures(schema_name, fixture_name):
    schema = load_agent_schema(schema_name)
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.Draft202012Validator(schema).validate(
        json.loads((FIXTURES / fixture_name).read_text(encoding="utf-8"))
    )


def test_gate0_request_contract_is_strict_and_versioned():
    request = AgentRequest.from_mapping(
        json.loads((FIXTURES / "request.inspect.json").read_text(encoding="utf-8"))
    )
    assert request.action.value == "inspect"
    assert request.schema_version == 1
    with pytest.raises(ValueError, match="unknown agent request"):
        AgentRequest.from_mapping({**request.as_dict(), "api_key": "forbidden"})
    with pytest.raises(ValueError, match="unsupported agent request schema"):
        AgentRequest.from_mapping({**request.as_dict(), "schema_version": 2})


def test_gate0_result_contract_round_trips_unicode_and_rejects_bad_state():
    envelope = AgentEnvelope(
        nyx_version=core.VERSION,
        request_id="unicode-result",
        status=AgentStatus.COMPLETED,
        result={"message": "مرحبا", "cue_count": 10},
    )
    encoded = envelope.json_text()
    encoded.encode("ascii")
    assert json.loads(encoded)["result"]["message"] == "مرحبا"
    restored = AgentEnvelope.from_mapping(json.loads(encoded))
    assert restored == envelope
    with pytest.raises(ValueError, match="requires an error"):
        AgentEnvelope(
            nyx_version=core.VERSION,
            request_id="bad",
            status=AgentStatus.FAILED,
        )


def test_gate0_structured_recovery_action_round_trips():
    error = AgentError(
        code=AgentErrorCode.NEEDS_OCR,
        message="Image subtitle requires OCR.",
        recoverable=True,
        required_action={"enable_ocr": True, "confirm_ocr_language": True},
    )
    envelope = AgentEnvelope(
        nyx_version=core.VERSION,
        request_id="ocr-needed",
        status=AgentStatus.BLOCKED,
        error=error,
    )
    restored = AgentEnvelope.from_mapping(envelope.as_dict())
    assert restored.error == error
    assert restored.error and restored.error.code is AgentErrorCode.NEEDS_OCR


def test_gate0_event_contract_is_strict_jsonl():
    payload = json.loads((FIXTURES / "event.progress.json").read_text(encoding="utf-8"))
    event = AgentEvent.from_mapping(payload)
    assert json.loads(event.json_line()) == payload
    with pytest.raises(ValueError, match="unknown agent event"):
        AgentEvent.from_mapping({**payload, "secret_dump": True})


def test_gate0_exit_codes_are_stable_and_distinct():
    assert AgentExitCode.SUCCESS == 0
    assert AgentExitCode.REQUEST_OR_INPUT == 2
    assert AgentExitCode.READINESS == 3
    assert AgentExitCode.TRANSIENT_PROVIDER == 4
    assert AgentExitCode.TRANSLATION_OR_QA == 5
    assert AgentExitCode.CANCELLED == 6
    assert AgentExitCode.INTERNAL == 70
    assert len(set(AgentExitCode)) == 7
