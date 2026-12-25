# A2A and MCP Call Monitoring Example

[中文](README-zh.md)

This directory contains a deterministic monitoring scenario that needs no LLM
API key. `provider.py` starts a real A2A Server and a real MCP Streamable HTTP
Server, registers both in Polaris, and serves deterministic success, slow,
HTTP 403, HTTP 503, and HTTP 200 MCP Tool Error behavior. `caller.py` uses one
Polaris SDK Context with real `PolarisA2AAgent`, `PolarisMCPResolver`, and the
MCP pool, exporting the Core SDK's v2 seven-metric Prometheus output.

## Scenarios

- `success`: one `SendMessage` success, one `SendStreamingMessage` success,
  and successful MCP `search` and `lookup` calls. This yields 4 series and
  28 samples.
- `mixed` (default): adds a second fast/slow Agent `SendMessage` success,
  Agent HTTP 403 and 503 calls, a second fast/slow MCP `search` success,
  MCP `search` HTTP 403 and 503 calls, and an HTTP 200 `lookup` Tool Error.
  This yields 8 series and 56 samples.

Agent metrics use `callee_instance_type="agent"` and an empty `callee_tool`;
MCP metrics keep `callee_method="tools/call"` and the actual Tool name in
`callee_tool`. The seven metrics are `upstream_rq_total`,
`upstream_rq_success`, `upstream_rq_4xx`, `upstream_rq_5xx`,
`upstream_rq_timeout` (total duration in milliseconds),
`upstream_rq_max_timeout`, and `upstream_rq_min_timeout`.

Only the caller enables the stat reporter. Pull mode exposes
`/metrics` on `127.0.0.1:<ephemeral-port>` and keeps the SDK alive until the
runner scrapes and verifies the exported window. Push mode flushes sealed
Agent and MCP v2 batches while destroying the SDK Context.

## Usage

```bash
POLARIS_SERVER_ADDRESS=<host>:8091 \
  ./integration/monitoring/run-local.sh

POLARIS_SERVER_ADDRESS=<host>:8091 \
POLARIS_PUSHGATEWAY_ADDRESS=http://<pushgateway>:9091 \
  ./integration/monitoring/run-local.sh --mode push
```

Manual processes:

```bash
python -m examples.agentscope.monitoring.provider \
  --polaris-server <host>:8091 \
  --namespace polaris-python-ai-integration \
  --agent-service demo-agent \
  --mcp-service demo-mcp

python -m examples.agentscope.monitoring.caller \
  --polaris-server <host>:8091 \
  --namespace polaris-python-ai-integration \
  --agent-service demo-agent \
  --mcp-service demo-mcp \
  --mode pull --scenario mixed --hold
```

Push mode treats HTTP 200 or 202 as acceptance. Durable persistence,
cross-replica deduplication, and completion-minute aggregation remain
gateway-side responsibilities.
