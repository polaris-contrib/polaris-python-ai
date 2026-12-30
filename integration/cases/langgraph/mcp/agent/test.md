# LangGraph 调用 MCP 工具

```bash
./integration/verify.sh --only langgraph/mcp/agent
./integration/verify_e2e.sh --only langgraph/mcp/agent
```

离线模式实际运行 Streamable HTTP、SSE 和 stdio echo Server。真实模式注册独占的 HTTP Server，验证发现、调用、结果和反注册。
真实 `--retain` 在验证完成后保留独立的 `--serve-only` HTTP Server 进程，
直到 cleanup 停止并反注册。

`console.log`、`verification.log`、`result.json` 与 SDK 日志保存在本用例的
`.logs/`。默认独占实例由用例反注册，真实服务的资源归属按集成运行器记录。
