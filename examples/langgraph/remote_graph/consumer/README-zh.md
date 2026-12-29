# LangGraph RemoteGraph Consumer

`PolarisRemoteGraph` 每次调用都刷新 Polaris 健康实例，优先复用上次选择的
`host:port`，并在端点变化时重建原生 `RemoteGraph` 客户端。
调用通过普通服务实例发现和 `langgraph.*` 实例 metadata 完成，不依赖
AI Agent 目录快照；调用上报统一使用 `callee_instance_type="agent"`，方法为
`langgraph.invoke` 或 `langgraph.stream`。

```bash
uv run --no-sync python -m examples.langgraph.remote_graph.consumer.main \
  --address 127.0.0.1:8091 \
  --service echo-langgraph \
  --graph-id echo-graph \
  --message 'Hello RemoteGraph'
```

示例支持 `POLARIS_AI_LANGGRAPH_*` 的地址、token、header 和调用归属配置，也接受
`POLARIS_SERVER_ADDRESS` 与 `POLARIS_TOKEN` 回退。调用结束后会关闭原生异步客户端
及自动创建的调用上报器。
