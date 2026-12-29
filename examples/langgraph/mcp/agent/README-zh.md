# LangGraph 图调用 MCP 工具

[English](README.md)

启动并注册 MCP echo Server，上报当前工具的 Service Contract。图通过原生
`ToolNode` 调用发现到的工具，再停止服务。`--transport sse` 验证 SSE，
`--transport stdio` 启动本地子进程，可独立运行。
使用 HTTP transport 时，传入 `--serve-only` 可保持服务运行供其他示例调用。
集成验证的 `--retain` 也使用该模式保留进程，直到 cleanup 停止并反注册实例。

```bash
uv run --no-sync python -m examples.langgraph.mcp.agent.main \
  --address <polaris-host>:8091 --message hello
```
