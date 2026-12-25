# Basic LangGraph A2A calls

This pair covers a known-service A2A call without catalog search:

- [Provider](provider/README.md): serves and registers a native `StateGraph` as
  a JSON-RPC A2A Agent.
- [Consumer](consumer/README.md): resolves the AgentCard and sends one A2A
  request from a LangGraph graph node.

Install and run:

```bash
uv sync --locked --extra langgraph --extra a2a --group dev
export POLARIS_SERVER_ADDRESS='<host>:8091'

uv run --no-sync python -m examples.langgraph.a2a.provider.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-graph-agent --port 8082
```

In a second terminal:

```bash
uv run --no-sync python -m examples.langgraph.a2a.consumer.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-graph-agent
```

Expected output: `echo-graph-agent: Hello LangGraph`.

```bash
./integration/verify.sh --only langgraph/a2a
./integration/verify_e2e.sh --only langgraph/a2a
```
