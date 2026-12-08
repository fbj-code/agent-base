"""Small file tools scoped to a server-owned, per-user workspace."""

import asyncio
import hashlib
import os
import stat
import uuid
from contextlib import contextmanager
from pathlib import PurePosixPath

from tools.base import Tool, ToolContext
from tools.results import ToolError

MAX_BYTES = 128 * 1024
MAX_ENTRIES = 200
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _parts(value):
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "\\" in value:
        raise ToolError("invalid_path", "请使用工作区内的相对路径，不允许上级目录或符号链接。")
    return path.parts


def _check_cancelled(context):
    if context.cancelled.is_set():
        raise asyncio.CancelledError


@contextmanager
def _directory(context, parts):
    # Resolve deployment settings only when executing, not when loading metadata.
    from django.conf import settings

    user_key = hashlib.sha256(context.user_id.encode("utf-8")).hexdigest()
    root = settings.DATA_DIR / "files" / user_key
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(root, DIRECTORY_FLAGS)
    try:
        for part in parts:
            child = os.open(part, DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _read(arguments, context):
    parts = _parts(arguments["path"])
    if not parts:
        raise ToolError("invalid_path", "请提供文件路径。")
    with _directory(context, parts[:-1]) as parent:
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ToolError("invalid_file", "只能读取普通文件。")
            data = source.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ToolError("file_too_large", "文件超过 128 KiB，无法通过此示例工具读取。")
    return {"path": str(PurePosixPath(arguments["path"])), "content": data.decode("utf-8")}


def _list(arguments, context):
    with _directory(context, _parts(arguments["path"])) as directory:
        entries = []
        with os.scandir(directory) as iterator:
            for entry in iterator:
                if len(entries) == MAX_ENTRIES:
                    break
                kind = (
                    "symlink"
                    if entry.is_symlink()
                    else "directory"
                    if entry.is_dir(follow_symlinks=False)
                    else "file"
                    if entry.is_file(follow_symlinks=False)
                    else "other"
                )
                entries.append({"name": entry.name, "type": kind})
            else:
                return {
                    "path": arguments["path"],
                    "entries": sorted(entries, key=lambda e: e["name"]),
                    "truncated": False,
                }
    return {"path": arguments["path"], "entries": sorted(entries, key=lambda e: e["name"]), "truncated": True}


def _write(arguments, context):
    parts = _parts(arguments["path"])
    if not parts:
        raise ToolError("invalid_path", "请提供文件路径。")
    data = arguments["content"].encode("utf-8")
    if len(data) > MAX_BYTES:
        raise ToolError("file_too_large", "内容超过 128 KiB。")
    with _directory(context, parts[:-1]) as parent:
        try:
            existing = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            existing = None
        if existing is not None and not stat.S_ISREG(existing.st_mode):
            raise ToolError("invalid_file", "只能写入普通文件，不允许符号链接。")
        temporary = ".write-" + uuid.uuid4().hex
        try:
            fd = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent
            )
            with os.fdopen(fd, "wb") as target:
                target.write(data)
            _check_cancelled(context)
            os.replace(temporary, parts[-1], src_dir_fd=parent, dst_dir_fd=parent)
        finally:
            try:
                os.unlink(temporary, dir_fd=parent)
            except FileNotFoundError:
                pass
    return {"path": str(PurePosixPath(arguments["path"])), "bytes_written": len(data)}


async def _execute(operation, arguments, context):
    _check_cancelled(context)
    try:
        return await asyncio.to_thread(operation, arguments, context)
    except UnicodeError:
        raise ToolError("invalid_encoding", "只支持有效的 UTF-8 文本。") from None
    except FileNotFoundError:
        raise ToolError("not_found", "文件或父目录不存在。") from None
    except OSError:
        raise ToolError("file_access_error", "无法访问该路径，请检查文件类型、路径和权限。") from None


async def read_file(arguments: dict, context: ToolContext) -> dict:
    return await _execute(_read, arguments, context)


async def list_files(arguments: dict, context: ToolContext) -> dict:
    return await _execute(_list, arguments, context)


async def write_file(arguments: dict, context: ToolContext) -> dict:
    return await _execute(_write, arguments, context)


PATH = {
    "type": "string",
    "minLength": 1,
    "maxLength": 1024,
    "description": "当前用户文件工作区内的相对路径。",
}


def _schema(properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


TOOLS = {
    "read_file": Tool(
        "read_file",
        "读取当前用户工作区内的 UTF-8 文本文件，上限 128 KiB，不读取工作区外的文件或符号链接。",
        _schema({"path": PATH}),
        read_file,
    ),
    "list_files": Tool(
        "list_files",
        "列出当前用户工作区某目录的直接子项；根目录传 .。最多返回 200 项，truncated 表示未列完；不递归、不跟随符号链接。",
        _schema({"path": PATH}),
        list_files,
    ),
    "write_file": Tool(
        "write_file",
        "在当前用户工作区创建或覆盖 UTF-8 文本文件，父目录必须已存在；不允许符号链接。内容最多 32768 个字符。",
        _schema({"path": PATH, "content": {"type": "string", "maxLength": 32768}}),
        write_file,
    ),
}
