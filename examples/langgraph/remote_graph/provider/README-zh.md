# LangGraph RemoteGraph Provider

该示例作为自包含的 LangGraph Server 兼容端点，实现原生 `RemoteGraph` 基础调用
使用的 `POST /runs/stream`（以及带 `thread_id` 的路径）SSE 协议。它执行真实的
LangGraph `StateGraph`，响应体包含 `metadata`、`values` 和 `end` 事件。

```bash
uv run --no-sync python -m examples.langgraph.remote_graph.provider.main \
  --address 127.0.0.1:8091 \
  --service echo-langgraph \
  --graph-id echo-graph \
  --host 127.0.0.1 \
  --port 8123
```

HTTP 服务启动后，示例通过 `PolarisLangGraphRegistrar` 注册实际监听端口，写入
`ai-agent-name` 和 `langgraph.graph-id`、`langgraph.path`、`langgraph.protocol`。
允许自动建服务时，Polaris 将新服务登记为 `AI_AGENT`。同名服务沿用已登记的类型，
原先登记为微服务的部署可迁到新建的 `AI_AGENT` 服务名并更新调用方配置。

示例仅开放 Runs。应用也可在 Runs 和 A2A 端点就绪后，调用
`register(service, transports, agent_card=card)` 或 `async_register()`，同时写入
`ai-agent-card` 和 `ai-a2a-version=1.0`。Card 的名称须与服务名一致，接口须使用
注册实例的 IP，A2A 可使用独立端口。部署侧可在服务目录发布
`ai-agent-protocols=langgraph` 或 `ai-agent-protocols=langgraph,a2a`，用于 A2A 搜索。
原生 `RemoteGraph` 调用方通过普通实例发现和这些实例 metadata 定位端点，
不需要 AI Agent 目录快照。
