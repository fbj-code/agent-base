"""Application run/tool execution policy; independent of Django and .env files."""

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class ServiceConfig:
    run_timeout: float = 180
    tool_timeout: float = 10

    def __post_init__(self):
        for name in ("run_timeout", "tool_timeout"):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"Service {name} must be positive and finite")

    @classmethod
    def from_env(cls, environ):
        return cls(
            run_timeout=float(environ.get("PI_RUN_TIMEOUT", cls.run_timeout)),
            tool_timeout=float(environ.get("PI_TOOL_TIMEOUT", cls.tool_timeout)),
        )
