# 验证范围与复现

2026-12-08 通用框架迁移验证：**138 项 pytest 全部通过**，Django check、模型迁移一致性、Python 依赖一致性、Ruff 检查与格式检查、Shell 语法检查和 TS 类型检查通过。

验证使用独立临时 PostgreSQL 实例与 Unix socket，测试完成后停止并清理；未连接既有部署的数据库或会话目录。官方 Pi 使用本项目新安装的固定 Node 依赖，模型服务在随机 loopback 端口运行，不携带真实模型凭据，也不消耗外部模型额度。

## 覆盖范围

| 测试 | 验证内容 |
|---|---|
| `test_rpc.py` | 命令 ID、乱序响应、Unicode JSONL、坏记录、迟到响应、EOF 与 stderr |
| `test_runtime.py` | 接收与完成、并发/容量、取消/超时、恢复、排他锁、提交断开及恢复事务回滚 |
| `test_tools_api.py` | 用户隔离、白名单、身份注入拒绝、参数枚举、重复调用、工具取消与超时 |
| `test_extensions.py` | 显式模块扩展、重名与键名冲突、契约导入边界、严格 JSON |
| `test_application_protocol.py` | 公开事件字段、非法状态拒绝、内容类型扩展及协议层独立性 |
| `test_content.py` | 正文投影、展示扩展、结果/展示分离、内容查询权限、重启后读取及原子回滚 |
| `test_events.py` | 增量合并、空闲和取消时刷新、审计/展示解耦、过滤后分页、游标及心跳 |
| `test_timings.py` | 单调计时、并行工具关联、队列延迟隔离及不记录思考正文 |
| `test_chat_client.py / test_terminal_input.py` | 终端渲染、断线重连、取消、内容去重及真实伪终端按键 |
| `test_layout.py / test_model_config.py / test_migrations.py` | 路径、提示词资源、配置诊断、模型配置及历史数据迁移保留 |
| `test_official_pi.py` | 真实官方 Pi、TS HTTP 桥接、实际 provider Schema 含枚举、会话文件、官方压缩、完整服务重启恢复 |

官方 Pi 集成同时验证正常落库与故意延迟审计写入超过一秒的情况，确认工具回调绑定不依赖展示消费者及时落库，运行结束后接收观察器解除。

## 复现

安装依赖后，使用独立测试 PostgreSQL 和专用账号配置 `DB_*`；Django 会创建并删除 `test_<DB_NAME>`，账号必须能创建测试数据库。不要把测试环境指向其他应用或共享测试库。真实 `.env` 不提交，环境变量可覆盖文件中的连接参数。

```bash
python -m pytest -c backend/pytest.ini backend/tests -q
./scripts/manage.sh check
./scripts/manage.sh makemigrations --check --dry-run
python -m pip check
python -m ruff check --select E,F,I,UP --ignore E501 --config 'src = ["backend"]' backend scripts
python -m ruff format --check --line-length 110 backend scripts
bash -n scripts/start.sh scripts/manage.sh scripts/chat.sh scripts/demo.sh
npm --prefix pi_runtime run typecheck
```

这些测试验证协议、事务和运行接线，不能证明真实模型一定选择正确工具或产生有用摘要。真实模型手工验收可运行 `./scripts/demo.sh begin`，重启后 `./scripts/demo.sh resume`，会消耗配置的模型额度。

本次不新增数据库模型或迁移，也不回填初始基线运行的展示内容；协议升级范围见 [内容与事件协议](content-blocks.md)。
