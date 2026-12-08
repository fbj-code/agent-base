# Agent-Base：基于 Pi 与 Python 的通用 Agent 后端开发模板

Agent-Base 面向 AI Agent 开发者，提供可复用的后端工程基础，降低从零搭建 Agent 应用的成本。开发者可以在已有的会话管理、工具执行、流式接口和持久化机制上接入自己的业务能力，快速启动并持续扩展 Agent 应用。

本次首次发布提供 Django ASGI 后端、官方 Pi RPC 运行时、Python 工具扩展机制和终端聊天客户端。默认系统提示词为中文，附带读文件、列出文件、写文件三个示例，便于验证完整调用链路。

## 产品定位

Agent-Base 适用于希望用 Python 实现工具与业务逻辑、通过 HTTP 接入客户端，并保留 Agent 运行过程可观测性的开发者。它既可以作为新项目的起点，也可以作为理解 Agent 后端分层设计的参考。

框架关注一条完整的工程链路：接收用户消息、绑定身份与会话、调度 Agent、执行受控工具、向客户端流式反馈，并在服务重启后恢复已保存的上下文。具体业务的数据源、权限规则和操作逻辑由应用开发者实现。

| 首次发布能力 | 作用 |
|---|---|
| 会话与运行管理 | 区分会话和单次运行，提供提交、查询、取消、压缩与恢复接口 |
| Python 工具扩展 | 统一工具定义、参数校验、显式注册、执行上下文和错误返回 |
| 流式应用协议 | 通过 SSE 传输正文、工具进度、压缩进度和运行状态 |
| 内容回放与展示扩展 | 从持久化事件重建内容，支持注册新的结构化内容类型 |
| 身份隔离 | 将访问 token 绑定到用户，按用户隔离会话、运行和示例文件 |
| 持久化与中断恢复 | PostgreSQL 保存运行记录，Pi 保存模型会话；重启后标记未完成运行 |
| 运行可观测性 | 记录模型、工具、压缩、准备和保存等阶段的耗时 |
| 终端演示客户端 | 支持连续对话、流式显示、取消、重连、输入编辑和历史输入 |

## 框架设计

### 整体架构

系统围绕两条链路组织：客户端通过 REST 提交请求、通过 SSE 接收事件；Python 后端通过 RPC 调度 Pi，Pi 内的扩展再通过内部 HTTP 调用 Python 工具。PostgreSQL 保存应用运行记录，Pi 会话文件保存模型上下文与压缩历史。

<p align="center">
  <img src="docs/images/architecture.png" alt="Agent-Base 技术架构：客户端、Python 后端、Pi 运行时与工具桥接" width="850">
</p>

### Pi 负责 Agent 循环，Python 负责应用后端

Agent-Base 通过 stdin/stdout JSONL RPC 启动官方 `@mariozechner/pi-coding-agent` 子进程。模型调用、工具调用循环、上下文管理、会话文件和压缩由 Pi 处理；Django 与 Python 负责对外接口、身份绑定、运行调度、工具实现和持久化访问。

TypeScript Extension 是两者之间的薄桥接层：读取 Python 导出的工具清单，向 Pi 注册工具，再将执行请求回调到 Python。工具名称、描述和参数 Schema 在 Python 中维护，新增普通工具无需再写一套 TypeScript 定义。

### 一次工具调用如何完成

Python 向 Pi 发送 `prompt` 命令后，Pi 先确认接收，再向模型发起请求。模型选择工具时，Pi 调用进程内的 `bridge.ts`，由它回调 Django 内部接口执行 Python 工具，并把结果转换为 Pi 的工具结果格式；随后 Pi 携带结果继续请求模型，直到本轮结束。

<p align="center">
  <img src="docs/images/python-pi-sequence.png" alt="Python 与 Pi 交互时序：命令接收、模型请求、工具回调与结果返回" width="850">
</p>

图中的 `demo_echo` 代表一次示例工具调用；当前版本使用 `read_file`、`list_files`、`write_file`，交互流程相同。图中省略了中间的流式事件，实际执行时 Python 会持续接收 Pi 事件并转换为对外应用事件；接收命令的 `response` 仅表示请求已接受，不表示运行完成。

### 以契约连接各层

- **工具契约**：`Tool` 定义描述、Schema 和执行函数，`ToolContext` 注入服务端身份、会话、运行和取消信号。模块通过 `TOOLS` 汇总，在代码中显式注册，并检查名称冲突。
- **应用协议**：客户端消费 `run.*`、`content.*`、`tool.*`、`compaction.*` 事件，无需理解 Pi 的内部事件结构。当前内容协议版本为 `1`，默认展示类型为文本。
- **工具结果与展示内容分离**：普通工具返回字典；需要结构化展示时，可通过 `ToolResult` 分别提供模型结果和客户端内容块。新类型通过 Schema 注册，目标客户端实现对应渲染。
- **存储契约**：数据库负责记录与事务，服务层负责构造事件。工具状态、结果和配套展示事件同事务提交；历史内容由事件投影得到。

工具类型可以独立导入，协议层不依赖 Django、Pi、工具或数据库。扩展普通工具无需修改运行编排；助手角色与跨工具规则放在独立提示词文件中，工具特有规则放在工具定义里。

### 执行与恢复有明确语义

每个会话同一时刻只允许一个活跃运行，不同会话可以并发，受 Pi 进程容量限制。提交接口返回 `202` 表示接收请求，执行结果以运行终态为准。

SSE 订阅与执行任务独立：断开连接不会取消运行，客户端可使用事件 ID 续读。正文增量短暂合并后批量保存，在内容边界、空闲和退出时刷新；完整内容可通过查询接口回放。

工具调用同时核对进程凭据及官方事件中的调用 ID、名称和参数，避免仅凭 HTTP 请求执行工具。运行超时或取消会传递到工具任务；服务重启后，遗留运行及工具被标记为 `interrupted`，不会自动重放已执行的操作。

## 系统边界

首次发布采用适合开发和单实例部署的运行模型，下列边界需要在应用设计时考虑：

| 边界 | 当前行为与扩展责任 |
|---|---|
| 交付范围 | 提供后端模板和终端客户端；网页、移动端、业务页面及其渲染由开发者接入 |
| 认证与授权 | 使用静态 Bearer token 到 `user_id` 的映射；不包含账号注册、登录平台或完整角色权限系统。业务资源授权需在工具内实现 |
| 并发与部署 | 一个 ASGI worker、一个服务实例；以进程内编排和数据目录文件锁协调，不包含分布式任务队列或多实例调度 |
| 持久化 | PostgreSQL 与 Pi 会话文件共同构成恢复所需数据；只备份其中一项不能恢复完整系统 |
| 取消与重试 | 取消和超时不保证撤销已完成的外部副作用；幂等性、补偿和业务事务需由工具实现 |
| 工具与系统权限 | 工具白名单、参数校验和示例文件路径约束属于应用层控制；运行进程仍具有操作系统账户权限，不构成 OS 沙箱 |
| 扩展加载 | 从代码显式注册工具及内容类型，重启后生效；不提供客户端动态上传工具、执行任意 RPC 或加载扩展的接口 |
| 模型兼容性 | 使用 Pi 支持的供应商配置或 OpenAI Chat Completions 兼容服务；目标模型仍需具备工具调用、流式响应能力，并验证实际兼容性 |
| 数据与展示 | 工具作者负责返回数据的权限、规模与敏感信息处理；目标客户端负责新增内容类型的渲染 |

用于生产应用时，应结合部署环境补充 TLS、网络访问控制、凭据管理、资源限制及备份策略。默认启动脚本监听本机地址；对外服务的接入方式由部署者配置。

## 快速开始

### 1. 准备环境并安装依赖

要求 Git、Python 3.12、Node.js 22.21.1，以及 PostgreSQL。脚本面向 Linux/macOS，单实例锁使用 `fcntl`；下面使用 Conda 管理 Python 环境，也可使用自己的 Python 环境。

```bash
git clone https://github.com/fbj-code/agent-base.git
cd agent-base

# 已有环境可跳过创建；先按安装方式初始化 conda。
conda create --name agent --override-channels --channel conda-forge python=3.12 pip -y
conda activate agent
python -m pip install -r backend/requirements.txt
npm --prefix pi_runtime ci --no-audit --no-fund

# 仅首次复制，保留已有私有配置。
[ -f settings/.env ] || cp settings/.env.example settings/.env
```

当前固定使用官方 Pi `0.73.1`，Python 依赖与 Node 锁文件随仓库维护。

### 2. 配置数据库、模型和访问凭据

编辑 `settings/.env`，至少填写：

| 配置 | 用途 |
|---|---|
| `DJANGO_SECRET_KEY` | 自行生成的随机签名密钥 |
| `API_TOKENS_JSON` | 访问 token 与用户映射，例如 `{"your-api-token":{"user_id":"demo"}}` |
| `DB_HOST / DB_PORT / DB_NAME / DB_USER / DB_PASSWORD` | Agent 应用自身的 PostgreSQL 连接 |
| `OPENAI_BASE_URL / OPENAI_MODEL / OPENAI_API_KEY` | 使用 OpenAI Chat Completions 兼容服务时的模型连接 |

数据库管理员需预先创建应用数据库并给连接账号建表权限，模板默认库名和账号为 `agent_db / agent_user`。迁移命令只创建应用表，不创建数据库本身。

使用直连供应商时，保持 `OPENAI_BASE_URL` 为空，按模板设置 `PI_PROVIDER / PI_MODEL` 与对应密钥。模型服务地址通常以 `/v1` 结尾，不追加 `/chat/completions`。客户端访问 token 与模型 API Key 是两套不同凭据。

### 3. 初始化并启动后端

在项目根目录、已激活 Python 环境时执行：

```bash
./scripts/manage.sh migrate
./scripts/manage.sh check
./scripts/start.sh
```

启动脚本在前台监听 `http://127.0.0.1:8000`，使用 Ctrl+C 停止。不要使用 Django `runserver`、Uvicorn `--reload` 或多 worker 共享同一运行环境。修改监听端口时，需同步调整 `PI_INTERNAL_BASE_URL` 和客户端地址。

### 4. 开始对话

另开终端，进入同一项目目录并激活环境：

```bash
conda activate agent
export API_TOKEN='API_TOKENS_JSON 中的一个 token'
./scripts/chat.sh

# 继续已有会话：
./scripts/chat.sh --session <session-id>
```

可以尝试：“请写入一个演示文本文件，列出工作区文件，再读取刚才的文件。”示例文件按用户隔离存放在 `var/files/`，默认不会读写项目源码与私有配置。示例用于体验工具调用链路，实际能力与参数以当前工具定义为准。

客户端支持 `/new`、`/compact`、`/wait`、`/cancel`、`/help`、`/quit`，生成中 Ctrl+C 请求取消。常用耗时直接显示，完整计时写入 `var/logs/chat-timing.log`。真实对话与上下文压缩会消耗配置的模型额度。

## 目录与扩展入口

```text
settings/                  私有部署配置和可公开模板
backend/
  config/                  Django 配置与路由
  api/                     HTTP / SSE 与请求校验
  protocol/                应用事件和可扩展内容块契约
  services/                运行编排、事件转换、内容回放、恢复、计时
  agent/                   Pi 子进程、RPC、模型配置和内部审计
    prompts/system.md      中文系统提示词
  tools/
    base.py                工具与执行上下文契约
    registry.py            显式模块注册、Schema 与参数校验
    results.py             模型结果、展示内容和可预期错误
    examples/              文件操作示例
  storage/                 数据模型、迁移和持久化访问
  tests/                   单元、接口、运行与官方 Pi 集成测试
pi_runtime/                固定版本的 Pi 依赖和薄 TS 桥接
scripts/                   管理、启动、聊天和演示入口
var/                       本机运行文件、示例文件、Pi 会话和日志
```

开发自己的应用时，通常从三个入口开始：

1. 修改 `backend/agent/prompts/system.md`，定义助手角色、回答风格和跨工具规则。
2. 实现 Python 工具，在模块中导出 `TOOLS`，加入 `tools/registry.py` 的 `TOOL_MODULES`。参数 Schema 是 Python 与 Pi 桥接共同使用的定义来源。
3. 通过 REST / SSE 接入客户端；需要新展示形式时，登记内容类型 Schema，并实现客户端渲染。

配置、提示词和工具注册在启动时加载，修改后需重启。更多内容见 [工具扩展契约](docs/tools.md)、[内容与事件协议](docs/content-blocks.md)、[API](docs/api.md) 和 [架构设计](docs/architecture.md)。

## 数据维护与验证

Git 不保存真实 `.env`、依赖目录、数据库和 `var/`。默认运行数据目录为项目根目录下的 `var/`，可通过 `AGENT_DATA_DIR / PI_SESSION_DIR` 覆盖。独立部署应使用独立数据库和数据目录，备份需要同时包含 PostgreSQL 与 Pi 会话文件。

安装依赖后，可在专用测试环境执行：

```bash
./scripts/manage.sh check
./scripts/manage.sh makemigrations --check --dry-run
python -m pip check
python -m pytest -c backend/pytest.ini backend/tests -q
python -m ruff check --select E,F,I,UP --ignore E501 --config 'src = ["backend"]' backend scripts
python -m ruff format --check --line-length 110 backend scripts
npm --prefix pi_runtime run typecheck
```

自动化测试覆盖身份隔离、工具校验、文件访问边界、取消与超时、流式重连、内容回放、原子恢复和真实官方 Pi 桥接。官方 Pi 集成测试使用本地脚本化模型，不请求外部模型；Django 会创建独立的 `test_<DB_NAME>` 数据库，测试账号需具备创建测试数据库的权限。

配置详见 [部署配置](settings/README.md)，终端使用详见 [聊天说明](docs/chat.md)，验证范围详见 [验证文档](docs/verification.md)。

---

<sub>作者的话</sub>

我是国内某高校的一名工科在读博士。这个项目起源于导师接下的一个校企合作 Agent 横向项目（大家应该懂，领导们口中的“Agent”……）。恰好我也在学习相关知识，于是一拍即合，边学边做。

琢磨了网上提到的 N 种框架后，发现不少框架主要关注 Agent runtime，而能直接作为后端服务起点、又符合自己需求的模板相对少一些。我比较熟悉 Python，也了解到大名鼎鼎的 Pi 原生使用 TypeScript（完全不想学），于是选择让 Pi 负责 Agent 循环，用 Python 搭建服务端，中间用 RPC 来负责两者之间的通信。在搓横向项目的过程中，顺手整理出了这个通用版本。

实测下来感觉适配性很好，可以改造成任意 agent，也希望它能成为大家改造成不同 Agent 应用的起点。对本项目感兴趣的各位大佬，欢迎通过邮箱与我交流：[a1064206876@gmail.com](mailto:a1064206876@gmail.com)。
