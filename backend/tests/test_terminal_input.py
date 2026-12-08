"""Exercise real readline key handling through a pseudo-terminal, without HTTP."""

import errno
import json
import os
import pty
import select
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        (b"abc\x7fd\n", ["abd"]),
        (b"abc\x08d\n", ["abd"]),
        ("你好啊\x7f！\n".encode(), ["你好！"]),
        (b"ac\x1b[Db\x1b[CX\n", ["abcX"]),
        (b"abc\x1b[D\x1b[3~\n", ["ab"]),
        (b"middle\x1b[Hstart-\x1b[F-end\n", ["start-middle-end"]),
        (b"first\nsecond\n\x1b[A\x1b[A\x1b[B\n", ["first", "second", "second"]),
        (b"first\ndraft\x1b[A\x1b[B\n", ["first", "draft"]),
        (b"/hel\t\n", ["/help"]),
        (b"discard\x15keep\n", ["keep"]),
    ],
)
def test_terminal_editing(keys, expected):
    master, slave = pty.openpty()
    script = (
        "import json; from scripts.chat_client import configure_terminal_input; "
        "configure_terminal_input(); "
        f"lines = [input('PROMPT>') for _ in range({len(expected)})]; "
        "print('RESULT:' + json.dumps(lines), flush=True)"
    )
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", script],
        cwd=ROOT,
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env={**os.environ, "TERM": "xterm-256color", "PYTHONUTF8": "1"},
    )
    os.close(slave)
    output = b""
    sent = False
    deadline = time.monotonic() + 10
    try:
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], 0.1)
            if not ready:
                continue
            try:
                chunk = os.read(master, 65536)
            except OSError as exc:
                if exc.errno == errno.EIO:
                    break
                raise
            if not chunk:
                break
            output += chunk
            if not sent and b"PROMPT>" in output:
                os.write(master, keys)
                sent = True
            if b"RESULT:" in output:
                break
        assert b"RESULT:" in output, output.decode(errors="replace")
        result = output.split(b"RESULT:", 1)[1].splitlines()[0]
        assert json.loads(result) == expected
        assert process.wait(timeout=2) == 0
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        os.close(master)
