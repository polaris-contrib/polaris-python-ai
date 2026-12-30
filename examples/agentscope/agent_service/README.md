# Agent Service

This example hosts a native AgentScope `Agent` behind a minimal FastAPI
service. It keeps one Agent per `session_id`, registers the HTTP listener in
Polaris, exposes `/health` and `/chat`, and can load published Polaris Skills.

```bash
python -m examples.agentscope.agent_service.main \
  --address 127.0.0.1:8091 \
  --namespace polaris-python-ai-integration \
  --load-skills \
  --skill-name self-improvement
```

When `--host` is omitted, the example connects to the effective Polaris server
and uses the selected local TCP source IP for both HTTP listening and instance
registration. `--address`, environment variables, and `--config` all determine
that server address; `--host` is only an explicit override.

The registered instance carries `ai-agent-name=<service>` so Polaris classifies
the service as an AI Agent, along with `framework=agentscope` and
`agent-service=true`. It does not publish an A2A AgentCard because it only
exposes the custom `/health` and `/chat` HTTP endpoints.

The in-process session cache keeps at most 100 Agents and evicts entries that
have been idle for one hour by default. Use `--max-sessions` and
`--session-ttl` to change those bounds; a zero TTL disables idle expiry while
the maximum still applies.

```bash
curl http://127.0.0.1:8000/health
curl -X POST http://127.0.0.1:8000/chat \
  -H 'Content-Type: application/json' \
  -d '{"session_id":"demo","message":"/skill-list"}'
```

The example focuses on the AgentScope-to-Polaris integration surface. It does
not bundle AgentScope's Redis-backed multi-tenant application deployment.
