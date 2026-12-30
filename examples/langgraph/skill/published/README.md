# Read a published Polaris Skill

[中文](README-zh.md)

Loads the Skill ZIP and runs its read tool in a native graph. Add `--skill-version` to select a specific version.

```bash
uv run --no-sync python -m examples.langgraph.skill.published.main \
  --address <polaris-host>:8091 --skill-name weather --message '/skill weather'
```
