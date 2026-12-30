# 动态挂载 Skill Agent

以 `mounted` 模式启动 LangGraph A2A Agent，默认每 `500ms` 刷新服务挂载。
启动时没有挂载 Skill，`/skill-list` 返回 `No skills`；通过 Console 或管理
API 给当前服务挂载 Skill 后，同一实例无需重启即可使用 `/skill-list` 和
`/skill <name>`。

```bash
uv run --no-sync python -m examples.langgraph.skill.dynamic_agent.main \
  --address <polaris-host>:8091 \
  --namespace <namespace> \
  --service langgraph-dynamic-skill-agent
```

验证用例：

```bash
./integration/verify.sh --only langgraph/a2a/dynamic_skill
./integration/verify_e2e.sh --only langgraph/a2a/dynamic_skill
```

该示例直接复用 LangGraph A2A Provider 与 `PolarisLangGraphSkillLoader`，不设置
固定 Skill 引用；挂载完全由外部管理操作写入。每轮图调用使用独立快照，Loader
按刷新周期读取同一服务的挂载变更。
真实集体验证会先准备共享已发布 Skill；`--retain` 时保留 Provider、Agent 服务
和共享 Skill，`cleanup.sh --force --delete-services` 按归属清理。
