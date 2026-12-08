# REST / SSE API

客户端携带 `Authorization: Bearer <token>`，token 由 `API_TOKENS_JSON` 绑定 `user_id`。未认证返回 401，其他用户的资源返回 404；请求体不接受未知字段。错误格式为 `{"error":{"code":"...","message":"..."}}`。JSON 不接受 NaN / Infinity，单请求上限 64 KiB。

| 方法 | 路径 | 请求 / 结果 |
|---|---|---|
| POST | `/api/sessions` | `{}` 或 `{"auto_compaction":true}`；201 会话 |
| GET | `/api/sessions` | 当前用户的会话列表 |
| GET | `/api/sessions/{id}` | 会话元数据 |
| PATCH | `/api/sessions/{id}` | `{"auto_compaction":false}`；仅空闲会话可更改 |
| POST | `/api/sessions/{id}/messages` | `{"message":"hello"}`；202 运行 |
| POST | `/api/sessions/{id}/compact` | `{}` 或 `{"instructions":"保留关键事实"}`；202 运行 |
| POST | `/api/sessions/{id}/restore` | `{}`；恢复 Pi 会话映射 |
| GET | `/api/runs/{id}` | 状态、错误、时间及会话 ID |
| POST | `/api/runs/{id}/cancel` | `{}`；请求取消，仍需等待终态 |
| GET | `/api/runs/{id}/events` | 应用协议 SSE，支持 Last-Event-ID 或 `?after=<id>` |
| GET | `/api/runs/{id}/content` | 当前已持久化展示内容快照 |

运行状态：queued、running、cancelling、succeeded、failed、cancelled、timed_out、interrupted。同会话已有活跃运行返回 409。客户端提交连接断开时，消息可能已被接收；不得直接自动重发。

```bash
export API_TOKEN='your-api-token'
curl -H "Authorization: Bearer $API_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{}' http://127.0.0.1:8000/api/sessions
# 用返回的会话 id：
curl -H "Authorization: Bearer $API_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"message":"List files in the workspace root"}' \
  http://127.0.0.1:8000/api/sessions/SESSION_ID/messages
# 用返回的运行 id；连接断开不取消运行：
curl -N -H "Authorization: Bearer $API_TOKEN" \
  http://127.0.0.1:8000/api/runs/RUN_ID/events
```

SSE 每条包含 `id / event / data`，无事件时发送注释心跳。事件 ID 可不连续；保存最后已处理 ID 并重连，不能假设是逐运行连续编号。客户端只处理公开的应用事件，不依赖 Pi 原始结构。事件列表及内容查询示例见 [内容与事件协议](content-blocks.md)。

内部 `/internal/tools/execute` 只接受子进程的独立随机凭据和 `{name,arguments,call_id}`；客户端 token 无效。必须匹配本轮官方工具事件、名称、参数及调用 ID，不提供面向用户的任意工具/RPC 执行端点。
