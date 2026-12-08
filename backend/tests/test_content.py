import asyncio
import json
import uuid

import pytest
from django.db import IntegrityError
from django.test import AsyncClient

from protocol.blocks import BLOCK_TYPES, BlockType
from protocol.events import EventName, application_event
from services.content import content_snapshot, prepare_tool_result
from services.pi_events import TextProjection
from storage import repository as repo
from storage.models import RunEvent, ToolCall
from tests.test_tools_api import active_slot
from tools.registry import REGISTRY, Tool
from tools.results import PresentationBlock, ToolError, ToolResult


def test_text_projection_orders_blocks_and_recovers_final_only_text():
    projection = TextProjection()
    events = []

    def emit(event):
        for name, data in projection.events(event):
            events.append({"name": name, "data": data})

    emit({"type": "message_start"})
    emit({"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": "private"}})
    emit(
        {
            "type": "message_update",
            "assistantMessageEvent": {"type": "text_delta", "delta": "第一段", "contentIndex": 0},
        }
    )
    text_id = events[0]["data"]["id"]
    events.append({"name": "content.block", "data": {"id": "table-1", "type": "table", "rows": [[1]]}})
    emit(
        {
            "type": "message_end",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "第一段完整文字"}]},
        }
    )
    emit({"type": "message_start"})
    emit(
        {
            "type": "message_end",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "第二段"}]},
        }
    )
    content = content_snapshot(events)
    assert [b["type"] for b in content] == ["text", "table", "text"]
    assert content[0] == {"id": text_id, "type": "text", "text": "第一段完整文字"}
    assert content[-1]["text"] == "第二段"
    assert content[-1]["id"] != text_id
    assert "private" not in json.dumps(content)


def test_registered_types_extend_without_runtime_changes(monkeypatch):
    monkeypatch.setitem(
        BLOCK_TYPES,
        "table",
        BlockType({"type": "object", "properties": {"rows": {"type": "array"}}, "required": ["rows"]}),
    )
    reply, blocks = prepare_tool_result(
        ToolResult({"count": 1}, (PresentationBlock("table", {"rows": [[1]]}),))
    )
    assert blocks[0]["type"] == "table"
    assert reply["result"]["count"] == 1
    assert prepare_tool_result({"available": 5}) == ({"ok": True, "result": {"available": 5}}, [])


async def test_expected_tool_failure_publishes_no_content(service, actor, monkeypatch):
    run, slot = await active_slot(service, actor)
    original = REGISTRY["read_file"]

    async def fail(_args, _context):
        raise ToolError("example_unavailable", "Example temporarily unavailable")

    monkeypatch.setitem(
        REGISTRY, original.name, Tool(original.name, original.description, original.schema, fail)
    )
    result = await service.execute_tool(slot.token, original.name, {"path": "hello"}, "c1")
    assert result["error"]["code"] == "example_unavailable"
    progress = await RunEvent.objects.aget(run_id=run["id"], name="tool.finished")
    assert progress.data == {
        "call_id": "c1",
        "tool_name": original.name,
        "status": "failed",
        "error": {"code": "example_unavailable", "message": "Example temporarily unavailable"},
    }
    assert not await RunEvent.objects.filter(
        run_id=run["id"], name="content.block", data__type="table"
    ).aexists()
    await service.cancel(actor, run["id"])
    await service.active[run["session_id"]].task


async def test_content_and_tool_result_commit_roll_back_as_a_unit(service, actor):
    session = await service.create_session(actor)
    run = await repo.create_run(session["id"], "message")
    pk = await repo.claim_tool_call(
        run["id"],
        "atomic",
        "read_file",
        events=[application_event(EventName.TOOL_STARTED, call_id="atomic", tool_name="read_file")],
    )
    events = [
        application_event(EventName.CONTENT_BLOCK, id="block", type="text", text="工具完成"),
        application_event(
            EventName.TOOL_FINISHED,
            call_id="atomic",
            tool_name="read_file",
            status="succeeded",
            error=None,
        ),
    ]
    # Fail after the call status and first event have been written.
    events.append((None, {}))
    with pytest.raises(IntegrityError):
        await repo.finish_tool_call(
            pk,
            "succeeded",
            {"ok": True},
            events=events,
        )
    assert not await RunEvent.objects.filter(run_id=run["id"], name="content.block").aexists()
    assert (await ToolCall.objects.aget(pk=pk)).status == "running"
    assert not await RunEvent.objects.filter(run_id=run["id"], name="tool.finished").aexists()


async def test_cancelled_rich_tool_does_not_publish_content(service, actor, monkeypatch):
    run, slot = await active_slot(service, actor)
    active = service.active[run["session_id"]]
    original = REGISTRY["read_file"]
    arguments = {"path": "hello"}
    active.expected_tools["cancel-block"] = (original.name, arguments)
    started = asyncio.Event()

    async def slow(_arguments, _context):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setitem(
        REGISTRY, original.name, Tool(original.name, original.description, original.schema, slow)
    )
    task = asyncio.create_task(service.execute_tool(slot.token, original.name, arguments, "cancel-block"))
    await started.wait()
    await service.cancel(actor, run["id"])
    await active.task
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (await ToolCall.objects.aget(call_id="cancel-block")).status == "cancelled"
    assert not await RunEvent.objects.filter(
        run_id=run["id"], name="content.block", data__type="table"
    ).aexists()


async def test_content_snapshot_survives_restart_and_partial_text(service, actor):
    session = await service.create_session(actor)
    run = await service.submit(actor, session["id"], "message", "hello")
    await service.active[session["id"]].task
    content = await service.get_content(actor, run["id"])
    assert content["content"][0]["text"] == "hello\u2028world\u2029!"
    await service.close()
    # Read-only projection is database-backed, independent of active processes.
    assert await service.get_content(actor, run["id"]) == content
    partial = await repo.create_run(session["id"], "message")
    await repo.append_event(
        partial["id"], "content.delta", {"id": str(uuid.uuid4()), "type": "text", "delta": "未完成"}
    )
    assert (await service.get_content(actor, partial["id"]))["content"][0]["text"] == "未完成"


async def test_rich_tool_content_is_persistent_user_isolated_and_separate_from_model(
    service, actor, monkeypatch
):
    run, slot = await active_slot(service, actor)
    original = REGISTRY["read_file"]

    async def rich(_arguments, _context):
        return ToolResult({"count": 1}, (PresentationBlock("text", {"text": "Visible example"}),))

    monkeypatch.setitem(
        REGISTRY, original.name, Tool(original.name, original.description, original.schema, rich)
    )
    result = await service.execute_tool(slot.token, original.name, {"path": "hello"}, "c1")
    assert result["result"]["count"] == 1
    assert "Visible example" not in json.dumps(result)
    content = await service.get_content(actor, run["id"])
    assert content["schema_version"] == 1
    assert content["content"] == [
        {"id": result["result"]["presentations"][0]["id"], "type": "text", "text": "Visible example"}
    ]
    call = await ToolCall.objects.aget(run_id=run["id"], call_id="c1")
    assert call.status == "succeeded" and call.result == result
    monkeypatch.setattr("services.runtime._service", service)
    client = AsyncClient()
    path = f"/api/runs/{run['id']}/content"
    assert (await client.get(path)).status_code == 401
    assert (await client.get(path, headers={"Authorization": "Bearer bob-token"})).status_code == 404
    assert (await client.get(path, headers={"Authorization": "Bearer alice-token"})).json() == content
    active = service.active[run["session_id"]]
    await service.cancel(actor, run["id"])
    await active.task
    assert await service.get_content(actor, run["id"]) == content
    assert "Visible example" in "".join([chunk async for chunk in service.stream(actor, run["id"])])
