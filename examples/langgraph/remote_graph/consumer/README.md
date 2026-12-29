# LangGraph RemoteGraph Consumer

`PolarisRemoteGraph` refreshes healthy Polaris instances for each call, prefers
the previously selected `host:port`, and rebuilds the native `RemoteGraph`
client when the endpoint changes.
Resolution uses ordinary service-instance discovery and `langgraph.*` instance
metadata, without an AI Agent catalog snapshot. Reports use
`callee_instance_type="agent"` with method `langgraph.invoke` or
`langgraph.stream`.

```bash
uv run --no-sync python -m examples.langgraph.remote_graph.consumer.main \
  --address 127.0.0.1:8091 \
  --service echo-langgraph \
  --graph-id echo-graph \
  --message 'Hello RemoteGraph'
```

The example supports `POLARIS_AI_LANGGRAPH_*` address, token, header and caller
settings, with `POLARIS_SERVER_ADDRESS` and `POLARIS_TOKEN` fallbacks. It closes
the native async client and automatically created call reporter on exit.
