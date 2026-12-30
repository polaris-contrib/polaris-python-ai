# LangGraph Examples

[中文](README-zh.md)

This directory contains runnable examples that connect LangGraph graphs to
Polaris. All examples use deterministic models or read A2A/MCP/Skill resources
directly, so no model API key is required. Every subdirectory has its own
README and Makefile. Integration verification, log collection and cleanup live
under [`../../integration`](../../integration/README.md).

## Install

From the repository root:

```bash
uv sync --all-extras
```

Install only the extras you need when working on a single example, for example
`uv sync --locked --extra langgraph --extra a2a --group dev`. Run examples with
`uv run --no-sync python -m ...`.

## Example Map

| Directory | Purpose | Entrypoint | Verification case |
| --- | --- | --- | --- |
| [`a2a/`](a2a/README.md) | Known-service A2A Provider/Consumer | `examples.langgraph.a2a.provider.main`, `examples.langgraph.a2a.consumer.main` | `langgraph/a2a` |
| [`a2a-auto-discovery/`](a2a-auto-discovery/README.md) | Search the AI Agent catalog, select a candidate and delegate | `...a2a-auto-discovery.coordinator.main`, `...a2a-auto-discovery.provider.main` | `langgraph/a2a-auto-discovery` |
| [`remote_graph/`](remote_graph/README.md) | Register a compatible endpoint and invoke it with native `RemoteGraph` | `...remote_graph.provider.main`, `...remote_graph.consumer.main` | `langgraph/remote_graph` |
| [`mcp/`](mcp/README.md) | Discover MCP instances and read the Service Contract | `examples.langgraph.mcp.main` | `langgraph/mcp` |
| [`mcp/agent/`](mcp/agent/README.md) | Run an MCP echo Server and call its Tool from a native graph | `examples.langgraph.mcp.agent.main` | `langgraph/mcp/agent` |
| [`skill/published/`](skill/published/README.md) | Load a published Skill in a native graph | `examples.langgraph.skill.published.main` | `langgraph/skill/published` |
| [`skill/mounted/`](skill/mounted/README.md) | Load Skills mounted on an Agent service snapshot | `examples.langgraph.skill.mounted.main` | `langgraph/skill/mounted` |
| [`skill/console_agent/`](skill/console_agent/README.md) | Serve repeated Skill requests on one graph | `examples.langgraph.skill.console_agent.main` | `langgraph/skill/console_agent` |
| [`skill/dynamic_agent/`](skill/dynamic_agent/README.md) | A2A Agent in mounted mode whose service mounts refresh without restart | `examples.langgraph.skill.dynamic_agent.main` | `langgraph/a2a/dynamic_skill` |
| [`monitoring/`](monitoring/caller.py) | Call-monitoring Caller for LangGraph/RemoteGraph/A2A/MCP | `integration/monitoring/run-local.sh --framework langgraph` | `langgraph/monitoring` |

## Basic A2A

[`a2a/`](a2a/README.md) shows the minimal known-service path. The Provider puts a
native `StateGraph` behind an A2A `AgentExecutor`; the Consumer resolves an
AgentCard and sends one request from a graph node.

```bash
export POLARIS_SERVER_ADDRESS='<host>:8091'

uv run --no-sync python -m examples.langgraph.a2a.provider.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-graph-agent --port 8082
```

In another terminal:

```bash
uv run --no-sync python -m examples.langgraph.a2a.consumer.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-graph-agent \
  --message 'Hello LangGraph'
```

Expected reply: `echo-graph-agent: Hello LangGraph`.
[Provider](a2a/provider/README.md) supports `--multi-protocol`,
`--skill-source published|mounted`, `--skill-name`, `--skill-version`,
`--skill-service`, `--skill-refresh-interval` and `--mcp-service`, so a graph
can combine Skills and MCP tools. [Consumer](a2a/consumer/README.md) can pin a
protocol with `--protocol-binding`.

## A2A Auto Discovery

[`a2a-auto-discovery/`](a2a-auto-discovery/README.md) uses a coordinator graph
to search the Polaris AI Agent catalog and delegate by `candidate_id` to an
AgentScope or LangGraph Provider. The server must support `AI_AGENT` catalog
queries and one-shot instance lookup.

```bash
export POLARIS_NAMESPACE='<namespace>'

# Terminal 1: AgentScope or LangGraph Provider
uv run --no-sync python -m examples.langgraph.a2a-auto-discovery.provider.main \
  --namespace "$POLARIS_NAMESPACE" --service order-status --port 8081

# Terminal 2: coordinator
uv run --no-sync python -m examples.langgraph.a2a-auto-discovery.coordinator.main \
  --namespace "$POLARIS_NAMESPACE" --enable-auto-discovery \
  --message 'help with billing refunds and order status'
```

See the subdirectory README for the second Provider, static-first behavior,
disabled-search path and fallback configuration. Applications configure
`PolarisLangGraphConfig.a2a_auto_discovery` or set
`POLARIS_AI_LANGGRAPH_A2A_AUTO_DISCOVERY_ENABLED=true`.

## RemoteGraph

[`remote_graph/`](remote_graph/README.md) registers a minimal LangGraph
Server-compatible endpoint, resolves it through ordinary Polaris instance
discovery and invokes it with native `RemoteGraph`. The Provider registers
`ai-agent-name` plus `langgraph.graph-id`, `langgraph.path` and
`langgraph.protocol`; the Consumer does not query the AI Agent catalog.

```bash
uv run --no-sync python -m examples.langgraph.remote_graph.provider.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-langgraph \
  --graph-id echo-graph --port 8123

uv run --no-sync python -m examples.langgraph.remote_graph.consumer.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-langgraph \
  --graph-id echo-graph --message 'Hello RemoteGraph'
```

Expected reply: `echo-langgraph: Hello RemoteGraph`.

## MCP

[`mcp/`](mcp/README.md) uses `examples.langgraph.mcp.main` to discover MCP
instances, resolve the `/mcp` endpoint and read the Service Contract.
`--discovery-only` skips the MCP HTTP endpoint and checks instances and
contracts.

```bash
uv run --no-sync python -m examples.langgraph.mcp.main \
  --address "$POLARIS_SERVER_ADDRESS" --service inventory-mcp
```

[`mcp/agent/`](mcp/agent/README.md) starts and registers an MCP echo Server,
then calls its tool from a native `ToolNode`. It supports
`--transport streamable-http|sse|stdio`; `--serve-only` keeps the HTTP server
alive for other examples or `--retain` cleanup flows.

```bash
uv run --no-sync python -m examples.langgraph.mcp.agent.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-mcp \
  --transport streamable-http --message hello
```

## Skill

[`skill/`](skill/README.md) contains four Skill usage patterns. Standalone
examples are deterministic local graphs or A2A Providers and require the
referenced Skill or mount to exist in Polaris. Integration verification prepares
a shared Skill fixture before running cases.

- [Published Skill](skill/published/README.md): load a named/versioned published
  Skill and read its body through the `read_skill` tool.

  ```bash
  uv run --no-sync python -m examples.langgraph.skill.published.main \
    --address "$POLARIS_SERVER_ADDRESS" \
    --skill-name weather --message /skill-list --message '/skill weather'
  ```

- [Mounted Skill](skill/mounted/README.md): read the mount name/version from a
  service snapshot and download that version.

  ```bash
  uv run --no-sync python -m examples.langgraph.skill.mounted.main \
    --address "$POLARIS_SERVER_ADDRESS" \
    --skill-service weather-agent --message /skill-list
  ```

- [Console multi-request](skill/console_agent/README.md): reuse one Loader and
  compiled graph across `--message` turns, with a fresh Skill snapshot per turn
  and `checkpointer=False`.

  ```bash
  uv run --no-sync python -m examples.langgraph.skill.console_agent.main \
    --address "$POLARIS_SERVER_ADDRESS" --skill-name weather \
    --message /skill-list --message '/skill weather'
  ```

- [Dynamic mounted Agent](skill/dynamic_agent/README.md): start a LangGraph A2A
  Provider in mounted mode and refresh service mounts every `500ms` by default.
  Initial `/skill-list` returns `No skills`; after a Console or management API
  mount, the same instance serves `/skill-list` and `/skill <name>` without a
  restart.

  ```bash
  uv run --no-sync python -m examples.langgraph.skill.dynamic_agent.main \
    --address "$POLARIS_SERVER_ADDRESS" \
    --namespace "$POLARIS_NAMESPACE" \
    --service langgraph-dynamic-skill-agent
  ```

## Call Monitoring

[`monitoring/`](monitoring/caller.py) works with the AgentScope monitoring
Provider to verify v2 metrics for native Runs, static non-streaming/streaming A2A
calls and MCP tools. Local mode defaults to Pull:

```bash
./integration/monitoring/run-local.sh --framework langgraph
./integration/monitoring/run-local.sh --framework langgraph --retain
./integration/monitoring/cleanup.sh --dry-run
./integration/monitoring/cleanup.sh
```

`--retain` keeps the Provider, Pull Caller and remote resources until
`integration/monitoring/cleanup.sh` cleans them. The unified cloud entrypoint
`./run-e2e.sh --only langgraph/monitoring` uses Push mode.

## Integration Verification and Shared Fixtures

```bash
# Offline verification for all LangGraph cases
./integration/verify.sh --only langgraph

# Real Polaris verification
./integration/verify_e2e.sh --only langgraph

# Retain one case, a group, a comma-separated selection or --all
./integration/verify_e2e.sh --only langgraph/a2a/provider --retain
./integration/verify_e2e.sh --only langgraph --retain
```

`--only langgraph` contains 10 E2E cases: basic A2A, auto-discovery, RemoteGraph,
MCP discovery, MCP Agent, three Skill cases, dynamic mounted Skill and enhanced
AgentCard. The cloud entrypoint `run-e2e.sh` calls
`integration/cloud/fixtures.py prepare` before cases and creates one shared
published Skill, mounted Agent and MCP fixture reused by LangGraph and
AgentScope cases.

The three LangGraph Skill cases, dynamic-mount case and enhanced AgentCard case
each create their own `AI_AGENT` service, named like:

- `langgraph-skill-published-<timestamp>`
- `langgraph-skill-mounted-<timestamp>`
- `langgraph-skill-console-<timestamp>`
- `langgraph-a2a-dynamic-skill-<timestamp>`
- `langgraph-a2a-agentcard-<timestamp>`
- `langgraph-a2a-agentcard-mcp-<timestamp>`

Each A2A instance carries `ai-agent-name`, `ai-agent-card` and
`ai-a2a-version` metadata, uses registration port `1` by default and stores the
business port in the AgentCard interface URL.

Normal runs clean shared fixtures according to `fixtures.json`. With
`--retain`, processes, services, the shared Skill and fixtures remain, and
`manifest.json` records `fixtures.retained=true`. Stop and clean all retained
resources with:

```bash
./cleanup.sh --dry-run
./cleanup.sh --force --delete-services
```

`--delete-services` verifies ownership before deleting E2E services, shared
fixtures from `fixtures.json` and monitoring resources. External resources
provided through `POLARIS_SKILL_NAME`, `POLARIS_AGENT_SERVICE` or
`POLARIS_MCP_SERVICE` are reused and never deleted. When retained processes must
use external resources, provide them through those variables and pass
`--no-prepare-fixtures`.

## Common Options and Artifacts

All examples accept `--config`, `--address`, `--skill-address`, `--namespace`
and `--timeout`; omitted addresses come from environment variables or
`polaris.yaml`. A2A services additionally support `--host`, `--port`,
`--registration-port`, `--ttl` and `--service-token`. When `--host` is omitted,
the source IP selected for the Polaris route is used. `--multi-protocol` exposes
JSONRPC 1.0, JSONRPC 0.3 compatibility and HTTP+JSON 1.0 on one listener.

Each example directory provides `build`, `run`, `package` and `clean` Make
targets. Logs, `console.log`, `verification.log`, `result.json` and categorized
SDK logs are stored per case under `integration/cases/<case>/.logs/`. See
[`../../integration/cases/langgraph/test.md`](../../integration/cases/langgraph/test.md)
for assertions and resource records.
