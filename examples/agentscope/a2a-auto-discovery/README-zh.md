# A2A Agent 自动发现

演示协调者在对话中按任务搜索下游 A2A Agent，并用本轮 `candidate_id` 委派任务。
下游仍按现有方式注册 AgentCard（实例 metadata），无需修改注册代码。

## 组成

- `provider`：注册一个 Echo 下游 Agent。启动两个实例即可模拟不同能力：
  `billing-refunds` 和 `order-status`。
- `coordinator`：开启 `PolarisA2AAutoDiscoveryConfig`，使用 `discover_agents` 和
  `invoke_agent` 两个固定工具完成“搜索 → 选择 → 调用”。

## 运行

```bash
# 终端 1
examples/agentscope/a2a-auto-discovery/provider/bin --service billing-refunds --port 18081
# 终端 2
examples/agentscope/a2a-auto-discovery/provider/bin --service order-status --port 18082
# 终端 3
examples/agentscope/a2a-auto-discovery/coordinator/bin --message "help me refund order 123"
```

需要可访问的 Polaris 服务端（`POLARIS_SERVER_ADDRESS` 或 `--address`）。
该部署需要包含按类型查询 AI Agent 列表和隐藏不可发现 Agent 的服务端改动。

常见选项：

- `--max-candidates`：候选上限，默认 10，范围 1–10。
- `--max-hops`：委派跳数上限，默认 3，范围 1–5。
- `--static-service`：任务包含该文本时视为命中静态目标，本轮不暴露自动发现工具。
- `--fallback-service`：目录暂时不可用时使用一次静态保底目标。

示例模型为确定性本地模型，不需要模型 API Key；接入真实模型时替换
`runtime.create_agent(..., model=...)` 即可。
