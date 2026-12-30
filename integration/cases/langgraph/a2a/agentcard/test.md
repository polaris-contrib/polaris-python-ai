# 增强 AgentCard 与 Skill、MCP 组合调用

```bash
./integration/verify.sh --only langgraph/a2a/agentcard
./integration/verify_e2e.sh --only langgraph/a2a/agentcard
```

在用例独占的 Agent 服务上挂载运行前准备的共享已发布 Skill。验证同实例的图在
下一轮使用该 Skill，显式发布后 Polaris 与 well-known 均读到同一张新卡。标准
A2A 客户端依次
验证 JSONRPC 1.0、JSONRPC 0.3 兼容和 HTTP+JSON 1.0，LangGraph 与 AgentScope
消费者各自从 Polaris 解析接口并取得 MCP 结果。最后移除挂载，再检查图和公开卡。

`console.log`、`verification.log`、`result.json` 与 SDK 日志保存在本用例的 `.logs/`。默认独占实例由用例反注册，真实服务的资源归属按集成运行器记录。
真实 `--retain` 会保留本用例启动的 A2A Provider 和 MCP Server 进程，直到
cleanup 停止并反注册。
