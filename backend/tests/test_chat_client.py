"""Terminal client tests use scripted HTTP, never an external model."""

import json
import logging

import httpx
from scripts.chat_client import ChatClient


def sse(records):
    return "".join(
        f"id: {cursor}\nevent: {name}\ndata: {json.dumps(data)}\n\n" for cursor, name, data in records
    )


def test_continuous_conversation_and_compaction(monkeypatch, capsys):
    requests = []
    count = 0

    def handler(request):
        nonlocal count
        body = json.loads(request.content) if request.content else None
        requests.append((request.method, request.url.path, body))
        if request.url.path == "/api/sessions":
            return httpx.Response(201, json={"id": "session-1"})
        if request.method == "POST":
            count += 1
            return httpx.Response(202, json={"id": f"run-{count}"})
        if request.url.path.endswith("/events"):
            records = [
                (1, "content.delta", {"id": "t1", "type": "text", "delta": "你好"}),
                (2, "content.delta", {"id": "t1", "type": "text", "delta": "，继续聊吧"}),
                (
                    3,
                    "tool.started",
                    {"tool_name": "demo_echo", "call_id": "c1"},
                ),
                (
                    4,
                    "tool.finished",
                    {
                        "tool_name": "demo_echo",
                        "call_id": "c1",
                        "status": "succeeded",
                        "error": None,
                    },
                ),
                (5, "run.finished", {"status": "succeeded"}),
            ]
            return httpx.Response(200, text=sse(records))
        return httpx.Response(200, json={"status": "succeeded"})

    lines = iter(["你好", "上一句说了什么？", "/compact 保留对话", "/quit"])
    monkeypatch.setattr("builtins.input", lambda _: next(lines))
    with httpx.Client(base_url="http://test", transport=httpx.MockTransport(handler)) as client:
        chat = ChatClient(client)
        chat.open_session()
        chat.loop()
    messages = [r for r in requests if r[1].endswith("/messages")]
    assert [r[2]["message"] for r in messages] == ["你好", "上一句说了什么？"]
    assert all(r[1].startswith("/api/sessions/session-1/") for r in messages)
    assert ("POST", "/api/sessions/session-1/compact", {"instructions": "保留对话"}) in requests
    output = capsys.readouterr().out
    assert "Agent：你好，继续聊吧" in output
    assert "[工具 demo_echo 开始]" in output
    assert "[工具 demo_echo 完成]" in output
    assert "pi.message_update" not in output


class Disconnect(httpx.SyncByteStream):
    def __iter__(self):
        yield sse([(1, "content.delta", {"id": "t1", "type": "text", "delta": "第一段"})]).encode()
        raise httpx.ReadError("fixture disconnect")


def test_sse_reconnect_uses_cursor_without_resubmitting(monkeypatch, capsys):
    attempts, submissions, cursors = 0, 0, []

    def handler(request):
        nonlocal attempts, submissions
        if request.url.path == "/api/sessions":
            return httpx.Response(201, json={"id": "s"})
        if request.method == "POST":
            submissions += 1
            return httpx.Response(202, json={"id": "r"})
        if request.url.path.endswith("/events"):
            attempts += 1
            cursors.append(request.headers["Last-Event-ID"])
            if attempts == 1:
                return httpx.Response(200, stream=Disconnect())
            return httpx.Response(
                200,
                text=sse(
                    [
                        (2, "content.delta", {"id": "t1", "type": "text", "delta": "第二段"}),
                        (3, "run.finished", {"status": "succeeded"}),
                    ]
                ),
            )
        return httpx.Response(200, json={"status": "succeeded"})

    lines = iter(["hello", "这条不能提前发送", "/wait", "/quit"])
    monkeypatch.setattr("builtins.input", lambda _: next(lines))
    with httpx.Client(base_url="http://test", transport=httpx.MockTransport(handler)) as client:
        chat = ChatClient(client)
        chat.open_session()
        chat.loop()
        assert chat.run_id is None
    assert submissions == 1
    assert cursors == ["0", "1"]
    output = capsys.readouterr().out
    assert output.count("第一段") == 1
    assert "第二段" in output
    assert "上一运行尚未确认结束" in output


def test_ctrl_c_cancels_and_waits_before_next_message(monkeypatch, capsys):
    requests = []
    statuses = iter(["cancelling", "cancelled"])
    interrupted = False

    def handler(request):
        nonlocal interrupted
        requests.append((request.method, request.url.path))
        if request.url.path == "/api/sessions":
            return httpx.Response(201, json={"id": "s"})
        if request.method == "POST":
            return httpx.Response(202, json={"id": "r"})
        if request.url.path.endswith("/events"):
            if not interrupted:
                interrupted = True
                raise KeyboardInterrupt
            return httpx.Response(200, text=sse([(1, "run.finished", {"status": "succeeded"})]))
        return httpx.Response(200, json={"status": next(statuses, "succeeded")})

    lines = iter(["慢慢回答", "接着聊", "/quit"])
    monkeypatch.setattr("builtins.input", lambda _: next(lines))
    monkeypatch.setattr("scripts.chat_client.time.sleep", lambda _: None)
    with httpx.Client(base_url="http://test", transport=httpx.MockTransport(handler)) as client:
        chat = ChatClient(client)
        chat.open_session()
        chat.loop()
    cancel_index = requests.index(("POST", "/api/runs/r/cancel"))
    message_indices = [i for i, req in enumerate(requests) if req == ("POST", "/api/sessions/s/messages")]
    assert len(message_indices) == 2
    assert message_indices[0] < cancel_index < message_indices[1]
    assert "[运行 cancelled]" in capsys.readouterr().out


def test_restore_and_new_session(monkeypatch):
    requests = []

    def handler(request):
        requests.append((request.method, request.url.path))
        return httpx.Response(200, json={"id": "new-session"})

    lines = iter(["/new", "/quit"])
    monkeypatch.setattr("builtins.input", lambda _: next(lines))
    with httpx.Client(base_url="http://test", transport=httpx.MockTransport(handler)) as client:
        chat = ChatClient(client, "existing-session")
        chat.open_session()
        chat.loop()
        assert chat.session_id == "new-session"
    assert requests == [("POST", "/api/sessions/existing-session/restore"), ("POST", "/api/sessions")]


def test_failed_run_does_not_end_chat(monkeypatch, capsys):
    calls = 0

    def handler(request):
        nonlocal calls
        if request.url.path == "/api/sessions":
            return httpx.Response(201, json={"id": "s"})
        if request.method == "POST":
            calls += 1
            return httpx.Response(202, json={"id": f"r{calls}"})
        if request.url.path.endswith("/events"):
            return httpx.Response(200, text=sse([(1, "run.finished", {"status": "failed"})]))
        return httpx.Response(200, json={"status": "failed", "error": {"message": "provider unavailable"}})

    lines = iter(["hello", "再试一次", "/quit"])
    monkeypatch.setattr("builtins.input", lambda _: next(lines))
    with httpx.Client(base_url="http://test", transport=httpx.MockTransport(handler)) as client:
        chat = ChatClient(client)
        chat.open_session()
        chat.loop()
    assert calls == 2
    assert "provider unavailable" in capsys.readouterr().out


def test_timing_event_is_printed_and_logged_with_run_identity(capsys, caplog):
    caplog.set_level(logging.INFO, logger="chat.timing")
    chat = ChatClient(None, "s")
    chat.run_id = "r"
    data = {"stage": "model", "duration_ms": 1234, "status": "succeeded", "round": 2}
    chat.render("run.timing", data)
    assert "[耗时] 模型响应 第 2 轮：1.234s" in capsys.readouterr().out
    assert json.loads(caplog.records[-1].message) == {"session_id": "s", "run_id": "r", **data}
    chat.render("content.delta", {"id": "t1", "type": "text", "delta": "前半句"})
    for stage in [
        "session_open",
        "http_submit",
        "submission",
        "prompt_dispatch",
        "model_first_output",
        "session_save",
    ]:
        detail = {**data, "stage": stage}
        chat.render("run.timing", detail)
        assert json.loads(caplog.records[-1].message) == {"session_id": "s", "run_id": "r", **detail}
    chat.render("content.delta", {"id": "t1", "type": "text", "delta": "后半句"})
    assert capsys.readouterr().out == "Agent：前半句后半句"


def test_progress_and_final_partial_line(capsys):
    chat = ChatClient(None)
    chat.render("compaction.started", {"reason": "threshold"})
    for status in ("succeeded", "failed", "cancelled"):
        chat.render("compaction.finished", {"status": status, "error": {"message": "压缩错误"}})
    for status in ("failed", "cancelled", "interrupted"):
        chat.render(
            "tool.finished",
            {"tool_name": "demo_echo", "status": status, "error": {"message": "工具错误"}},
        )
    chat.render("content.delta", {"id": "t1", "type": "text", "delta": "部分文字"})
    chat.render("run.finished", {"status": "cancelled"})
    assert not chat.line_open
    output = capsys.readouterr().out
    assert "[正在压缩上下文…]" in output
    for label in ("压缩结束", "压缩失败", "压缩取消"):
        assert f"[{label}]" in output
    for label in ("失败", "取消", "中断"):
        assert f"[工具 demo_echo {label}] 工具错误" in output
    assert output.endswith("Agent：部分文字\n")


def test_content_blocks_render_once_and_ignore_internal_events(capsys):
    with httpx.Client(base_url="http://test") as client:
        chat = ChatClient(client)
        chat.render("pi.message_update", {"type": "text_delta", "delta": "private"})
        chat.render("content.delta", {"id": "t1", "type": "text", "delta": "Hello"})
        chat.render("content.block", {"id": "t1", "type": "text", "text": "Hello world"})
        chat.render("content.block", {"id": "t1", "type": "text", "text": "Hello world"})
        block = {"id": "future", "type": "table", "rows": [[1]]}
        chat.render("content.block", block)
        chat.render("content.block", block)
    output = capsys.readouterr().out
    assert output.count("Hello world") == 1
    assert output.count("暂不支持在终端展示 table") == 1
    assert "private" not in output
