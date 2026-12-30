# LangGraph A2A Consumer

This example wraps known-service A2A discovery and one request in a LangGraph
graph node. The endpoint, protocol and business port come from Polaris
instances and the AgentCard.

```bash
uv run --no-sync python -m examples.langgraph.a2a.consumer.main \
  --address 127.0.0.1:8091 \
  --service echo-graph-agent \
  --message 'Hello LangGraph'
```

Use `--protocol-binding JSONRPC` or `--protocol-binding HTTP+JSON` to pin an
interface; otherwise the first consumable interface is selected.
`--invocation-timeout` controls the A2A request timeout and defaults to 30
seconds.
