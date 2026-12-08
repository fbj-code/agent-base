"""Domain-independent tool contracts, safe to import without loading the registry."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from tools.results import ToolResult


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
    execute: Callable[[dict, ToolContext], Awaitable[dict | ToolResult]]


def merge_registries(*registries):
    merged = {}
    for registry in registries:
        duplicates = merged.keys() & registry.keys()
        if duplicates:
            raise ValueError(f"Duplicate tool names: {', '.join(sorted(duplicates))}")
        merged.update(registry)
    return merged
