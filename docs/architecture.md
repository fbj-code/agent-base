# 架构与协议映射

Python 分层代码统一在 `backend/`；部署参数放在 `settings/.env`，Pi 依赖和薄扩展在 `pi_runtime/`。模块依赖关系保持不变。

```mermaid
flowchart LR
    C[HTTP 客户端] --> A[api: REST / SSE]
    A --> S[services: 权限与用例]
    S --> D[storage: Django ORM]
    S --> M[agent: ProcessManager / RpcClient]
    M <-->|stdin / stdout JSONL| P[官方 Pi 进程]
    P --> F[官方会话 JSONL]
    P --> X[受控 Pi Extension]
    X -->|loopback HTTP + 进程凭据| I[api: internal/tools/execute]
    I --> S
    S --> T[tools: Python registry / 实现]
```

Python 依赖方向：`config → api → services → agent / storage / tools`。`agent` 不导入 Django、services 或 storage；`tools` 不导入 Django 或 services；`storage` 不依赖 services。HTTP 回调形成运行时调用链，代码模块没有循环依赖。视图只验证和调用 service，不接触子进程。service 选择权限及事务用例；repository 执行短事务，不在数据库事务中等待模型或 HTTP。

| Django API | service 方法 | 官方 RPC 命令 | 官方 Pi 事件与结果 |
|---|---|---|---|
| POST /api/sessions | create_session | 延迟启动，无 RPC | DB 新建归属；不创建第二套对话 |
| GET /api/sessions、/:id | list_sessions / get_session | 无 | 查询授权后的元数据 |
| POST /api/sessions/:id/messages | submit → _execute → _message | get_commands、set_auto_retry、set_auto_compaction、get_state、prompt | agent_start、message_*、tool_execution_*、turn_*、agent_end、compaction_* |
| GET /api/runs/:id | get_run | 无 | DB 运行状态 |
| GET /api/runs/:id/events | stream | 无 | 官方事件的审计投影 + run.*；支持重放 |
| POST /api/runs/:id/cancel | cancel → _execute 清理 | abort，然后关闭 stdin | 取消 Python 工具，停止/关闭进程，run.finished |
| POST /api/sessions/:id/restore | restore → _prepare | CLI --session；get_state 等准备命令 | session_start 在 Extension 内验证；get_state 核对 sessionFile/sessionId |
| POST /api/sessions/:id/compact | submit → _execute → _compact | compact | compaction_start/end；最终 compact 响应决定本次手动压缩完成 |
| PATCH /api/sessions/:id | configure | 当前空闲进程关闭；下次准备 set_auto_compaction | DB 保存期望开关，重新应用后验证映射 |
| POST /internal/tools/execute | execute_tool | 无；扩展 execute 发 HTTP | tool_execution_start/end 包围 Python 工具执行 |

`bridge.ready`、`bridge.provider_tools` 是本项目放进官方 `extension_ui_request` / `notify` 的 JSON 内容，**不是 Pi 新增 RPC 事件类型**。`run.created/accepted/finished`、`tools.verified` 是 Django 的应用事件。

## 接受与完成

`POST messages` 的 202 表示运行已在 Django 创建。之后 `run.accepted` 表示官方 `prompt` 的对应 ID 返回成功；这不是运行完成。

0.73.1 的 `AgentSession._processAgentEvent` 先发送 `agent_end`，再检查压缩。阈值压缩在它之后发 `compaction_start/end`；溢出压缩结束可能带 `willRetry: true`，然后延迟继续 Agent。service 因此同时跟踪 agent_end、压缩与继续状态，以 `get_state` 的关联响应作为收尾屏障，再检查已排队事件和 `isStreaming/isCompacting`。`willRetry` 未迎来下一轮时不会提前完成。自动网络重试由 `set_auto_retry(false)` 明确关闭，保留 Pi 原生压缩/溢出继续；若出现意外 auto_retry_start 则失败并关闭进程。Provider 内部网络行为仍受运行总超时约束。

手动压缩等待 `compact` 响应，不把 `compaction_start` 当作完成。assistant `stopReason: error/aborted`、RPC 拒绝、坏 JSON、退出及超时都会产生非成功运行。最终 `run.finished` 写入后再提交终态，SSE 读者不会因为看到终态而漏掉最后事件。

## 进程与并发

每个活跃会话独占 Pi 进程，空闲会话可保留到 `PI_IDLE_SECONDS`。同会话不排队，直接 409；数据库部分唯一约束也防止同时创建两个非终态运行。进程上限为 `PI_MAX_PROCESSES`，不足时先回收最久空闲进程，全部忙碌则失败。不同会话在同一 asyncio 事件循环并发。

RPC 读取任务持续读取 stdout：仅 LF 分帧，保留 JSON 字符串里的 U+2028/U+2029；response 按 ID 和命令名匹配，事件没有命令 ID，依赖会话串行绑定运行。stderr 单独持续记录。超时响应会被丢弃，不会转成事件。事件队列和单行大小有界，协议错误触发失败清理。

关闭先取消运行和 Python 工具，尝试官方 `abort`，关闭 stdin（官方 EOF 关闭机制）；超时依次 SIGTERM、SIGKILL 并 wait。手动压缩的 `abort` 并不提供独立压缩取消命令，最终由关闭官方运行时/有界终止完成。SSE 消费任务不持有运行任务的生命周期。ASGI shutdown 将未完成运行标为 interrupted。

第一版使用进程内活动状态和不可持久化的进程凭据；没有 Redis/Celery。独立进程不能共享这些状态，数据库行约束不能替代跨 worker 的进程所有权和回调路由。排他文件锁提供同一数据目录的启动防误用；不同数据目录仍不能安全地共享同一数据库/会话目录。横向扩展需要专门的会话所有权、路由与事件方案，本版本不提供。

## 数据权威与恢复

Pi JSONL 是对话和压缩记录唯一权威来源。DB 保存 Session(归属/文件映射/配置)、Run(状态)、RunEvent(不可编辑审计投影)、ToolCall(调用审计)。事件投影省略完整 message 和压缩摘要，不能用作第二套上下文。工具结果也可能包含敏感数据，需按部署要求管理审计保留期限。

Pi 在第一条 assistant 记录前推迟创建文件，因此新建/恢复空会话不承诺稳定的 Pi ID，只有已落盘文件才绑定映射。完成轮次后核对官方文件 header、路径和 session ID。恢复只接受 DB 映射的私有文件，用 `--session` 打开；文件丢失、header 不匹配、官方返回不同映射时拒绝，避免 Pi 对损坏 header 自动新建会话导致静默丢上下文。

启动恢复把旧 queued/running/cancelling 标为 interrupted，旧运行中的 ToolCall 同样标为 interrupted。官方文件可能保留中断前已经写入的记录；服务不修改/回滚它们，也不重放工具，不承诺在途操作或外部副作用的恢复。未来有副作用的工具必须自己设计幂等性。

配置默认值按职责放在 agent/config.py、services/config.py，都是不依赖 Django 的普通 Python 配置对象。Django config/settings.py 统一加载部署环境并装配 AGENT_CONFIG、SERVICE_CONFIG；service 接收运行策略对象，ProcessManager 接收 Pi 配置对象。各模块不单独读取 .env，密钥保留在 settings/.env，通过进程环境传给 Pi。

## 用户身份

系统只区分用户，`Actor` 仅包含 `user_id`。会话归属、运行和事件访问由服务端身份检查，工具上下文携带同一用户身份。`user_id` 在本系统中应唯一标识一个用户；多个 token 映射到同一 `user_id` 时代表同一个用户，可访问其同一组会话。

## PostgreSQL 存储

应用表由 Django 在独立的 `agent_db` 中管理，通过 `DB_*` 环境变量连接；不使用 SQLite。数据中台 `cct_dm` 不参与 Django migrations。Pi 上下文继续保存在配置的会话文件目录中，数据库只保存映射和审计；迁移数据库不会把 Pi 文件转换为数据库消息表。ASGI 使用短连接（CONN_MAX_AGE=0），仍需单 worker。
