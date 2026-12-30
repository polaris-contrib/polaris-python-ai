# LangGraph RemoteGraph 基础调用验证

```bash
./integration/verify.sh --only langgraph/remote_graph
./integration/verify_e2e.sh --only langgraph/remote_graph
```

## 测试拓扑

| 角色 | 资源与行为 |
| --- | --- |
| Provider | `examples/langgraph/remote_graph/provider` 启动最小 LangGraph Server 兼容端点，执行原生 `StateGraph`，并通过 `PolarisLangGraphRegistrar` 注册 |
| Consumer | `examples/langgraph/remote_graph/consumer` 通过 `PolarisLangGraphResolver` 获取健康端点，再由原生 `RemoteGraph` 调用 |
| Probe | 等待实例注册，校验 graph metadata、心跳和退出反注册 |

## 通过标准

1. Provider 注册实际监听端口、`langgraph.graph-id=echo-graph`、
   `langgraph.path=/` 和 `langgraph.protocol=http`，版本为 `1.0.0`。
2. Provider 兼容端点执行真实 `StateGraph`，对原生 `RemoteGraph` 返回
   `<service>: Hello RemoteGraph`。
3. Consumer 每次调用通过 Polaris 解析健康实例，并上报 `instance_type="agent"`。
4. Provider 保持自动心跳；停止后实例被反注册，离线 Stub 无残留实例。
5. `console.log`、`verification.log` 和 `result.json` 保留在运行目录，
   `result.json` 退出码为 0，未超时且未中断，AI 日志写入 `langgraph` 分类。
6. 真实验证通过 `verify_e2e.sh` 执行，入口和资源清理范围与离线一致。

本用例只依赖普通服务实例发现和实例 `langgraph.*` metadata，不查询 AI Agent 目录。
AI Agent 目录可见性与自动搜索验证由独立的
[`langgraph/a2a-auto-discovery`](../a2a-auto-discovery/test.md) 和
[`agentscope/a2a-auto-discovery`](../../agentscope/a2a-auto-discovery/test.md) 用例覆盖。
真实 `--retain` 会保留 RemoteGraph Provider 进程，直到 cleanup 停止并反注册。

最小兼容端点只用于离线演示和验证；生产环境的 Provider 应为真实 LangGraph Server。
