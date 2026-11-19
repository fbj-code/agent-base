import asyncio
import sys

import pytest

from agent.rpc import RpcClient, RpcError


async def spawn(script):
    return await RpcClient.spawn([sys.executable, "-u", "-c", script], cwd="/tmp", env={}, timeout=1)


async def test_ids_out_of_order_unicode_events_and_stderr(caplog):
    client = await spawn("""
import json,sys
commands=[json.loads(sys.stdin.readline()),json.loads(sys.stdin.readline())]
print("diagnostic on stderr",file=sys.stderr,flush=True)
print(json.dumps({"type":"message_update","delta":"a\\u2028b\\u2029c"},ensure_ascii=False),flush=True)
for c in reversed(commands):
 print(json.dumps({"id":c["id"],"type":"response","command":c["type"],"success":True,"data":{"echo":c["type"]}}),flush=True)
sys.stdin.read()
""")
    try:
        first, second = await asyncio.gather(client.command("get_state"), client.command("get_commands"))
        assert first == {"echo": "get_state"}
        assert second == {"echo": "get_commands"}
        assert (await client.next_event())["delta"] == "a\u2028b\u2029c"
        await asyncio.sleep(0.02)
        assert "diagnostic on stderr" in caplog.text
    finally:
        await client.close(0.1)


@pytest.mark.parametrize(
    "record", ["not json", '{"type":"response","id":ID,"command":"wrong","success":true}']
)
async def test_invalid_records_fail_pending_command(record):
    client = await spawn(
        """
import json,sys
c=json.loads(sys.stdin.readline())
record = """
        + repr(record)
        + """
print(record.replace("ID",json.dumps(c["id"])),flush=True)
sys.stdin.read()
"""
    )
    try:
        with pytest.raises(RpcError):
            await client.command("get_state")
    finally:
        await client.close(0.1)


async def test_late_response_does_not_become_event():
    client = await spawn("""
import json,sys,time
c=json.loads(sys.stdin.readline()); time.sleep(.08)
print(json.dumps({"id":c["id"],"type":"response","command":c["type"],"success":True}),flush=True)
sys.stdin.read()
""")
    try:
        with pytest.raises(TimeoutError):
            await client.command("get_state", timeout=0.01)
        await asyncio.sleep(0.15)
        assert not client.pending
        assert client.events.empty()
    finally:
        await client.close(0.1)


async def test_eof_rejects_outstanding_command():
    client = await spawn("import sys; sys.stdin.readline()")
    try:
        with pytest.raises(RpcError, match="closed"):
            await client.command("get_state")
    finally:
        await client.close(0.1)
