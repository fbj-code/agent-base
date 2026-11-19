# REST、SSE 与 curl

路径不带尾斜杠。所有对外接口都要求 Bearer token；user 来自 `settings/.env` 的服务端映射。未知 JSON 字段拒绝，不接受 `user_id`、`session_file`、RPC 类型或任意工具列表。

```bash
export BASE=http://127.0.0.1:8000
export API_TOKEN='替换为 API_TOKENS_JSON 中的 token'

# 1. 创建/查询会话
SESSION=$(curl -fsS "$BASE/api/sessions" \
  -H "Authorization: Bearer $API_TOKEN" -H 'Content-Type: application/json' \
  -d '{"auto_compaction":true}')
SID=$(python -c 'import json,sys; print(json.load(sys.stdin)["id"])' <<< "$SESSION")
curl -fsS "$BASE/api/sessions/$SID" -H "Authorization: Bearer $API_TOKEN"
curl -fsS "$BASE/api/sessions" -H "Authorization: Bearer $API_TOKEN"

# 2. 提交消息；202 是 Django 已创建运行，Pi 接受与最终完成是后续事件
RUN=$(curl -fsS "$BASE/api/sessions/$SID/messages" \
  -H "Authorization: Bearer $API_TOKEN" -H 'Content-Type: application/json' \
  -d '{"message":"Remember marker ALPHA-42. Call demo_echo with text exactly hello, and report its result."}')
RID=$(python -c 'import json,sys; print(json.load(sys.stdin)["id"])' <<< "$RUN")

# 3. SSE：读到 run.finished 后连接关闭。模型决定是否调用 demo_echo。
curl -fNsS "$BASE/api/runs/$RID/events" -H "Authorization: Bearer $API_TOKEN"
curl -fsS "$BASE/api/runs/$RID" -H "Authorization: Bearer $API_TOKEN"

# 断线重连：把 123 替换为最后收到的 SSE id。也支持 ?after=123。
curl -fNsS "$BASE/api/runs/$RID/events" \
  -H "Authorization: Bearer $API_TOKEN" -H 'Last-Event-ID: 123'

# 4. 再次对话；需等待上一运行终态。
RUN=$(curl -fsS "$BASE/api/sessions/$SID/messages" \
  -H "Authorization: Bearer $API_TOKEN" -H 'Content-Type: application/json' \
  -d '{"message":"What marker did I give you, and what did demo_echo return?"}')
RID=$(python -c 'import json,sys; print(json.load(sys.stdin)["id"])' <<< "$RUN")
curl -fNsS "$BASE/api/runs/$RID/events" -H "Authorization: Bearer $API_TOKEN"

# 5. 手动压缩也创建一个运行，可能调用模型。
RUN=$(curl -fsS "$BASE/api/sessions/$SID/compact" \
  -H "Authorization: Bearer $API_TOKEN" -H 'Content-Type: application/json' \
  -d '{"instructions":"Preserve the marker and echo result."}')
RID=$(python -c 'import json,sys; print(json.load(sys.stdin)["id"])' <<< "$RUN")
curl -fNsS "$BASE/api/runs/$RID/events" -H "Authorization: Bearer $API_TOKEN"

# 6. 在服务终端 Ctrl+C，再运行 ./scripts/start.sh。
# 同一 shell 保留 SID，或重新设置此前会话 ID；数据目录不变。
curl -fsS "$BASE/api/sessions/$SID/restore" \
  -H "Authorization: Bearer $API_TOKEN" -H 'Content-Type: application/json' -d '{}'
RUN=$(curl -fsS "$BASE/api/sessions/$SID/messages" \
  -H "Authorization: Bearer $API_TOKEN" -H 'Content-Type: application/json' \
  -d '{"message":"Continue: what marker and echo result do you remember?"}')
RID=$(python -c 'import json,sys; print(json.load(sys.stdin)["id"])' <<< "$RUN")
curl -fNsS "$BASE/api/runs/$RID/events" -H "Authorization: Bearer $API_TOKEN"
```

修改自动压缩开关（必须空闲；保存后回收旧进程，下次使用官方 `set_auto_compaction` 应用）：

```bash
curl -fsS -X PATCH "$BASE/api/sessions/$SID" \
  -H "Authorization: Bearer $API_TOKEN" -H 'Content-Type: application/json' \
  -d '{"auto_compaction":false}'
```

取消一个正在执行的运行：

```bash
curl -fsS "$BASE/api/runs/$RID/cancel" \
  -H "Authorization: Bearer $API_TOKEN" -H 'Content-Type: application/json' -d '{}'
```

返回 202 代表已请求取消，继续查询运行直至终态。对终态重复取消保持终态。取消会传递到 Python 工具，并关闭会话进程；后续消息从已落盘的官方会话重新启动。

状态：`queued → running → succeeded/failed/timed_out`；取消路径为 `cancelling → cancelled`；关闭/重启遗留为 `interrupted`。创建运行返回 `{id, session_id, kind, status, error, created_at, finished_at}`。同会话有运行返回 409；无权限会话/运行返回 404；无凭据 401；无效请求 422；错误统一为 `{"ok":false,"error":{"code":"...","message":"..."}}`。

SSE 的 `id` 是数据库单调递增事件 ID，允许有间隔。原生事件转换为 `pi.*`；`message_update` 的 data 只保留 `{type, delta, contentIndex}`，文本增量对应 `type=text_delta`。`run.accepted`、`run.finished`、`tools.verified` 为应用事件。活跃时每 15 秒发注释心跳，服务端禁用缓冲；反向代理也需关闭 SSE 缓冲和配置足够长的读取超时。终态运行可以完整重放，`Last-Event-ID` 优先于 query cursor。

没有对外“任意执行工具”接口。内部 `/internal/tools/execute` 的 token 由服务端为 Pi 进程随机生成，不是用户 API token，也不放进提示词或工具参数。只能执行当前活跃运行通过官方事件宣布的允许工具调用。curl 演示工具调用通过模型触发，不能手工伪造调用身份。
