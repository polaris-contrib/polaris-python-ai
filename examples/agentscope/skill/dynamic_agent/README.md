# Dynamic Mounted Skill Agent

Start an AgentScope A2A Agent in `mounted` mode. It refreshes the service's
Skill mounts every `500ms` by default. The initial `/skill-list` returns
`No skills`; after a Skill is mounted through the Console or management API,
`/skill-list` and `/skill <name>` use it without restarting the Provider.

```bash
uv run --no-sync python -m examples.agentscope.skill.dynamic_agent.main \
  --address <polaris-host>:8091 \
  --namespace <namespace> \
  --service polaris-dynamic-skill-agent
```

Verification:

```bash
./integration/verify.sh --only agentscope/a2a/dynamic_skill
./integration/verify_e2e.sh --only agentscope/a2a/dynamic_skill
```

The example reuses the AgentScope A2A Provider and `PolarisSkillLoader`
without fixed Skill references. Mounts are written by external management
operations and become visible on the same Provider instance after a refresh.
Real integration verification prepares the shared published Skill first. With
`--retain`, the Provider, Agent service and shared Skill remain until
`cleanup.sh --force --delete-services` verifies ownership and removes them.
