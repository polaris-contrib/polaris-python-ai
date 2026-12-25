# LangGraph A2A Provider

Run a native LangGraph `StateGraph` behind an `AgentExecutor`, then register its
AgentCard, instance and automatic heartbeat after HTTP startup.

```bash
uv run --no-sync python -m examples.langgraph.a2a.provider.main \
  --address 127.0.0.1:8091 \
  --service echo-graph-agent \
  --host 127.0.0.1 \
  --port 8082
```

This basic demo exposes the non-streaming JSONRPC 1.0 interface and replies with
`<service>: <input>`. With `--host` omitted, it binds and registers the local
source IP selected for the route to Polaris. `--registration-port` defaults to
the instance identity port `1`; the real service port remains in the AgentCard
URL.

Use `--multi-protocol` to add JSONRPC 0.3 compatibility and HTTP+JSON 1.0
routes. Use `--skill-source published --skill-name weather` for a published
Skill, or `--skill-source mounted --skill-service weather-agent` to load the
current version mounted on a service. With `--mcp-service <echo-mcp>`, the
graph reads the Skill on `/skill weather` and sends its instructions to the
echo tool.

Start the [MCP echo server](../../mcp/agent/README.md) in another terminal with
`--serve-only --service echo-mcp` and pass `--mcp-service echo-mcp` to the provider.

Applications can build a public card with `polaris_ai.a2a.build_agent_card`
and serve their graph with `polaris_ai.langgraph.create_langgraph_a2a_app`.
After registration, `PolarisA2AServerRegistration.async_update_card`
publishes a replacement to the same instance. The result distinguishes
`visible`, `visibility_pending` and `outcome_unknown`. Pass a separate card
and an application-owned authorization callback to serve an extended card.
