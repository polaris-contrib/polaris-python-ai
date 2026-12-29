# LangGraph 集成验证

```bash
./integration/verify.sh --only langgraph
./integration/verify_e2e.sh --only langgraph
./integration/verify_e2e.sh --only langgraph/a2a/provider --retain
```

该分组按默认顺序运行 9 个 LangGraph 用例：

1. [A2A 基础 Provider/Consumer](a2a/test.md)：已知服务的 AgentCard 注册、发现和调用。
2. [A2A 自动搜索](a2a-auto-discovery/test.md)：目录搜索、候选选择、委派和跨框架回包；真实环境依赖 AI Agent 目录。
3. [RemoteGraph 基础 Provider/Consumer](remote_graph/test.md)：graph 注册、普通健康实例解析、
   原生 `RemoteGraph` 调用和 `agent` 指标归属。该用例不查询 AI Agent 目录。
4. [MCP 实例发现与契约读取](mcp/test.md)：离线严格断言 `disabled_tools == ["disabled_tool"]`，
   真实模式断言结果是列表，并记录服务端省略 `service_features` 时的限制。
5. [原生图调用真实 MCP Server](mcp/agent/test.md)：Streamable HTTP、SSE、stdio 分支及真实 MCP Tool 调用。
6. [下载并读取已发布 Skill](skill/published/test.md)。
7. [按挂载版本加载 Skill](skill/mounted/test.md)。
8. [在同一张图上运行多次 Skill 读取](skill/console_agent/test.md)。
9. [动态 Skill、显式 AgentCard 发布、跨框架多协议调用及 MCP 回包](a2a/agentcard/test.md)。

默认验证会在结束时取消 Provider/Server 任务并反注册实例。真实验证传入
`--retain` 后，成功且启动服务的用例会保留实际 Provider/Server 进程，在
`.runtime/processes` 登记 PID、创建时间和命令，直到执行：

`--retain` 只接受一个具体用例，框架或父分组会在启动用例前被拒绝，避免多个
完整验证进程及其 SDK Context、线程和连接同时常驻。

```bash
./integration/cleanup.sh --dry-run
./integration/cleanup.sh --force --keep-logs
```

需要同时删除归属校验通过的远端服务记录时，给 cleanup 加 `--delete-services`。
Skill 和外部 MCP 解析等没有自建服务进程的用例接受 `--retain`，但没有本地服务
进程可保留。调用监控的 LangGraph 入口使用
`./integration/monitoring/run-local.sh --framework langgraph --retain`，保留
Provider 和 Pull Caller，直到 `./integration/monitoring/cleanup.sh` 清理。

每次执行在用例的 `.logs/` 下记录 `console.log`、`verification.log` 和
`result.json`；`verify_e2e.sh` 用于真实 Polaris，离线验证使用 `verify.sh`。
