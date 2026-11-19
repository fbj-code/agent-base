# 验证范围

当前 PostgreSQL 切换验证：应用仅使用 `agent_db`，账号 `cct_dm`，不再使用 SQLite。**56 项测试在独立 PostgreSQL 测试库全部通过，无清理警告**；测试库已自动删除，包含真实官方 Pi + 本地模拟模型的工具桥接、压缩及恢复验证。Django check、迁移一致性、依赖检查、Ruff 和 TS 类型检查通过。正式服务已重启，REST 创建/查询与 PostgreSQL 实际记录一致；验证记录随后清理，四张应用表保持空。

本次按要求不导入历史数据：旧 SQLite、SQLite 备份、旧 Pi 会话和进程状态及演示客户端会话引用均已删除。`cct_dm` 业务库未执行任何写入或结构变更；未调用真实外部模型。以下为历次改动的验证记录，不代表仍保留旧数据。

先前用户身份简化验证：**56 项 pytest 全部通过（含用户隔离和已有数据迁移保留验证）**；数据库 migration、Django check、migration 一致性检查、ruff 检查/格式检查及 TS 类型检查通过。实际启动单 worker ASGI 服务，完成鉴权、创建会话、真实 Pi 就绪/恢复调用及优雅关闭，未发送模型请求。可按 README 命令重现。

`backend/tests/test_rpc.py` 使用可控真实子进程，覆盖响应乱序/关联、事件、Unicode JSONL、坏记录、迟到响应、stderr 与 EOF。`backend/tests/test_runtime.py` 覆盖接受和完成区别、同会话串行、不同会话并发、进程上限、空闲回收、超时、取消、会话映射、手动/自动压缩边界、SSE 断开、恢复与单 worker 锁。`backend/tests/test_tools_api.py` 验证 API 用户隔离、工具白名单、额外身份字段拒绝、参数验证、重复调用拒绝、超时与取消。

`backend/tests/test_official_pi.py` 使用**真实已安装的官方 Pi 0.73.1**及其 Extension/Agent/会话机制。模型端通过与生产相同的 OPENAI_* 配置解析和 models.json 生成链路，指向测试中绑定随机 loopback 端口的脚本化 OpenAI SSE 接口，不是外部模型，不消耗模型额度。Pi 的环境不带真实 provider 凭据。测试捕获实际工具 payload，触发 TS HTTP → Django → Python demo_echo，验证工具结果被 Pi 写入 JSONL；再次对话、官方 compact 落盘、关闭整个 service 并重新启动、官方 --session 恢复及续聊也在这个测试中执行。

这能验证协议和接线，不能证明真实模型会正确使用工具或生成有用的压缩摘要。**真实外部模型联调未执行**。

真实模型人工验收：

1. 在 `settings/.env` 设置可用的 `PI_PROVIDER`、该 provider 支持的 `PI_MODEL`，以及 `PI_CREDENTIAL_ENV` 明确允许的凭据。模型 ID 必须以你使用的 provider 当前配置为准，示例不保证你的账户有访问权限。
2. migrate 并按单 worker 命令启动。执行 `scripts/demo_client.py begin`，确认 run.accepted 后持续有事件、`tools.verified.names` 仅为 `[demo_echo]`、工具执行结束，再对话、压缩全部 succeeded。
3. 停止/重启服务，使用相同数据库及会话目录，执行 `scripts/demo_client.py resume`，核对 marker 和 echo 结果。模型回答的准确性需要人工检查，客户端只核对运行状态和工具事件。
4. 用另一个会话验证并发；取消长运行并查询 cancelled；强制终止服务后重启，旧活动运行应为 interrupted。不要期待在途工具重新执行。
5. 若 provider 的实际 payload 结构无法识别，运行会失败，需先补充该结构的无费用本地测试；不能删除工具白名单验证来声称联调成功。

Python 演示客户端与 curl 示例都走真实配置，可能产生模型费用。本地脚本化 provider 只存在于 tests，不作为产品中的 TS Agent 服务或新的 Agent 循环。

中转配置测试另覆盖优先级、缺失字段、非法 URL、密钥不落盘、凭据白名单及切换直连时清除旧配置。官方 Pi 本地测试断言实际请求的模型名与 Bearer 鉴权头，未访问外部中转站。

`backend/tests/test_chat_client.py` 使用 httpx MockTransport，不访问后端或真实模型，覆盖连续多轮使用相同会话、工具结果显示、手动压缩、SSE 断线按游标重连且不重复提交、Ctrl+C 取消等待终态、已有会话恢复/新会话，以及运行失败后继续输入。新增 5 项测试通过。

目录重组验证：`backend/tests/test_layout.py` 检查从其他工作目录加载配置时仍使用根目录 var/，并验证聊天/验收脚本入口。原配置文件、会话 JSONL 内容与 DB 映射保留；Pi 依赖位于 pi_runtime/node_modules/。启动和客户端入口统一在根目录 scripts/。Python 现使用 Conda `agent` 环境，依赖统一在 `backend/requirements.txt`，测试配置在 `backend/pytest.ini`。

重组后实际启动 scripts/start.sh，使用现有鉴权访问 REST 并恢复两个已有官方 Pi 会话；从 /tmp 启动 scripts/chat.sh 接回原会话并退出，未发送模型消息。原 settings/.env 内容、Pi 会话文件内容及数据库映射校验一致。

配置拆分验证：agent/config.py、services/config.py 独立导入不加载 Django、dotenv 或更改环境变量；测试覆盖代码默认值、环境覆盖、非法超时/回调地址及凭据白名单。以临时数据库和独立端口启动新的 ASGI 实例，通过新配置装配完成官方 Pi 就绪检查和优雅关闭，未发送模型请求；已有服务及私有 .env 未更改。

Conda/requirements 迁移验证：Miniconda 安装在 `/opt/miniconda3`，`agent` 环境使用 Python 3.12.16；按 `backend/requirements.txt` 安装后，54 项测试、pip check、Django check、migration 一致性检查、Ruff 和 TS 类型检查通过。新环境使用独立临时数据库和随机端口启动 ASGI，验证鉴权、会话创建、官方 Pi 就绪/恢复和优雅关闭，未发送模型请求。已删除 pyproject.toml、uv.lock 和 .python-version，pytest 配置迁入 pytest.ini；修正模块隔离测试的子进程工作目录，使项目根目录也可运行完整测试。原服务继续使用旧环境，未重启或删除其正在使用的 backend/.venv；下次按 README 激活 Conda 再启动即可切换。

`backend/tests/test_migrations.py` 在独立测试数据库中从初始结构升级，验证会话归属、Pi 文件映射、运行、事件和工具审计记录保留，实际表结构仅包含当前用户字段。

当前用户身份简化升级已在本地运行数据库执行，保留 5 个会话、18 次运行、2051 条事件和 2 条工具审计；Pi 会话文件内容未变。重启后按真实访问凭据检查会话与运行查询，未发送模型请求。
