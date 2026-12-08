# 内容与事件协议

公开协议与 Pi、存储和客户端表现形式解耦。`protocol/events.py` 定义事件名称与闭合 Schema，`protocol/blocks.py` 定义可扩展内容类型；当前默认只注册文本。不向客户端暴露内部审计或模型思考片段。

| 事件 | 主要字段 |
|---|---|
| `run.created` | `kind`, `content_schema_version:1` |
| `run.accepted` | 空对象，表示 Pi 接收命令 |
| `run.finished` | `status`, `error` |
| `run.timing` | `stage`, `duration_ms`, `status`，可含 `round/tool_name/call_id` |
| `content.delta` | `id`, `type:"text"`, `delta` |
| `content.block` | `id`, `type`，及对应类型的完整数据 |
| `tool.started` | `call_id`, `tool_name` |
| `tool.finished` | `call_id`, `tool_name`, `status`, `error` |
| `compaction.started` | `reason` |
| `compaction.finished` | `status`, `will_retry`, `error` |

工具进度不含参数或完整工具结果；压缩进度不含摘要。事件构造时校验 Schema 和有限 JSON 数值。展示数据仍需由工具自身判断是否适合向该用户公开。

文本增量按内容 ID 追加，最终 `content.block` 以完整文本替换同 ID 的暂存文本，不能再拼接一次。正文片段按时间合并后写入，在边界、空闲和取消时刷新。每条助手消息的各个文本块有独立 ID；多个模型轮次、工具展示和正文按事件顺序排列。

```json
{"id":"text-1","type":"text","delta":"Hello"}
```

随后完整块可以是：

```json
{"id":"text-1","type":"text","text":"Hello world"}
```

`GET /api/runs/{id}/content` 返回：

```json
{"schema_version":1,"run_id":"...","role":"assistant","content":[{"id":"text-1","type":"text","text":"Hello world"}]}
```

快照反映当前已持久化事件，运行期间可能只是部分内容。接口复用用户隔离，服务重启后仍可读取。SSE 断线按游标续读；首次打开历史记录可用快照，若同时订阅流，客户端需自行协调初始加载，不能把已存在正文重复追加。

## 添加展示类型

例如需要一个通用表格类型，在 `protocol/blocks.py` 的代码注册表中增加：

```python
"table": BlockType({
    "type": "object",
    "properties": {"rows": {"type": "array", "items": {"type": "array"}}},
    "required": ["rows"],
    "additionalProperties": False,
}),
```

工具可返回：

```python
from tools.results import PresentationBlock, ToolResult

return ToolResult(
    result={"count": 1},
    blocks=(PresentationBlock("table", {"rows": [["Example", 1]]}),),
)
```

服务端验证类型和数据、分配 ID，给模型返回 `count` 与 `presentations` 引用，客户端接收完整块。普通工具仍可返回字典。展示块不允许覆盖保留的 `id/type`，单块 JSON 上限 8 MiB；工具也应自行限制总体输出。失败、超时、取消的工具不会发布成功展示，状态与展示写入同事务。

新增类型需同步实现目标客户端渲染并测试；终端对未知类型给出提示，不尝试执行其数据。扩展不需要改 `runtime.py` 或 TS 桥接，但需要在服务启动前登记内容 Schema，不支持客户端动态注册。

## 从初始基线升级

旧的 `pi.message_update / pi.tool_execution_* / pi.compaction_*` 不再是公开展示契约。客户端应整体切换上述事件；内部审计仍可在后端保存，但没有公开原始事件回退。

没有新增模型或迁移。旧运行缺少 `content.*` 时快照为空；现有历史不会自动回填。新运行以 `run.created.content_schema_version=1` 标识内容版本。
