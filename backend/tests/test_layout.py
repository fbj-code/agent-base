"""Verify relocated entry points and CWD-independent data/config paths."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_backend_settings_resolve_root_paths_from_another_directory(tmp_path):
    env = {
        **os.environ,
        "AGENT_DATA_DIR": "./var",
        "PI_SESSION_DIR": "./var/pi-sessions",
        "OPENAI_BASE_URL": "",
        "OPENAI_MODEL": "",
        "DJANGO_SECRET_KEY": "test-only-secret",
        "API_TOKENS_JSON": "{}",
    }
    script = (
        "import json,sys; sys.path.insert(0,sys.argv[1]); "
        "from config import settings as s; "
        "print(json.dumps([str(s.PROJECT_ROOT),str(s.DATA_DIR),str(s.PI_SESSION_DIR),str(s.PI_RUNTIME_DIR)]))"
    )
    result = subprocess.run(
        [sys.executable, "-c", script, str(ROOT / "backend")],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(result.stdout) == [
        str(ROOT),
        str(ROOT / "var"),
        str(ROOT / "var/pi-sessions"),
        str(ROOT / "pi_runtime"),
    ]


def test_client_entrypoints_work_outside_project_root(tmp_path):
    for name in ("chat.sh", "demo.sh"):
        result = subprocess.run(
            [str(ROOT / "scripts" / name), "--help"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        assert "usage:" in result.stdout
        assert not (tmp_path / "var").exists()


@pytest.mark.parametrize("value", ["", "'invalid-secret-value'", "{invalid-secret-value}"])
def test_invalid_token_environment_identifies_source_without_leaking_value(value, tmp_path):
    result = subprocess.run(
        [sys.executable, "-c", "from config import settings"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(ROOT / "backend"), "API_TOKENS_JSON": value},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert "来源：环境变量" in result.stderr
    assert "unset API_TOKENS_JSON" in result.stderr
    assert "invalid-secret-value" not in result.stderr


def test_system_prompt_loads_from_file_outside_project_root(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "from agent.manager import SYSTEM_PROMPT; print(SYSTEM_PROMPT, end='')",
            str(ROOT / "backend"),
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    expected = (ROOT / "backend/agent/prompts/system.md").read_text(encoding="utf-8").strip()
    assert result.stdout == expected
    assert expected.startswith("You are a general-purpose AI assistant")
