# 用同一张图运行多个 Skill 请求

[English](README.md)

确定性模型通过原生工具节点读取正文。重复传入 `--message` 时复用图和 Loader，每轮使用自己的 Skill 快照。

```bash
uv run --no-sync python -m examples.langgraph.skill.console_agent.main \
  --address <polaris-host>:8091 --skill-name weather --message /skill-list --message '/skill weather'
```
