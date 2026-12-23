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
`--retain` is limited to the A2A Provider case; a successful real verification
keeps the recorded Provider process running until cleanup.

See [`test.md`](test.md) for the 15-case overview, case coverage, environment
variables, artifacts and cleanup scope.

Cloud packages support both `run-e2e.sh` (default
`agentscope/a2a-auto-discovery`) and `run-monitoring-e2e.sh` (Push-only A2A/MCP
v2 monitoring), bundling both the local `polaris-python-ai` feature wheel and
the sibling `polaris-python` feature wheel. See
[`cloud/README.md`](cloud/README.md) for packaging, upload, execution, cleanup
and log transfer.

Verification, log and cleanup automation runs exclusively from `integration/`.

## Call Monitoring And Cloud Verification

- [`monitoring/`](monitoring/README.md): real-Polaris A2A/MCP v2 monitoring
  verification; local default is Pull, with optional Push.
- [`cloud/`](cloud/README.md): packages both monitoring branches for cloud
  Push-only verification, log collection, and owned-resource cleanup.
