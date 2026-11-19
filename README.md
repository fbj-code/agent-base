# Django + 官方 Pi RPC Agent 后端

## 仓库用途

- [agent-base](https://github.com/fbj-code/agent-base)：保存当前通用后端基线，后续业务开发不向此仓库推送。
- [agent-cct](https://github.com/fbj-code/agent-cct)：从相同基线开始，持续提交具体业务代码。

## 从 GitHub 下载并启动

新机器需要先安装 Git、Conda、Node.js 22.21.1，并准备可连接的 PostgreSQL 数据库。支持 Linux/macOS。

```bash
# 下载通用基线；业务开发请改用 https://github.com/fbj-code/agent-cct.git
git clone https://github.com/fbj-code/agent-base.git
cd agent-base

# 若 agent 环境已存在，跳过创建命令。
conda create --name agent --override-channels --channel conda-forge python=3.12 pip -y
conda activate agent
python -m pip install -r backend/requirements.txt
npm --prefix pi_runtime ci --no-audit --no-fund

# 仅首次复制，不覆盖已有配置。
[ -f settings/.env ] || cp settings/.env.example settings/.env
```

启动前编辑 `settings/.env`：填写 `DJANGO_SECRET_KEY`、`API_TOKENS_JSON`、PostgreSQL 的 `DB_*`，以及模型的 `OPENAI_BASE_URL / OPENAI_MODEL / OPENAI_API_KEY`。使用直连供应商时按模板配置 `PI_PROVIDER / PI_MODEL` 和对应密钥。数据库管理员需提前创建 `DB_NAME` 对应的空数据库，并给 `DB_USER` 建表权限；迁移命令不会创建数据库本身。

在同一个终端、项目根目录执行：

```bash
./scripts/manage.sh migrate
./scripts/manage.sh check
./scripts/start.sh
```

服务默认监听 `http://127.0.0.1:8000`。保持该终端运行，另开终端进入同一项目目录并聊天：

```bash
conda activate agent
export API_TOKEN='填写 API_TOKENS_JSON 中的一个 token'
./scripts/chat.sh
```

聊天使用 `/quit` 退出；后端使用 Ctrl+C 停止。已有环境日常启动只需激活 `agent`、进入项目目录并执行 `./scripts/start.sh`。若终端尚不能使用 `conda activate`，先按自己的安装路径加载 Conda，例如 `source /opt/miniconda3/etc/profile.d/conda.sh`。

Git 仓库不包含真实 `settings/.env`、Python/Node 依赖或 `var/` 会话数据；重新克隆后需要安装依赖并填写配置。现有部署的 PostgreSQL 数据和 `var/` 必须单独备份。更多配置和运行限制见下文。

## 项目说明

通用 Agent 后端：Django ASGI / REST / SSE，官方 `@mariozechner/pi-coding-agent@0.73.1` 子进程，Python 工具。没有前端或具体业务。

这是原生 stdin/stdout JSONL RPC 集成。Python 负责权限、运行编排和工具；官方 Pi 负责 Agent 循环、上下文、会话持久化和压缩；TS 仅用于 Pi Extension 工具桥接。

## 目录与日常维护

```text
settings/                  手工维护的部署配置：.env、.env.example
backend/                   Python 后端及依赖
  config/                  Django 配置代码、路由、ASGI、统一配置装配
  api/                     REST、SSE、参数验证、内部工具 HTTP 接口
  services/                运行策略配置、会话/运行编排、权限、取消与恢复
  agent/                   Pi 配置默认值、模型解析、子进程、RPC 通信、事件转换
  tools/                   Python 工具定义、Schema 与实现
  storage/                 数据模型、迁移、持久化访问
  tests/                   无模型费用测试
  manage.py                Django 管理命令入口
  requirements.txt         Python 依赖及固定版本（含测试/检查工具）
  pytest.ini               测试配置
pi_runtime/                官方 Pi 依赖、薄 TS 扩展及类型检查配置
  extensions/bridge.ts     Python 工具桥接
  package.json             Pi / Node 依赖声明
  package-lock.json        Node 依赖锁文件
scripts/                   启动、数据库管理、聊天和流程验证入口
docs/                      架构、API、工具开发和验证说明
var/                       Pi 会话和运行时文件，需保留及备份
```

**日常修改模型、密钥、用户 token 和运行参数，只编辑 `settings/.env`。** 配置模板为 `settings/.env.example`，不放真实密钥。`backend/config/` 是处理配置的 Python 代码，通常不需要改。Pi 默认值与模型规则位于 `backend/agent/config.py`，运行/工具超时默认值位于 `backend/services/config.py`；`.env` 只需填写真实部署参数和需要覆盖的选项，详见 [配置组织](settings/README.md)。

Python 使用 Conda 的 `agent` 环境，本机安装在 `/opt/miniconda3/envs/agent/`，不在项目中创建虚拟环境。测试/检查缓存为 `.pytest_cache/`、`.ruff_cache/`；Node 依赖在 `pi_runtime/node_modules/`，不要手工编辑。`var/` 是持久化数据，不能当作缓存删除。

## 首次安装

要求 Conda、Python 3.12、Node.js 22.21.1；Node 版本提示文件为 `pi_runtime/.nvmrc`。支持 Linux/macOS（单实例文件锁使用 `fcntl`）。本机 Miniconda 位于 `/opt/miniconda3`；其他机器按实际安装位置调整下列激活命令。

Conda 管理 Python 环境，Python 包统一通过环境内的 pip 安装，依赖只维护在 `backend/requirements.txt`，不需要 uv、pyproject.toml 或 requirements-dev.txt。测试和检查工具也在同一文件中。

在项目根目录执行：

```bash
cd /opt/agent
source /opt/miniconda3/etc/profile.d/conda.sh
# 仅首次创建；本机已创建 agent，无需重复执行。
conda create --name agent --override-channels --channel conda-forge python=3.12 pip -y
conda activate agent
python -m pip install -r backend/requirements.txt
npm --prefix pi_runtime ci --no-audit --no-fund
# 仅首次安装时复制；已有配置不要覆盖。
[ -f settings/.env ] || cp settings/.env.example settings/.env
# 编辑 settings/.env：Django secret、访问 token、PostgreSQL 连接和模型凭据。
# 管理员预先创建空的 agent_db 并授权给 DB_USER。
./scripts/manage.sh migrate
./scripts/start.sh
```

`backend/requirements.txt` 固定 Python 直接及间接依赖版本，`pi_runtime/package-lock.json` 固定 Node 依赖。已有 `settings/.env` 和 `var/` 数据不需迁移。以后增加依赖时，在 `agent` 环境安装并更新 requirements 中的固定版本；更换环境可按同一文件重建。

如果 PyPI 下载较慢，可以临时使用镜像，不修改全局 pip 配置：

```bash
python -m pip install -i https://mirrors.aliyun.com/pypi/simple -r backend/requirements.txt
```

OpenAI Chat Completions 兼容中转站配置：

```dotenv
OPENAI_API_KEY=你的中转站密钥
OPENAI_BASE_URL=https://api.openlux.ai/v1
OPENAI_MODEL=deepseek-v4.1-flash
```

`OPENAI_BASE_URL` 非空时，中转配置优先于 `PI_PROVIDER/PI_MODEL`；不要在地址后追加 `/chat/completions`。默认 `PI_CREDENTIAL_ENV` 已包含 `OPENAI_API_KEY`，自行修改时需保留。未配置中转地址则使用原直连方式。

服务为每个 Pi 进程生成官方 `models.json`，仅保存密钥环境变量名，实际密钥只经进程环境传递。修改配置后重启后端。中转站必须支持流式响应和工具调用。`PI_INTERNAL_BASE_URL` 是 Django 工具回调地址，与中转站地址无关。

客户端访问凭据由配置中的 `API_TOKENS_JSON` 映射到用户，与模型密钥不同。第一版使用静态 Bearer token；接口不能自行指定用户身份。

每个会话归属于一个 `user_id`，会话列表、运行查询、SSE、取消和恢复均按该用户隔离；工具执行身份由服务端绑定。配置格式为 `API_TOKENS_JSON={"your-api-token":{"user_id":"demo"}}`。已有安装更新代码后先停止服务、执行 `./scripts/manage.sh migrate`，再重新启动；迁移保留现有会话、运行和 Pi 文件映射。

## 启动和聊天

日常只需两个终端：

```bash
# 终端一：后端
source /opt/miniconda3/etc/profile.d/conda.sh
conda activate agent
cd /opt/agent
./scripts/start.sh
```

```bash
# 终端二：聊天
source /opt/miniconda3/etc/profile.d/conda.sh
conda activate agent
cd /opt/agent
export API_TOKEN='与 settings/.env 中 API_TOKENS_JSON 的 token 一致'
./scripts/chat.sh
```

也可将客户端 `API_TOKEN` 写入 `settings/.env`，省去每次 export。连续输入文字、回车发送，回复流式显示；支持 `/new`、`/compact`、`/wait`、`/cancel`、`/quit`。生成过程中 Ctrl+C 请求取消。退出后继续原会话：

```bash
./scripts/chat.sh --session 此前显示的会话ID
```

更多见 [聊天说明](docs/chat.md)、[curl/API](docs/api.md)、[架构与 RPC 映射](docs/architecture.md)。真实对话和压缩会产生模型费用。

启动脚本使用单 ASGI worker 并启用 lifespan，等价于：

```bash
cd /opt/agent/backend
python -m uvicorn config.asgi:application \
  --host 127.0.0.1 --port 8000 --workers 1 --lifespan on \
  --timeout-graceful-shutdown 30
```

不能使用 Django runserver、多 worker、多个副本或 `--reload` 共享会话。服务对数据目录加排他锁，内部工具回调必须指向这个 worker；改端口需同步改 `PI_INTERNAL_BASE_URL` 和客户端 `--url`。

应用数据使用 PostgreSQL `agent_db`，通过 `settings/.env` 的 `DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD` 连接；甲方数据中台 `cct_dm` 是独立业务数据库，本项目迁移只操作 `agent_db`。不再使用 SQLite。Pi 会话仍在 `var/pi-sessions/`，该目录保存对话与压缩记录。备份需同时包含 PostgreSQL 数据库和 Pi 会话目录；只保留 `var/` 不能恢复整个系统。

同会话只允许一个活跃运行，冲突返回 409；不同会话可并发，受进程数上限约束。SSE 断开不取消运行，支持游标重连。重启后的在途运行标为 interrupted，不重放工具；已完成上下文通过官方 Pi 会话文件恢复。

## 管理和验证

以下命令在项目根目录、已激活 `agent` 环境时执行；脚本使用当前环境的 Python，不会自动安装依赖或切换环境。

```bash
./scripts/manage.sh check
./scripts/manage.sh migrate
./scripts/manage.sh makemigrations --check --dry-run
python -m pip check
python -m pytest -c backend/pytest.ini backend/tests -q
python -m ruff check --select E,F,I,UP --ignore E501 --config 'src = ["backend"]' backend scripts
python -m ruff format --check --line-length 110 backend scripts
npm --prefix pi_runtime run typecheck
```

固定流程验收脚本仍保留，日常聊天不需要运行：

```bash
./scripts/demo.sh begin
# 停止/重启后端后：
./scripts/demo.sh resume
```

基础测试不消耗模型费用。官方 Pi 测试使用本地脚本化模型，验证真实工具 payload、HTTP 桥接、文件持久化、压缩和重启恢复；本次目录整理未调用外部模型。详见 [验证说明](docs/verification.md)、[协议依据](docs/protocol.md)、[新增工具](docs/tools.md)。

禁用工具和资源自动加载是应用能力限制，不构成操作系统沙箱。Pi 进程仍拥有运行账户的系统权限。

## PostgreSQL 验证与备份

测试使用 Django 自动创建和删除的独立 `test_agent_db`，不会清空正式库；测试账号需要建测试数据库的权限。数据库迁移测试也只操作测试库。配置 `DB_NAME` 时请使用 Agent 专用库，不要指向甲方业务库。

查看应用库：

```bash
/opt/pgsql/pgsql-14.18/bin/psql -h 127.0.0.1 -p 5432 -U cct_dm -d agent_db -W
```

进入后使用 `\dt`、`\d storage_session` 查看表结构。备份示例（交互输入密码）：

```bash
/opt/pgsql/pgsql-14.18/bin/pg_dump -h 127.0.0.1 -p 5432 -U cct_dm -d agent_db -W -Fc -f agent_db.dump
```
