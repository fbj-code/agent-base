"""Official Pi JSONL transport. No agent loop and no application dependencies."""

import asyncio
import contextlib
import json
import logging
import time
import uuid

log = logging.getLogger(__name__)
MAX_RECORD = 16 * 1024 * 1024


class RpcError(Exception):
    pass


class RpcEvent(dict):
    """Receipt time stays outside the official event payload."""

    def __init__(self, payload):
        super().__init__(payload)
        self.received_at = time.monotonic()


class RpcClient:
    def __init__(self, process, timeout=15):
        self.process, self.timeout = process, timeout
        self.pending = {}
        self.events = asyncio.Queue(maxsize=4096)
        self.write_lock = asyncio.Lock()
        self.error = None
        self.event_observer = None
        self.stdout_task = asyncio.create_task(self._read_stdout())
        self.stderr_task = asyncio.create_task(self._read_stderr())

    @classmethod
    async def spawn(cls, argv, *, cwd, env, timeout=15):
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=MAX_RECORD,
        )
        return cls(process, timeout)

    async def command(self, command, *, timeout=None, **fields):
        if self.error:
            raise RpcError(str(self.error))
        request_id = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[request_id] = (command, future)
        try:
            payload = (
                json.dumps({**fields, "id": request_id, "type": command}, ensure_ascii=False).encode() + b"\n"
            )
            async with self.write_lock:
                self.process.stdin.write(payload)
                await self.process.stdin.drain()
            response = await asyncio.wait_for(future, self.timeout if timeout is None else timeout)
            if not response["success"]:
                raise RpcError(response.get("error", "Pi command failed"))
            return response.get("data")
        finally:
            self.pending.pop(request_id, None)

    @contextlib.contextmanager
    def observe_events(self, observer):
        """Observe receipt synchronously, independently of event persistence."""
        if self.event_observer is not None:
            raise RpcError("An event observer is already attached")
        self.event_observer = observer
        try:
            yield
        finally:
            self.event_observer = None

    async def _read_stdout(self):
        try:
            while True:
                # StreamReader.readline splits LF only, preserving U+2028/U+2029.
                line = await self.process.stdout.readline()
                if not line:
                    raise RpcError("Pi stdout closed")
                try:
                    obj = json.loads(line.rstrip(b"\r\n").decode("utf-8"))
                except (ValueError, UnicodeError) as exc:
                    raise RpcError("Invalid JSONL from Pi stdout") from exc
                if not isinstance(obj, dict) or not isinstance(obj.get("type"), str):
                    raise RpcError("Malformed Pi record")
                if obj["type"] == "response":
                    entry = self.pending.get(obj.get("id"))
                    if entry:
                        command, future = entry
                        if obj.get("command") != command or not isinstance(obj.get("success"), bool):
                            raise RpcError("RPC response command does not match request ID")
                        if not future.done():
                            future.set_result(obj)
                    # A timed-out request's late response is never reclassified as an event.
                else:
                    event = RpcEvent(obj)
                    try:
                        self.events.put_nowait(event)
                    except asyncio.QueueFull as exc:
                        raise RpcError("Pi event queue overflow") from exc
                    if self.event_observer is not None:
                        self.event_observer(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.error = exc
            for _, future in list(self.pending.values()):
                if not future.done():
                    future.set_exception(RpcError(str(exc)))
            # The manager also checks error before waiting; wake any current waiter.
            with contextlib.suppress(asyncio.QueueFull):
                self.events.put_nowait({"type": "transport_error", "error": str(exc)})

    async def _read_stderr(self):
        # Read chunks, so an unbounded stderr line cannot stop stderr draining.
        while chunk := await self.process.stderr.read(4096):
            log.warning(
                "Pi stderr pid=%s: %s", self.process.pid, chunk.decode("utf-8", errors="replace").rstrip()
            )

    async def next_event(self):
        if self.events.empty() and self.error:
            raise RpcError(str(self.error))
        event = await self.events.get()
        if event["type"] == "transport_error":
            raise RpcError(event["error"])
        return event

    async def close(self, grace=5):
        # EOF is an official RPC shutdown path. No invented `shutdown` command.
        if self.process.returncode is None:
            self.process.stdin.close()
            try:
                await asyncio.wait_for(self.process.wait(), grace)
            except TimeoutError:
                self.process.terminate()
                try:
                    await asyncio.wait_for(self.process.wait(), grace)
                except TimeoutError:
                    self.process.kill()
                    await self.process.wait()
        for task in (self.stdout_task, self.stderr_task):
            task.cancel()
        await asyncio.gather(self.stdout_task, self.stderr_task, return_exceptions=True)
