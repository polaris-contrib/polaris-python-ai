# 读取 Agent 挂载的 Skill

[English](README.md)

从指定 Agent 服务读取挂载列表。下载优先使用挂载记录中的版本。

```bash
uv run --no-sync python -m examples.langgraph.skill.mounted.main \
  --address <polaris-host>:8091 --skill-service weather-agent --message /skill-list
```
