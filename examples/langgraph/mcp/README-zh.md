# 发现 Polaris MCP 服务

[English](README.md)

从发现到的 MCP 实例读取工具清单。`--discovery-only` 查看实例和服务契约。对以 `type=mcp` 上报的契约加 `--contract-type mcp`。

```bash
uv run --no-sync python -m examples.langgraph.mcp.main \
  --service inventory-mcp --address <polaris-host>:8091
```
