import sys
from pathlib import Path

import pytest
import pytest_asyncio
from asgiref.sync import sync_to_async
from django.db import connections

from agent.config import AgentConfig
from agent.manager import SYSTEM_PROMPT
from agent.rpc import RpcClient
from services.config import ServiceConfig
from services.identity import Actor
from services.runtime import AgentService


@pytest_asyncio.fixture(autouse=True)
async def close_async_database_connections():
    yield
    # Repository calls run on asgiref's thread. Close its connections there too,
    # so PostgreSQL can drop the isolated database after the test session.
    await sync_to_async(connections.close_all, thread_sensitive=True)()


@pytest.fixture
def actor():
    return Actor("alice")


@pytest.fixture
def runtime_settings(settings, tmp_path):
    settings.DATA_DIR = tmp_path / "data"
    settings.PI_SESSION_DIR = tmp_path / "sessions"
    settings.DATA_DIR.mkdir()
    settings.AGENT_CONFIG = AgentConfig(
        max_processes=2, command_timeout=5, shutdown_timeout=0.3, idle_seconds=60
    )
    settings.SERVICE_CONFIG = ServiceConfig(run_timeout=5, tool_timeout=0.1)
    settings.API_TOKENS = {
        "alice-token": {"user_id": "alice"},
        "bob-token": {"user_id": "bob"},
    }
    return settings


@pytest_asyncio.fixture
async def service(runtime_settings, monkeypatch, transactional_db):
    original = RpcClient.spawn.__func__

    async def spawn(cls, argv, *, cwd, env, timeout=15):
        directory = argv[argv.index("--session-dir") + 1]
        command = [sys.executable, str(Path(__file__).parent / "fake_pi.py"), directory]
        if "--session" in argv:
            command.append(argv[argv.index("--session") + 1])
        env["FAKE_SYSTEM_PROMPT"] = SYSTEM_PROMPT
        return await original(cls, command, cwd=cwd, env=env, timeout=timeout)

    monkeypatch.setattr(RpcClient, "spawn", classmethod(spawn))
    svc = AgentService()
    await svc.start(check_version=False)
    yield svc
    await svc.close()
