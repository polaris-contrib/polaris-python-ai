# Consumer Example

Run from the project root after installing the example dependencies:

```bash
python -m examples.agentscope.a2a.consumer.main --address <host>:8091 --service echo-agent --message 'Hello Polaris'
./integration/verify.sh --only agentscope/a2a/consumer
```

Use `--config examples/agentscope/polaris.yaml` to start from YAML.
Repeat `--message` for a multi-turn conversation; the native A2A client is reused.
Use `--protocol-binding JSONRPC` or `--protocol-binding HTTP+JSON` to pin one
transport when a card advertises several interfaces; `--caller-key` keeps a
separate sticky instance per caller.
The consumer selects the AgentCard codec from `ai-a2a-version` and validates
interface hosts and instance version. The callable endpoint comes from the
AgentCard, not the registration identity port.
`make build` creates `bin`; `make package` creates `.build/consumer.tar.gz`
with shared helpers; `make clean` removes build products. Logs and backups
are kept per run. See [test.md](../../../../integration/cases/agentscope/a2a/consumer/test.md) and the parent documentation.
