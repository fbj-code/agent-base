"""Pi defaults, model resolution and validation; no Django or .env loading."""

import math
from dataclasses import dataclass, field
from urllib.parse import urlsplit

RELAY_PROVIDER = "openai-relay"


def resolve_model(environ):
    base_url = environ.get("OPENAI_BASE_URL", "").strip().rstrip("/")
    model = environ.get("OPENAI_MODEL", "").strip()
    if not base_url:
        if model:
            raise ValueError("OPENAI_MODEL requires OPENAI_BASE_URL")
        return (
            environ.get("PI_PROVIDER", AgentConfig.provider),
            environ.get("PI_MODEL", AgentConfig.model),
            {},
        )
    try:
        parsed = urlsplit(base_url)
        valid = (
            parsed.scheme in {"http", "https"}
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
        )
        parsed.port  # Validate malformed port numbers too.
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("OPENAI_BASE_URL must be an HTTP(S) base URL without credentials, query or fragment")
    if base_url.endswith(("/chat/completions", "/responses")):
        raise ValueError("OPENAI_BASE_URL must be the API base URL, usually ending in /v1")
    if not model:
        raise ValueError("OPENAI_BASE_URL requires OPENAI_MODEL")
    if not environ.get("OPENAI_API_KEY", "").strip():
        raise ValueError("OPENAI_BASE_URL requires OPENAI_API_KEY")
    return (
        RELAY_PROVIDER,
        model,
        {
            "providers": {
                RELAY_PROVIDER: {
                    "baseUrl": base_url,
                    "api": "openai-completions",
                    # Official Pi resolves this environment variable at request time.
                    "apiKey": "OPENAI_API_KEY",
                    "models": [{"id": model}],
                }
            }
        },
    )


@dataclass(frozen=True)
class AgentConfig:
    """Pi defaults and validation. No Django dependency or environment-file loading."""

    provider: str = "anthropic"
    model: str = "claude-sonnet-4-5"
    models_config: dict = field(default_factory=dict)
    max_processes: int = 4
    idle_seconds: float = 300
    command_timeout: float = 15
    shutdown_timeout: float = 5
    internal_url: str = "http://127.0.0.1:8000"
    credential_names: tuple[str, ...] = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY")

    def __post_init__(self):
        if self.max_processes < 1:
            raise ValueError("PI_MAX_PROCESSES must be positive")
        for name in ("idle_seconds", "command_timeout", "shutdown_timeout"):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"Agent {name} must be positive and finite")
        try:
            url = urlsplit(self.internal_url)
            valid = (
                url.scheme == "http"
                and url.hostname in {"127.0.0.1", "localhost"}
                and url.port is not None
                and not url.username
                and not url.password
                and not url.query
                and not url.fragment
                and url.path in {"", "/"}
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("PI_INTERNAL_BASE_URL must be this worker's loopback HTTP address with a port")
        if self.models_config and "OPENAI_API_KEY" not in self.credential_names:
            raise ValueError("PI_CREDENTIAL_ENV must include OPENAI_API_KEY for the OpenAI relay")

    @classmethod
    def from_env(cls, environ):
        defaults = cls()
        provider, model, models_config = resolve_model(environ)
        return cls(
            provider=provider,
            model=model,
            models_config=models_config,
            max_processes=int(environ.get("PI_MAX_PROCESSES", defaults.max_processes)),
            idle_seconds=float(environ.get("PI_IDLE_SECONDS", defaults.idle_seconds)),
            command_timeout=float(environ.get("PI_COMMAND_TIMEOUT", defaults.command_timeout)),
            shutdown_timeout=float(environ.get("PI_SHUTDOWN_TIMEOUT", defaults.shutdown_timeout)),
            internal_url=environ.get("PI_INTERNAL_BASE_URL", defaults.internal_url).rstrip("/"),
            credential_names=tuple(
                name.strip()
                for name in environ.get("PI_CREDENTIAL_ENV", ",".join(defaults.credential_names)).split(",")
                if name.strip()
            ),
        )
