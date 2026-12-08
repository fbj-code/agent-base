"""Use cases and trust boundaries. The ASGI lifespan owns exactly one instance."""

import asyncio
import contextlib
import fcntl
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings

from agent.events import project
from agent.manager import SYSTEM_PROMPT, CapacityError, ProcessManager
from agent.rpc import RpcError
from protocol.events import CONTENT_EVENTS, PUBLIC_EVENTS, EventName, application_event
from services.content import content_snapshot, prepare_tool_result
from services.errors import RepositoryError, ServiceError
from services.pi_events import PiEventAdapter
from services.recovery import recover_interrupted
from services.timings import RunTimings
from storage import repository as repo
from tools.export import export_manifest
from tools.registry import REGISTRY, ToolContext, validate_arguments
from tools.results import ToolError

log = logging.getLogger(__name__)


@dataclass
class ActiveRun:
    id: str
    session_id: str
    actor: object
    kind: str
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    tool_tasks: set = field(default_factory=set)
    stop_status: str = "cancelled"
    started: bool = False
    expected_tools: dict = field(default_factory=dict)
    timings: RunTimings | None = None
    presentation: PiEventAdapter = field(default_factory=lambda: PiEventAdapter(flush_interval=0.05))


class AgentService:
    def __init__(self, manager=None, config=None):
        self.config = config or settings.SERVICE_CONFIG
        self.manager = manager or ProcessManager(
            runtime_dir=settings.PI_RUNTIME_DIR,
            data_dir=settings.DATA_DIR,
            session_dir=settings.PI_SESSION_DIR,
            config=settings.AGENT_CONFIG,
        )
        self.active = {}
        self.locks = {}
        self.closed = False
        self.reaper = None
        self.owner_file = None
        self.submissions = set()

    def lock(self, session_id):
        return self.locks.setdefault(str(session_id), asyncio.Lock())

    async def start(self, check_version=True):
        settings.DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        settings.PI_SESSION_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.owner_file = (settings.DATA_DIR / "worker.lock").open("a+")
        try:
            fcntl.flock(self.owner_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            if check_version:
                await self.manager.check_version()
            export_manifest(settings.DATA_DIR / "tools.json")
            await recover_interrupted()
            self.reaper = asyncio.create_task(self._reap())
        except BaseException:
            self.owner_file.close()
            raise

    async def _reap(self):
        while True:
            await asyncio.sleep(min(30, max(0.1, self.manager.idle_seconds / 2)))
            await self.manager.reap()

    def _ensure_idle(self, session_id):
        if self.closed:
            raise ServiceError("shutting_down", "Server is shutting down", 503)
        if str(session_id) in self.active:
            raise ServiceError("session_busy", "Wait for the active run to finish", 409)

    async def create_session(self, actor, auto_compaction=True):
        return await repo.create_session(actor, auto_compaction)

    async def list_sessions(self, actor):
        return await repo.list_sessions(actor)

    async def get_session(self, actor, session_id):
        record = await repo.session_record(actor, session_id)
        return {k: v for k, v in record.items() if k != "pi_session_file"}

    async def submit(self, actor, session_id, kind, text=""):
        # Once a short submission starts, an HTTP disconnect cannot orphan a DB run.
        task = asyncio.create_task(self._submit(actor, session_id, kind, text))
        self.submissions.add(task)
        task.add_done_callback(self.submissions.discard)
        return await asyncio.shield(task)

    async def _submit(self, actor, session_id, kind, text):
        started_at = time.monotonic()
        session_id = str(session_id)
        async with self.lock(session_id):
            record = await repo.session_record(actor, session_id)
            self._ensure_idle(session_id)
            run = await repo.create_run(session_id, kind)
            active = ActiveRun(run["id"], session_id, actor, kind)
            active.timings = RunTimings(active.id, session_id, started_at)
            self.active[session_id] = active
            # Audit creation before handing execution to an independent task.
            try:
                await repo.append_event(
                    active.id, *application_event(EventName.RUN_CREATED, kind=kind, content_schema_version=1)
                )
                await active.timings.emit("submission", started_at)
            except BaseException:
                self.active.pop(session_id, None)
                await repo.update_run(active.id, "interrupted")
                raise
            active.task = asyncio.create_task(self._execute(active, record, text))
            return run

    async def _prepare(self, record):
        sid = record["id"]
        mapped_path = record["pi_session_file"]
        if mapped_path:
            path = Path(mapped_path)
            if not path.is_file():
                raise ServiceError(
                    "missing_session_file", "The authoritative Pi session file is missing", 409
                )
            self._verify_header(path, record["pi_session_id"])
        slot = await self.manager.acquire(sid, mapped_path)
        try:
            if not getattr(slot, "ready", False):
                async with asyncio.timeout(self.manager.command_timeout):
                    while True:
                        event = await slot.rpc.next_event()
                        if event["type"] == "extension_error":
                            raise RpcError("Controlled bridge failed to load")
                        if event["type"] == "extension_ui_request" and event.get("method") == "notify":
                            notice = self._notice(event)
                            if notice.get("type") == "bridge.ready":
                                expected = sorted(REGISTRY)
                                if notice.get("active_tools") != expected or SYSTEM_PROMPT not in notice.get(
                                    "system_prompt", ""
                                ):
                                    raise RpcError("Bridge tool or system prompt verification failed")
                                break
                commands = await slot.rpc.command("get_commands")
                if commands.get("commands"):
                    raise RpcError("Uncontrolled commands were loaded")
                await slot.rpc.command("set_auto_retry", enabled=False)
                slot.ready = True
            await slot.rpc.command("set_auto_compaction", enabled=record["auto_compaction"])
            await self._sync_mapping(slot, record)
            return slot
        except BaseException:
            await self.manager.discard(sid)
            raise

    @staticmethod
    def _notice(event):
        try:
            result = json.loads(event.get("message", "{}"))
            return result if isinstance(result, dict) else {}
        except (ValueError, TypeError):
            return {}

    @staticmethod
    def _verify_header(path, expected_id):
        try:
            with path.open(encoding="utf-8") as source:
                header = json.loads(source.readline(65536))
            if header.get("type") != "session" or header.get("id") != expected_id:
                raise ValueError("Session header mismatch")
        except (OSError, ValueError, AttributeError) as exc:
            raise ServiceError(
                "invalid_session_file", "Invalid authoritative Pi session header", 409
            ) from exc

    async def _sync_mapping(self, slot, record, required=False):
        state = await slot.rpc.command("get_state")
        path = Path(state.get("sessionFile", "")).resolve()
        directory = (self.manager.session_dir / record["id"]).resolve()
        if path.parent != directory or not state.get("sessionId"):
            raise RpcError("Invalid Pi session mapping")
        if record["pi_session_file"] and (
            str(path) != record["pi_session_file"] or state["sessionId"] != record["pi_session_id"]
        ):
            raise RpcError("Pi session mapping changed")
        if path.is_file():
            self._verify_header(path, state["sessionId"])
            await repo.bind_session(record["id"], str(path), state["sessionId"])
            record["pi_session_file"], record["pi_session_id"] = str(path), state["sessionId"]
        elif required:
            raise RpcError("Pi did not persist the completed conversation")
        # Empty Pi sessions are deliberately not mapped until Pi flushes its first assistant.
        return state

    async def restore(self, actor, session_id):
        sid = str(session_id)
        async with self.lock(sid):
            record = await repo.session_record(actor, sid)
            self._ensure_idle(sid)
            try:
                slot = await self._prepare(record)
            except CapacityError as exc:
                raise ServiceError("capacity", str(exc), 503) from exc
            except RpcError as exc:
                raise ServiceError("pi_error", str(exc), 502) from exc
            self.manager.release(slot)
            return await self.get_session(actor, sid)

    async def configure(self, actor, session_id, enabled):
        sid = str(session_id)
        async with self.lock(sid):
            await repo.session_record(actor, sid)
            self._ensure_idle(sid)
            # Persist desired setting first; discard an existing slot to apply on next use.
            await repo.set_auto_compaction(sid, enabled)
            await self.manager.discard(sid)
            return await self.get_session(actor, sid)

    async def _emit(self, active, event):
        await active.timings.event(event, manual_compaction=active.kind == "compact")
        if event["type"] == "extension_error":
            raise RpcError("Controlled extension reported an error")
        if event["type"] == "extension_ui_request":
            notice = self._notice(event)
            if notice.get("type") == "bridge.provider_tools":
                names = notice.get("names", [])
                if not notice.get("known_shape") or sorted(names) != sorted(REGISTRY):
                    raise RpcError("Provider tool payload could not be verified")
                await repo.append_event(active.id, "tools.verified", {"names": names})
            return
        audit = project(event)
        # Audit filtering must never decide whether an application event is produced.
        events = ([audit] if audit is not None else []) + active.presentation.events(event)
        if events:
            await repo.append_events(active.id, events)

    async def _message(self, active, slot, text):
        def register(event):
            if event["type"] == "tool_execution_start" and not active.cancelled.is_set():
                active.expected_tools[event["toolCallId"]] = (event["toolName"], event["args"])

        # Bind only official events received during this run. The HTTP callback
        # must not wait behind database writes in the presentation consumer.
        with slot.rpc.observe_events(register):
            try:
                await self._message_events(active, slot, text)
            finally:
                await self._flush_text(active)

    async def _flush_text(self, active):
        events = active.presentation.flush()
        if events:
            await repo.append_events(active.id, events)

    async def _message_events(self, active, slot, text):
        async with active.timings.phase("prompt_dispatch"):
            await slot.rpc.command("prompt", message=text, timeout=self.config.run_timeout)
        await repo.append_event(active.id, *application_event(EventName.RUN_ACCEPTED))
        ended, compacting, waiting_retry = False, False, False
        final_message = None
        while True:
            if ended and not compacting and not waiting_retry and slot.rpc.events.empty():
                # agent_end is followed by synchronous compaction_start, if needed.
                # A correlated get_state round trip is the barrier; inspect queued events again.
                state = await slot.rpc.command("get_state")
                if slot.rpc.events.empty() and not state["isStreaming"] and not state["isCompacting"]:
                    if final_message and final_message.get("stopReason") in {"error", "aborted"}:
                        raise RpcError(
                            final_message.get("errorMessage", "Agent did not complete successfully")
                        )
                    return
            if active.presentation.pending_delta is None:
                event = await slot.rpc.next_event()
            else:
                remaining = (
                    active.presentation.pending_since + active.presentation.flush_interval - time.monotonic()
                )
                try:
                    event = await asyncio.wait_for(slot.rpc.next_event(), timeout=max(0.001, remaining))
                except TimeoutError:
                    await self._flush_text(active)
                    continue
            await self._emit(active, event)
            kind = event["type"]
            if kind == "agent_start":
                ended, waiting_retry, final_message = False, False, None
            elif kind == "agent_end":
                ended = True
                final_message = next(
                    (m for m in reversed(event.get("messages", [])) if m.get("role") == "assistant"), None
                )
            elif kind == "compaction_start":
                compacting = True
            elif kind == "compaction_end":
                compacting, waiting_retry = False, bool(event.get("willRetry"))
                if event.get("errorMessage"):
                    raise RpcError(event["errorMessage"])
            elif kind == "auto_retry_start":
                # Automatic network retry was explicitly disabled for deterministic boundaries.
                raise RpcError("Unexpected automatic retry")

    async def _compact(self, active, slot, instructions):
        # Unlike prompt, compact response is emitted after compaction actually completes.
        result = await slot.rpc.command(
            "compact", customInstructions=instructions, timeout=self.config.run_timeout
        )
        while not slot.rpc.events.empty():
            await self._emit(active, await slot.rpc.next_event())
        await repo.append_event(
            active.id, "compaction.completed", {"tokens_before": result.get("tokensBefore")}
        )

    async def _execute(self, active, record, text):
        slot, status, error = None, "succeeded", None
        active.started = True
        try:
            if active.cancelled.is_set():
                raise asyncio.CancelledError
            await repo.update_run(active.id, "running")
            async with asyncio.timeout(self.config.run_timeout):
                async with active.timings.phase("prepare"):
                    slot = await self._prepare(record)
                if active.kind == "message":
                    await self._message(active, slot, text)
                else:
                    async with active.timings.phase("compaction"):
                        await self._compact(active, slot, text)
                async with active.timings.phase("session_save"):
                    await self._sync_mapping(slot, record, required=active.kind == "message")
        except asyncio.CancelledError:
            status = active.stop_status
        except TimeoutError:
            status, error = "timed_out", {"code": "run_timeout", "message": "Run deadline exceeded"}
        except (RpcError, RepositoryError, CapacityError) as exc:
            status, error = "failed", {"code": getattr(exc, "code", "pi_error"), "message": str(exc)}
        except Exception:
            log.exception("Unexpected run failure: %s", active.id)
            status, error = "failed", {"code": "internal_error", "message": "Run failed"}
        finally:
            active.cancelled.set()
            for task in list(active.tool_tasks):
                task.cancel()
            if active.tool_tasks:
                await asyncio.gather(*list(active.tool_tasks), return_exceptions=True)
            if status != "succeeded":
                if slot:
                    with contextlib.suppress(Exception):
                        await slot.rpc.command("abort", timeout=self.manager.shutdown_timeout)
                    with contextlib.suppress(Exception):
                        await self._sync_mapping(slot, record)
                await self.manager.discard(active.session_id)
            elif slot:
                self.manager.release(slot)
            await active.timings.finish(status)
            # Finish event is written first; a terminal DB status implies all events are committed.
            await repo.append_event(
                active.id, *application_event(EventName.RUN_FINISHED, status=status, error=error)
            )
            await repo.update_run(active.id, status, error)
            self.active.pop(active.session_id, None)

    async def get_run(self, actor, run_id):
        return await repo.get_run(actor, run_id)

    async def get_content(self, actor, run_id):
        events = await repo.content_events(actor, run_id, names=CONTENT_EVENTS)
        return {
            "schema_version": 1,
            "run_id": str(run_id),
            "role": "assistant",
            "content": content_snapshot(events),
        }

    async def cancel(self, actor, run_id):
        run = await repo.get_run(actor, run_id)
        active = self.active.get(run["session_id"])
        if active and active.id == str(run_id) and not active.cancelled.is_set():
            active.cancelled.set()
            # The submitter's HTTP task is independent of this background task.
            if active.started:
                active.task.cancel()
            await repo.request_cancellation(active.id)
        return await repo.get_run(actor, run_id)

    async def stream(self, actor, run_id, cursor=0):
        await repo.get_run(actor, run_id)
        heartbeat_at = time.monotonic()
        while True:
            batch = await repo.events_after(run_id, cursor, names=PUBLIC_EVENTS)
            for event in batch:
                cursor = event["id"]
                yield f"id: {cursor}\nevent: {event['event']}\ndata: {json.dumps(event['data'], ensure_ascii=False)}\n\n"
            if batch:
                continue
            run = await repo.get_run(actor, run_id)
            if run["status"] in {"succeeded", "failed", "cancelled", "timed_out", "interrupted"}:
                # One more read closes the status/events visibility race.
                if await repo.events_after(run_id, cursor, names=PUBLIC_EVENTS):
                    continue
                return
            if time.monotonic() - heartbeat_at >= 15:
                heartbeat_at = time.monotonic()
                yield ": heartbeat\n\n"
            await asyncio.sleep(0.1)

    async def execute_tool(self, token, name, arguments, call_id):
        slot = self.manager.by_token(token)
        if not slot:
            raise ServiceError("unauthorized", "Invalid process credential", 401)
        active = self.active.get(slot.session_id)
        if not active or active.kind != "message" or active.cancelled.is_set():
            raise ServiceError("inactive_run", "No active tool-enabled run", 409)
        tool = REGISTRY.get(name)
        if not tool:
            raise ServiceError("tool_not_allowed", "Tool is not allowed", 403)
        try:
            validate_arguments(tool, arguments)
        except ValueError as exc:
            raise ServiceError("invalid_arguments", str(exc), 422) from exc
        # stdout announces the official call before the extension executes it. The HTTP
        # callback can race the event consumer, so allow it to catch up, within a bound.
        for _ in range(100):
            if call_id in active.expected_tools or active.cancelled.is_set():
                break
            await asyncio.sleep(0.01)
        if active.cancelled.is_set() or active.expected_tools.get(call_id) != (name, arguments):
            raise ServiceError("unbound_tool_call", "Tool call is not bound to this active run", 403)
        task = asyncio.current_task()
        active.tool_tasks.add(task)
        pk, outcome, result = None, "failed", None
        blocks = []
        try:
            pk = await repo.claim_tool_call(
                active.id,
                call_id,
                name,
                events=[application_event(EventName.TOOL_STARTED, call_id=call_id, tool_name=name)],
            )
            # Recheck after database await; cancellation may arrive while claiming.
            if active.cancelled.is_set():
                raise asyncio.CancelledError
            context = ToolContext(active.actor.user_id, active.session_id, active.id, active.cancelled)
            async with asyncio.timeout(self.config.tool_timeout):
                output = await tool.execute(arguments, context)
                result, blocks = prepare_tool_result(output)
            if active.cancelled.is_set():
                raise asyncio.CancelledError
            outcome = "succeeded"
            return result
        except TimeoutError:
            result = {"ok": False, "error": {"code": "tool_timeout", "message": "Tool deadline exceeded"}}
            return result
        except asyncio.CancelledError:
            outcome = "cancelled"
            result = {"ok": False, "error": {"code": "cancelled", "message": "Tool was cancelled"}}
            raise
        except RepositoryError:
            raise
        except ToolError as exc:
            result = {"ok": False, "error": {"code": exc.code, "message": exc.message}}
            return result
        except Exception:
            log.exception("Tool execution failed: %s", name)
            result = {"ok": False, "error": {"code": "tool_error", "message": "Tool execution failed"}}
            return result
        finally:
            try:
                if pk:
                    events = (
                        [application_event(EventName.CONTENT_BLOCK, **block) for block in blocks]
                        if outcome == "succeeded"
                        else []
                    )
                    events.append(
                        application_event(
                            EventName.TOOL_FINISHED,
                            call_id=call_id,
                            tool_name=name,
                            status=outcome,
                            error=result.get("error")
                            if isinstance(result, dict) and outcome != "succeeded"
                            else None,
                        )
                    )
                    await repo.finish_tool_call(
                        pk,
                        outcome,
                        result,
                        events=events,
                    )
            finally:
                active.tool_tasks.discard(task)

    async def close(self):
        self.closed = True
        await asyncio.gather(*list(self.submissions), return_exceptions=True)
        if self.reaper:
            self.reaper.cancel()
            await asyncio.gather(self.reaper, return_exceptions=True)
        runs = list(self.active.values())
        for active in runs:
            if not active.cancelled.is_set():
                active.stop_status = "interrupted"
                active.cancelled.set()
                if active.started:
                    active.task.cancel()
        await asyncio.gather(*(a.task for a in runs), return_exceptions=True)
        await self.manager.close()
        if self.owner_file:
            self.owner_file.close()


_service: AgentService | None = None


def get_service():
    if _service is None or _service.closed:
        raise ServiceError("not_ready", "ASGI lifespan startup is required", 503)
    return _service


async def startup():
    global _service
    _service = AgentService()
    await _service.start()


async def shutdown():
    if _service:
        await _service.close()
