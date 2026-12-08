"""Construct recovery outcomes; the repository commits all changes together."""

from protocol.events import EventName, application_event
from storage import repository as repo


async def recover_interrupted():
    records = await repo.interrupted_records()
    for call in records["calls"]:
        call["events"] = [
            application_event(
                EventName.TOOL_FINISHED,
                call_id=call["call_id"],
                tool_name=call["name"],
                status="interrupted",
                error={"code": "server_restart", "message": "Tool execution was interrupted"},
            )
        ]
    for run in records["runs"]:
        run["error"] = {"code": "server_restart", "message": "In-flight operation was interrupted"}
        run["events"] = [application_event(EventName.RUN_FINISHED, status="interrupted", error=run["error"])]
    return await repo.recover_interrupted(**records)
