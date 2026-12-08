"""Extension contracts do not require changes to runtime or a live model."""

import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from django.test import AsyncClient

from tools.base import Tool, merge_registries
from tools.registry import REGISTRY, load_tools, manifest


def test_explicit_modules_merge_export_and_reject_conflicts(monkeypatch):
    module = ModuleType("example_extension")
    original = REGISTRY["read_file"]
    tool = Tool("extension_echo", "An offline extension", original.schema, original.execute)
    module.TOOLS = {tool.name: tool}
    monkeypatch.setitem(sys.modules, module.__name__, module)
    loaded = load_tools(("tools.examples", module.__name__))
    assert set(loaded) == set(REGISTRY) | {tool.name}
    monkeypatch.setattr("tools.registry.REGISTRY", loaded)
    assert {"name": tool.name, "description": tool.description, "schema": tool.schema} in manifest()["tools"]
    with pytest.raises(ValueError, match="Duplicate tool names"):
        merge_registries(loaded, module.TOOLS)
    module.TOOLS = {"wrong_key": tool}
    with pytest.raises(ValueError, match="does not match"):
        load_tools((module.__name__,))


def test_base_contract_does_not_import_registry_or_runtime(tmp_path):
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import tools.base; assert 'tools.registry' not in sys.modules; assert 'django' not in sys.modules; assert 'services.runtime' not in sys.modules",
        ],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        cwd=tmp_path,
        check=True,
        timeout=10,
    )


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity"])
async def test_http_rejects_nonfinite_json_before_execution(service, actor, monkeypatch, number):
    monkeypatch.setattr("services.runtime._service", service)
    session = await service.create_session(actor)
    response = await AsyncClient().post(
        f"/api/sessions/{session['id']}/messages",
        data='{"message":' + number + "}",
        content_type="application/json",
        headers={"Authorization": "Bearer alice-token"},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_json"
