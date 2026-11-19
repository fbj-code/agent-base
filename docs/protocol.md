# 固定版本与官方接口核查

实现前读取官方 npm 包内文档、已安装包的 `.d.ts` / 实现，并实际执行 CLI。固定 `@mariozechner/pi-coding-agent@0.73.1`；没有更改 node_modules 或 Pi 源码。npm 当前对该旧命名空间提示迁移到 `@earendil-works`；此项目为保持已核对的协议和类型，明确锁定这个官方发行版本，迁移需重新核查及跑协议测试，不能无锁升级。

来源：

- [官方仓库](https://github.com/badlogic/pi-mono/tree/v0.73.1/packages/coding-agent)
- [npm 官方发行包](https://www.npmjs.com/package/@mariozechner/pi-coding-agent/v/0.73.1)
- [官方 RPC 文档](https://github.com/badlogic/pi-mono/blob/v0.73.1/packages/coding-agent/docs/rpc.md)
- [官方 Extensions 文档](https://github.com/badlogic/pi-mono/blob/v0.73.1/packages/coding-agent/docs/extensions.md)
- [官方 Models 文档](https://github.com/badlogic/pi-mono/blob/v0.73.1/packages/coding-agent/docs/models.md)

安装后的具体核查文件（相对 pi_runtime/node_modules/@mariozechner/pi-coding-agent/）：

| 文件 | 本实现核查的事实 |
|---|---|
| docs/rpc.md | JSONL LF 分帧、ID 关联、prompt 接受语义、abort/get_state/compact/set_auto_compaction |
| dist/modes/rpc/rpc-types.d.ts、rpc-mode.js | prompt 先 preflight response、compact await 后 response、并发处理 stdin 命令、get_state 实际字段、EOF/SIGTERM 关闭 |
| dist/cli/args.d.ts、args.js；实际 --help | --no-builtin-tools、--no-context-files、--no-extensions + 显式 -e、资源禁用、--session、--system-prompt、--offline |
| dist/core/extensions/types.d.ts | registerTool、execute 五参数、set/getActiveTools、session_start、tool_call、before_provider_request、ctx.ui.notify |
| dist/core/agent-session.js | agent_end 先发出、后检查压缩；compaction_end.willRetry 后延迟 continue；abort 不等于所有压缩取消 |
| dist/core/session-manager.js | 第一条 assistant 前延迟落盘、getSessionFile、官方 --session 恢复、header 缺失会自动创建新会话 |
| dist/core/resource-loader.js | 禁用发现仍允许显式 extension；noContextFiles 禁止 AGENTS/CLAUDE 自动加载 |
| dist/core/system-prompt.js | customPrompt 替换默认编程角色；资源禁用后不会附加项目上下文 |
| dist/core/sdk.js | noTools=builtin 保留扩展工具；before_provider_request 位于 provider payload 构造之后 |

CLI 实测版本和帮助输出保存在 `docs/evidence/`。这个版本通过输出保护机制将 `console.log` 重定向到 stderr，`--version` 和 `--help` 的输出都在 stderr；运行时 stdout 只按 RPC JSONL 处理。不要把 stderr 诊断混入协议流。

TypeBox 使用固定的 `typebox@1.1.24`，与所装官方接口一致，使用 `Type.Object/Array/String/Number/Integer/Boolean` 做转换。没有假设旧版本的 `@sinclair/typebox` API。TS 类型检查直接对已安装官方包执行。

依赖固定版本：Python `backend/requirements.txt`（直接及间接依赖）、Node `pi_runtime/package-lock.json`；Django 5.2.19、uvicorn 0.38.0，Node 22.21.1、Python 3.12。Conda 管理 `agent` Python 环境，环境内 pip 按 requirements 安装。Node 版本提示文件位于 `pi_runtime/.nvmrc`，启动会校验实际 Pi CLI 版本。

## OpenAI 兼容中转配置

`backend/agent/config.py` 将 `OPENAI_BASE_URL + OPENAI_MODEL + OPENAI_API_KEY` 解析为固定 provider `openai-relay`，并生成官方 `models.json` 的 `baseUrl/api/apiKey/models`。`api` 固定为 `openai-completions`（Chat Completions）；`apiKey` 是字面变量名 `OPENAI_API_KEY`，由官方 Pi 解析进程环境中的值。

`backend/config/settings.py` 统一加载 `settings/.env` 后调用模块的 `AgentConfig.from_env` / `ServiceConfig.from_env` 解析并校验配置；`backend/services/runtime.py` 将配置传给 `ProcessManager`；`backend/agent/manager.py` 每次创建子进程前原子写入权限 0600 的 `models.json`，并通过现有凭据白名单传递密钥。退出中转模式后下次启动会写入空配置，清除之前的中转定义。已有空闲子进程不热更新，改配置后重启后端。

中转配置优先于 `PI_PROVIDER/PI_MODEL`；未配置 BASE_URL 时保留原直连模式。模型或密钥缺失、孤立的 OPENAI_MODEL、非法 URL 会在配置加载时报错，错误信息不回显 URL 或密钥。模型未声明的 contextWindow/maxTokens 使用固定版本 Pi 的官方默认值（128000/16384），它们不是对中转站真实能力的保证；准确限额应在后续配置扩展中按供应商文档明确设置。
