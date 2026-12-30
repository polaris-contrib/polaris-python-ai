# LangGraph RemoteGraph Provider

This self-contained example implements the LangGraph Server-compatible
`POST /runs/stream` SSE subset (including the `thread_id` path) used by native
`RemoteGraph`. It executes a real LangGraph `StateGraph` and emits `metadata`,
`values` and `end` events.

```bash
uv run --no-sync python -m examples.langgraph.remote_graph.provider.main \
  --address 127.0.0.1:8091 \
  --service echo-langgraph \
  --graph-id echo-graph \
  --host 127.0.0.1 \
  --port 8123
```

After HTTP startup, `PolarisLangGraphRegistrar` registers the listening port
with `ai-agent-name`, `langgraph.graph-id`, `langgraph.path`, and
`langgraph.protocol`. With service auto-creation enabled, Polaris creates new
services as `AI_AGENT`. Existing service names retain their registered type.
Deployments registered as microservices can move to a new `AI_AGENT` service
name and update their consumers.

This example serves Runs only. Once both Runs and A2A endpoints are ready,
applications can pass `agent_card=card` to `register()` or `async_register()`
to publish `ai-agent-card` and `ai-a2a-version=1.0`. The card name must match
the service name and its interfaces must use the registered IP address.
A2A can use a separate port. Publish `ai-agent-protocols=langgraph` or
`ai-agent-protocols=langgraph,a2a` in the service catalog for A2A discovery.
Native `RemoteGraph` consumers locate the endpoint through ordinary instance
discovery and these instance metadata keys without requiring an AI Agent
catalog snapshot.
