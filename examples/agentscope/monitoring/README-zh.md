# A2A 与 MCP 调用监控示例

[English](README.md)

本目录提供一套不需要模型密钥的确定性监控验证场景。`provider.py` 同时启动真实
A2A Server 与 MCP Streamable HTTP Server，并把它们注册到 Polaris；
`caller.py` 在同一个 Polaris SDK Context 中通过真实
`PolarisA2AAgent`、`PolarisMCPResolver` 和 MCP Pool 发起调用，由 v2
Prometheus 插件上报 Agent 与 MCP 调用指标。
同一 Provider 也被 [`examples/langgraph/monitoring/caller.py`](../../langgraph/monitoring/caller.py)
使用：LangGraph Caller 通过真实 `StateGraph`/`ToolNode` 验证静态非流式与流式
A2A（`SendMessage` / `SendStreamingMessage`）、MCP Tool 和原生 RemoteGraph，
额外产生 `langgraph.invoke` 与 `langgraph.stream` 指标，不依赖 AI Agent 目录。

## 场景

- `success`：1 次 Agent `SendMessage` 成功、1 次
  `SendStreamingMessage` 成功、MCP `search` 和 `lookup` 各成功 1 次，
  产生 4 组序列、28 个样本。
- `mixed`（默认）：在 `success` 基础上增加 Agent 的两类成功调用
  （快速、慢速）、HTTP 403 和 HTTP 503，以及 MCP `search` 的快速/慢速成功、
  HTTP 403、HTTP 503 和 `lookup` 的 HTTP 200 Tool Error。
  共产生 8 组序列、56 个样本。

LangGraph Caller 复用同一组 A2A/MCP 调用，并额外上报原生 Runs 的两个方法：
`success` 为 6 组 / 42 个样本，`mixed` 为 10 组 / 70 个样本。

Agent 的 `callee_instance_type` 归一化为 `agent`，`callee_tool` 为空串；
MCP 保持 `callee_method="tools/call"`，实际 Tool 名保留在 `callee_tool`。
七项指标为：

- `upstream_rq_total`
- `upstream_rq_success`
- `upstream_rq_4xx`
- `upstream_rq_5xx`
- `upstream_rq_timeout`（窗口内总耗时，单位毫秒）
- `upstream_rq_max_timeout`
- `upstream_rq_min_timeout`

`provider.py` 不启用 stat reporter；AgentScope 与 LangGraph Caller 启用 v2 上报。
Caller 默认使用 Pull，在 `127.0.0.1:<随机端口>/metrics` 暴露指标，并在
退出前先关闭调用上报队列，确保结果已进入 SDK 聚合窗口。Push 模式在销毁
SDK Context 时强制封存并刷出 Agent/MCP 批次。

## 手动运行

推荐使用集成脚本启动完整验证：

```bash
POLARIS_SERVER_ADDRESS=<host>:8091 \
  ./integration/monitoring/run-local.sh

POLARIS_SERVER_ADDRESS=<host>:8091 \
POLARIS_PUSHGATEWAY_ADDRESS=http://<pushgateway>:9091 \
  ./integration/monitoring/run-local.sh --mode push

# LangGraph Caller；加 --retain 保留 Provider/Caller 直到 cleanup
POLARIS_SERVER_ADDRESS=<host>:8091 \
  ./integration/monitoring/run-local.sh --framework langgraph --retain
```

也可以手动启动两个进程：

```bash
python -m examples.agentscope.monitoring.provider \
  --polaris-server <host>:8091 \
  --namespace polaris-python-ai-integration \
  --agent-service demo-agent \
  --mcp-service demo-mcp

python -m examples.agentscope.monitoring.caller \
  --polaris-server <host>:8091 \
  --namespace polaris-python-ai-integration \
  --agent-service demo-agent \
  --mcp-service demo-mcp \
  --mode pull --scenario mixed --hold
```

`caller.py` 写出的 `ready-file` 包含实际 Pull 端口；集成脚本会轮询该端口并按
`X-Polaris-Metrics-Window-ID` 合并多个已封存窗口。Push 模式将 HTTP 200/202 视为
接收成功；持久化、跨副本去重和按完成分钟聚合由网关侧负责。
