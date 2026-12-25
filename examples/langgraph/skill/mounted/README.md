# Read the Skills mounted on an Agent

[中文](README-zh.md)

Reads the mount list from the configured service. The recorded mount version takes precedence over the CLI version.

```bash
uv run --no-sync python -m examples.langgraph.skill.mounted.main \
  --address <polaris-host>:8091 --skill-service weather-agent --message /skill-list
```
