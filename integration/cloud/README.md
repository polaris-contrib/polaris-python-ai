# Polaris Python AI Cloud Deployment and A2A Auto Discovery

[中文](README-zh.md)

These scripts package the local `feat/a2a-auto-discovery` SDK, examples, and
integration verification into a self-contained bundle for a cloud test host.
The default run registers two A2A Agents, searches the AI Agent catalog, resolves
the selected service instances, and performs a real A2A invocation.

The package does not deploy Polaris Server. The target test environment must
already support AI Agent catalog queries, token-filtered visibility, and
one-shot instance discovery. Unsupported servers fail explicitly instead of
falling back to the offline stub.

## Build Locally

```bash
./integration/cloud/build-package.sh
```

The default bundle targets Linux x86_64 and Python 3.12 and includes the
third-party runtime. The build machine needs `uv`, Python 3, and both local
feature checkouts:

```text
../polaris-python
../polaris-python-ai
```

The script builds and validates both local wheels. It fails when either wheel
does not contain the A2A auto-discovery modules.

Useful options:

```bash
./integration/cloud/build-package.sh \
  --polaris-python-root /path/to/polaris-python

./integration/cloud/build-package.sh \
  --python-platform aarch64-manylinux_2_28

./integration/cloud/build-package.sh --without-runtime
```

The package contains no tokens, `.env`, `.git`, historical `.logs`, or
`.runtime` records. `manifest.json` records both repositories' versions,
branches, commits, dirty state, target platform, and wheel names.

## Upload and Run

```bash
scp integration/cloud/dist/<package>.tar.gz \
    integration/cloud/dist/<package>.tar.gz.sha256 \
    <user>@<cloud-host>:~/

sha256sum -c <package>.tar.gz.sha256
tar xzf <package>.tar.gz
cd <package>

POLARIS_SERVICE_TOKEN=<optional-service-token> \
POLARIS_TOKEN=<optional-sdk-token> \
./run-e2e.sh --server <polaris-host>:8091
```

The default selection is `agentscope/a2a-auto-discovery` and creates no extra
resources. Use `--only` for a comma-separated list or `--all` for every
registered case:

```bash
./run-e2e.sh \
  --server 172.16.0.23:8091 \
  --namespace polaris-python-integration \
  --all
```

When `--all` is used, or `--only` selects a case that needs Skill or MCP
resources (`agentscope/mcp`, `agentscope/skill`, `agentscope/runtime`,
`agentscope/agent_service`, mounted Skill cases, and their parent groups),
`run-e2e.sh` calls `integration/cloud/fixtures.py` first. It creates and
verifies in the target namespace:

1. A published, downloadable multi-file Skill.
2. An `AI_AGENT` service with `EXTENDED_METADATA_SKILL` mount metadata and a
   healthy instance, exported as `POLARIS_AGENT_SERVICE`.
3. An `MCP_SERVER` service with a healthy MCP instance and a reported Service
   Contract, exported as `POLARIS_MCP_SERVICE`.

The fixture Skill name and version are exported as `POLARIS_SKILL_NAME` and
`POLARIS_SKILL_VERSION`. Names include a UTC timestamp and random suffix and
carry `polaris.python.ai.e2e.owner` and `fixture_id` ownership metadata. The
created resources are recorded in `cloud-runs/<run-id>/fixtures.json` and are
deleted after verification, including when verification fails. A failed
prepare skips verification and cleans up whatever was already created.

Pre-set fixtures are reused and never deleted:

| Variable | Behavior |
| --- | --- |
| `POLARIS_SKILL_NAME` | Reuse the published Skill; mounting uses its active version or `POLARIS_SKILL_VERSION` |
| `POLARIS_AGENT_SERVICE` | Reuse an existing AI Agent service with mounted Skill metadata |
| `POLARIS_MCP_SERVICE` | Reuse an existing discoverable MCP service |

`--no-prepare-fixtures` disables automatic preparation and
`--prepare-fixtures` forces it. `--fixture-timeout` sets the per-resource
visibility timeout in seconds (default `60`). Fixtures can also be managed
directly with `./fixtures.sh prepare ...` and
`./fixtures.sh cleanup --state ...`; `./fixtures.sh --help` lists the options.

Credentials are read only from environment variables. The runner records only
whether each token was set.

## Results and Logs

Each run is written below:

```text
cloud-runs/<run-id>/
├── manifest.json
├── environment.txt
├── run.log
├── summary.json
├── analysis.txt
├── fixtures.json
├── fixtures.env
├── fixtures-prepare.log
├── fixtures-cleanup.log
├── fixtures-sdk/
├── logs/
└── runtime-records/
```

`run-e2e.sh` also creates `<run-id>-logs.tar.gz` and its checksum. Return the
archive and import it locally:

```bash
scp <user>@<cloud-host>:~/cloud-runs/<run-id>-logs.tar.gz \
    <user>@<cloud-host>:~/cloud-runs/<run-id>-logs.tar.gz.sha256 .
sha256sum -c <run-id>-logs.tar.gz.sha256
./integration/cloud/import-logs.sh ./<run-id>-logs.tar.gz
```

Download both the `.tar.gz` and `.sha256` files and verify the checksum before
importing. A transfer interrupted while copying only the tar file produces a
truncated gzip, which the importer reports as `invalid or truncated log archive`.

The importer verifies the checksum, rejects unsafe paths and links, and
refreshes `analysis.txt`.

## Cleanup

Providers deregister their instances, but remote service objects and artifacts
remain by default. Delete only resources with verified run ownership:

```bash
./cleanup.sh --dry-run --delete-services
./cleanup.sh --force --delete-services
```

Remote services are never deleted without `--delete-services`.

Fixtures created by `run-e2e.sh` (Skill, mounted AI Agent service, MCP service,
instances and Service Contract) are deleted at the end of every run according
to `fixtures.json`. If a run was killed before cleanup, remove only its recorded
fixtures:

```bash
./fixtures.sh cleanup --state cloud-runs/<run-id>/fixtures.json
```

Cleanup re-checks ownership metadata before deleting. External values passed
through `POLARIS_SKILL_NAME`, `POLARIS_AGENT_SERVICE` or
`POLARIS_MCP_SERVICE` are absent from `created` and are never deleted. Failures
return non-zero and are recorded in `fixtures.json` under `cleanup.errors`, so
the same command can be retried.

## Source-Only Mode

`--without-runtime` ships source, both local wheels, and locked third-party
requirements. On first run, `run-e2e.sh` creates a `uv` environment, installs
the third-party dependencies, and installs both local wheels with `--no-deps`.
This preserves the feature-branch SDK without relying on the published
`polaris-python` version constraint.
