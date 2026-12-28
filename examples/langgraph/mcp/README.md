# Discover a Polaris MCP service

[中文](README-zh.md)

Lists MCP tools from a discovered endpoint. Use `--discovery-only` to inspect its instance, service contract and `disabled_tools` without contacting the MCP HTTP endpoint. Contract entries with `DISABLED` status are hidden from the client tool list, and an already published Tool object is rejected locally when called. Use `--contract-type mcp` for contracts published with that type.

```bash
uv run --no-sync python -m examples.langgraph.mcp.main \
  --service inventory-mcp --address <polaris-host>:8091
```
