# 动态挂载 Skill Agent

以 `mounted` 模式启动 AgentScope A2A Agent，默认每 `500ms` 刷新服务挂载。
启动时没有挂载 Skill，`/skill-list` 返回 `No skills`；通过 Console 或管理
API 给当前服务挂载 Skill 后，无需重启即可使用 `/skill-list` 和
`/skill <name>`。

```bash
uv run --no-sync python -m examples.agentscope.skill.dynamic_agent.main \
  --address <polaris-host>:8091 \
  --namespace <namespace> \
  --service polaris-dynamic-skill-agent
```

验证用例：

```bash
./integration/verify.sh --only agentscope/a2a/dynamic_skill
./integration/verify_e2e.sh --only agentscope/a2a/dynamic_skill
```

该示例直接复用 AgentScope A2A Provider 与 `PolarisSkillLoader`，不设置固定
Skill 引用；挂载完全由外部管理操作写入。周期刷新，不需要重启 Provider。
真实集体验证会先准备共享已发布 Skill；`--retain` 时保留 Provider、Agent 服务
和共享 Skill，`cleanup.sh --force --delete-services` 按归属清理。
