# 新增 Python 工具

工具定义和 JSON Schema 的唯一来源是 `backend/tools/registry.py`。`ToolContext` 由 service 注入，只读包含 user/session/run 和取消事件，不属于模型参数。

1. 编写 `async def execute(arguments: dict, context: ToolContext) -> dict`。工具应使用异步、可取消的 I/O；需要权限时依据 context 检查资源归属，不信任模型传来的身份。不得把阻塞函数简单放进 async；线程中的不可取消副作用无法由本框架回滚。
2. 在 `REGISTRY` 中注册 `Tool(name, description, schema, execute)`。不要另建 TS 工具定义。注册表就是第一版工具白名单；默认只有 `demo_echo`。
3. 重启服务。启动时 `tools.export.export_manifest` 校验 Schema，写入数据目录下权限 0600 的 `tools.json`，原子替换。运行时不会从 HTTP/模型/用户路径加载任意定义。
4. TS 扩展从服务端固定环境变量指定的路径读取该清单，通过机械转换调用官方 `pi.registerTool`。TypeBox 负责 Pi 侧校验，Python 侧再做 Draft 7 校验。只有扩展允许修改时才修改 TS 转换器；新增普通工具不需要改 TS。
5. 添加针对工具实际权限、取消和副作用的测试。真实工具应自行定义幂等性、事务范围和结果大小限制。

第一版只接受两侧都支持的明确子集：`object/array/string/number/integer/boolean`，description，字符串长度，数组长度，数值 minimum/maximum。所有 object 必须 `additionalProperties: false`，所有属性都必须 required。暂不接受 `$ref`、组合 Schema、nullable/union、format、自定义关键字、可选属性、默认值或 enum；导出时拒绝，不静默降级。需要表达额外约束时先扩展并测试转换器及 provider 兼容性。

每个 Pi 进程持有独立随机 Bearer token。内部 API 查找对应 slot，再绑定服务端的当前 ActiveRun 和 Actor。额外核对 `tool_execution_start` 宣布的 `toolCallId/name/args`，避免迟到/伪造 HTTP 调用被归到另一个运行；事件读取和 HTTP 到达可并发，最多等候一秒让事件消费者跟上。数据库的 `(run, call_id)` 唯一约束阻止同一调用被重复执行，重复请求返回结构化冲突，不自动重试。

内部 HTTP 请求体固定为 `{name, arguments, call_id}`；身份/会话/运行字段全部拒绝。凭据不会经过模型。工具结果为 `{"ok":true,"result":...}`，失败为 `{"ok":false,"error":{"code":...,"message":...}}`；扩展把失败转换为官方工具执行异常，使模型看到 `toolResult.isError`，同时保留结构化 JSON 错误文本。

`PI_TOOL_TIMEOUT` 限制 Python 执行，默认 10 秒；扩展 HTTP 默认 30 秒硬截止，应保持 Python 超时低于它。取消首先设置服务端取消事件、取消在途工具任务，然后发送官方 abort 并关闭进程。HTTP 断开也由 Django ASGI 取消对应工具视图。超时或取消不能撤销已完成的外部副作用。业务事务应留在工具自己的 service/repository 中，不能包住整个模型运行。

扩展在 session_start 设置工具白名单并向 Django 报告实际 active tools 和系统提示词；Django 拒绝不匹配的启动。before_provider_request 报告最终请求里的工具名，Django 生成 `tools.verified` 审计；无法识别或不匹配的工具结构使运行失败并关闭进程。当前识别 Anthropic、OpenAI Chat/Responses 和 Gemini 常见形状，新增 provider 需验证其实际 payload。测试通过真实 Pi + 本地 OpenAI 兼容响应捕获请求，确认模型请求中只有 demo_echo，参数 Schema 没有身份字段。

应用能力白名单不等于 OS 沙箱，扩展也在 Pi 账户权限内运行。服务不对外暴露 bash/RPC/任意文件/动态扩展加载接口；有更强隔离要求时在进程外配置系统级权限与网络边界。
