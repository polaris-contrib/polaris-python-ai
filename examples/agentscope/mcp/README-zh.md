# MCP Resolver

通过 Polaris 发现健康 MCP Server，生成原生 AgentScope MCP URL，读取服务契约并输出
禁用 Tool。

```bash
python -m examples.agentscope.mcp.main \
  --address 127.0.0.1:8091 --service search-mcp --connect
```

`--connect` 会执行原生 MCP 握手和 `tools/list`；不传时只验证注册中心 metadata 和
契约过滤。服务端返回 `service_features` 时，`DISABLED` 状态的 `MCP_TOOL`
会从客户端工具清单隐藏并在调用时本地拒绝；若服务端只返回契约身份而省略 feature
明细，则 `disabled_tools` 为空列表，真实用例只断言其类型，离线用例严格断言
`["disabled_tool"]`。

[agent](agent/) 示例还会启动自包含的 Streamable HTTP MCP Server，注册到
Polaris，并通过 Agent 实际调用 Tool。
