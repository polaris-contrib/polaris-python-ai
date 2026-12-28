# Monitoring Integration Verification

[中文](README-zh.md)

This suite verifies A2A and MCP call monitoring end to end with a real Polaris
registry and the real Python SDK v2 Prometheus plugin. Local execution supports
Pull and Push (Pull is the default); cloud packages support Push only.
Cloud `run-e2e.sh` includes this monitoring case by default and runs it in Push
mode.

The entrypoint verifies that the paired `polaris-python` build provides
`PrometheusConfig.report_version`, `interval`, and the v2 metric constants. An
older published `0.2.0` wheel fails immediately with an actionable error instead
of reaching metric verification with a `TypeError` or drifted constants.

See [`../test.md`](../test.md) (Chinese) for the full scenario matrix, seven
metrics, Pull/Push assertions, and artifacts, and
[`../cloud/test.md`](../cloud/test.md) (Chinese) for the cloud execution and
cleanup procedure.

## Local Usage

```bash
# Default Pull + mixed scenario (8 series / 56 samples)
POLARIS_SERVER_ADDRESS=<host>:8091 \
  ./integration/monitoring/run-local.sh

# Four-series success-only scenario
POLARIS_SERVER_ADDRESS=<host>:8091 \
  ./integration/monitoring/run-local.sh --scenario success

# Local Push through a loopback relay to a Pushgateway
POLARIS_SERVER_ADDRESS=<host>:8091 \
POLARIS_PUSHGATEWAY_ADDRESS=http://<pushgateway>:9091 \
  ./integration/monitoring/run-local.sh --mode push

# Keep the provider and Pull caller processes alive for cleanup
POLARIS_SERVER_ADDRESS=<host>:8091 \
  ./integration/monitoring/run-local.sh --framework langgraph --retain
```

Cloud wrappers invoke the same engine with Push forced:

Use `--framework langgraph` to exercise configured non-streaming and streaming A2A calls, MCP tools and native RemoteGraph through LangGraph without requiring an AI Agent catalog snapshot. Native graph services register as `AI_AGENT` and report in the `agent` group. LangGraph verifies 10 series / 70 samples in `mixed` and 6 series / 42 samples in `success`.

```bash
./integration/monitoring/run-local.sh --framework langgraph \
  --polaris-server '<host>:8091' --scenario mixed
```

```bash
./integration/monitoring/run-cloud-push.sh \
  --polaris-server <host>:8091 \
  --pushgateway-address http://<pushgateway>:9091
```

The default namespace is `polaris-python-ai-integration`; `default` is
rejected. The runner creates an owned namespace and Agent/MCP services through
the Console HTTP API (default port `8090`, override with `--console-address`
or `--polaris-http-port`). Service metadata records the exact run ownership,
and cleanup refuses to delete services whose ownership does not match.
`--run-id` selects the run directory while `--ownership-id` selects service
names and ownership metadata; it defaults to `--run-id`, and the unified cloud
entrypoint assigns a separate run directory and ownership ID to each framework.
An explicit `--run-dir` must not exist, be empty, or contain only the cloud
wrapper's initial `manifest.json`/`console.log`; directories with old receipts
are rejected.

Tokens come only from `POLARIS_TOKEN`, `POLARIS_SERVICE_TOKEN`,
`POLARIS_CONSOLE_TOKEN`, `POLARIS_E2E_SERVICE_TOKEN`, and
`PUSHGATEWAY_TOKEN`.

## Pull Verification

The caller exposes the real `GET /metrics` endpoint. The runner waits for
service registration and the MCP Service Contract, drives the deterministic
`success` or `mixed` calls on one SDK Context, then:

1. Polls `/metrics` and requires `X-Polaris-Metrics-Window-ID`.
2. Saves each distinct window snapshot.
3. Merges windows by summing counts/durations and taking global max/min.
4. Asserts exact series, labels, seven metric values, sample totals, and
   single/multi-call duration relationships.

After closing its reporter, the caller writes `drained`, `dropped`,
`delivered`, `stream_errors`, and `update_failures` to `caller.ready.json`.
The runner checks these counters before metric verification so lost results
or SDK update failures fail with the direct cause.

## Push Verification

The SDK sends v2 PUT batches to an ephemeral `127.0.0.1` relay. The relay
validates v2 headers and path, forwards to the configured Pushgateway, and
treats HTTP 200/202 as acceptance. A non-empty
`X-Polaris-Metrics-Accepted-Batch-ID` must match the request batch ID when
present. Accepted batches are persisted under `push-receipts/`, with
`push-agent.accepted.json` and `push-mcp.accepted.json` as the two completion
markers.

The verifier waits for both acceptance markers, merges all accepted batches, asserts
Push labels omit `callee_instance_type` and `metric_name`, and checks the
exact seven metrics for Agent and MCP. Legacy v1 `/instance/...` requests
return HTTP 410 with a warning and are never treated as accepted. The relay
serializes lookup, forwarding, and receipt recording for one batch and uses a
3-second upstream timeout below the SDK's 5-second request timeout.
`--verify-timeout` applies to each serial stage, and timeout errors include the
stage name and elapsed time.

## Cleanup and Artifacts

Normal completion, including failures, stops the caller and provider,
deregisters instances, and deletes the owned services and MCP Service
Contract. `--keep-remote` retains remote resources while stopping local
processes. `--retain` keeps the provider, Pull caller, and remote resources
alive, records `retained-processes.json`, and leaves cleanup to:

```bash
./integration/monitoring/cleanup.sh --dry-run
./integration/monitoring/cleanup.sh --run-dir integration/monitoring/.logs/<run>
```

Run artifacts include `run.log`, `environment.txt`, `manifest.json`,
`summary.json`, `analysis.txt`, `provider.log`, `caller.log`, Pull snapshots
or Push receipts, `retained-processes.json` when retained, and the
`resources.json` ownership record.
