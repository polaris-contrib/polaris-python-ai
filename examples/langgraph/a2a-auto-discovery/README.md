# Discover and call A2A Agents from LangGraph

[中文](README-zh.md)

The coordinator uses a native `StateGraph`. When discovery is enabled, the
model searches the current Polaris namespace, then delegates to one Agent
using its `candidate_id`. A configured static match sends an A2A request
directly. The default deterministic model requires no API key.

## Run the example

Install the dependencies from the repository root. LangGraph auto discovery
uses `polaris-python-ai[langgraph,a2a]`. This example also installs dependencies
for the AgentScope Provider and the ASGI servers.

```bash
uv sync --locked --extra langgraph --extra a2a --extra agentscope --group dev
export POLARIS_SERVER_ADDRESS='<host>:8091'
export POLARIS_NAMESPACE=polaris-python-ai-integration
```

Use a Polaris server that supports `AI_AGENT` catalog discovery. In a namespace
with manual publication, publish each service before searching. Set
`POLARIS_TOKEN` and `POLARIS_SERVICE_TOKEN` if required by the environment.
Run the two Providers in separate terminals.

```bash
uv run --no-sync python -m examples.agentscope.a2a-auto-discovery.provider.main \
  --namespace "$POLARIS_NAMESPACE" --service billing-refunds --port 8080

uv run --no-sync python -m examples.langgraph.a2a-auto-discovery.provider.main \
  --namespace "$POLARIS_NAMESPACE" --service order-status --port 8081
```

Each Provider registers its instance and AgentCard when its HTTP server is
ready. The LangGraph Provider uses an `AgentExecutor` to forward A2A input to
`graph.ainvoke()`. The Providers register the local source IP used to reach
Polaris by default. The instance port is `1` and the request port comes from
the AgentCard.

```bash
uv run --no-sync python -m examples.langgraph.a2a-auto-discovery.coordinator.main \
  --enable-auto-discovery --message 'help with billing refunds and order status'
```

The default reply is `completed: billing-refunds: help with billing refunds and order status`.
Pass `--static-service order-status` to exercise a direct A2A call.
Pass `--fallback-service billing-refunds` to configure a fallback for temporary
catalog failures. With discovery disabled, the local model answers tasks that
have no static target.

## Connect your application

- Set `PolarisLangGraphConfig.a2a_auto_discovery` or
  `POLARIS_AI_LANGGRAPH_A2A_AUTO_DISCOVERY_ENABLED=true`. Under the same
  environment prefix, `MAX_CANDIDATES` defaults to 10 (range 1–10) and
  `MAX_HOPS` defaults to 3 (range 1–5). The default `top_k` is 5, bounded by
  the configured candidate limit.
- Discovery tools require `langgraph-prebuilt>=1.0.2` after installing
  `[langgraph,a2a]`. Projects that pin an earlier LangGraph can install
  `langgraph>=1.0.2,<2` alongside those extras.
- Pass a model that implements `bind_tools()` and async `ainvoke()` to
  `build_coordinator_graph(model, discovery, dispatch_static)` or call
  `await main(argv, model=model)`. To build your own graph, use `TurnContext`
  and `discovery.tool_node` and invoke it inside `discovery.turn(...)`.
  When using `astream()`, close the iterator with `aclosing()` inside the turn.
  In a graph with other tools, route any batch containing an A2A call to this
  node before dispatching any tools in the batch.
- Supply `principal`, `tenant`, and static targets from authenticated
  application context. If identity can change during execution, pass an
  `identity_provider` that reads the current trusted identity. A2A receivers
  that delegate onward should propagate an authenticated chain with
  `wrap_agent_asgi_app(verify_upstream=..., require_chain=True)`.
- The reference graph uses `checkpointer=False` and returns only its final
  reply. It summarizes a delegation with the unbound model. Complete any
  human approval before invoking the coordinator graph.

[Coordinator and model entry point](coordinator/main.py) · [Offline and real-registry checks](../../../integration/cases/langgraph/a2a-auto-discovery/test.md)
