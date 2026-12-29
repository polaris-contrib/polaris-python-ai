# Agent Service 示例

示例使用一个精简的 FastAPI 服务承载原生 AgentScope `Agent`。服务按
`session_id` 隔离 Agent，将 HTTP 实例注册到 Polaris，提供 `/health` 和
`/chat`，并可按需加载已发布的 Polaris Skill。

```bash
python -m examples.agentscope.agent_service.main \
  --address 127.0.0.1:8091 \
  --namespace polaris-python-ai-integration \
  --load-skills \
  --skill-name self-improvement
```

未指定 `--host` 时，示例会通过与有效 Polaris 服务端建立 TCP 连接取得本机源 IP，
并同时用于 HTTP 监听和实例注册；`--address`、环境变量或 `--config` 均可确定该
服务端地址。`--host` 仅用于显式覆盖本机地址。

注册实例会携带 `ai-agent-name=<service>`，服务端据此将其识别为 AI Agent 服务，
同时保留 `framework=agentscope` 和 `agent-service=true`。该服务只提供自定义的
`/health`、`/chat` HTTP 接口，因此不发布 A2A AgentCard。

进程内 session 缓存默认最多保留 100 个 Agent，并淘汰空闲超过一小时的条目。
可通过 `--max-sessions` 和 `--session-ttl` 调整上限；TTL 为 0 时关闭空闲淘汰，
最大数量限制仍然生效。

该示例聚焦 AgentScope 与 Polaris 的集成面，不包含 AgentScope 基于 Redis 的
多租户完整服务部署。
