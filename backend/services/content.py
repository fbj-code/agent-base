"""Prepare tool presentations and rebuild historical display content."""

import json
import uuid

from protocol.blocks import validate_block, validate_payload
from tools.results import ToolResult


def prepare_tool_result(output):
    """Validate inline presentations and keep model results explicit and separate."""
    if not isinstance(output, ToolResult):
        return {"ok": True, "result": output}, []
    result = dict(output.result)
    blocks = []
    for presentation in output.blocks:
        validate_payload(presentation.type, presentation.data)
        serialized = json.dumps(presentation.data, ensure_ascii=False, allow_nan=False)
        if len(serialized.encode("utf-8")) > 8 * 1024 * 1024:
            raise ValueError("Presentation exceeds 8 MiB")
        if {"id", "type"} & presentation.data.keys():
            raise ValueError("Presentation cannot override reserved block fields")
        block = {"id": str(uuid.uuid4()), "type": presentation.type, **presentation.data}
        validate_block(block)
        blocks.append(block)
    if blocks:
        result["presentations"] = [{"id": block["id"], "type": block["type"]} for block in blocks]
    return {"ok": True, "result": result}, blocks


def content_snapshot(events):
    blocks = {}
    for event in events:
        data = event["data"]
        if event["name"] == "content.delta":
            block = blocks.setdefault(data["id"], {"id": data["id"], "type": "text", "text": ""})
            block["text"] += data["delta"]
        elif event["name"] == "content.block":
            blocks[data["id"]] = data
    return list(blocks.values())
