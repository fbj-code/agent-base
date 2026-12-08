import asyncio
import contextlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.events import project
from protocol.events import PUBLIC_EVENTS
from services.pi_events import PiEventAdapter
from services.runtime import ActiveRun, AgentService
from services.timings import RunTimings
from storage import repository as repo
from storage.models import RunEvent


def test_thinking_delta_is_not_projected():
    assert (
        project(
            {
                "type": "message_update",
                "assistantMessageEvent": {
                    "type": "thinking_delta",
                    "delta": "private reasoning",
                },
            }
        )
        is None
    )


@pytest.mark.parametrize(
    "kind", ["text_delta", "toolcall_delta", "thinking_delta", "toolcall_start", "text_end"]
)
def test_stream_fragments_are_not_duplicated_in_audit(kind):
    assert (
        project(
            {
                "type": "message_update",
                "assistantMessageEvent": {"type": kind, "delta": "visible answer", "contentIndex": 0},
            }
        )
        is None
    )


async def test_emit_skips_thinking_and_preserves_text(monkeypatch):
    append_events = AsyncMock()
    monkeypatch.setattr(repo, "append_events", append_events)
    active = SimpleNamespace(
        id="test-run", kind="message", timings=RunTimings("test-run", "s", 0), presentation=PiEventAdapter()
    )
    await AgentService._emit(
        None,
        active,
        {
            "type": "message_update",
            "assistantMessageEvent": {"type": "thinking_delta", "delta": "private reasoning"},
        },
    )
    append_events.assert_not_awaited()
    await AgentService._emit(
        None,
        active,
        {
            "type": "message_update",
            "assistantMessageEvent": {"type": "text_delta", "delta": "visible answer", "contentIndex": 0},
        },
    )
    append_events.assert_awaited_once()
    run_id, events = append_events.await_args.args
    assert run_id == "test-run"
    assert len(events) == 1
    assert events[0].name == "content.delta"
    assert events[0].data["delta"] == "visible answer"


def test_text_coalescing_preserves_contents_boundaries_and_flush(monkeypatch):
    now = 0
    monkeypatch.setattr("services.pi_events.time.monotonic", lambda: now)
    adapter = PiEventAdapter(flush_interval=0.05)

    def delta(text, index=0):
        return adapter.events(
            {
                "type": "message_update",
                "assistantMessageEvent": {"type": "text_delta", "delta": text, "contentIndex": index},
            }
        )

    assert delta("你") == []
    now = 0.02
    assert delta("好") == []
    now = 0.06
    assert delta("！")[0].data["delta"] == "你好！"
    assert delta("第二段") == []
    assert delta("另一块", 1)[0].data["delta"] == "第二段"
    events = adapter.events({"type": "message_end", "message": {"role": "assistant", "content": []}})
    assert [e.name for e in events] == ["content.delta", "content.block", "content.block"]
    assert events[0].data["delta"] == "另一块"
    assert [e.data["text"] for e in events[1:]] == ["你好！第二段", "另一块"]
    assert delta("未结束") == []
    assert adapter.flush()[0].data["delta"] == "未结束"
    assert adapter.flush() == []


async def test_audit_filter_does_not_suppress_application_projection(monkeypatch):
    append = AsyncMock()
    monkeypatch.setattr(repo, "append_events", append)
    monkeypatch.setattr("services.runtime.project", lambda event: None)
    active = SimpleNamespace(
        id="r", kind="message", timings=RunTimings("r", "s", 0), presentation=PiEventAdapter()
    )
    await AgentService._emit(
        None,
        active,
        {
            "type": "message_update",
            "assistantMessageEvent": {"type": "text_delta", "delta": "仍然展示"},
        },
    )
    events = append.await_args.args[1]
    assert len(events) == 1 and events[0].name == "content.delta"
    assert events[0].data["delta"] == "仍然展示"


async def test_buffered_text_flushes_on_idle_and_cancellation(monkeypatch):
    service = AgentService.__new__(AgentService)
    service.config = SimpleNamespace(run_timeout=5)
    active = ActiveRun("r", "s", None, "message", timings=RunTimings("r", "s", 0))
    queue = asyncio.Queue()
    rpc = SimpleNamespace(
        events=queue,
        next_event=queue.get,
        command=AsyncMock(),
        observe_events=lambda observer: contextlib.nullcontext(),
    )
    saved = []
    flushed = asyncio.Event()

    async def append(run_id, events):
        saved.extend(events)
        flushed.set()

    monkeypatch.setattr(repo, "append_event", AsyncMock())
    monkeypatch.setattr(repo, "append_events", append)

    def send(text):
        queue.put_nowait(
            {
                "type": "message_update",
                "assistantMessageEvent": {
                    "type": "text_delta",
                    "delta": text,
                },
            }
        )

    send("空闲时刷出")
    task = asyncio.create_task(service._message(active, SimpleNamespace(rpc=rpc), "hello"))
    try:
        await asyncio.wait_for(flushed.wait(), 1)
        assert [e.data["delta"] for e in saved] == ["空闲时刷出"]
        send("取消时刷出")
        async with asyncio.timeout(1):
            while active.presentation.pending_delta is None:
                await asyncio.sleep(0)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert [e.data["delta"] for e in saved] == ["空闲时刷出", "取消时刷出"]


@pytest.mark.parametrize(
    "aborted,failed,status",
    [
        (False, False, "succeeded"),
        (True, False, "cancelled"),
        (False, True, "failed"),
    ],
)
async def test_compaction_progress_preserves_backend_audit(monkeypatch, aborted, failed, status):
    append = AsyncMock()
    monkeypatch.setattr(repo, "append_events", append)
    active = SimpleNamespace(
        id="r", kind="compact", timings=RunTimings("r", "s", 0), presentation=PiEventAdapter()
    )
    await AgentService._emit(None, active, {"type": "compaction_start", "reason": "overflow"})
    assert append.await_args.args[1][-1] == ("compaction.started", {"reason": "overflow"})
    event = {
        "type": "compaction_end",
        "aborted": aborted,
        "willRetry": True,
        "result": {"tokensBefore": 1234, "firstKeptEntryId": "internal-id", "summary": "private"},
    }
    if failed:
        event["errorMessage"] = "internal provider detail"
    await AgentService._emit(None, active, event)
    events = append.await_args.args[1]
    assert events[0] == project(event)
    name, data = events[-1]
    assert name == "compaction.finished"
    assert data == {
        "status": status,
        "will_retry": True,
        "error": {"code": "compaction_failed", "message": "Context compaction failed"} if failed else None,
    }


async def test_public_stream_filters_before_pagination_and_preserves_cursors(service, actor):
    session = await service.create_session(actor)
    run = await repo.create_run(session["id"], "message")
    internal_names = [
        "pi.message_update",
        "pi.tool_execution_end",
        "tools.verified",
        "compaction.completed",
        "future.internal",
    ]

    def hidden():
        return [
            RunEvent(
                run_id=run["id"],
                name=internal_names[i % len(internal_names)],
                data={"private": "raw payload"},
            )
            for i in range(205)
        ]

    before = await RunEvent.objects.abulk_create(hidden())
    deltas = await RunEvent.objects.abulk_create(
        [
            RunEvent(run_id=run["id"], name="content.delta", data={"id": "t1", "type": "text", "delta": "x"})
            for _ in range(201)
        ]
    )
    middle = await RunEvent.objects.abulk_create(hidden())
    end = await repo.append_event(run["id"], "run.finished", {"status": "succeeded", "error": None})
    await RunEvent.objects.abulk_create(hidden())
    await repo.update_run(run["id"], "succeeded")

    expected_ids = [e.id for e in deltas] + [end["id"]]
    stream = await asyncio.wait_for(_collect(service.stream(actor, run["id"])), 5)
    assert [int(e.splitlines()[0].removeprefix("id: ")) for e in stream] == expected_ids
    assert all("event: content.delta\n" in e or "event: run.finished\n" in e for e in stream)
    assert "raw payload" not in "".join(stream)
    # A saved public cursor, or a historical internal cursor, still resumes by DB ID.
    resumed = await _collect(service.stream(actor, run["id"], deltas[199].id))
    assert resumed == stream[200:]
    assert await _collect(service.stream(actor, run["id"], before[-1].id)) == stream
    assert await _collect(service.stream(actor, run["id"], middle[-1].id)) == stream[-1:]
    assert await asyncio.wait_for(_collect(service.stream(actor, run["id"], end["id"])), 1) == []
    audit = await repo.events_after(run["id"], 0)
    assert audit[0]["event"] == "pi.message_update"
    assert audit[0]["data"] == {"private": "raw payload"}


async def _collect(stream):
    return [event async for event in stream]


async def test_active_internal_only_stream_still_heartbeats(monkeypatch):
    get_run = AsyncMock(return_value={"status": "running"})
    events_after = AsyncMock(return_value=[])
    monkeypatch.setattr(repo, "get_run", get_run)
    monkeypatch.setattr(repo, "events_after", events_after)
    times = iter([0, 16, 16])
    monkeypatch.setattr("services.runtime.time", SimpleNamespace(monotonic=lambda: next(times)))
    stream = AgentService.stream(None, "actor", "run", 123)
    assert await anext(stream) == ": heartbeat\n\n"
    events_after.assert_awaited_once_with("run", 123, names=PUBLIC_EVENTS)
    await stream.aclose()
