# LangGraph 示例

[English](README.md)

这些示例展示 LangGraph 原生构建块如何接入 Polaris，全部使用确定性流程，无需模型
API Key。

- [A2A 基础 Provider/Consumer](a2a/README-zh.md)：把一个 `StateGraph` 暴露为
  A2A Agent，并由另一个 LangGraph 图调用已知 A2A 服务。
- [A2A 自动搜索](a2a-auto-discovery/README-zh.md)：协调图搜索 AI Agent 目录，
  选择候选并委派到 AgentScope 或 LangGraph Provider。
- [RemoteGraph Provider/Consumer](remote_graph/README-zh.md)：注册 LangGraph
  AI Agent 的 Runs 端点，经 Polaris 健康发现后由原生 `RemoteGraph` 调用。
- [MCP](mcp/README-zh.md) 发现 Polaris 实例及服务契约，[MCP Agent](mcp/agent/README-zh.md)
  通过原生图执行工具。
- Skill 示例覆盖[已发布](skill/published/README-zh.md)、[已挂载](skill/mounted/README-zh.md)
  及[控制台多轮调用](skill/console_agent/README-zh.md)。
- [A2A Provider](a2a/provider/README-zh.md) 可声明多个接口，并在同一张图使用挂载的
  Skill 和 MCP 工具。
- [调用监控](../../integration/monitoring/README-zh.md) 验证原生 Runs、静态 A2A
  非流式与流式调用和 MCP Tool 的 v2 指标，不依赖 AI Agent 目录快照。

```bash
./integration/verify.sh --only langgraph
./integration/verify_e2e.sh --only langgraph
./integration/verify_e2e.sh --only langgraph/a2a/provider --retain
```

基础示例提供 `build`、`run`、`package` 和 `clean` Make 目标。监控使用
`integration/monitoring/run-local.sh --framework langgraph`，加 `--retain`
保留 Provider/Caller，直到 `integration/monitoring/cleanup.sh` 清理。
