import json
from dataclasses import replace

import pytest

from agent.config import RELAY_PROVIDER, resolve_model


def test_relay_format_and_precedence():
    provider, model, config = resolve_model(
        {
            "OPENAI_BASE_URL": "https://api.openlux.ai/v1/",
            "OPENAI_MODEL": "deepseek-v4.1-flash",
            "OPENAI_API_KEY": "test-only-key",
            "PI_PROVIDER": "anthropic",
            "PI_MODEL": "ignored",
        }
    )
    assert (provider, model) == (RELAY_PROVIDER, "deepseek-v4.1-flash")
    definition = config["providers"][provider]
    assert definition["baseUrl"] == "https://api.openlux.ai/v1"
    assert definition["api"] == "openai-completions"
    assert definition["apiKey"] == "OPENAI_API_KEY"
    assert definition["models"] == [{"id": model}]
    assert "test-only-key" not in json.dumps(config)


def test_direct_provider_unchanged_without_relay():
    assert resolve_model({}) == ("anthropic", "claude-sonnet-4-5", {})
    assert resolve_model({"PI_PROVIDER": "openai", "PI_MODEL": "model", "OPENAI_API_KEY": "test"}) == (
        "openai",
        "model",
        {},
    )


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/model",
        "https://user:password@example.com/v1",
        "https://example.com/v1?key=secret",
        "https://example.com/#fragment",
        "https://example.com:invalid/v1",
        "https://example.com/v1/chat/completions",
    ],
)
def test_invalid_base_url_rejected_without_exposing_it(url):
    with pytest.raises(ValueError) as exc:
        resolve_model({"OPENAI_BASE_URL": url, "OPENAI_MODEL": "test", "OPENAI_API_KEY": "test"})
    assert url not in str(exc.value)


@pytest.mark.parametrize("missing", ["OPENAI_MODEL", "OPENAI_API_KEY", "OPENAI_BASE_URL"])
def test_partial_relay_config_fails_early(missing):
    env = {"OPENAI_BASE_URL": "https://example.com/v1", "OPENAI_MODEL": "test", "OPENAI_API_KEY": "test"}
    env.pop(missing)
    with pytest.raises(ValueError, match=missing):
        resolve_model(env)


def test_relay_requires_key_in_process_allowlist(runtime_settings):
    with pytest.raises(ValueError, match="PI_CREDENTIAL_ENV must include OPENAI_API_KEY"):
        replace(runtime_settings.AGENT_CONFIG, models_config={"providers": {}}, credential_names=())


async def test_switch_to_direct_clears_previous_models_file(service, actor):
    session = await service.create_session(actor)
    manager = service.manager
    manager.models_config = resolve_model(
        {
            "OPENAI_BASE_URL": "https://example.com/v1",
            "OPENAI_MODEL": "test",
            "OPENAI_API_KEY": "test",
        }
    )[2]
    slot = await manager.acquire(session["id"])
    path = slot.directory / "pi-config/models.json"
    assert "openai-relay" in path.read_text()
    await manager.discard(session["id"])
    manager.models_config = {}
    await manager.acquire(session["id"])
    assert json.loads(path.read_text()) == {}


def test_module_defaults_and_environment_overrides():
    from agent.config import AgentConfig
    from services.config import ServiceConfig

    assert AgentConfig.from_env({}) == AgentConfig()
    assert ServiceConfig.from_env({}) == ServiceConfig()
    config = AgentConfig.from_env(
        {
            "PI_MAX_PROCESSES": "2",
            "PI_IDLE_SECONDS": "60",
            "PI_COMMAND_TIMEOUT": "3",
            "PI_SHUTDOWN_TIMEOUT": "2",
            "PI_INTERNAL_BASE_URL": "http://localhost:8123/",
            "PI_CREDENTIAL_ENV": " OPENAI_API_KEY, GEMINI_API_KEY, ",
        }
    )
    assert (config.max_processes, config.idle_seconds, config.command_timeout, config.shutdown_timeout) == (
        2,
        60,
        3,
        2,
    )
    assert config.internal_url == "http://localhost:8123"
    assert config.credential_names == ("OPENAI_API_KEY", "GEMINI_API_KEY")
    assert ServiceConfig.from_env({"PI_RUN_TIMEOUT": "40", "PI_TOOL_TIMEOUT": "4"}) == ServiceConfig(40, 4)


@pytest.mark.parametrize(
    "name,value",
    [
        ("PI_MAX_PROCESSES", "0"),
        ("PI_IDLE_SECONDS", "-1"),
        ("PI_COMMAND_TIMEOUT", "nan"),
        ("PI_SHUTDOWN_TIMEOUT", "inf"),
        ("PI_INTERNAL_BASE_URL", "http://127.0.0.1:8000@remote.example:80"),
    ],
)
def test_invalid_agent_config_fails_at_startup(name, value):
    from agent.config import AgentConfig

    with pytest.raises(ValueError):
        AgentConfig.from_env({name: value})


@pytest.mark.parametrize("name,value", [("PI_RUN_TIMEOUT", "0"), ("PI_TOOL_TIMEOUT", "nan")])
def test_invalid_service_config_fails_at_startup(name, value):
    from services.config import ServiceConfig

    with pytest.raises(ValueError):
        ServiceConfig.from_env({name: value})


def test_module_configs_do_not_load_django_or_environment_files():
    import subprocess
    import sys
    from pathlib import Path

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import os, sys; before=dict(os.environ); "
            "from agent.config import AgentConfig; from services.config import ServiceConfig; "
            "assert not any(n == 'django' or n.startswith('django.') for n in sys.modules); "
            "assert 'dotenv' not in sys.modules; assert dict(os.environ)==before",
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
