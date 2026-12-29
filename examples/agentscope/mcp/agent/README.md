# MCP Agent

This example starts a real MCP streamable HTTP server, registers it in Polaris,
discovers the healthy instance, and invokes its read-only `echo_text` Tool from
an AgentScope `Agent`. The local fixture makes the example runnable without a
pre-existing MCP deployment.

```bash
python -m examples.agentscope.mcp.agent.main \
  --address 127.0.0.1:8091 \
  --namespace polaris-python-ai-integration
```

When `--host` is omitted, the MCP instance is registered with the local TCP
source IP selected for the effective Polaris server and its dynamic listener
port. `--host` remains available as an explicit local-address override.
With HTTP transport, `--serve-only` registers the server, prints the ready JSON,
and keeps listening; integration `--retain` uses this mode until cleanup stops it.
