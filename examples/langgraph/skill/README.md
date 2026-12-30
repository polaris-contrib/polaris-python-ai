# LangGraph Skill Examples

This group covers published loading, service mounts, multi-request snapshots and
dynamic mount refresh without restart. Real integration verification prepares
one shared published Skill fixture before cases and reuses it across Skill
cases; each LangGraph test creates and registers its own Agent service.

- [Published](published/README.md): load a named/versioned published Skill and
  call `read_skill` from a native LangGraph graph.
- [Mounted](mounted/README.md): read names/versions from service extended
  metadata and download the mounted version.
- [Console agent](console_agent/README.md): reuse one Loader and graph across
  `--message` turns with fresh per-turn snapshots and the installation cache.
- [Dynamic mounted Skill Agent](dynamic_agent/README.md): register a real A2A
  Provider in mounted mode, refresh mounts every `500ms` by default, return
  `No skills` initially and apply mounts without restarting the instance.

## Verification

```bash
./integration/verify.sh --only langgraph/skill
./integration/verify_e2e.sh --only langgraph/skill
./integration/verify_e2e.sh --only langgraph/a2a/dynamic_skill --retain
```

`--retain` supports a single case, the `langgraph/skill` and `langgraph/a2a`
groups, the full `langgraph` group, comma-separated cases and `--all`. Clean all
retained resources with `./cleanup.sh --force --delete-services`.
