# LangGraph 集成验证

```bash
./integration/verify.sh --only langgraph
./integration/verify_e2e.sh --only langgraph
```

该分组运行以下 LangGraph 用例：

- [A2A 基础 Provider/Consumer](a2a/test.md)：已知服务的 AgentCard 注册、发现和调用。
- [A2A 自动搜索](a2a-auto-discovery/test.md)：目录搜索、候选选择、委派和跨框架回包。
- [RemoteGraph 基础 Provider/Consumer](remote_graph/test.md)：graph 注册、健康解析、
  原生 `RemoteGraph` 调用和调用指标归属。

每次执行在用例的 `.logs/` 下记录 `console.log`、`verification.log` 和
`result.json`；`verify_e2e.sh` 用于真实 Polaris，离线验证使用 `verify.sh`。

- [MCP 实例发现与契约读取](mcp/test.md)
- [原生图调用真实 MCP Server](mcp/agent/test.md)
- [下载并读取已发布 Skill](skill/published/test.md)
- [按挂载版本加载 Skill](skill/mounted/test.md)
- [在同一张图上运行多次 Skill 读取](skill/console_agent/test.md)
- [动态 Skill、显式 AgentCard 发布、跨框架多协议调用及 MCP 回包](a2a/agentcard/test.md)
