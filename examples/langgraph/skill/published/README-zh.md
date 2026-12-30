# 读取已发布的 Polaris Skill

[English](README.md)

加载已发布的 Skill ZIP，在原生图中读取正文。可用 `--skill-version` 选择指定版本。

```bash
uv run --no-sync python -m examples.langgraph.skill.published.main \
  --address <polaris-host>:8091 --skill-name weather --message '/skill weather'
```
