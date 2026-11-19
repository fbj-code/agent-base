#!/usr/bin/env python3
"""Interactive terminal chat over the existing Django REST/SSE API."""

import argparse
import json
import os
import sys
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

TERMINAL = {"succeeded", "failed", "cancelled", "timed_out", "interrupted"}
HELP = "命令：/new 新会话，/compact 压缩，/wait 继续读取，/cancel 取消当前运行，/help 帮助，/quit 退出"


class ChatClient:
    def __init__(self, client, session_id=None):
        self.client = client
        self.session_id = session_id
        self.run_id = None
        self.cursor = "0"
        self.line_open = False

    def request(self, method, path, body=None):
        response = self.client.request(method, path, json=body)
        response.raise_for_status()
        return response.json()

    def notice(self, text):
        if self.line_open:
            print()
            self.line_open = False
        print(text, flush=True)

    def open_session(self):
        if self.session_id:
            self.request("POST", f"/api/sessions/{self.session_id}/restore", {})
        else:
            self.session_id = self.request("POST", "/api/sessions", {})["id"]
        self.notice(f"会话：{self.session_id}")
        self.notice(f"下次继续：./scripts/chat.sh --session {self.session_id}")

    def render(self, event, data):
        if event == "pi.message_update" and data.get("type") == "text_delta":
            if not self.line_open:
                print("Agent：", end="", flush=True)
                self.line_open = True
            print(data.get("delta", ""), end="", flush=True)
        elif event == "pi.message_end" and data.get("role") == "assistant":
            if self.line_open:
                print()
                self.line_open = False
        elif event == "pi.tool_execution_start":
            self.notice(
                f"[工具 {data.get('toolName')} 开始] {json.dumps(data.get('args', {}), ensure_ascii=False)}"
            )
        elif event == "pi.tool_execution_end":
            status = "失败" if data.get("isError") else "完成"
            result = data.get("result", {})
            content = " ".join(
                c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"
            )
            self.notice(f"[工具 {data.get('toolName')} {status}] {content}")
        elif event == "pi.compaction_start":
            self.notice("[正在压缩上下文…]")
        elif event == "pi.compaction_end":
            self.notice("[压缩失败] " + data["errorMessage"] if data.get("errorMessage") else "[压缩结束]")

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
        operation = self.request("POST", f"/api/sessions/{self.session_id}/{suffix}", payload)
        self.run_id, self.cursor = operation["id"], "0"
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
        self.notice(HELP)
        while True:
            try:
                text = input("\n你：").strip()
                if not text:
                    continue
                if text == "/quit":
                    break
                if text == "/help":
                    self.notice(HELP)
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
    args = parser.parse_args()
    if not args.token:
        parser.error("请设置 API_TOKEN，值与后端 API_TOKENS_JSON 中的 token 一致")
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
