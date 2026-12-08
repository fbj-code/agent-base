# 终端连续聊天

激活 Python 环境，在项目根目录的一个终端运行 `./scripts/start.sh`，另一个终端执行：

```bash
conda activate agent
cd /opt/agent-base
export API_TOKEN='API_TOKENS_JSON 中的一个 token'
./scripts/chat.sh
```

客户端也读取私有 `settings/.env` 中的 `API_TOKEN`。它与模型 API Key 不同，客户端不会自行选择用户身份。

| 输入 | 行为 |
|---|---|
| 普通文字 | 提交一轮消息并读取流式输出 |
| `/new` | 新建会话，不删除旧会话 |
| `/compact` 或 `/compact 保留关键事实` | 请求官方上下文压缩，可能产生模型费用 |
| `/wait` | 按已保存的事件游标继续读取运行 |
| `/cancel` 或生成中 Ctrl+C | 请求取消，等待终态后再允许下一轮 |
| `/help` | 显示命令和输入编辑帮助 |
| `/quit` 或空闲时 Ctrl+C / Ctrl+D | 退出客户端，不隐式取消后台运行 |

真实终端支持方向键编辑、历史输入、Home/End 和 Tab 命令补全；管道输入保持普通逐行模式。`--session <id>` 使用原用户 token 恢复会话，`--url` 可指定后端地址。

客户端只消费应用协议。文本按块 ID 更新，完整块不会将已显示增量重复输出；工具只展示名称和状态，完整模型工具结果不从内部审计打印。未知内容类型给出提示，需要网页或其他客户端实现相应渲染。

准备、模型、工具、压缩和总耗时显示在终端；首个输出等待、HTTP 提交、保存等细项记录到 `var/logs/chat-timing.log`。可用 `--timing-log <path>` 覆盖位置，日志按 10 MiB 轮转，保留三份。

SSE 断开不取消运行。用 `/wait` 续读，不重发消息；运行未确认结束前不能发送下一轮。若提交 HTTP 请求中断且未取得运行 ID，应先查询状态，不盲目重发。客户端不维护第二套模型对话历史，重启服务时需保留数据库和 Pi 会话目录。

`./scripts/demo.sh begin`、重启后 `./scripts/demo.sh resume` 用于真实模型手工验收，检查标记记忆、demo_echo、压缩和恢复；会消耗模型额度。日常使用聊天客户端即可。
