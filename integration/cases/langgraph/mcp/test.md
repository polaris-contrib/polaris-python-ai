# 发现 MCP 实例与契约

```bash
./integration/verify.sh --only langgraph/mcp
./integration/verify_e2e.sh --only langgraph/mcp
```

本地启动 MCP Server 并验证工具清单。真实模式使用 `POLARIS_MCP_SERVICE`，检查实例与契约。

`console.log`、`verification.log`、`result.json` 与 SDK 日志保存在本用例的 `.logs/`。独占实例由用例反注册，真实服务的资源归属按集成运行器记录。
