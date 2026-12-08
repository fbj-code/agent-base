"""Contract boundaries and validation, independent of HTTP or a live model."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import ValidationError

from protocol.blocks import BLOCK_TYPES, BlockType
from protocol.events import EventName, application_event
from services.content import prepare_tool_result
from tools.results import PresentationBlock, ToolResult


@pytest.mark.parametrize(
    "name,data",
    [
        (
            EventName.TOOL_STARTED,
            {"call_id": "c1", "tool_name": "demo_echo", "args": {"secret": "hidden"}},
        ),
        (
            EventName.TOOL_FINISHED,
            {
                "call_id": "c1",
                "tool_name": "demo_echo",
                "status": "succeeded",
                "error": None,
                "result": {"private": True},
            },
        ),
        (
            EventName.TOOL_FINISHED,
            {"call_id": "c1", "tool_name": "demo_echo", "status": "running", "error": None},
        ),
        (EventName.CONTENT_DELTA, {"id": "t1", "type": "table", "delta": "wrong type"}),
        (
            EventName.COMPACTION_FINISHED,
            {
                "status": "failed",
                "will_retry": False,
                "error": {"code": "error", "message": "safe", "stack": "internal"},
            },
        ),
    ],
)
def test_public_contract_rejects_internal_payloads_and_invalid_states(name, data):
    with pytest.raises(ValidationError):
        application_event(name, **data)


def test_internal_names_and_nonfinite_timings_cannot_be_public_events():
    with pytest.raises(ValueError):
        application_event("pi.message_update", delta="raw")
    with pytest.raises(ValueError):
        application_event(EventName.RUN_TIMING, stage="tool", duration_ms=float("nan"), status="succeeded")


def test_new_block_types_use_the_same_public_event_validation(monkeypatch):
    monkeypatch.setitem(
        BLOCK_TYPES,
        "table",
        BlockType(
            {
                "type": "object",
                "properties": {"rows": {"type": "array"}},
                "required": ["rows"],
                "additionalProperties": False,
            }
        ),
    )
    _, blocks = prepare_tool_result(ToolResult({}, (PresentationBlock("table", {"rows": [[1]]}),)))
    event = application_event(EventName.CONTENT_BLOCK, **blocks[0])
    assert event.data["rows"] == [[1]]
    with pytest.raises(ValidationError):
        application_event(EventName.CONTENT_BLOCK, id="table-1", type="table", rows="bad")


def test_protocol_imports_do_not_load_framework_runtime_or_tools(tmp_path):
    backend = Path(__file__).resolve().parents[1]
    script = """
import os, sys
before = dict(os.environ)
import protocol.events, protocol.blocks
for forbidden in ('django', 'agent', 'services', 'storage', 'tools', 'dotenv'):
    assert not any(name == forbidden or name.startswith(forbidden + '.') for name in sys.modules), forbidden
assert dict(os.environ) == before
"""
    subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(backend)},
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
