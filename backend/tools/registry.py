"""The sole source of tool metadata and JSON Schema; no Django or Pi dependencies."""

import json
from importlib import import_module

from jsonschema import Draft7Validator

from tools.base import Tool, ToolContext, merge_registries

# Existing tool integrations can keep importing these names from registry.
__all__ = [
    "Tool",
    "ToolContext",
    "merge_registries",
    "REGISTRY",
    "manifest",
    "check_schema",
    "validate_arguments",
]


# Explicit, code-owned extension points. No directory scanning or user-supplied imports.
TOOL_MODULES = ("tools.examples",)


def load_tools(modules=TOOL_MODULES):
    registries = [import_module(module).TOOLS for module in modules]
    merged = merge_registries(*registries)
    for name, tool in merged.items():
        if name != tool.name:
            raise ValueError(f"Registry key does not match tool name: {name}")
    return merged


REGISTRY = load_tools()

# A deliberately small intersection of JSON Schema Draft 7 / TypeBox / provider schemas.
COMMON = {"type", "description"}
KEYS = {
    "object": COMMON | {"properties", "required", "additionalProperties"},
    "array": COMMON | {"items", "minItems", "maxItems"},
    "string": COMMON | {"minLength", "maxLength", "enum"},
    "number": COMMON | {"minimum", "maximum", "enum"},
    "integer": COMMON | {"minimum", "maximum", "enum"},
    "boolean": COMMON | {"enum"},
}


def check_schema(schema):
    Draft7Validator.check_schema(schema)
    kind = schema.get("type")
    if kind not in KEYS or set(schema) - KEYS[kind]:
        raise ValueError("Unsupported tool schema: use the documented portable subset")
    if "enum" in schema:
        validator = Draft7Validator(schema)
        if not schema["enum"] or any(not validator.is_valid(value) for value in schema["enum"]):
            raise ValueError("Enum values must be nonempty and satisfy the declared type and constraints")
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
    json.dumps(arguments, allow_nan=False)
    errors = sorted(Draft7Validator(tool.schema).iter_errors(arguments), key=lambda e: str(e.path))
    if errors:
        raise ValueError("; ".join(e.message for e in errors)[:1000])
