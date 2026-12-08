"""Validated application events; this module knows nothing about Pi or storage."""

import json
from enum import StrEnum
from typing import NamedTuple

from jsonschema import Draft7Validator

from protocol.blocks import validate_block


class EventName(StrEnum):
    RUN_CREATED = "run.created"
    RUN_ACCEPTED = "run.accepted"
    RUN_FINISHED = "run.finished"
    RUN_TIMING = "run.timing"
    CONTENT_DELTA = "content.delta"
    CONTENT_BLOCK = "content.block"
    TOOL_STARTED = "tool.started"
    TOOL_FINISHED = "tool.finished"
    COMPACTION_STARTED = "compaction.started"
    COMPACTION_FINISHED = "compaction.finished"


STRING = {"type": "string", "minLength": 1}
ERROR = {
    "type": ["object", "null"],
    "properties": {"code": STRING, "message": {"type": "string"}},
    "required": ["code", "message"],
    "additionalProperties": False,
}
TERMINAL_STATUSES = ["succeeded", "failed", "cancelled", "timed_out", "interrupted"]


def _object(properties, required=None):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties) if required is None else required,
        "additionalProperties": False,
    }


EVENT_SCHEMAS = {
    EventName.RUN_CREATED: _object(
        {"kind": {"enum": ["message", "compact"]}, "content_schema_version": {"const": 1}}
    ),
    EventName.RUN_ACCEPTED: _object({}),
    EventName.RUN_FINISHED: _object({"status": {"enum": TERMINAL_STATUSES}, "error": ERROR}),
    EventName.RUN_TIMING: _object(
        {
            "stage": STRING,
            "duration_ms": {"type": "number", "minimum": 0},
            "status": {"enum": TERMINAL_STATUSES},
            "round": {"type": "integer", "minimum": 1},
            "tool_name": STRING,
            "call_id": STRING,
        },
        required=["stage", "duration_ms", "status"],
    ),
    EventName.CONTENT_DELTA: _object({"id": STRING, "type": {"const": "text"}, "delta": {"type": "string"}}),
    # The block registry validates this payload, including extensions added later.
    EventName.CONTENT_BLOCK: {"type": "object", "required": ["id", "type"]},
    EventName.TOOL_STARTED: _object({"call_id": STRING, "tool_name": STRING}),
    EventName.TOOL_FINISHED: _object(
        {
            "call_id": STRING,
            "tool_name": STRING,
            "status": {"enum": ["succeeded", "failed", "cancelled", "interrupted"]},
            "error": ERROR,
        }
    ),
    EventName.COMPACTION_STARTED: _object({"reason": {"type": ["string", "null"]}}),
    EventName.COMPACTION_FINISHED: _object(
        {
            "status": {"enum": ["succeeded", "failed", "cancelled"]},
            "will_retry": {"type": "boolean"},
            "error": ERROR,
        }
    ),
}
PUBLIC_EVENTS = frozenset(name.value for name in EVENT_SCHEMAS)
CONTENT_EVENTS = frozenset({EventName.CONTENT_DELTA.value, EventName.CONTENT_BLOCK.value})
_VALIDATORS = {name: Draft7Validator(schema) for name, schema in EVENT_SCHEMAS.items()}


class ApplicationEvent(NamedTuple):
    name: str
    data: dict


def application_event(name: EventName | str, **data) -> ApplicationEvent:
    """Build and validate a public event before handing it to persistence."""
    name = EventName(name)
    _VALIDATORS[name].validate(data)
    if name == EventName.CONTENT_BLOCK:
        validate_block(data)
    json.dumps(data, ensure_ascii=False, allow_nan=False)
    return ApplicationEvent(name.value, data)
