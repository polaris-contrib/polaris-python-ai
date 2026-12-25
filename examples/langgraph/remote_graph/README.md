# Basic LangGraph RemoteGraph calls

This pair verifies native LangGraph `RemoteGraph` registration, discovery and
invocation through Polaris:

- [Provider](provider/README.md): runs a minimal LangGraph Server-compatible
  endpoint backed by a native `StateGraph` and registers `langgraph.graph-id`
  and other endpoint metadata.
- [Consumer](consumer/README.md): resolves a healthy endpoint with
  `PolarisRemoteGraph` and calls it through native `RemoteGraph` while
  reporting `instance_type="langgraph"`.

```bash
uv sync --locked --extra langgraph --group dev
export POLARIS_SERVER_ADDRESS='<host>:8091'

uv run --no-sync python -m examples.langgraph.remote_graph.provider.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-langgraph \
  --graph-id echo-graph --port 8123
```

In a second terminal:

```bash
uv run --no-sync python -m examples.langgraph.remote_graph.consumer.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-langgraph \
  --graph-id echo-graph --message 'Hello RemoteGraph'
```

Expected output: `echo-langgraph: Hello RemoteGraph`.

```bash
./integration/verify.sh --only langgraph/remote_graph
./integration/verify_e2e.sh --only langgraph/remote_graph
```
