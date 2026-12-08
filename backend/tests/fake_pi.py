"""A protocol fixture, never used by production and never calls a model."""

import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path

write_lock = threading.Lock()
stop = threading.Event()
session_dir = Path(sys.argv[1])
path = Path(sys.argv[2]) if len(sys.argv) > 2 else session_dir / "fake-session.jsonl"
sid = json.loads(path.read_text().splitlines()[0])["id"] if path.exists() else str(uuid.uuid4())
streaming, compacting, enabled = False, False, True


def emit(obj):
    with write_lock:
        print(json.dumps(obj, ensure_ascii=False), flush=True)


def response(command, data=None, success=True):
    emit(
        {
            "type": "response",
            "id": command["id"],
            "command": command["type"],
            "success": success,
            "data": data,
            "error": "rejected",
        }
    )


def persist():
    if not path.exists():
        path.write_text(json.dumps({"type": "session", "id": sid, "version": 3, "cwd": os.getcwd()}) + "\n")


def run(message):
    global streaming, compacting
    streaming = True
    emit({"type": "agent_start"})
    if message == "crash":
        os._exit(4)
    if message == "slow":
        stop.wait(20)
    emit(
        {
            "type": "message_update",
            "assistantMessageEvent": {
                "type": "text_delta",
                "delta": "hello\u2028world\u2029!",
                "contentIndex": 0,
            },
        }
    )
    final = {
        "role": "assistant",
        "content": [],
        "stopReason": "error" if message == "model-error" else "stop",
        "errorMessage": "fake provider error",
    }
    persist()
    streaming = False
    emit({"type": "agent_end", "messages": [final]})
    if message in {"threshold", "overflow"}:
        compacting = True
        emit({"type": "compaction_start", "reason": message})
        time.sleep(0.12)
        compacting = False
        emit(
            {
                "type": "compaction_end",
                "reason": message,
                "willRetry": message == "overflow",
                "aborted": False,
            }
        )
        if message == "overflow":
            time.sleep(0.12)
            emit({"type": "agent_start"})
            emit({"type": "agent_end", "messages": [{"role": "assistant", "stopReason": "stop"}]})


emit(
    {
        "type": "extension_ui_request",
        "method": "notify",
        "message": json.dumps(
            {
                "type": "bridge.ready",
                "active_tools": ["list_files", "read_file", "write_file"],
                "system_prompt": os.environ["FAKE_SYSTEM_PROMPT"],
            }
        ),
    }
)
for line in sys.stdin:
    command = json.loads(line)
    kind = command["type"]
    if kind == "get_state":
        response(
            command,
            {
                "sessionId": sid,
                "sessionFile": str(path),
                "isStreaming": streaming,
                "isCompacting": compacting,
                "pendingMessageCount": 0,
            },
        )
    elif kind == "get_commands":
        response(command, {"commands": []})
    elif kind == "set_auto_compaction":
        enabled = command["enabled"]
        response(command)
    elif kind == "prompt":
        if command["message"] == "reject":
            response(command, success=False)
        else:
            # Acceptance happens before any agent events.
            response(command)
            threading.Thread(target=run, args=(command["message"],), daemon=True).start()
    elif kind == "compact":
        compacting = True
        emit({"type": "compaction_start", "reason": "manual"})
        time.sleep(0.04)
        compacting = False
        emit({"type": "compaction_end", "reason": "manual", "willRetry": False, "aborted": False})
        response(command, {"tokensBefore": 10, "summary": "fixture only"})
    elif kind == "abort":
        stop.set()
        response(command)
    else:
        response(command)
