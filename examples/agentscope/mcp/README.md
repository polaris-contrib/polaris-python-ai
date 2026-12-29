# MCP Resolver

Discover a healthy MCP Server through Polaris, derive the native AgentScope MCP
URL, read the service contract and print disabled Tool names.

```bash
python -m examples.agentscope.mcp.main \
  --address 127.0.0.1:8091 --service search-mcp --connect
```

`--connect` performs the native MCP handshake and `tools/list`. Without it the
example only verifies registry metadata and contract filtering. When the server
returns `service_features`, `DISABLED` `MCP_TOOL` entries are hidden from the
client list and rejected locally on call. If the server omits feature details
and returns only contract identity, `disabled_tools` is empty; the real case
asserts the list type while the offline case strictly asserts `["disabled_tool"]`.

The [agent](agent/) example additionally starts a self-contained Streamable HTTP
MCP Server, registers it in Polaris, and invokes its Tool through an Agent.
