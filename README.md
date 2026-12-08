# Django + 官方 Pi RPC Agent 通用后端

一个可扩展的 Agent 后端基线：Django ASGI / REST / SSE、官方 `@mariozechner/pi-coding-agent@0.73.1` 子进程、Python 工具，以及终端聊天客户端。默认包含读文件、列出文件、写文件三个离线示例，文件按用户隔离在 `var/files/` 中，不需要额外外部服务或数据源；实际对话仍需模型服务和 PostgreSQL。

Python 负责身份隔离、运行编排、工具执行和展示协议；Pi 负责模型循环、会话文件和上下文压缩。TS Extension 只负责工具桥接，不重复维护 Python 工具定义。没有网页前端。

## 快速启动

要求 Git、Conda / Python 3.12、Node.js 22.21.1，以及已创建并授权的 PostgreSQL 数据库。支持 Linux/macOS；单实例锁使用 `fcntl`。

```bash
git clone git@github.com:fbj-code/agent-base.git
cd agent-base
# 已有同名环境可跳过创建；先按自己的安装方式初始化 conda。
conda create --name agent --override-channels --channel conda-forge python=3.12 pip -y
conda activate agent
python -m pip install -r backend/requirements.txt
npm --prefix pi_runtime ci --no-audit --no-fund
[ -f settings/.env ] || cp settings/.env.example settings/.env
```

编辑 `settings/.env`：填写随机 `DJANGO_SECRET_KEY`、`API_TOKENS_JSON`、PostgreSQL `DB_*`，以及模型连接配置。OpenAI Chat Completions 兼容服务使用 `OPENAI_BASE_URL / OPENAI_MODEL / OPENAI_API_KEY`，地址通常以 `/v1` 结尾；直连供应商使用模板中的 `PI_PROVIDER / PI_MODEL` 和相应密钥。数据库管理员需预先创建 `agent_db` 并授权 `agent_user` 建表，迁移命令不会创建数据库本身。

```bash
# 在项目根目录、已激活 agent 环境时执行。
./scripts/manage.sh migrate
./scripts/manage.sh check
./scripts/start.sh
```

后端默认在前台监听 `127.0.0.1:8000`，Ctrl+C 停止。另开终端进入同一目录并聊天：

```bash
conda activate agent
export API_TOKEN='API_TOKENS_JSON 中的一个 token'
./scripts/chat.sh
# 或继续已有会话：
./scripts/chat.sh --session <session-id>
```

使用 `/new`、`/compact`、`/wait`、`/cancel`、`/help`、`/quit`。生成中 Ctrl+C 请求取消。终端支持输入编辑、历史输入和命令补全；常用耗时会直接显示，完整计时写入 `var/logs/chat-timing.log`。聊天、压缩和真实模型验收会消耗模型额度。

日常启动只需激活环境并运行 `./scripts/start.sh`。配置和提示词修改后重启；已有部署的 `.env` 不要覆盖。HTTP 身份认证与模型密钥互相独立；`API_TOKENS_JSON={"your-api-token":{"user_id":"demo"}}` 将客户端凭据绑定到用户。

## 框架分层

```text
settings/                  私有部署配置及可提交模板
backend/
  config/                  Django 配置与路由
  api/                     HTTP / SSE 与请求校验
  protocol/                应用事件和可扩展内容块契约
  services/                运行编排、事件转换、内容回放、恢复、计时
  agent/                   Pi 子进程、RPC、模型配置、内部审计
    prompts/system.md      通用角色与跨工具规则
  tools/
    base.py                工具与身份上下文契约、重名检查
    registry.py            显式模块注册、Schema / 参数校验
    results.py             模型结果、展示块与可预期错误
    examples/              不依赖外部服务的示例
  storage/                 PostgreSQL 持久化与事务
  tests/                   模拟协议与本地官方 Pi 验证
pi_runtime/                固定版本的官方 Pi 和薄 TS 桥接
scripts/                   管理、前台启动、聊天、验收脚本
var/                       本机运行文件、Pi 会话和日志，不入 Git
```

通用类型不导入注册表；协议层不导入 Django、Pi、工具或存储。工具结果与展示内容分开，新增展示类型可通过内容类型注册表接入。公开事件使用应用协议，客户端不解析 Pi 内部事件。Pi 审计保留在服务端，工具参数片段不逐 token 重复保存；文本增量按约 50 ms 合并后批量写入，边界、空闲和取消时刷新。

普通工具以 `Tool` 定义描述、参数 Schema 和异步实现，在自身包导出 `TOOLS`，再加入 `TOOL_MODULES` 显式列表。新增工具不需要修改运行编排、TS 桥接或提示词。提示词只维护通用行为，工具特有规则放在工具说明和 Schema 中。完整示例见 [工具接入](docs/tools.md) 和 [内容与事件协议](docs/content-blocks.md)。

## 协议升级

本次框架更新调整了对外 SSE：旧版 `pi.*` 展示事件不再公开，客户端需改用 `content.delta / content.block`、`tool.*`、`compaction.*`、`run.*`。终端客户端和验收脚本已同步升级。`run.created.content_schema_version` 和内容查询响应中的 `schema_version` 当前均为 `1`。

没有新增数据库模型或迁移。旧数据继续保留，但旧运行没有新内容事件时，`GET /api/runs/{id}/content` 返回空内容；不会自动把旧 Pi 审计转换为新内容。升级前请停止后端，并备份数据库和会话目录。

## 运行限制与维护

- 单个 ASGI worker、单个服务实例；不要用 `runserver`、`--reload` 或多个副本共享数据目录。服务启动持有排他文件锁。
- 同会话串行，不同会话受 Pi 进程上限控制。SSE 断开不取消运行；客户端通过事件 ID 重连，不重复提交消息。
- 工具上下文的用户身份来自服务端。内部调用还要匹配官方事件中的调用 ID、名称和参数；数据库唯一约束阻止重复执行。
- 工具取消和超时不能撤销已经完成的外部副作用。新工具需自行定义权限、幂等性及事务边界。
- 应用工具白名单不等于操作系统沙箱；Pi 子进程仍拥有运行账户权限。

Git 不保存 `.env`、依赖、数据库或 `var/`。备份必须同时包含 PostgreSQL 与 Pi 会话目录。默认运行数据为项目根目录的 `var/`，可用 `AGENT_DATA_DIR` / `PI_SESSION_DIR` 覆盖；不同部署应使用独立目录和数据库。

```bash
./scripts/manage.sh check
./scripts/manage.sh makemigrations --check --dry-run
python -m pip check
python -m pytest -c backend/pytest.ini backend/tests -q
python -m ruff check --select E,F,I,UP --ignore E501 --config 'src = ["backend"]' backend scripts
python -m ruff format --check --line-length 110 backend scripts
npm --prefix pi_runtime run typecheck
```

测试会由 Django 创建独立 `test_<DB_NAME>` 数据库，需要测试数据库创建权限；使用专用测试账号和环境。测试中的官方 Pi 使用本机脚本化模型服务，不调用外部模型。配置和验证方法见 [配置](settings/README.md)、[架构](docs/architecture.md)、[API](docs/api.md)、[终端](docs/chat.md)、[验证](docs/verification.md)。
