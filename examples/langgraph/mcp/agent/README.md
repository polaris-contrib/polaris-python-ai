# Call an MCP tool from a native LangGraph graph

[中文](README-zh.md)

Starts and registers an MCP echo server and reports its tool contract.
The graph calls the discovered tool through a native `ToolNode`, then stops the server.
Pass `--transport sse` for SSE or `--transport stdio` for a local child process that needs no registry.
Use `--serve-only` with either HTTP transport to serve other examples.
Integration `--retain` also uses this mode to keep the process alive until
cleanup stops it and deregisters the instance.

```bash
uv run --no-sync python -m examples.langgraph.mcp.agent.main \
  --address <polaris-host>:8091 --message hello
```
