"""Optional rich tool output; independent of the Agent, Django, and transport."""

from dataclasses import dataclass


@dataclass(frozen=True)
class PresentationBlock:
    type: str
    data: dict


@dataclass(frozen=True)
class ToolResult:
    result: dict
    blocks: tuple[PresentationBlock, ...] = ()


class ToolError(Exception):
    """An expected, safe-to-display tool failure. Never include credentials."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message
