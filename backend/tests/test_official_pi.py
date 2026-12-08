"""Installed official Pi + a loopback scripted provider; no real model or credentials."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from agent.config import AgentConfig, resolve_model
from agent.manager import SYSTEM_PROMPT
from services.runtime import AgentService
from storage import repository as repo
from tests.live_server import serve
from tools.registry import REGISTRY, ToolContext

pytestmark = pytest.mark.django_db(transaction=True)


class ScriptedProvider:
    def __init__(self, django_app):
        self.django_app = django_app
        self.requests = []
        self.authorizations = []

    async def __call__(self, scope, receive, send):
        if scope["path"] != "/v1/chat/completions":
            return await self.django_app(scope, receive, send)
        raw = b""
        while True:
            message = await receive()
            raw += message.get("body", b"")
            if not message.get("more_body"):
                break
        self.authorizations.append(dict(scope["headers"]).get(b"authorization"))
        payload = json.loads(raw)
        self.requests.append(payload)
        # First agent request calls the real TS bridge -> authenticated Django -> Python tool.
        call_tool = len(self.requests) == 1
        delta = (
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "echo-1",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": '{"path":"hello"}'},
                    }
                ],
            }
            if call_tool
            else {"role": "assistant", "content": "Confirmed hello. The previous exchange used read_file."}
        )
        chunk = {
            "id": "mock",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "local-script",
            "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
        }
        finish = {
            **chunk,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if call_tool else "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
        }
        body = (
            b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in (chunk, finish))
            + b"data: [DONE]\n\n"
        )
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        await send({"type": "http.response.body", "body": body})


@pytest.mark.parametrize("audit_delay", [0, 1.2])
async def test_official_pi_tool_payload_bridge_persistence_and_restore(
    runtime_settings, actor, monkeypatch, audit_delay
):
    from config.asgi import django_application

    original = REGISTRY["read_file"]
    schema = {**original.schema, "properties": {"path": {"type": "string", "enum": ["hello", "world"]}}}
    execute = AsyncMock(wraps=original.execute)
    monkeypatch.setitem(REGISTRY, original.name, replace(original, schema=schema, execute=execute))
    await REGISTRY["write_file"].execute(
        {"path": "hello", "content": "hello"},
        ToolContext(actor.user_id, "setup", "setup", asyncio.Event()),
    )
    svc = AgentService()
    append_events = repo.append_events
    delayed = False

    async def slow_audit(run_id, events):
        nonlocal delayed
        if audit_delay and not delayed and any(name == "pi.turn_start" for name, _ in events):
            delayed = True
            # Delay persistence beyond the callback registration deadline.
            await asyncio.sleep(audit_delay)
            assert svc.active[session["id"]].expected_tools
            execute.assert_awaited_once()
        return await append_events(run_id, events)

    monkeypatch.setattr(repo, "append_events", slow_audit)
    svc.manager.credential_names = []  # No real provider credentials can reach this process.
    await svc.start()
    monkeypatch.setattr("services.runtime._service", svc)
    provider = ScriptedProvider(django_application)
    try:
        async with serve(provider) as url:
            monkeypatch.setenv("OPENAI_API_KEY", "local-test-key")
            provider_name, model_name, models_config = resolve_model(
                {
                    "OPENAI_BASE_URL": url + "/v1/",
                    "OPENAI_MODEL": "local-script",
                    "OPENAI_API_KEY": "local-test-key",
                }
            )
            runtime_settings.AGENT_CONFIG = AgentConfig(
                provider=provider_name,
                model=model_name,
                models_config=models_config,
                credential_names=("OPENAI_API_KEY",),
                internal_url=url,
                command_timeout=5,
                shutdown_timeout=0.3,
            )
            svc.manager.internal_url = url
            svc.manager.provider, svc.manager.model = provider_name, model_name
            svc.manager.models_config = models_config
            svc.manager.credential_names = ["OPENAI_API_KEY"]
            session = await svc.create_session(actor)
            async with httpx.AsyncClient(
                base_url=url, headers={"Authorization": "Bearer alice-token"}
            ) as client:
                run = (
                    await client.post(
                        f"/api/sessions/{session['id']}/messages",
                        json={"message": "Call read_file with hello"},
                    )
                ).json()
                await asyncio.wait_for(svc.active[session["id"]].task, 20)
                status = (await client.get(f"/api/runs/{run['id']}")).json()
                assert status["status"] == "succeeded", status
                assert len(provider.requests) == 2
                assert svc.manager.slots[session["id"]].rpc.event_observer is None
                assert provider.authorizations == [b"Bearer local-test-key"] * 2
                config_file = (
                    runtime_settings.DATA_DIR / "processes" / session["id"] / "pi-config" / "models.json"
                )
                assert json.loads(config_file.read_text()) == models_config
                assert "local-test-key" not in config_file.read_text()
                assert config_file.stat().st_mode & 0o777 == 0o600
                assert provider.requests[0]["model"] == "local-script"
                for payload in provider.requests:
                    assert [t["function"]["name"] for t in payload["tools"]] == sorted(REGISTRY)
                    schema = next(
                        t["function"]["parameters"]
                        for t in payload["tools"]
                        if t["function"]["name"] == "read_file"
                    )
                    assert schema["additionalProperties"] is False
                    assert set(schema["properties"]) == {"path"}
                    assert schema["properties"]["path"]["enum"] == ["hello", "world"]
                    assert SYSTEM_PROMPT in payload["messages"][0]["content"]
                    assert "expert coding assistant" not in payload["messages"][0]["content"]
                tool_message = next(m for m in provider.requests[-1]["messages"] if m["role"] == "tool")
                assert '"hello"' in tool_message["content"]
                record = await repo.session_record(actor, session["id"])
                assert Path(record["pi_session_file"]).is_file()
                entries = [
                    json.loads(line) for line in Path(record["pi_session_file"]).read_text().splitlines()
                ]
                assert any(e.get("message", {}).get("role") == "toolResult" for e in entries)
                # A second turn uses the same official session before compaction.
                run2 = await svc.submit(actor, session["id"], "message", "What did the tool return?")
                await svc.active[session["id"]].task
                assert (await svc.get_run(actor, run2["id"]))["status"] == "succeeded"
                compaction = await svc.submit(actor, session["id"], "compact", "Keep the echo result")
                await svc.active[session["id"]].task
                compact_status = await svc.get_run(actor, compaction["id"])
                assert compact_status["status"] == "succeeded", compact_status
                entries = [
                    json.loads(line) for line in Path(record["pi_session_file"]).read_text().splitlines()
                ]
                assert any(e["type"] == "compaction" for e in entries)
                # Full service restart releases the process and OS worker lock, then reopens --session.
                await svc.close()
                svc = AgentService()
                await svc.start()
                monkeypatch.setattr("services.runtime._service", svc)
                restored = await svc.restore(actor, session["id"])
                assert restored["pi_session_id"] == record["pi_session_id"]
                resumed = await svc.submit(
                    actor, session["id"], "message", "Continue from our earlier exchange"
                )
                await svc.active[session["id"]].task
                assert (await svc.get_run(actor, resumed["id"]))["status"] == "succeeded"
                assert any("read_file" in str(m.get("content")) for m in provider.requests[-1]["messages"])
    finally:
        await svc.close()
