"""Monotonic run timings, persisted alongside SSE events and in backend logs."""

import json
import logging
import time
from contextlib import asynccontextmanager

from protocol.events import EventName, application_event
from storage import repository as repo

log = logging.getLogger(__name__)


class RunTimings:
    def __init__(self, run_id, session_id, started_at):
        self.run_id = run_id
        self.session_id = session_id
        self.started_at = started_at
        self.spans = {}
        self.first_output = False
        self.model_round = 0

    async def emit(self, stage, started_at, status="succeeded", *, ended_at=None, **details):
        ended_at = time.monotonic() if ended_at is None else ended_at
        data = {
            "stage": stage,
            "duration_ms": round((ended_at - started_at) * 1000, 3),
            "status": status,
            **details,
        }
        log.info(
            "run.timing %s",
            json.dumps({"run_id": self.run_id, "session_id": self.session_id, **data}),
        )
        await repo.append_event(self.run_id, *application_event(EventName.RUN_TIMING, **data))

    @asynccontextmanager
    async def phase(self, stage):
        started_at = time.monotonic()
        try:
            yield
        except BaseException:
            await self.emit(stage, started_at, "interrupted")
            raise
        else:
            await self.emit(stage, started_at)

    def begin(self, key, stage, *, started_at=None, **details):
        self.spans[key] = (time.monotonic() if started_at is None else started_at, stage, details)

    async def end(self, key, status="succeeded", *, ended_at=None):
        span = self.spans.pop(key, None)
        if span:
            started_at, stage, details = span
            await self.emit(stage, started_at, status, ended_at=ended_at, **details)

    async def event(self, event, *, manual_compaction=False):
        kind = event["type"]
        received_at = getattr(event, "received_at", time.monotonic())
        if kind == "turn_start":
            self.model_round += 1
            self.first_output = False
            self.begin("model", "model", started_at=received_at, round=self.model_round)
        elif kind == "message_update":
            delta = event.get("assistantMessageEvent", {})
            if (
                not self.first_output
                and delta.get("type") in {"text_delta", "thinking_delta", "toolcall_delta"}
                and delta.get("delta")
                and "model" in self.spans
            ):
                self.first_output = True
                await self.emit(
                    "model_first_output", self.spans["model"][0], ended_at=received_at, round=self.model_round
                )
        elif kind == "message_end" and event.get("message", {}).get("role") == "assistant":
            reason = event["message"].get("stopReason")
            await self.end(
                "model",
                "failed" if reason == "error" else "cancelled" if reason == "aborted" else "succeeded",
                ended_at=received_at,
            )
        elif kind == "tool_execution_start":
            self.begin(
                ("tool", event["toolCallId"]),
                "tool",
                started_at=received_at,
                tool_name=event["toolName"],
                call_id=event["toolCallId"],
            )
        elif kind == "tool_execution_end":
            await self.end(
                ("tool", event["toolCallId"]),
                "failed" if event.get("isError") else "succeeded",
                ended_at=received_at,
            )
        elif kind == "compaction_start" and not manual_compaction:
            self.begin("compaction", "compaction", started_at=received_at)
        elif kind == "compaction_end" and not manual_compaction:
            await self.end(
                "compaction",
                "failed"
                if event.get("errorMessage")
                else "cancelled"
                if event.get("aborted")
                else "succeeded",
                ended_at=received_at,
            )

    async def finish(self, status):
        for key in list(self.spans):
            await self.end(key, status if status != "succeeded" else "interrupted")
        await self.emit("total", self.started_at, status)
