# Python 工具接入契约

`Tool`、`ToolContext` 和 `merge_registries` 定义在 `tools/base.py`，可独立导入，不加载全体工具。`tools.registry` 保留类型导入兼容路径，并负责工具清单和参数校验。默认模块为 `tools.examples`，只提供离线 `demo_echo`。

## 添加工具模块

1. 在自己的包中实现可取消的异步执行函数，定义工具名称、说明和 JSON Schema。
2. 包的 `__init__.py` 导出 `TOOLS` 字典；可用 `merge_registries` 汇总子模块，同名工具报错而非覆盖。
3. 将该包的导入路径加入 `tools/registry.py` 的 `TOOL_MODULES`。这是代码中的显式扩展入口，不扫描目录，不接受 HTTP / 模型提供的模块路径。
4. 重启服务。启动时导出唯一工具清单；新增普通工具无需修改运行编排、TS 桥接或系统提示词。
5. 测试权限、参数、取消、错误及实际副作用。工具的事务、幂等性和输出规模由工具作者负责。

```python
from tools.base import Tool, ToolContext

async def execute(arguments: dict, context: ToolContext) -> dict:
    # 使用 context.user_id 进行必要的权限检查，不信任模型提供的身份。
    return {"text": arguments["text"]}

TOOLS = {
    "example_echo": Tool(
        name="example_echo",
        description="Return the supplied text unchanged; no external actions.",
        schema={
            "type": "object",
            "properties": {"text": {"type": "string", "maxLength": 4096}},
            "required": ["text"],
            "additionalProperties": False,
        },
        execute=execute,
    )
}
```

`ToolContext` 包含服务端绑定的 `user_id/session_id/run_id` 和 `cancelled` 事件，不属于模型参数。通用基线不内置额外业务上下文。工具说明应明确适用范围、字段单位、空值约定和结果限制；系统提示词只维护角色和跨工具规则，不维护工具清单。

## 参数 Schema

两侧共同支持 `object/array/string/number/integer/boolean`、description、字符串及数组长度、数值 minimum/maximum。所有对象必须关闭额外字段，所有属性必须 required。支持标量 `enum`，含嵌套对象属性和数组元素；枚举非空且值必须满足类型及约束。

```python
{"type": "string", "enum": ["brief", "full"], "description": "Output detail level"}
```

不接受 `$ref`、组合 Schema、nullable/union、format、默认值、可选属性或未支持的关键字；不静默降级。输入必须是有限 JSON 数值。扩展 Schema 子集时需验证 Python、TS 转换器、Pi 和目标 provider 的实际 payload。

`tools.export` 在服务启动时校验并原子写入权限 0600 的 `tools.json`。TS 从固定的进程环境路径读取，机械转换为 TypeBox 后注册到官方 Pi。模型请求前验证最终工具名单；Python 执行前再次校验参数。当前测试验证 OpenAI 兼容请求中的枚举，其他 provider 应单独验证兼容性。

## 结果、展示与错误

普通工具返回字典，由服务包成 `{"ok":true,"result":...}`。需要展示内容时返回 `ToolResult(result=..., blocks=(PresentationBlock(...),))`，模型结果与客户端展示分开；见 [内容块扩展](content-blocks.md)。

可预期错误抛出 `ToolError("example_unavailable", "Safe user-facing explanation")`；框架返回结构化错误并发布失败进度。错误消息必须适合向用户公开，不能包含密钥、SQL 或连接参数。未知异常在后端记录，给模型返回通用 `tool_error`。失败由桥接转换为官方工具错误，保留结构化错误文本。

## 身份与并发

每个 Pi 进程持有独立随机 Bearer token。内部 API 根据 token 找到服务端 slot、当前运行和用户，额外匹配官方 `tool_execution_start` 中的调用 ID、名称及参数。RPC 接收观察器在数据库写入前绑定调用，避免展示落库阻塞 HTTP 回调；重复调用由 `(run, call_id)` 唯一约束拒绝，不自动重试。

工具开始状态与进度事件原子提交，结束状态、结果及成功展示也同事务提交。`PI_TOOL_TIMEOUT` 默认 10 秒，应低于桥接 HTTP 的 30 秒截止；取消会传递到 Python 工具任务。工具使用真正异步、可取消 I/O，不应把阻塞调用简单包装为 async。超时或取消不能撤销外部已完成的操作，不要把整个模型运行包进业务事务。

白名单仅限制应用接口，不是操作系统沙箱；需要更强隔离时，在进程外配置系统权限与网络边界。
