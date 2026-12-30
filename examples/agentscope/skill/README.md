# Skill Integration

Published loaders list and download Skill ZIPs. Mounted loaders discover
service metadata and load only mounts in the selected namespace.

```bash
./integration/verify.sh --only agentscope/skill
./integration/verify_e2e.sh --only agentscope/skill
```

The [console_agent](console_agent/) example adds an interactive Agent with
dynamic Skill refresh. Set `POLARIS_SKILL_NAME` to choose a published Skill;
otherwise the newer verifier selects the first Skill in the namespace. Mounted
verification still requires `POLARIS_AGENT_SERVICE`. See [test.md](../../../integration/cases/agentscope/skill/test.md).

[dynamic_agent](dynamic_agent/) starts an A2A Agent in mounted mode and
refreshes service mounts every `500ms` by default. It starts with no Skills and
serves `/skill-list` and `/skill <name>` on the same instance after a mount is
written. Its verification case is `agentscope/a2a/dynamic_skill`.
