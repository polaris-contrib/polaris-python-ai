# LangGraph RemoteGraph 基础调用

这组示例验证 LangGraph 原生 `RemoteGraph` 的注册、健康发现和调用路径。

- [Provider](provider/README-zh.md)：启动一个最小 LangGraph Server 兼容端点，
  执行原生 `StateGraph`，按实际监听端口注册 `ai-agent-name` 和
  `langgraph.graph-id` / `langgraph.path` / `langgraph.protocol` metadata。
- [Consumer](consumer/README-zh.md)：通过 `PolarisRemoteGraph` 解析健康实例，
  由原生 `RemoteGraph` 发起调用并上报 `instance_type="agent"`。解析使用普通
  服务实例发现，不查询 AI Agent 目录。

```bash
uv sync --locked --extra langgraph --group dev
export POLARIS_SERVER_ADDRESS='<host>:8091'

uv run --no-sync python -m examples.langgraph.remote_graph.provider.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-langgraph \
  --graph-id echo-graph --port 8123
```

另一个终端：

```bash
uv run --no-sync python -m examples.langgraph.remote_graph.consumer.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-langgraph \
  --graph-id echo-graph --message 'Hello RemoteGraph'
```

预期输出为 `echo-langgraph: Hello RemoteGraph`。

```bash
./integration/verify.sh --only langgraph/remote_graph
./integration/verify_e2e.sh --only langgraph/remote_graph
./integration/verify_e2e.sh --only langgraph/remote_graph --retain
```

真实验证传入 `--retain` 后 Provider 进程会继续监听并心跳，直到
`./integration/cleanup.sh --force --keep-logs` 或带 `--delete-services` 的
cleanup 停止。AI Agent 目录可见性由独立的自动搜索用例验证。
