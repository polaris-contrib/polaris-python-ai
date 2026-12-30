# 发现 MCP 实例与契约

```bash
./integration/verify.sh --only langgraph/mcp
./integration/verify_e2e.sh --only langgraph/mcp
```

本地启动 MCP Server 并验证工具清单。真实模式使用 `POLARIS_MCP_SERVICE`，检查实例与契约。

离线模式通过 `RegistryStub` 的 `offline-mcp` 契约断言
`disabled_tools == ["disabled_tool"]`。真实模式断言 `disabled_tools` 是列表；若服务端
省略 `service_features` 明细，则结果为空列表，与 AgentScope 的 MCP 用例口径一致。
`--discovery-only` 不访问 MCP HTTP endpoint。

`console.log`、`verification.log`、`result.json` 与 SDK 日志保存在本用例的
`.logs/`。离线自建 MCP Server 实例由用例反注册；真实解析只读取外部
`POLARIS_MCP_SERVICE`，不拥有本地服务进程，`--retain` 不保留额外服务进程。
