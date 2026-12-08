import asyncio
import time
from dataclasses import replace
from pathlib import Path

import pytest

from agent.manager import CapacityError
from services.errors import RepositoryError, ServiceError
from services.identity import Actor
from services.recovery import recover_interrupted
from services.runtime import AgentService
from storage import repository as repo
from storage.models import Run, ToolCall


async def finished(service, actor, run):
    active = service.active.get(run["session_id"])
    if active:
        await active.task
    return await service.get_run(actor, run["id"])


async def test_acceptance_is_not_completion_and_same_session_is_serial(service, actor):
    session = await service.create_session(actor)
    run = await service.submit(actor, session["id"], "message", "slow")
    for _ in range(100):
        events = await repo.events_after(run["id"], 0)
        if any(e["event"] == "run.accepted" for e in events):
            break
        await asyncio.sleep(0.01)
    else:
        pytest.fail("Prompt was not accepted")
    assert (await service.get_run(actor, run["id"]))["status"] == "running"
    with pytest.raises(ServiceError, match="active run"):
        await service.submit(actor, session["id"], "message", "other")
    await service.cancel(actor, run["id"])
    assert (await finished(service, actor, run))["status"] == "cancelled"
    assert not service.manager.slots


async def test_immediate_cancel_and_shutdown_leave_no_orphan_run(service, actor):
    s = await service.create_session(actor)
    run = await service.submit(actor, s["id"], "message", "slow")
    await service.cancel(actor, run["id"])
    assert (await finished(service, actor, run))["status"] == "cancelled"
    run = await service.submit(actor, s["id"], "message", "slow")
    await service.close()
    assert (await service.get_run(actor, run["id"]))["status"] == "interrupted"


@pytest.mark.parametrize(
    "text,status",
    [("hello", "succeeded"), ("reject", "failed"), ("model-error", "failed"), ("crash", "failed")],
)
async def test_run_outcomes(service, actor, text, status):
    s = await service.create_session(actor)
    run = await service.submit(actor, s["id"], "message", text)
    assert (await finished(service, actor, run))["status"] == status
    events = await repo.events_after(run["id"], 0)
    assert events[-1]["event"] == "run.finished"


@pytest.mark.parametrize("text,min_duration", [("threshold", 0.1), ("overflow", 0.22)])
async def test_waits_for_compaction_and_overflow_continuation(service, actor, text, min_duration):
    s = await service.create_session(actor)
    started = time.monotonic()
    run = await service.submit(actor, s["id"], "message", text)
    assert (await finished(service, actor, run))["status"] == "succeeded"
    assert time.monotonic() - started >= min_duration


async def test_sessions_run_concurrently_and_capacity_is_bounded(service, actor):
    runs = []
    for _ in range(2):
        s = await service.create_session(actor)
        runs.append(await service.submit(actor, s["id"], "message", "slow"))
    for _ in range(100):
        if len(service.manager.slots) == 2:
            break
        await asyncio.sleep(0.01)
    assert len(service.manager.slots) == 2
    assert len({s.rpc.process.pid for s in service.manager.slots.values()}) == 2
    s = await service.create_session(actor)
    with pytest.raises(CapacityError):
        await service.manager.acquire(s["id"])
    for run in runs:
        await service.cancel(actor, run["id"])
        await finished(service, actor, run)


async def test_mapping_restore_compact_and_sse_disconnect(service, actor):
    s = await service.create_session(actor)
    run = await service.submit(actor, s["id"], "message", "hello")
    stream = service.stream(actor, run["id"])
    await anext(stream)
    await stream.aclose()  # A subscriber owns no execution task.
    assert (await finished(service, actor, run))["status"] == "succeeded"
    record = await repo.session_record(actor, s["id"])
    assert Path(record["pi_session_file"]).is_file()
    old_id = record["pi_session_id"]
    await service.manager.discard(s["id"])
    await service.restore(actor, s["id"])
    assert (await service.get_session(actor, s["id"]))["pi_session_id"] == old_id
    compact = await service.submit(actor, s["id"], "compact", "Keep key facts")
    assert (await finished(service, actor, compact))["status"] == "succeeded"
    await service.configure(actor, s["id"], False)
    assert not service.manager.slots
    events = [e async for e in service.stream(actor, run["id"], 0)]
    assert "run.finished" in events[-1]
    cursor = (await repo.events_after(run["id"], 0))[-1]["id"]
    assert [e async for e in service.stream(actor, run["id"], cursor)] == []


async def test_missing_mapping_is_rejected_and_ownership_is_checked(service, actor):
    s = await service.create_session(actor)
    run = await service.submit(actor, s["id"], "message", "hello")
    await finished(service, actor, run)
    record = await repo.session_record(actor, s["id"])
    await service.manager.discard(s["id"])
    Path(record["pi_session_file"]).unlink()
    with pytest.raises(ServiceError, match="missing"):
        await service.restore(actor, s["id"])
    with pytest.raises(RepositoryError, match="not found"):
        await service.get_session(Actor("bob"), s["id"])


async def test_idle_eviction_and_run_timeout(service, actor, settings):
    s = await service.create_session(actor)
    await service.restore(actor, s["id"])
    slot = service.manager.slots[s["id"]]
    slot.last_used -= 1000
    await service.manager.reap()
    assert slot.rpc.process.returncode is not None
    assert not service.manager.slots
    service.config = replace(service.config, run_timeout=0.1)
    run = await service.submit(actor, s["id"], "message", "slow")
    assert (await finished(service, actor, run))["status"] == "timed_out"
    assert not service.manager.slots


async def test_restart_recovers_interrupted_and_worker_lock(service, actor):
    s = await service.create_session(actor)
    stale = await repo.create_run(s["id"], "message")
    await ToolCall.objects.acreate(run_id=stale["id"], name="demo_echo", call_id="stale")
    second = AgentService()
    with pytest.raises(BlockingIOError):
        await second.start(check_version=False)
    await service.close()
    await second.start(check_version=False)
    try:
        assert (await second.get_run(actor, stale["id"]))["status"] == "interrupted"
        assert await Run.objects.filter(status__in=["queued", "running"]).acount() == 0
        assert (await ToolCall.objects.aget(call_id="stale")).status == "interrupted"
    finally:
        await second.close()


async def test_http_submit_cancellation_cannot_orphan_committed_run(service, actor, monkeypatch):
    session = await service.create_session(actor)
    entered, release = asyncio.Event(), asyncio.Event()
    original = repo.create_run

    async def delayed_create(*args):
        result = await original(*args)
        entered.set()
        await release.wait()
        return result

    monkeypatch.setattr(repo, "create_run", delayed_create)
    http_task = asyncio.create_task(service.submit(actor, session["id"], "message", "hello"))
    await entered.wait()
    http_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await http_task
    release.set()
    await asyncio.gather(*list(service.submissions))
    active = service.active[session["id"]]
    await active.task
    assert (await service.get_run(actor, active.id))["status"] == "succeeded"


async def test_late_cancel_status_cannot_overwrite_terminal_run(service, actor):
    session = await service.create_session(actor)
    run = await service.submit(actor, session["id"], "message", "hello")
    await finished(service, actor, run)
    await repo.request_cancellation(run["id"])
    assert (await service.get_run(actor, run["id"]))["status"] == "succeeded"


async def test_recovery_keeps_tool_run_and_events_atomic(service, actor, monkeypatch):
    session = await service.create_session(actor)
    stale = await repo.create_run(session["id"], "message")
    call = await ToolCall.objects.acreate(run_id=stale["id"], name="demo_echo", call_id="stale")
    insert = repo._insert_events

    def fail_run_event(run_id, events):
        if any(name == "run.finished" for name, _ in events):
            raise RuntimeError("simulated event write failure")
        insert(run_id, events)

    with monkeypatch.context() as patch:
        patch.setattr(repo, "_insert_events", fail_run_event)
        with pytest.raises(RuntimeError, match="simulated"):
            await recover_interrupted()
    assert (await ToolCall.objects.aget(pk=call.pk)).status == "running"
    assert (await repo.get_run(actor, stale["id"]))["status"] == "queued"
    assert await repo.events_after(stale["id"], 0) == []
    assert await recover_interrupted() == 1
    assert [e["event"] for e in await repo.events_after(stale["id"], 0)] == ["tool.finished", "run.finished"]
