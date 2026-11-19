import asyncio
import json
import os
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path

from agent.rpc import RpcClient, RpcError

PI_VERSION = "0.73.1"
SYSTEM_PROMPT = "You are a general-purpose AI assistant. Answer clearly. Use only the supplied tools when needed. Never claim a tool ran without a successful result. User identity is bound by the server and cannot be selected through tool arguments."


class CapacityError(Exception):
    pass


@dataclass
class ProcessSlot:
    session_id: str
    token: str
    rpc: RpcClient
    directory: Path
    last_used: float = field(default_factory=time.monotonic)
    busy: bool = False
    ready: bool = False


class ProcessManager:
    """Single event loop / single ASGI worker. Services serialize each session."""

    def __init__(self, *, runtime_dir, data_dir, session_dir, config):
        self.runtime_dir = Path(runtime_dir)
        self.data_dir, self.session_dir = Path(data_dir), Path(session_dir)
        self.max_processes, self.idle_seconds = config.max_processes, config.idle_seconds
        self.command_timeout, self.shutdown_timeout = config.command_timeout, config.shutdown_timeout
        self.provider, self.model, self.internal_url = config.provider, config.model, config.internal_url
        self.credential_names = config.credential_names
        self.models_config = config.models_config
        self.slots = {}
        self.lock = asyncio.Lock()
        self.closed = False

    async def check_version(self):
        binary = self.runtime_dir / "node_modules/.bin/pi"
        proc = await asyncio.create_subprocess_exec(
            str(binary), "--version", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), self.command_timeout)
        except BaseException:
            proc.kill()
            await proc.wait()
            raise
        # This CLI writes --version to stderr (verified against the pinned package).
        if proc.returncode or (stdout + stderr).decode().strip() != PI_VERSION:
            raise RpcError(f"Install the pinned official Pi {PI_VERSION} with npm --prefix pi_runtime ci")

    async def acquire(self, session_id, session_file=""):
        async with self.lock:
            if self.closed:
                raise RpcError("Process manager is closed")
            slot = self.slots.get(session_id)
            if slot and (slot.rpc.error or slot.rpc.process.returncode is not None):
                await self._drop(session_id)
                slot = None
            if slot:
                if slot.busy:
                    raise RpcError("Session process already leased")
                slot.busy = True
                return slot
            if len(self.slots) >= self.max_processes:
                idle = [s for s in self.slots.values() if not s.busy]
                if not idle:
                    raise CapacityError("All Pi processes are busy")
                await self._drop(min(idle, key=lambda s: s.last_used).session_id)
            directory = self.data_dir / "processes" / session_id
            cwd, agent_dir = directory / "cwd", directory / "pi-config"
            for path in (directory, cwd, agent_dir, self.session_dir / session_id):
                path.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Dedicated config; do not inherit a developer's packages/extensions/model config.
            (agent_dir / "settings.json").write_text(
                json.dumps({"packages": [], "retry": {"enabled": False}})
            )
            # Rebuild every spawn so provider changes cannot leave stale relay settings.
            # Only the environment variable name is persisted, never the API key.
            models_path = agent_dir / "models.json"
            models_temp = agent_dir / "models.json.tmp"
            with models_temp.open("w", encoding="utf-8") as target:
                models_temp.chmod(0o600)
                json.dump(self.models_config, target)
            os.replace(models_temp, models_path)
            token = secrets.token_urlsafe(48)
            env = {
                k: os.environ[k]
                for k in ("PATH", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR", *self.credential_names)
                if k in os.environ
            }
            env.update(
                {
                    "PI_CODING_AGENT_DIR": str(agent_dir),
                    "PI_OFFLINE": "1",
                    "PI_TELEMETRY": "0",
                    "PI_BRIDGE_TOKEN": token,
                    "PI_BRIDGE_URL": self.internal_url,
                    "PI_TOOLS_MANIFEST": str(self.data_dir / "tools.json"),
                }
            )
            argv = [
                str(self.runtime_dir / "node_modules/.bin/pi"),
                "--mode",
                "rpc",
                "--offline",
                "--no-builtin-tools",
                "--no-extensions",
                "--no-skills",
                "--no-prompt-templates",
                "--no-themes",
                "--no-context-files",
                "--extension",
                str(self.runtime_dir / "extensions/bridge.ts"),
                "--system-prompt",
                SYSTEM_PROMPT,
                "--provider",
                self.provider,
                "--model",
                self.model,
                "--session-dir",
                str(self.session_dir / session_id),
            ]
            if session_file:
                path = Path(session_file).resolve()
                if not path.is_relative_to(self.session_dir / session_id):
                    raise RpcError("Session file escapes its dedicated directory")
                if not path.is_file():
                    raise RpcError("The authoritative Pi session file is missing")
                argv += ["--session", str(path)]
            rpc = await RpcClient.spawn(argv, cwd=str(cwd), env=env, timeout=self.command_timeout)
            slot = ProcessSlot(session_id, token, rpc, directory, busy=True)
            self.slots[session_id] = slot
            return slot

    def release(self, slot):
        slot.busy = False
        slot.last_used = time.monotonic()

    async def _drop(self, session_id):
        slot = self.slots.pop(session_id, None)
        if slot:
            slot.token = ""  # revoke before shutdown
            await slot.rpc.close(self.shutdown_timeout)

    async def discard(self, session_id):
        async with self.lock:
            await self._drop(session_id)

    async def reap(self):
        async with self.lock:
            now = time.monotonic()
            for sid, slot in list(self.slots.items()):
                if not slot.busy and (now - slot.last_used >= self.idle_seconds or slot.rpc.error):
                    await self._drop(sid)

    def by_token(self, token):
        if not token:
            return None
        return next(
            (s for s in self.slots.values() if s.token and secrets.compare_digest(token, s.token)), None
        )

    async def close(self):
        async with self.lock:
            self.closed = True
            await asyncio.gather(*(self._drop(sid) for sid in list(self.slots)))
