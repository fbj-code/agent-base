#!/usr/bin/env python3
"""Interactive terminal chat over the existing Django REST/SSE API."""

import argparse
import json
import logging
import logging.handlers
import os
import sys
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

TERMINAL = {"succeeded", "failed", "cancelled", "timed_out", "interrupted"}
HELP = "命令：/new 新会话，/compact 压缩，/wait 继续读取，/cancel 取消当前运行，/help 帮助，/quit 退出"
EDITING_HELP = "编辑：↑↓ 历史输入，←→ 移动光标，Home/End 行首行尾，Tab 补全命令，Ctrl+U 清空光标前内容"
COMMANDS = ("/new", "/compact", "/wait", "/cancel", "/help", "/quit")
TIMING_LABELS = {
    "prepare": "准备运行环境",
    "model": "模型响应",
    "tool": "工具调用",
    "compaction": "上下文压缩",
    "total": "运行总耗时（服务端）",
}
timing_log = logging.getLogger("chat.timing")


def configure_terminal_input():
    """Enable line editing for real terminals; keep pipes and tests as plain input."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return
    try:
        import readline
    except ImportError:
        return

    readline.set_auto_history(True)
    readline.set_completer_delims(" \t\n")

    def complete(text, state):
        matches = [command for command in COMMANDS if command.startswith(text)]
        return matches[state] if state < len(matches) else None

    readline.set_completer(complete)
    if "libedit" in (readline.__doc__ or ""):
        readline.parse_and_bind("bind -e")
        readline.parse_and_bind("bind ^I rl_complete")
    else:
        for binding in (
            "set editing-mode emacs",
            "tab: complete",
            '"\\C-h": backward-delete-char',
            '"\\C-?": backward-delete-char',
            '"\\e[3~": delete-char',
            '"\\e[A": previous-history',
            '"\\e[B": next-history',
            '"\\e[C": forward-char',
            '"\\e[D": backward-char',
            '"\\eOA": previous-history',
            '"\\eOB": next-history',
            '"\\eOC": forward-char',
            '"\\eOD": backward-char',
            '"\\e[H": beginning-of-line',
            '"\\e[F": end-of-line',
            '"\\eOH": beginning-of-line',
            '"\\eOF": end-of-line',
            '"\\e[1~": beginning-of-line',
            '"\\e[4~": end-of-line',
        ):
            readline.parse_and_bind(binding)


class ChatClient:
    def __init__(self, client, session_id=None):
        self.client = client
        self.session_id = session_id
        self.run_id = None
        self.cursor = "0"
        self.line_open = False
        self.content_blocks = {}

    def render_content(self, event, data):
        block_id = data["id"]
        previous = self.content_blocks.get(block_id, {})
        if data["type"] == "text":
            old_text = previous.get("text", "")
            text = old_text + data["delta"] if event == "content.delta" else data["text"]
            remaining = text[len(old_text) :] if text.startswith(old_text) else text
            if remaining:
                if not self.line_open:
                    print("Agent：", end="", flush=True)
                    self.line_open = True
                print(remaining, end="", flush=True)
            self.content_blocks[block_id] = {"type": "text", "text": text}
            if event == "content.block" and self.line_open:
                print()
                self.line_open = False
            return
        if previous == data:
            return
        self.content_blocks[block_id] = data
        self.notice(f"[内容] 暂不支持在终端展示 {data['type']}")

    def request(self, method, path, body=None):
        response = self.client.request(method, path, json=body)
        response.raise_for_status()
        return response.json()

    def notice(self, text):
        if self.line_open:
            print()
            self.line_open = False
        print(text, flush=True)

    def show_timing(self, data):
        timing_log.info(
            json.dumps({"session_id": self.session_id, "run_id": self.run_id, **data}, ensure_ascii=False)
        )
        if data["stage"] not in TIMING_LABELS:
            return
        label = TIMING_LABELS[data["stage"]]
        if "round" in data:
            label += f" 第 {data['round']} 轮"
        if "tool_name" in data:
            label += f" {data['tool_name']}（{data['call_id']}）"
        status = "" if data.get("status") == "succeeded" else f"，{data.get('status')}"
        self.notice(f"[耗时] {label}：{data['duration_ms'] / 1000:.3f}s{status}")

    def open_session(self):
        started_at = time.monotonic()
        if self.session_id:
            self.request("POST", f"/api/sessions/{self.session_id}/restore", {})
        else:
            self.session_id = self.request("POST", "/api/sessions", {})["id"]
        self.notice(f"会话：{self.session_id}")
        self.notice(f"下次继续：./scripts/chat.sh --session {self.session_id}")
        self.show_timing(
            {
                "stage": "session_open",
                "duration_ms": (time.monotonic() - started_at) * 1000,
                "status": "succeeded",
            }
        )

    def render(self, event, data):
        if event in {"content.delta", "content.block"}:
            self.render_content(event, data)
        elif event == "run.timing":
            self.show_timing(data)
        elif event == "tool.started":
            self.notice(f"[工具 {data['tool_name']} 开始]")
        elif event == "tool.finished":
            labels = {"succeeded": "完成", "failed": "失败", "cancelled": "取消", "interrupted": "中断"}
            status = labels.get(data["status"], data["status"])
            error = (data.get("error") or {}).get("message", "")
            self.notice(f"[工具 {data['tool_name']} {status}]" + (f" {error}" if error else ""))
        elif event == "compaction.started":
            self.notice("[正在压缩上下文…]")
        elif event == "compaction.finished":
            error = (data.get("error") or {}).get("message", "")
            if data["status"] == "failed":
                self.notice("[压缩失败] " + error)
            elif data["status"] == "cancelled":
                self.notice("[压缩取消]")
            else:
                self.notice("[压缩结束]")
        elif event == "run.finished" and self.line_open:
            print()
            self.line_open = False

    def read_events(self):
        # Preserve the cursor across reconnects; never resubmit a user message.
        event, data, record_id = "", [], None
        with self.client.stream(
            "GET", f"/api/runs/{self.run_id}/events", headers={"Last-Event-ID": self.cursor}
        ) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if line.startswith("event:"):
                    event = line[6:].lstrip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip())
                elif line.startswith("id:"):
                    record_id = line[3:].strip()
                elif not line:
                    if data:
                        self.render(event, json.loads("\n".join(data)))
                    if record_id is not None:
                        self.cursor = record_id
                    event, data, record_id = "", [], None

    def wait(self):
        if not self.run_id:
            self.notice("没有等待中的运行。")
            return
        self.read_events()
        result = self.request("GET", f"/api/runs/{self.run_id}")
        if result["status"] not in TERMINAL:
            self.notice("运行仍在继续，输入 /wait 继续读取，或 /cancel 取消。")
            return
        if result["status"] != "succeeded":
            error = result.get("error") or {}
            self.notice(f"[运行 {result['status']}] {error.get('message', '')}")
        self.run_id = None
        self.cursor = "0"

    def submit(self, suffix, payload):
        if self.run_id:
            self.notice("上一运行尚未确认结束，请输入 /wait 或 /cancel。")
            return
        started_at = time.monotonic()
        try:
            operation = self.request("POST", f"/api/sessions/{self.session_id}/{suffix}", payload)
        except httpx.HTTPError:
            self.show_timing(
                {
                    "stage": "http_submit",
                    "duration_ms": (time.monotonic() - started_at) * 1000,
                    "status": "failed",
                }
            )
            raise
        self.run_id, self.cursor = operation["id"], "0"
        self.content_blocks.clear()
        self.show_timing(
            {
                "stage": "http_submit",
                "duration_ms": (time.monotonic() - started_at) * 1000,
                "status": "succeeded",
            }
        )
        self.notice("[等待回复…]" if suffix == "messages" else "[请求压缩…]")
        self.wait()

    def cancel(self):
        if not self.run_id:
            self.notice("没有等待中的运行。")
            return
        self.request("POST", f"/api/runs/{self.run_id}/cancel", {})
        self.notice("[已请求取消，等待结束…]")
        # A cancellation response is acceptance only. Do not enable a new turn yet.
        for _ in range(100):
            result = self.request("GET", f"/api/runs/{self.run_id}")
            if result["status"] in TERMINAL:
                self.notice(f"[运行 {result['status']}]")
                self.run_id, self.cursor = None, "0"
                return
            time.sleep(0.1)
        self.notice("取消仍在处理中，稍后输入 /wait。")

    def loop(self):
        configure_terminal_input()
        self.notice(HELP)
        if sys.stdin.isatty() and sys.stdout.isatty():
            self.notice(EDITING_HELP)
        while True:
            try:
                text = input("\n你：").strip()
                if not text:
                    continue
                if text == "/quit":
                    break
                if text == "/help":
                    self.notice(HELP)
                    self.notice(EDITING_HELP)
                elif text == "/wait":
                    self.wait()
                elif text == "/cancel":
                    self.cancel()
                elif text == "/new":
                    if self.run_id:
                        self.notice("请先 /wait 等待完成或 /cancel 取消，再新建会话。")
                    else:
                        self.session_id = None
                        self.open_session()
                elif text == "/compact" or text.startswith("/compact "):
                    self.submit("compact", {"instructions": text[len("/compact") :].strip()})
                else:
                    self.submit("messages", {"message": text})
            except EOFError:
                break
            except KeyboardInterrupt:
                self.notice("\n[中断]")
                if not self.run_id:
                    break
                try:
                    self.cancel()
                except (httpx.HTTPError, KeyboardInterrupt) as exc:
                    self.report_error(exc)
            except httpx.HTTPError as exc:
                self.report_error(exc)
        if self.run_id:
            self.notice(f"运行 {self.run_id} 仍可能在后台继续；退出客户端不会隐式取消。")
        self.notice(f"已退出。会话 ID：{self.session_id}")

    def report_error(self, exc):
        if isinstance(exc, httpx.HTTPStatusError):
            try:
                detail = exc.response.json().get("error", {}).get("message", "")
            except ValueError:
                detail = ""
            self.notice(f"请求失败（HTTP {exc.response.status_code}）：{detail}")
        else:
            self.notice("连接中断或请求超时，请检查后端和网络。")
        if self.run_id:
            self.notice(f"运行 ID：{self.run_id}；输入 /wait 重连，或 /cancel 取消。消息不会自动重发。")
        else:
            self.notice("如提交时连接中断，消息可能已被接收；请先查询运行状态，再决定是否重发。")


def main():
    load_dotenv(Path(__file__).resolve().parent.parent / "settings/.env", override=False)
    parser = argparse.ArgumentParser(description="连续对话客户端；流式显示回复和工具结果")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--token", default=os.environ.get("API_TOKEN"))
    parser.add_argument("--session", help="继续已有会话的 ID；省略则创建新会话")
    parser.add_argument(
        "--timing-log",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "var/logs/chat-timing.log",
        help="耗时日志路径（默认 var/logs/chat-timing.log）",
    )
    args = parser.parse_args()
    if not args.token:
        parser.error("请设置 API_TOKEN，值与后端 API_TOKENS_JSON 中的 token 一致")
    args.timing_log.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        args.timing_log, maxBytes=10 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    timing_log.addHandler(handler)
    timing_log.setLevel(logging.INFO)
    timing_log.propagate = False
    with httpx.Client(
        base_url=args.url,
        headers={"Authorization": f"Bearer {args.token}"},
        timeout=httpx.Timeout(30, read=60),
    ) as client:
        chat = ChatClient(client, args.session)
        try:
            chat.open_session()
        except httpx.HTTPError as exc:
            chat.report_error(exc)
            return 1
        chat.loop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
