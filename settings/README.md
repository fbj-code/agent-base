# 部署配置

日常手工维护统一放在这个目录：

- `.env`：当前环境的真实配置，不提交仓库。
- `.env.example`：可提交的模板，不含真实密钥。

首次使用从模板复制；已有 `.env` 不要覆盖。Django 和命令行客户端都读取这里的 `.env`，已导出的环境变量优先。修改后重启后端。

常改的配置：

| 配置 | 作用 |
|---|---|
| `DJANGO_SECRET_KEY` | Django 内部签名密钥 |
| `API_TOKENS_JSON` | 后端访问 token → 用户映射 |
| `API_TOKEN`（可选） | 聊天客户端使用的访问 token，取上述映射中的一个 |
| `OPENAI_BASE_URL / OPENAI_MODEL / OPENAI_API_KEY` | OpenAI Chat Completions 兼容中转站 |
| `PI_PROVIDER / PI_MODEL` | 未使用中转配置时的模型供应商与模型 |
| `DB_HOST / DB_PORT / DB_NAME / DB_USER / DB_PASSWORD` | Agent 专用 PostgreSQL 数据库连接，默认库名 agent_db |
| `AGENT_DATA_DIR / PI_SESSION_DIR` | 运行数据目录、官方 Pi 会话目录 |
| `PI_MAX_PROCESSES / PI_*_TIMEOUT` | 并发容量和各类超时 |
| `PI_INTERNAL_BASE_URL` | 本机 Django 工具回调地址，不是模型中转地址 |

相对数据目录以项目根目录为基准，默认 `./var`。配置文件本身放在 settings/ 不会把数据目录变成 settings/var 或 backend/var。运行时的 Pi `settings.json/models.json` 由后端根据配置生成，无需手工修改。

## 默认值由所属模块维护

| 文件 | 负责的默认值和规则 |
|---|---|
| `backend/config/settings.py` | Django、数据库、路径、日志；统一加载 .env 和装配配置对象 |
| `backend/agent/config.py` | `AgentConfig`：Pi 进程上限、回收、RPC/关闭超时、回调地址、凭据白名单、模型解析 |
| `backend/services/config.py` | `ServiceConfig`：单次运行总超时、Python 工具超时 |

后端配置加载顺序：代码默认值 → settings/.env → 进程已有环境变量（优先）。Django 设置模块只加载一次 .env，并将解析结果放在 `AGENT_CONFIG` / `SERVICE_CONFIG` 中，传给 service/进程管理器。两个模块的 config.py 都是普通 Python，不导入 Django、不自行加载 .env，导入本身不会读取部署配置。

密钥和实际模型配置保留在私有 .env；未覆盖的选项可以省略，无需把所有默认值复制进来。模板按职责分组，高级选项默认以注释展示。现有 .env 中已设置的覆盖项仍然有效；本次整理没有删除或修改实际配置、密钥或数据。

修改 Python 默认值或 .env 后均需重启后端。配置对象在启动时确定，不支持运行中热更新。原来的 PI_* 环境变量名保持不变。

## 数据库边界

当前只配置 Agent 自身的 PostgreSQL `agent_db`，`DB_USER=cct_dm`，密码属于该账号，两个库使用同一账号时密码相同。`.env.example` 只保留这一套 DB_*；不写入真实密码。甲方业务库 `cct_dm` 尚未接入 Python 工具，当前无需第二套连接配置；接入时使用独立的业务数据库配置，不能把 Django 默认 DB_NAME 指向业务库。
