"""A minimal, cancellable tool with no external services or side effects."""

import asyncio

from tools.base import Tool, ToolContext


async def execute(arguments: dict, context: ToolContext) -> dict:
    if context.cancelled.is_set():
        raise asyncio.CancelledError
    return {"text": arguments["text"]}


TOOLS = {
    "demo_echo": Tool(
        name="demo_echo",
        description="Return the supplied text unchanged. A generic demonstration tool.",
        schema={
            "type": "object",
            "properties": {"text": {"type": "string", "maxLength": 4096}},
            "required": ["text"],
            "additionalProperties": False,
        },
        execute=execute,
    )
}
