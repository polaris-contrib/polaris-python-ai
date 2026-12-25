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

HTTP 服务启动后，示例通过 `PolarisLangGraphRegistrar` 注册实际监听端口和
`langgraph.graph-id`、`langgraph.path`、`langgraph.protocol` metadata。这个最小
端点用于离线演示和验证；生产环境应把注册逻辑指向真实 LangGraph Server。
