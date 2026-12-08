import json
import logging

import pytest

from agent.rpc import RpcEvent
from services.timings import RunTimings


@pytest.fixture
def recorder(monkeypatch):
    records = []

    async def append(run_id, name, data):
        records.append((run_id, name, data))

    monkeypatch.setattr("services.timings.repo.append_event", append)
    return records


async def test_model_wait_includes_time_before_stream_and_thinking_is_not_logged(
    monkeypatch, recorder, caplog
):
    now = 10.0
    monkeypatch.setattr("services.timings.time.monotonic", lambda: now)
    caplog.set_level(logging.INFO, logger="services.timings")
    timings = RunTimings("r", "s", now)
    await timings.event({"type": "turn_start"})
    now = 12.0
    await timings.event({"type": "message_start", "message": {"role": "assistant"}})
    now = 13.0
    for kind in ["thinking_delta", "text_delta"]:
        await timings.event(
            {"type": "message_update", "assistantMessageEvent": {"type": kind, "delta": "private content"}}
        )
    now = 15.0
    await timings.event({"type": "message_end", "message": {"role": "assistant", "stopReason": "toolUse"}})
    await timings.event({"type": "turn_start"})
    now = 16.0
    await timings.event({"type": "message_end", "message": {"role": "assistant", "stopReason": "error"}})
    await timings.finish("failed")
    data = [record[2] for record in recorder]
    assert [(d["stage"], d["duration_ms"]) for d in data] == [
        ("model_first_output", 3000),
        ("model", 5000),
        ("model", 1000),
        ("total", 6000),
    ]
    assert [d["round"] for d in data[:-1]] == [1, 1, 2]
    assert data[-2]["status"] == "failed"
    assert "private content" not in caplog.text
    assert len(caplog.records) == len(recorder)
    logged = json.loads(caplog.records[0].getMessage().removeprefix("run.timing "))
    assert logged == {"run_id": "r", "session_id": "s", **data[0]}


async def test_parallel_tools_are_correlated_and_unfinished_spans_close_on_timeout(monkeypatch, recorder):
    now = 0.0
    monkeypatch.setattr("services.timings.time.monotonic", lambda: now)
    timings = RunTimings("r", "s", now)
    for call_id in ["a", "b"]:
        await timings.event({"type": "tool_execution_start", "toolCallId": call_id, "toolName": "same_tool"})
        now += 1
    await timings.event({"type": "tool_execution_end", "toolCallId": "b", "isError": True})
    now = 3.0
    await timings.finish("timed_out")
    data = [record[2] for record in recorder]
    assert [(d.get("call_id"), d["duration_ms"], d["status"]) for d in data] == [
        ("b", 1000, "failed"),
        ("a", 3000, "timed_out"),
        (None, 3000, "timed_out"),
    ]


async def test_manual_compaction_uses_command_duration_instead_of_buffered_events(monkeypatch, recorder):
    now = 0.0
    monkeypatch.setattr("services.timings.time.monotonic", lambda: now)
    timings = RunTimings("r", "s", now)
    async with timings.phase("compaction"):
        now = 4.0
        for kind in ["compaction_start", "compaction_end"]:
            await timings.event({"type": kind}, manual_compaction=True)
    assert len(recorder) == 1
    assert recorder[0][2]["duration_ms"] == 4000


async def test_event_queue_delay_does_not_distort_stage_duration(monkeypatch, recorder):
    now = 1.0
    monkeypatch.setattr("services.timings.time.monotonic", lambda: now)
    start = RpcEvent({"type": "compaction_start"})
    now = 3.0
    end = RpcEvent({"type": "compaction_end"})
    now = 20.0
    timings = RunTimings("r", "s", 0)
    await timings.event(start)
    now = 30.0
    await timings.event(end)
    assert recorder[0][2]["duration_ms"] == 2000
    assert json.loads(json.dumps(start)) == {"type": "compaction_start"}
