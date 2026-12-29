# AgentScope Integration Verification

This directory owns offline and real-service E2E verification. Runnable code
stays under [`../examples`](../examples); cases here import those entry points
and verify registration, discovery, calls, Skill loading, MCP behavior, process
lifecycle and AI log isolation.

```bash
./integration/verify.sh
./integration/verify.sh --only agentscope/a2a
./integration/verify_e2e.sh --only agentscope/mcp/agent
./integration/verify_e2e.sh --only agentscope/a2a/provider --retain
./integration/logs.sh --latest --tail 50
./integration/cleanup.sh --dry-run

# Build a self-contained cloud test package and import returned logs
./integration/cloud/build-package.sh
./integration/cloud/import-logs.sh <returned-logs.tar.gz>
```

Real-service verification uses `polaris-python-ai-integration` by default. Provide
`POLARIS_SERVER_ADDRESS`, an optional service token, and the fixtures required
by selected cases. Published, mounted and MCP fixture requirements are checked
before each case starts.

Each case retains artifacts under `integration/cases/<case>/.logs/`. Offline
verification replaces only the Polaris gRPC boundary. Real verification uses
the configured Polaris and Pushgateway endpoints.
Real `verify_e2e.sh --retain` works for exactly one individual case. Framework
and parent groups are rejected because every successful case would retain one
live verifier process with its SDK contexts, threads and connections. A
successful verification keeps the actual Provider/Server process registered
until cleanup. The monitoring runner supports `--retain` as well, keeping
Provider and Pull Caller processes alive until `integration/monitoring/cleanup.sh`.

Run `./integration/verify.sh --only langgraph` to check basic LangGraph A2A,
A2A auto-discovery and RemoteGraph registration/invocation. Use the same
selector with `verify_e2e.sh` to connect to a real registry.

See [`test.md`](test.md) for the 24 E2E cases plus `agentscope/monitoring` and
`langgraph/monitoring`, execution steps, assertions, environment variables,
artifacts and cleanup scope.

Cloud packages support `run-e2e.sh` (by default all 24 E2E cases plus both
framework monitoring cases in Push mode) and standalone
`run-monitoring-e2e.sh`, bundling both the local `polaris-python-ai` feature
wheel and the sibling `polaris-python` feature wheel. For the complete cloud
test procedure, selection rules, pass criteria and recovery steps, see
[`cloud/test.md`](cloud/test.md) (Chinese). See
[`cloud/README.md`](cloud/README.md) for packaging, upload, cleanup and log transfer.

Verification, log and cleanup automation runs exclusively from `integration/`.

## Call Monitoring And Cloud Verification

- [`monitoring/`](monitoring/README.md): real-Polaris A2A/MCP v2 monitoring
  verification; local default is Pull, with optional Push.
- [`cloud/test.md`](cloud/test.md): complete cloud test procedure for the
  default 26-case selection, fixture lifecycle, pass criteria and recovery.
- [`cloud/`](cloud/README.md): packages both monitoring branches for cloud
  Push monitoring verification and the full E2E suite, log collection, and
  owned-resource cleanup.
