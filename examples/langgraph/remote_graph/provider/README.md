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

After HTTP startup it registers the listening port plus
`langgraph.graph-id`, `langgraph.path`, and `langgraph.protocol` metadata
through `PolarisLangGraphRegistrar`. This minimal endpoint is for the example
and offline verification; production applications should register a real
LangGraph Server endpoint.
