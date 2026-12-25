# Reuse a LangGraph graph across Skill invocations

[中文](README-zh.md)

Runs a deterministic model through the native tool loop. Repeat `--message` to reuse the same graph and loader.

```bash
uv run --no-sync python -m examples.langgraph.skill.console_agent.main \
  --address <polaris-host>:8091 --skill-name weather --message /skill-list --message '/skill weather'
```
