# Basic LangGraph RemoteGraph calls

This pair verifies native LangGraph `RemoteGraph` registration, discovery and
invocation through Polaris:

- [Provider](provider/README.md): runs a minimal LangGraph Server-compatible
  endpoint backed by a native `StateGraph`, and registers `ai-agent-name`,
  `langgraph.graph-id`, `langgraph.path`, and `langgraph.protocol` with the
  actual listening port.
- [Consumer](consumer/README.md): resolves a healthy endpoint with
  `PolarisRemoteGraph` and calls it through native `RemoteGraph` while
  reporting `instance_type="agent"`. Resolution uses ordinary service-instance
  discovery and does not query the AI Agent catalog.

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
./integration/verify_e2e.sh --only langgraph/remote_graph --retain
```

With `--retain`, the real verification leaves the Provider process listening
and heartbeating until cleanup (`./integration/cleanup.sh --force --keep-logs`
or cleanup with `--delete-services`). AI Agent catalog visibility is covered
by the separate auto-discovery cases.
