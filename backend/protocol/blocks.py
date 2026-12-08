"""Extensible content block contracts, independent of Pi, Django and tools."""

import json
from dataclasses import dataclass

from jsonschema import Draft7Validator


@dataclass(frozen=True)
class BlockType:
    schema: dict


# Register additional types here in code; never accept schemas from client input.
BLOCK_TYPES = {
    "text": BlockType(
        {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        }
    ),
}


def validate_payload(block_type, data):
    Draft7Validator(BLOCK_TYPES[block_type].schema).validate(data)
    json.dumps(data, ensure_ascii=False, allow_nan=False)


def validate_block(block):
    """Validate a registered inline block and its reserved public envelope."""
    payload = BLOCK_TYPES[block["type"]].schema
    schema = {
        **payload,
        "properties": {
            **payload.get("properties", {}),
            "id": {"type": "string", "minLength": 1},
            "type": {"const": block["type"]},
        },
        "required": [*payload.get("required", []), "id", "type"],
    }
    Draft7Validator(schema).validate(block)
    json.dumps(block, ensure_ascii=False, allow_nan=False)
