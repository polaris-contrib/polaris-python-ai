# MCP Agent 示例

示例启动真实的 MCP Streamable HTTP Server，将其注册到 Polaris，再通过服务发现
取得健康实例，并在 AgentScope `Agent` 中调用只读 `echo_text` Tool。
本地 fixture 使示例无需预先部署 MCP 服务。

```bash
python -m examples.agentscope.mcp.agent.main \
  --address 127.0.0.1:8091 \
  --namespace polaris-python-ai-integration
```

未指定 `--host` 时，MCP 实例使用连接实际 Polaris 服务端时取得的 TCP 源 IP 与
动态监听端口注册；`--host` 可用于显式指定本机可达地址。
HTTP 传输传入 `--serve-only` 时，服务注册并打印 ready JSON 后持续监听；
集成验证的 `--retain` 使用该模式保留进程，直到 cleanup 停止。
