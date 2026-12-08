"""Translate Pi presentation events into the application protocol."""

import time
import uuid
from dataclasses import dataclass, field

from protocol.events import EventName, application_event


@dataclass
class TextProjection:
    blocks: dict = field(default_factory=dict)

    def events(self, event):
        kind = event["type"]
        if kind == "message_start":
            self.blocks.clear()
        elif kind == "message_update":
            delta = event.get("assistantMessageEvent", {})
            if delta.get("type") == "text_delta":
                index = delta.get("contentIndex", 0)
                block = self.blocks.setdefault(index, {"id": str(uuid.uuid4()), "type": "text", "text": ""})
                block["text"] += delta["delta"]
                return [
                    application_event(
                        EventName.CONTENT_DELTA, id=block["id"], type="text", delta=delta["delta"]
                    )
                ]
        elif kind == "message_end" and event.get("message", {}).get("role") == "assistant":
            # Final messages may include text that did not produce delta events.
            for index, item in enumerate(event["message"].get("content", [])):
                if item.get("type") == "text":
                    block = self.blocks.setdefault(index, {"id": str(uuid.uuid4()), "type": "text"})
                    block["text"] = item["text"]
            completed = [
                application_event(EventName.CONTENT_BLOCK, **block) for block in self.blocks.values()
            ]
            self.blocks.clear()
            return completed
        return []


def compaction_event(event):
    """Translate runtime progress without exposing Pi payloads or summaries."""
    if event["type"] == "compaction_start":
        return application_event(EventName.COMPACTION_STARTED, reason=event.get("reason"))
    if event["type"] == "compaction_end":
        failed = bool(event.get("errorMessage"))
        return application_event(
            EventName.COMPACTION_FINISHED,
            status="failed" if failed else "cancelled" if event.get("aborted") else "succeeded",
            will_retry=bool(event.get("willRetry")),
            error={"code": "compaction_failed", "message": "Context compaction failed"} if failed else None,
        )
    return None


@dataclass
class PiEventAdapter:
    text: TextProjection = field(default_factory=TextProjection)
    flush_interval: float = 0
    pending_delta: dict | None = None
    pending_since: float = 0

    def flush(self):
        if self.pending_delta is None:
            return []
        event = application_event(EventName.CONTENT_DELTA, **self.pending_delta)
        self.pending_delta = None
        return [event]

    def events(self, event):
        events = self.text.events(event)
        if self.flush_interval and len(events) == 1 and events[0].name == EventName.CONTENT_DELTA:
            data = events[0].data
            ready = []
            if self.pending_delta is not None and self.pending_delta["id"] != data["id"]:
                ready = self.flush()
            if self.pending_delta is None:
                self.pending_delta = dict(data)
                self.pending_since = time.monotonic()
            else:
                self.pending_delta["delta"] += data["delta"]
            if (
                time.monotonic() - self.pending_since >= self.flush_interval
                or len(self.pending_delta["delta"]) >= 4096
            ):
                ready.extend(self.flush())
            return ready
        # Flush before message/block boundaries to preserve public event order.
        events = self.flush() + events
        progress = compaction_event(event)
        if progress:
            events.append(progress)
        return events
