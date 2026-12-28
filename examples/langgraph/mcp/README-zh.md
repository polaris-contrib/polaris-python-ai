# 发现 Polaris MCP 服务

[English](README.md)

从发现到的 MCP 实例读取工具清单。`--discovery-only` 查看实例、服务契约和 `disabled_tools`，不会访问 MCP HTTP endpoint。契约中状态为 `DISABLED` 的 Tool 会从客户端工具清单中隐藏，已发布的 Tool 对象在调用时也会被本地拒绝。对以 `type=mcp` 上报的契约加 `--contract-type mcp`。

```bash
uv run --no-sync python -m examples.langgraph.mcp.main \
  --service inventory-mcp --address <polaris-host>:8091
```
