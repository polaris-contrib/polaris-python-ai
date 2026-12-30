# LangGraph A2A 基础调用

这组示例只验证“已知服务名”的基础 A2A 链路，不经过自动目录搜索。

- [Provider](provider/README-zh.md)：启动并注册一个由原生 `StateGraph` 处理的
  A2A JSON-RPC 服务。
- [Consumer](consumer/README-zh.md)：在 LangGraph 图节点中解析 AgentCard 并发送
  一次 A2A 请求。

安装依赖并运行：

```bash
uv sync --locked --extra langgraph --extra a2a --group dev
export POLARIS_SERVER_ADDRESS='<host>:8091'

uv run --no-sync python -m examples.langgraph.a2a.provider.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-graph-agent --port 8082
```

另一个终端：

```bash
uv run --no-sync python -m examples.langgraph.a2a.consumer.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-graph-agent
```

预期输出为 `echo-graph-agent: Hello LangGraph`。

```bash
./integration/verify.sh --only langgraph/a2a
./integration/verify_e2e.sh --only langgraph/a2a
```
