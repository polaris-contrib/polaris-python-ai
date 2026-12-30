# Dynamic Mounted Skill Agent

Start a LangGraph A2A Agent in `mounted` mode. It refreshes the service's
Skill mounts every `500ms` by default. The initial `/skill-list` returns
`No skills`; after a Skill is mounted through the Console or management API,
the same Provider instance serves `/skill-list` and `/skill <name>` without a
restart.

```bash
uv run --no-sync python -m examples.langgraph.skill.dynamic_agent.main \
  --address <polaris-host>:8091 \
  --namespace <namespace> \
  --service langgraph-dynamic-skill-agent
```

Verification:

```bash
./integration/verify.sh --only langgraph/a2a/dynamic_skill
./integration/verify_e2e.sh --only langgraph/a2a/dynamic_skill
```

The example reuses the LangGraph A2A Provider and `PolarisLangGraphSkillLoader`
without fixed Skill references. Each graph invocation gets its own snapshot,
and the loader reads mount changes from the same service on its refresh cycle.
Real integration verification prepares the shared published Skill first. With
`--retain`, the Provider, Agent service and shared Skill remain until
`cleanup.sh --force --delete-services` verifies ownership and removes them.
