# LangGraph A2A 基础调用验证

```bash
./integration/verify.sh --only langgraph/a2a
./integration/verify_e2e.sh --only langgraph/a2a
```

## 测试拓扑

| 角色 | 资源与行为 |
| --- | --- |
| Provider | `examples/langgraph/a2a/provider` 启动原生 `StateGraph`，通过 `AgentExecutor` 暴露 JSONRPC 1.0 A2A 接口并注册实例和 AgentCard |
| Consumer | `examples/langgraph/a2a/consumer` 在 LangGraph 图节点中按服务名解析 AgentCard，并通过 A2A 客户端发送一次请求 |
| Probe | 等待 Provider 健康实例出现，校验 AgentCard 注册契约和 TTL 心跳，结束后等待反注册 |

## 通过标准

1. Provider 的 HTTP 服务启动后注册一个健康实例，实例 metadata 包含
   `ai-agent-name`、`ai-agent-card` 和 `ai-a2a-version`，注册端口为 `1`。
2. AgentCard 只声明 JSONRPC 1.0 接口，真实业务端口来自实例卡片 URL。
3. Consumer 的 LangGraph 图调用返回 `<service>: Hello LangGraph`。
4. Provider 保持自动心跳；停止后实例被反注册，离线 Stub 无残留实例。
5. `console.log`、`verification.log` 和 `result.json` 保留在运行目录，
   `result.json` 退出码为 0，未超时且未中断，AI 日志写入 `a2a` 分类。
6. 真实验证通过 `verify_e2e.sh` 执行，入口和资源清理范围与离线一致。

真实 `verify_e2e.sh --retain` 会保留 Provider 服务进程，直到
`integration/cleanup.sh` 停止进程并反注册实例。

[Provider 子选择器](provider/test.md) · [Consumer 子选择器](consumer/test.md)
