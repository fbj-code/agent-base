"""Terminal client tests use scripted HTTP, never an external model."""

import json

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
                (1, "pi.message_update", {"type": "text_delta", "delta": "你好"}),
                (2, "pi.message_update", {"type": "text_delta", "delta": "，继续聊吧"}),
                (3, "pi.tool_execution_start", {"toolName": "demo_echo", "args": {"text": "hello"}}),
                (
                    4,
                    "pi.tool_execution_end",
                    {
                        "toolName": "demo_echo",
                        "isError": False,
                        "result": {"content": [{"type": "text", "text": "hello"}]},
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
    assert "[工具 demo_echo 完成] hello" in output
    assert "pi.message_update" not in output


class Disconnect(httpx.SyncByteStream):
    def __iter__(self):
        yield sse([(1, "pi.message_update", {"type": "text_delta", "delta": "第一段"})]).encode()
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
                        (2, "pi.message_update", {"type": "text_delta", "delta": "第二段"}),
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
