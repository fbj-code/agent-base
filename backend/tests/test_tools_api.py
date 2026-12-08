import asyncio

import pytest
from django.test import AsyncClient

from services.errors import RepositoryError, ServiceError
from services.identity import Actor
from storage import repository as repo
from storage.models import ToolCall
from tools.registry import REGISTRY, Tool, check_schema, manifest, validate_arguments


async def active_slot(service, actor):
    s = await service.create_session(actor)
    run = await service.submit(actor, s["id"], "message", "slow")
    for _ in range(200):
        slot = service.manager.slots.get(s["id"])
        if slot and getattr(slot, "ready", False):
            # Announcements normally arrive as official stdout tool_execution_start.
            service.active[s["id"]].expected_tools.update(
                {
                    "c1": ("read_file", {"path": "hello"}),
                    "timeout": ("read_file", {"path": "x"}),
                    "cancel": ("read_file", {"path": "x"}),
                }
            )
            return run, slot
        await asyncio.sleep(0.01)
    pytest.fail("Fixture process did not start")


async def test_tool_identity_validation_allowlist_and_duplicate_calls(service, actor, monkeypatch):
    run, slot = await active_slot(service, actor)
    observed = []

    async def execute(args, context):
        observed.append(context)
        return args

    original = REGISTRY["read_file"]
    monkeypatch.setitem(
        REGISTRY, "read_file", Tool(original.name, original.description, original.schema, execute)
    )
    assert await service.execute_tool(slot.token, "read_file", {"path": "hello"}, "c1") == {
        "ok": True,
        "result": {"path": "hello"},
    }
    assert (observed[0].user_id, observed[0].run_id) == (
        actor.user_id,
        run["id"],
    )
    for name, args, expected in [
        ("bash", {}, "not allowed"),
        ("read_file", {"path": "x", "user_id": "evil"}, "Additional properties"),
        ("read_file", {"path": 42}, "not of type"),
    ]:
        with pytest.raises(ServiceError, match=expected):
            await service.execute_tool(slot.token, name, args, "bad")
    with pytest.raises(RepositoryError, match="already used"):
        await service.execute_tool(slot.token, "read_file", {"path": "hello"}, "c1")
    with pytest.raises(ServiceError, match="not bound"):
        await service.execute_tool(slot.token, "read_file", {"path": "forged"}, "forged-id")
    with pytest.raises(ServiceError, match="credential"):
        await service.execute_tool("alice-token", "read_file", {"path": "hello"}, "c2")
    await service.cancel(actor, run["id"])
    await service.active[run["session_id"]].task
    with pytest.raises(ServiceError, match="credential"):
        await service.execute_tool(slot.token, "read_file", {"path": "hello"}, "late")


async def test_tool_deadline_and_cancellation_reach_python(service, actor, monkeypatch):
    run, slot = await active_slot(service, actor)
    cancelled = asyncio.Event()
    started = asyncio.Event()

    async def execute(_args, _context):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    original = REGISTRY["read_file"]
    monkeypatch.setitem(
        REGISTRY, "read_file", Tool(original.name, original.description, original.schema, execute)
    )
    result = await service.execute_tool(slot.token, "read_file", {"path": "x"}, "timeout")
    assert result["error"]["code"] == "tool_timeout"
    assert cancelled.is_set()
    cancelled.clear()
    task = asyncio.create_task(service.execute_tool(slot.token, "read_file", {"path": "x"}, "cancel"))
    await started.wait()
    while not await ToolCall.objects.filter(call_id="cancel").aexists():
        await asyncio.sleep(0.01)
    active = service.active[run["session_id"]]
    await service.cancel(actor, run["id"])
    await active.task
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()
    assert (await ToolCall.objects.aget(call_id="cancel")).status == "cancelled"


async def test_api_ownership_rejects_identity_and_raw_rpc(service, monkeypatch):
    monkeypatch.setattr("services.runtime._service", service)
    client = AsyncClient()
    assert (await client.get("/api/sessions")).status_code == 401
    auth = {"Authorization": "Bearer alice-token"}
    response = await client.post("/api/sessions", data={}, content_type="application/json", headers=auth)
    sid = response.json()["id"]
    assert response.status_code == 201
    assert (
        await client.get(f"/api/sessions/{sid}", headers={"Authorization": "Bearer bob-token"})
    ).status_code == 404
    response = await client.post(
        f"/api/sessions/{sid}/messages",
        data={"message": "hello", "user_id": "evil"},
        content_type="application/json",
        headers=auth,
    )
    assert response.status_code == 422
    assert (
        await client.post("/api/rpc", data={"type": "bash"}, content_type="application/json", headers=auth)
    ).status_code == 404
    assert (
        await client.post("/internal/tools/execute", data={}, content_type="application/json", headers=auth)
    ).status_code == 401
    run = (
        await client.post(
            f"/api/sessions/{sid}/messages",
            data={"message": "hello"},
            content_type="application/json",
            headers=auth,
        )
    ).json()
    await service.active[sid].task
    response = await client.get(f"/api/runs/{run['id']}/events", headers={**auth, "Last-Event-ID": "bad"})
    assert response.status_code == 422
    response = await client.get(f"/api/runs/{run['id']}/events", headers=auth)
    chunks = [part async for part in response.streaming_content]
    assert b"run.finished" in b"".join(chunks)
    assert (await repo.get_run(Actor("alice"), run["id"]))["status"] == "succeeded"


async def test_all_session_and_run_endpoints_are_user_isolated(service, actor, monkeypatch):
    monkeypatch.setattr("services.runtime._service", service)
    alice = await service.create_session(actor)
    bob = await service.create_session(Actor("bob"))
    run = await service.submit(actor, alice["id"], "message", "hello")
    await service.active[alice["id"]].task
    client = AsyncClient()
    auth = {"Authorization": "Bearer bob-token"}
    listed = (await client.get("/api/sessions", headers=auth)).json()["sessions"]
    assert [session["id"] for session in listed] == [bob["id"]]
    session_path, run_path = f"/api/sessions/{alice['id']}", f"/api/runs/{run['id']}"
    for path in (session_path, run_path, run_path + "/events", run_path + "/content"):
        assert (await client.get(path, headers=auth)).status_code == 404
    for path, data in (
        (session_path + "/messages", {"message": "hello"}),
        (session_path + "/compact", {}),
        (session_path + "/restore", {}),
        (run_path + "/cancel", {}),
    ):
        assert (
            await client.post(path, data=data, content_type="application/json", headers=auth)
        ).status_code == 404
    assert (
        await client.patch(
            session_path, data={"auto_compaction": False}, content_type="application/json", headers=auth
        )
    ).status_code == 404


def test_portable_schema_rejects_unsupported_features():
    assert {tool["name"] for tool in manifest()["tools"]} == {"read_file", "list_files", "write_file"}
    for schema in [
        {"$ref": "#/x"},
        {"type": "object", "properties": {}, "additionalProperties": True},
        {"type": "string", "format": "email"},
    ]:
        with pytest.raises(ValueError):
            check_schema(schema)


@pytest.mark.parametrize(
    "kind,values,invalid",
    [
        ("string", ["ready", "paused"], "other"),
        ("integer", [1, 2], 3),
        ("number", [1.5, 2.5], 3.5),
        ("boolean", [True], False),
    ],
)
def test_enum_validates_arguments_and_manifest(kind, values, invalid, monkeypatch):
    schema = {
        "type": "object",
        "properties": {"status": {"type": kind, "enum": values}},
        "required": ["status"],
        "additionalProperties": False,
    }
    check_schema(schema)
    tool = Tool("enum_example", "Enum test", schema, REGISTRY["read_file"].execute)
    monkeypatch.setitem(REGISTRY, tool.name, tool)
    exported = next(t for t in manifest()["tools"] if t["name"] == tool.name)
    assert exported["schema"]["properties"]["status"]["enum"] == values
    validate_arguments(tool, {"status": values[0]})
    with pytest.raises(ValueError, match="is not one of"):
        validate_arguments(tool, {"status": invalid})


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "string", "enum": [1]},
        {"type": "integer", "enum": [True]},
        {"type": "string", "minLength": 2, "enum": ["x"]},
        {"type": "string", "enum": []},
    ],
)
def test_enum_rejects_inconsistent_definitions(schema):
    with pytest.raises(ValueError):
        check_schema(schema)
