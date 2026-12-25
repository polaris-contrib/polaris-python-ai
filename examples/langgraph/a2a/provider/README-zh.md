# LangGraph A2A Provider

把原生 LangGraph `StateGraph` 放入 `AgentExecutor`，在 HTTP 服务就绪后注册
AgentCard、实例和自动心跳。

```bash
uv run --no-sync python -m examples.langgraph.a2a.provider.main \
  --address 127.0.0.1:8091 \
  --service echo-graph-agent \
  --host 127.0.0.1 \
  --port 8082
```

默认暴露 JSONRPC 1.0 非流式接口，对输入返回
`<service>: <input>`；显式配置 `--host` 时直接绑定该地址，未配置时从连接 Polaris
的本机路由选择注册源 IP。`--registration-port` 默认是实例身份端口 `1`，真实业务
端口保存在 AgentCard URL 中。

使用 `--multi-protocol` 同时暴露 JSONRPC 1.0、JSONRPC 0.3 兼容和 HTTP+JSON 1.0。
`--skill-source published --skill-name weather` 会把已加载的 Skill 写入实例卡。
改用 `--skill-source mounted --skill-service weather-agent` 可按请求加载服务挂载的
版本。传入 `--mcp-service <echo-mcp>` 后，示例收到 `/skill weather` 时会读取 Skill
正文，再通过 MCP echo 工具返回结果。

可在另一个终端启动 [MCP echo Server](../../mcp/agent/README-zh.md)，使用
`--serve-only --service echo-mcp` 保持服务运行，再为 Provider 传入
`--mcp-service echo-mcp`。

应用可通过 `polaris_ai.a2a.build_agent_card` 填充标准字段，调用
`polaris_ai.langgraph.create_langgraph_a2a_app` 托管图。注册完成后调用
`PolarisA2AServerRegistration.async_update_card` 发布已构建的公开卡。
`visible` 表示已从 Polaris 读到同实例的新卡，`visibility_pending` 表示注册已提交，
后续可调用同一方法重新核对。`outcome_unknown` 表示 Core 无法确认写入结果。
鉴权扩展卡需要同时提供私有卡和应用的授权回调。
