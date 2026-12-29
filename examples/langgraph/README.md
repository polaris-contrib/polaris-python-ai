# LangGraph examples

[中文](README-zh.md)

These deterministic examples need no model API key and cover the LangGraph
integration surfaces:

- [Basic A2A Provider/Consumer](a2a/README.md): expose a `StateGraph` as an A2A
  Agent and call a known A2A service from another LangGraph graph.
- [A2A auto-discovery](a2a-auto-discovery/README.md): search the AI Agent
  catalog from a coordinator graph and delegate to AgentScope or LangGraph
  Providers.
- [RemoteGraph Provider/Consumer](remote_graph/README.md): register a LangGraph
  Runs endpoint as an AI Agent, resolve it through Polaris, and invoke native
  `RemoteGraph`.
- [MCP](mcp/README.md) resolves Polaris instances and contracts. The
  [MCP Agent](mcp/agent/README.md) calls an echo tool through a native graph.
- Skill examples load [published](skill/published/README.md) and
  [mounted](skill/mounted/README.md) packages, then reuse a graph in the
  [console example](skill/console_agent/README.md).
- The [A2A Provider](a2a/provider/README.md) advertises multiple interfaces and
  can use mounted Skills and MCP tools in the same graph.
- [Call monitoring](../../integration/monitoring/README.md) covers v2 metrics
  for native Runs, static non-streaming and streaming A2A calls, and MCP tools
  without requiring an AI Agent catalog snapshot.

```bash
./integration/verify.sh --only langgraph
./integration/verify_e2e.sh --only langgraph
./integration/verify_e2e.sh --only langgraph/a2a/provider --retain
```

The basic examples provide `build`, `run`, `package` and `clean` Make targets.
Run monitoring with `integration/monitoring/run-local.sh --framework langgraph`.
Add `--retain` to keep Provider/Caller processes alive until
`integration/monitoring/cleanup.sh` cleans up.
