# Discover a Polaris MCP service

[中文](README-zh.md)

Lists MCP tools from a discovered endpoint. Use `--discovery-only` to inspect its instance and contract, and `--contract-type mcp` for contracts published with that type.

```bash
uv run --no-sync python -m examples.langgraph.mcp.main \
  --service inventory-mcp --address <polaris-host>:8091
```
