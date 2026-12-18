# A2A Agent Auto Discovery

This demo shows a coordinator discovering a downstream A2A Agent for a task and
delegating to it with the `candidate_id` from the current discover result.
Downstream Agents keep registering their AgentCard in instance metadata.

## Layout

- `provider`: registers one echo downstream Agent. Start two instances to model
  `billing-refunds` and `order-status`.
- `coordinator`: enables `PolarisA2AAutoDiscoveryConfig` and uses the two fixed
  tools `discover_agents` and `invoke_agent` to search, select and invoke.

## Run

```bash
# terminal 1
examples/agentscope/a2a-auto-discovery/provider/bin --service billing-refunds --port 18081
# terminal 2
examples/agentscope/a2a-auto-discovery/provider/bin --service order-status --port 18082
# terminal 3
examples/agentscope/a2a-auto-discovery/coordinator/bin --message "help me refund order 123"
```

A reachable Polaris server is required (`POLARIS_SERVER_ADDRESS` or `--address`).
The deployment must support filtered AI Agent listing and hiding undiscoverable
Agents.

Options:

- `--max-candidates`: candidate cap, default 10, range 1–10.
- `--max-hops`: delegation hop cap, default 3, range 1–5.
- `--static-service`: tasks containing this text are treated as statically
  matched; auto discovery tools are hidden for that reply.
- `--fallback-service`: authorized static fallback used once when the catalog
  is temporarily unavailable.

The demo uses a deterministic local model and requires no model API key;
replace `runtime.create_agent(..., model=...)` to use a real model.
