# 部署配置

`.env` 保存真实密钥及本机参数，不提交 Git；`.env.example` 是可公开模板。首次从模板复制，已有配置不要覆盖。Django 和命令行客户端都读取项目根目录下的 `settings/.env`；进程已有环境变量优先，修改后需重启。

| 配置 | 用途 |
|---|---|
| `DJANGO_SECRET_KEY` | 随机 Django 签名密钥 |
| `API_TOKENS_JSON` | 客户端 token 到 `user_id` 的映射 |
| `API_TOKEN`（可选） | 终端客户端 token，取上述映射中的一个 |
| `DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD` | Agent 自身 PostgreSQL 数据库，默认 `agent_db/agent_user` |
| `OPENAI_BASE_URL/OPENAI_MODEL/OPENAI_API_KEY` | OpenAI Chat Completions 兼容服务，BASE_URL 通常以 `/v1` 结尾 |
| `PI_PROVIDER/PI_MODEL` | BASE_URL 为空时的直连供应商与模型 |
| `PI_CREDENTIAL_ENV` | 允许传给 Pi 的凭据变量名白名单 |
| `AGENT_DATA_DIR/PI_SESSION_DIR` | 运行数据与官方会话目录 |
| `PI_MAX_PROCESSES/PI_*_TIMEOUT` | 容量和超时 |
| `PI_INTERNAL_BASE_URL` | Pi 回调本机 Django 的地址，与模型服务地址无关 |

相对路径以项目根目录为基准，默认 `./var`。各部署必须使用独立数据库、会话目录和运行数据目录。数据库由管理员预建并授权，迁移只建应用表；测试会自动创建独立 `test_<DB_NAME>`，测试账号需具备创建数据库的权限。

默认值由对应代码模块维护：`backend/config/settings.py` 负责 Django、数据库与路径；`backend/agent/config.py` 负责 Pi、模型与进程参数；`backend/services/config.py` 负责运行和工具超时。配置解析后注入运行服务，不在每个工具中重新加载 .env。

`API_TOKENS_JSON` 必须是合法 JSON，如 `{"your-api-token":{"user_id":"demo"}}`。格式错误会说明来源但不回显配置值；若错误来自环境变量且希望使用文件中的值，先 `unset API_TOKENS_JSON`。

Pi 的 `models.json` 仅引用凭据环境变量名，不写真实密钥；运行配置文件由服务端生成。提示词是代码资源 `backend/agent/prompts/system.md`，缺失或空文件会阻止启动。修改后重启并用新会话验证，不支持热更新。
