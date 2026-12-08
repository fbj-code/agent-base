import asyncio

import pytest

from tools.base import ToolContext
from tools.examples.files import MAX_BYTES
from tools.registry import REGISTRY
from tools.results import ToolError


@pytest.fixture
def file_context(runtime_settings):
    return ToolContext("alice", "session", "run", asyncio.Event())


async def call(name, args, context):
    return await REGISTRY[name].execute(args, context)


async def test_write_read_list_overwrite_and_user_isolation(file_context):
    alice = file_context
    bob = ToolContext("bob", "session", "run", asyncio.Event())
    assert (await call("list_files", {"path": "."}, alice))["entries"] == []
    content = "你好，文件！\n"
    result = await call("write_file", {"path": "example.txt", "content": content}, alice)
    assert result == {"path": "example.txt", "bytes_written": len(content.encode())}
    assert await call("read_file", {"path": "example.txt"}, alice) == {
        "path": "example.txt",
        "content": content,
    }
    assert (await call("list_files", {"path": "."}, alice))["entries"] == [
        {"name": "example.txt", "type": "file"}
    ]
    assert (await call("list_files", {"path": "."}, bob))["entries"] == []
    with pytest.raises(ToolError, match="不存在"):
        await call("read_file", {"path": "example.txt"}, bob)
    await call("write_file", {"path": "example.txt", "content": "updated"}, alice)
    assert (await call("read_file", {"path": "example.txt"}, alice))["content"] == "updated"
    assert (await call("list_files", {"path": "."}, alice))["entries"] == [
        {"name": "example.txt", "type": "file"}
    ]


@pytest.mark.parametrize("name", ["read_file", "write_file", "list_files"])
@pytest.mark.parametrize("path", ["../secret", "/etc/passwd", "folder/../../secret", "..\\secret"])
async def test_paths_cannot_escape_workspace(file_context, name, path):
    args = {"path": path}
    if name == "write_file":
        args["content"] = "changed"
    with pytest.raises(ToolError) as error:
        await call(name, args, file_context)
    assert error.value.code == "invalid_path"


async def test_symlinks_cannot_read_write_or_list_external_files(file_context, runtime_settings, tmp_path):
    await call("write_file", {"path": "local.txt", "content": "local"}, file_context)
    workspace = next((runtime_settings.DATA_DIR / "files").iterdir())
    outside = tmp_path / "private"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("private")
    (workspace / "link.txt").symlink_to(secret)
    (workspace / "linked-dir").symlink_to(outside, target_is_directory=True)
    for name, args in [
        ("read_file", {"path": "link.txt"}),
        ("write_file", {"path": "link.txt", "content": "changed"}),
        ("list_files", {"path": "linked-dir"}),
        ("write_file", {"path": "linked-dir/new.txt", "content": "changed"}),
    ]:
        with pytest.raises(ToolError):
            await call(name, args, file_context)
    assert secret.read_text() == "private"
    assert not (outside / "new.txt").exists()


async def test_binary_oversized_missing_files_and_listing_limit(file_context, runtime_settings):
    await call("list_files", {"path": "."}, file_context)
    workspace = next((runtime_settings.DATA_DIR / "files").iterdir())
    (workspace / "binary").write_bytes(b"\xff")
    (workspace / "large").write_bytes(b"x" * (MAX_BYTES + 1))
    for name, code in [("binary", "invalid_encoding"), ("large", "file_too_large"), ("missing", "not_found")]:
        with pytest.raises(ToolError) as error:
            await call("read_file", {"path": name}, file_context)
        assert error.value.code == code
    for i in range(201):
        (workspace / f"entry-{i}").touch()
    listed = await call("list_files", {"path": "."}, file_context)
    assert listed["truncated"] and len(listed["entries"]) == 200


async def test_pre_cancelled_write_has_no_side_effect(file_context, runtime_settings):
    file_context.cancelled.set()
    with pytest.raises(asyncio.CancelledError):
        await call("write_file", {"path": "never.txt", "content": "no"}, file_context)
    assert not (runtime_settings.DATA_DIR / "files").exists()
