"""Audit/SSE projections, never an alternate mutable conversation store."""


def project(event):
    kind = event["type"]
    if kind == "message_update":
        delta = event.get("assistantMessageEvent", {})
        if delta.get("type") == "thinking_delta":
            return None
        return "pi.message_update", {
            key: delta[key] for key in ("type", "delta", "contentIndex") if key in delta
        }
    if kind in {"message_start", "message_end"}:
        message = event.get("message", {})
        return f"pi.{kind}", {
            key: message[key] for key in ("role", "stopReason", "errorMessage") if key in message
        }
    if kind == "agent_end":
        return "pi.agent_end", {
            "stop_reasons": [
                m.get("stopReason") for m in event.get("messages", []) if m.get("role") == "assistant"
            ]
        }
    if kind in {"compaction_start", "compaction_end"}:
        data = {key: event[key] for key in ("reason", "aborted", "willRetry", "errorMessage") if key in event}
        if event.get("result"):
            data["result"] = {
                key: event["result"][key]
                for key in ("tokensBefore", "firstKeptEntryId")
                if key in event["result"]
            }
        return f"pi.{kind}", data
    if kind == "turn_end":
        return "pi.turn_end", {}
    return f"pi.{kind}", {
        k: v for k, v in event.items() if k not in {"type", "messages", "message", "toolResults"}
    }
