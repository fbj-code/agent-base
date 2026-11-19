"""The sole source of tool metadata and JSON Schema; no Django or Pi dependencies."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from jsonschema import Draft7Validator


@dataclass(frozen=True)
class ToolContext:
    user_id: str
    session_id: str
    run_id: str
    cancelled: asyncio.Event


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    schema: dict
    execute: Callable[[dict, ToolContext], Awaitable[dict]]


async def demo_echo(arguments: dict, context: ToolContext) -> dict:
    if context.cancelled.is_set():
        raise asyncio.CancelledError
    return {"text": arguments["text"]}


REGISTRY = {
    "demo_echo": Tool(
        name="demo_echo",
        description="Return the supplied text unchanged. A generic demonstration tool.",
        schema={
            "type": "object",
            "properties": {"text": {"type": "string", "maxLength": 4096}},
            "required": ["text"],
            "additionalProperties": False,
        },
        execute=demo_echo,
    )
}

# A deliberately small intersection of JSON Schema Draft 7 / TypeBox / provider schemas.
COMMON = {"type", "description"}
KEYS = {
    "object": COMMON | {"properties", "required", "additionalProperties"},
    "array": COMMON | {"items", "minItems", "maxItems"},
    "string": COMMON | {"minLength", "maxLength"},
    "number": COMMON | {"minimum", "maximum"},
    "integer": COMMON | {"minimum", "maximum"},
    "boolean": COMMON,
}


def check_schema(schema):
    Draft7Validator.check_schema(schema)
    kind = schema.get("type")
    if kind not in KEYS or set(schema) - KEYS[kind]:
        raise ValueError("Unsupported tool schema: use the documented portable subset")
    if kind == "object":
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is not False or set(schema.get("required", [])) != set(props):
            raise ValueError("Objects must be closed and all properties required")
        for child in props.values():
            check_schema(child)
    if kind == "array":
        check_schema(schema["items"])


def manifest():
    definitions = []
    for tool in REGISTRY.values():
        check_schema(tool.schema)
        if tool.schema["type"] != "object":
            raise ValueError("Tool arguments must be an object")
        definitions.append({"name": tool.name, "description": tool.description, "schema": tool.schema})
    return {"version": 1, "tools": definitions}


def validate_arguments(tool, arguments):
    errors = sorted(Draft7Validator(tool.schema).iter_errors(arguments), key=lambda e: str(e.path))
    if errors:
        raise ValueError("; ".join(e.message for e in errors)[:1000])
