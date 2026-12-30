# Polaris Python AI Cloud Deployment, Auto Discovery, and Call Monitoring

[中文](README-zh.md)

These scripts package the current checkouts of the SDKs, examples, and
integration verification into a self-contained bundle for a cloud test host.
The bundle supports two independent suites:

- `run-e2e.sh`: unified cloud entrypoint. By default it runs all 25 E2E cases
  (including ten LangGraph cases) plus `agentscope/monitoring` and
  `langgraph/monitoring` in cloud Push mode.
- `run-monitoring-e2e.sh`: A2A/MCP v2 call monitoring in Push mode registers
  deterministic Agent and MCP endpoints, forwards batches through a loopback
  relay to the Pushgateway, and verifies HTTP 200/202 acceptance plus all seven
  metrics.

The package does not deploy Polaris Server. Auto-discovery E2E cases require
AI Agent catalog queries, token-filtered visibility, and one-shot instance
discovery. Monitoring and basic RemoteGraph calls only need instance
AgentCards, MCP Service Contracts, and native Runs instances. Unsupported
catalog servers fail auto-discovery explicitly instead of falling back to the
offline stub.

For the complete cloud test procedure, default 27-case selection, fixture
lifecycle, pass criteria, and recovery steps, see `integration/cloud/test.md`
(Chinese) inside the repository and the extracted deployment package. This
README focuses on packaging, upload, run options, resource cleanup, and log
transfer.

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

The builder uses only `../polaris-python` by default. A different feature
worktree must be selected explicitly with `--polaris-python-root` or
`POLARIS_PYTHON_ROOT`, so package contents never depend on a developer's local
directory naming.

The script builds and validates both local wheels. It fails when either wheel
does not contain the auto-discovery or monitoring modules.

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

The default selection includes 25 E2E cases (15 AgentScope and 10 LangGraph)
plus `agentscope/monitoring` and `langgraph/monitoring` in Push mode. Monitoring uses
`http://<polaris-host>:9091` by default; override it with
`--pushgateway-address` or `POLARIS_PUSHGATEWAY_ADDRESS`. Use `--only` for a
comma-separated list or `--all` for the same full selection:

```bash
# Specific E2E cases or groups
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --only agentscope/a2a,agentscope/a2a-auto-discovery

# Monitoring only (Push mode, default mixed scenario)
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --only langgraph/monitoring \
  --pushgateway-address http://<pushgateway>:9091

# Explicit --all is equivalent to the default full run
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --namespace polaris-python-integration \
  --all

# Retain one E2E case and its monitoring resources
./run-e2e.sh --server <polaris-host>:8091 \
  --only agentscope/a2a/provider,agentscope/monitoring --retain

# Retain the whole LangGraph E2E group and its monitoring resources
./run-e2e.sh --server <polaris-host>:8091 \
  --only langgraph --retain
```

`--retain` is forwarded to both phases. The E2E phase keeps its Provider/Server
processes running, and the monitoring phase keeps its Provider processes and
owned remote services and MCP Service Contracts until cleanup. `--retain`
supports a single case, comma-separated cases, framework or parent groups and
`--all`. Groups expand to multiple cases; every successful case that starts a
service retains its own live verifier process with its SDK contexts, threads
and connections, recorded under that case's `.runtime/processes`. With
`--retain`, automatically prepared shared fixtures, including the shared
published Skill reused by LangGraph Skill, dynamic-mount, AgentCard and
AgentScope cases, are also kept, so mounts remain valid and visible in Skill
Management. Stop
the E2E processes and clean both E2E and monitoring resources with
`./cleanup.sh --force --delete-services`. Use
`./cleanup-monitoring.sh --run-dir cloud-runs/<run-id>` when only one monitoring
run should be cleaned. External Skill, Agent or MCP resources can still be
supplied through the environment variables with `--no-prepare-fixtures`.

The default full run, `--all`, or `--only` selecting a case that needs Skill or
MCP resources (`agentscope/mcp`, `agentscope/skill`, `agentscope/runtime`,
`agentscope/agent_service`, mounted Skill cases, and their parent groups)
calls `integration/cloud/fixtures.py` first. Selections that do not need those
resources (for example `agentscope/a2a-auto-discovery` or
`agentscope/monitoring`) create no fixtures. Fixture preparation creates and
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
deleted after verification, including when verification fails. With `--retain`
they remain until explicit cleanup instead. A failed prepare skips verification
and cleans up whatever was already created.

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

## Cloud Push Monitoring Verification

`run-e2e.sh` includes the monitoring case by default, while
`run-monitoring-e2e.sh` remains available for monitoring-only runs. Cloud
monitoring supports Push only and defaults its gateway to
`http://<polaris-host>:9091`:

```bash
POLARIS_SERVICE_TOKEN=<optional-service-token> \
POLARIS_TOKEN=<optional-sdk-token> \
./run-monitoring-e2e.sh \
  --server <polaris-host>:8091
```

Useful options:

```bash
# success: 4 series / 28 samples
./run-monitoring-e2e.sh \
  --server <polaris-host>:8091 \
  --pushgateway-address http://<pushgateway>:9091 \
  --scenario success

# Custom namespace, timeout, and run directory
./run-monitoring-e2e.sh \
  --server <polaris-host>:8091 \
  --pushgateway-address http://<pushgateway>:9091 \
  --namespace polaris-python-ai-integration \
  --timeout 120 --runs-root /data/monitoring-runs
```

- Use `./run-e2e.sh --only langgraph/monitoring --server '<host>:8091'` to select LangGraph only.
  The standalone entrypoint takes `--framework langgraph`. Counts are 10 series / 70 samples
  for `mixed` and 6 series / 42 samples for `success`.
- `mixed` is the default and yields 8 series / 56 samples, covering Agent
  `SendMessage`, `SendStreamingMessage`, MCP `search`/`lookup`, HTTP 403/503,
  and an HTTP 200 Tool Error.
- `--mode pull` is rejected; local Pull verification uses
  `integration/monitoring/run-local.sh` and defaults to Pull.
- The SDK sends v2 batches to a loopback relay that forwards to the configured
  Pushgateway. The batch succeeds when the gateway returns HTTP 200/202; a
  non-empty `X-Polaris-Metrics-Accepted-Batch-ID` must match the request batch ID.
- The runner creates and deletes run-owned `AI_AGENT` and `MCP_SERVER` services
  plus the MCP Service Contract. With `--keep-remote` or `--retain`, use
  `./cleanup-monitoring.sh --run-dir cloud-runs/<run-id>` to remove only owned
  resources; see
  [Clean Monitoring Verification Resources](#clean-monitoring-verification-resources).
- Artifacts include `provider.log`, `caller.log`, `push-relay.log`,
  `push-agent.accepted.json`, `push-mcp.accepted.json`, `push-receipts/`,
  `push.agent.metrics`, `push.mcp.metrics`, `summary.json`, and `analysis.txt`.

## Test Cases

By default, `./run-e2e.sh` (and explicit `--all`) runs the following 25 real
Polaris E2E cases in order, followed by both frameworks' monitoring Push cases.
Each E2E case runs in its own subprocess with `--real`. See the case overview
in [integration/test.md](../test.md) and the linked `test.md` for full
assertions and resource details.

| Order | Case | What It Verifies | Auto-Prepared Fixture |
| ---: | --- | --- | --- |
| 1 | `agentscope/a2a` | Standard A2A registration, AgentCard discovery, JSON-RPC/SSE call and deregistration | None |
| 2 | `agentscope/a2a/streaming_provider` | Streaming A2A Provider and Consumer call with streaming Tool results | None |
| 3 | `agentscope/a2a/console_consumer` | A2A Console Consumer non-interactive call path | None |
| 4 | `agentscope/a2a/state_resume` | Two A2A turns resume the same `context_id` through a state file | None |
| 5 | `agentscope/a2a-auto-discovery` | AI Agent catalog search, one-shot instance lookup by candidate ID and delegation | None |
| 6 | `agentscope/a2a/skill` | A2A Agent answers `/skill-list` and `/skill <name>` with a Skill | Published Skill; mounted Skill preferred when `POLARIS_AGENT_SERVICE` is set |
| 7 | `agentscope/a2a/dynamic_skill` | Dynamic Skill mount written after registration takes effect without restart | Published Skill |
| 8 | `agentscope/mcp` | Discover MCP instances, resolve the `/mcp` endpoint and read the Service Contract | `POLARIS_MCP_SERVICE` |
| 9 | `agentscope/mcp/agent` | Self-hosted MCP Server with Agent `tools/list` and `tools/call` | None |
| 10 | `agentscope/runtime` | Runtime borrows the Context, wires Skill/A2A adapters and loads a Skill | Published Skill |
| 11 | `agentscope/runtime/multi_agent` | One Runtime with multiple Agents sharing a Toolkit/Skill | Published Skill |
| 12 | `agentscope/skill/published` | List and download a published Skill and verify content, cache and cleanup | Published Skill |
| 13 | `agentscope/skill/mounted` | Load a mounted Skill from AI Agent service extended metadata | `POLARIS_AGENT_SERVICE` |
| 14 | `agentscope/skill/console_agent` | Console Agent loads a Skill and answers `/skill-list` and `/skill <name>` | Published Skill |
| 15 | `agentscope/agent_service` | Agent Service `/health`, multi-session `/chat` and deregistration | Published Skill |
| 16 | `langgraph/a2a` | LangGraph A2A Provider/Consumer known-service registration, AgentCard discovery and invocation | None |
| 17 | `langgraph/a2a-auto-discovery` | Static A2A calls and dynamic candidate selection across AgentScope and LangGraph Providers | None |
| 18 | `langgraph/remote_graph` | Graph registration, healthy discovery, native `RemoteGraph` invocation and metric ownership without an AI Agent catalog snapshot | None |
| 19 | `langgraph/mcp` | MCP discovery, contract lookup, and disabled-Tool verification (strict offline assertion) | MCP fixture |
| 20 | `langgraph/mcp/agent` | Native graph calls an MCP server | None |
| 21 | `langgraph/skill/published` | Own LangGraph Agent service loads the shared published Skill over A2A | Published Skill |
| 22 | `langgraph/skill/mounted` | Own LangGraph Agent service mounts the shared Skill and loads its mounted version | Published Skill |
| 23 | `langgraph/skill/console_agent` | Own LangGraph Agent service serves repeated shared-Skill requests on one graph | Published Skill |
| 24 | `langgraph/a2a/dynamic_skill` | Own LangGraph Agent service applies a dynamic mount of the shared Skill without restart | Published Skill |
| 25 | `langgraph/a2a/agentcard` | Own Agent/MCP with the shared Skill; explicit card publication and cross-framework calls | Published Skill |
| 26 | `agentscope/monitoring` | A2A/MCP v2 seven-metric cloud Push verification (default `mixed`, 8 series / 56 samples) | None |
| 27 | `langgraph/monitoring` | A2A/MCP/RemoteGraph v2 seven-metric cloud Push verification (default `mixed`, 10 series / 70 samples) | None |

Run the LangGraph group with
`./run-e2e.sh --server <host>:8091 --only langgraph`, or select one case with
`--only langgraph/a2a`, `--only langgraph/a2a-auto-discovery`, or
`--only langgraph/remote_graph` or `--only langgraph/monitoring`.
Each case starts its own providers.
[LangGraph verification](../cases/langgraph/test.md)

`agentscope/a2a/provider` and `agentscope/a2a/consumer` are subselectors of the
`agentscope/a2a` group and are not duplicated as separate entries in the
default 27-case list. Per-case documentation lives under
`integration/cases/<framework>/<case>/test.md`.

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
│   └── agentscope/a2a-auto-discovery/verify-e2e-.../
├── monitoring-agentscope/
├── monitoring-langgraph/
│   ├── manifest.json
│   ├── summary.json
│   ├── analysis.txt
│   ├── console.log
│   ├── run.log
│   ├── push-relay.log
│   ├── push-receipts/
│   ├── push-agent.accepted.json
│   ├── push-mcp.accepted.json
│   ├── push.agent.metrics
│   └── push.mcp.metrics
└── runtime-records/
```

`fixtures-cleanup.log` is only created by the non-`--retain` automatic cleanup.
With `--retain`, `manifest.json` records `fixtures.retained=true` and the shared
fixtures remain until `cleanup.sh --force --delete-services` removes them.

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

### Clean the Local dist Directory

Local packaging produces two directories:

```text
integration/cloud/dist/    # deployment .tar.gz archives and matching .sha256 files
integration/cloud/.build/  # temporary build root, wheels, requirements and staging runtime
```

To remove local packaging output, run this from the repository root:

```bash
./integration/cloud/build-package.sh --clean
```

This command deletes `integration/cloud/.build` and `integration/cloud/dist`
without a confirmation prompt, including every historical package and checksum
in `dist`. Run it only after the packages are no longer needed or have been
uploaded and backed up locally, and do not run it while a build is in progress.

When packaging used a custom output or build directory, pass the same options
to `--clean`; otherwise those custom directories are not removed:

```bash
./integration/cloud/build-package.sh --clean \
  --output-dir /tmp/polaris-ai-dist \
  --build-root /tmp/polaris-ai-build
```

When a new package is built successfully with the default package name,
timestamped packages in `dist` with the same version and commit are removed.
Build with `--name` or `--keep-old` to retain the old packages.

### Clean Monitoring Verification Resources

Both monitoring cases record their Agent/MCP services and MCP Service Contract
in each run's `resources.json`. `./cleanup.sh --delete-services` runs regular
E2E cleanup first and then calls `cleanup-monitoring.sh`, so it cleans both
resource scopes in one command. `cleanup-monitoring.sh` remains available when
only monitoring resources, or one exact monitoring run, should be cleaned.

Normal monitoring runs (including failed verification) deregister instances and
delete owned services automatically. Manual cleanup is only needed when you
retained resources with `--retain` or `--keep-remote`, including through
`run-e2e.sh --retain`, or when a run was interrupted before automatic cleanup
completed. Run the commands below from the same extracted deployment package
directory used for that verification.

Preview first. A standalone `run-monitoring-e2e.sh` run lives in
`cloud-runs/<run-id>`; when launched by `run-e2e.sh`, the monitoring sub-run
lives under `cloud-runs/<run-id>/monitoring-agentscope` or
`cloud-runs/<run-id>/monitoring-langgraph`:

```bash
# Scan every monitoring run with resources.json under cloud-runs
./cleanup-monitoring.sh --dry-run

# Or preview one run
./cleanup-monitoring.sh --dry-run --run-dir cloud-runs/<run-id>
./cleanup-monitoring.sh --dry-run --run-dir cloud-runs/<run-id>/monitoring-langgraph
```

After confirming the preview, remove `--dry-run`:

```bash
./cleanup-monitoring.sh
./cleanup-monitoring.sh --run-dir cloud-runs/<run-id>
./cleanup-monitoring.sh --run-dir cloud-runs/<run-id>/monitoring-langgraph
```

The unified command previews or cleans both scopes:

```bash
./cleanup.sh --dry-run --delete-services
./cleanup.sh --force --delete-services
```

`--dry-run` is forwarded to monitoring cleanup. Without `--delete-services`,
`cleanup.sh` does not scan monitoring runs or delete monitoring remote
resources. If regular E2E cleanup fails, the script still attempts monitoring
cleanup and returns the E2E failure status.

The script reads `manifest.json` and `resources.json`, deletes only Agent/MCP
services and MCP Service Contracts whose ownership metadata matches, and writes
`cleanup-result.json` into the run directory. It never deletes the namespace,
external services, logs, or the `cloud-runs/` directory; repeating it after the
services are gone is safe.

The script prefers `server` and `console_address` from `manifest.json`; if those
fields are missing, set `POLARIS_SERVER_ADDRESS` and/or
`POLARIS_CONSOLE_ADDRESS` in the environment. When authentication is enabled,
provide the same `POLARIS_CONSOLE_TOKEN`, `POLARIS_SERVICE_TOKEN` (or
`POLARIS_E2E_SERVICE_TOKEN`), and `POLARIS_TOKEN` used for the verification run.

### Clean E2E and Monitoring Remote Polaris Resources

Regular E2E cases deregister the Provider instances they start, but
remote service objects remain by default. Their ownership records are stored in
`integration/cases/**/.runtime/resources`. Monitoring ownership records are
stored in `cloud-runs/**/resources.json`. Monitoring cleanup also stops
identity-matched processes recorded in `retained-processes.json`. Before
cleaning, point to the registry and namespace used by the verification run, and
enter the same extracted package directory that ran that `run-e2e.sh`:

```bash
cd <deployment-package-directory-used-for-the-run>
export POLARIS_SERVER_ADDRESS=<polaris-host>:8091
export POLARIS_E2E_NAMESPACE=polaris-python-integration

# Set this when the management endpoint is not the default port 8090
# export POLARIS_CONSOLE_ADDRESS=http://<polaris-host>:8090

# When authentication is enabled, use the same service token as the verification run
# export POLARIS_SERVICE_TOKEN=<service-token>
# export POLARIS_E2E_SERVICE_TOKEN=<e2e-service-token>  # takes precedence over POLARIS_SERVICE_TOKEN
```

`run-e2e.sh` only exports `POLARIS_SERVER_ADDRESS` and
`POLARIS_E2E_NAMESPACE` to the verification subprocesses; it does not modify
the environment of a new shell. When running `cleanup.sh` manually, omitting
either variable or using a `POLARIS_CONSOLE_ADDRESS` that differs from the run
causes services to be skipped because ownership verification fails.

Preview first, then run cleanup:

```bash
./cleanup.sh --dry-run --delete-services
./cleanup.sh --force --delete-services
```

Behavior of `cleanup.sh`:

- Without `--delete-services`, it only stops locally recorded processes and
  removes local `.logs` and `.runtime/processes`; remote services, shared
  fixtures and instances are not deleted, and monitoring runs are not scanned.
  Adding `--keep-logs` stops processes and keeps logs.
- With `--delete-services`, it re-checks the registry, management endpoint,
  namespace, service ID and instance list recorded for each service. Any
  identity mismatch or unrecorded instance causes that service to be skipped
  and reported as `Skipped service: ...`; it never deletes by name prefix.
- It also deletes retained shared fixtures recorded in
  `cloud-runs/<run-id>/fixtures.json`, after re-checking their ownership
  metadata.
- After regular E2E cleanup, `--delete-services` scans monitoring resources
  under `cloud-runs`, stops retained monitoring processes whose PID, creation
  time and command still match, and deletes owned Agent, MCP and LangGraph
  Remote services plus MCP Service Contracts.
- `--dry-run` only prints the processes, directories, remote services and shared Skill
  that would be handled across regular E2E, retained fixtures and monitoring,
  and changes nothing. `--force` only skips the regular E2E interactive
  confirmation and does not bypass ownership checks.
- Cleanup does not delete the namespace, nor externally provided
  `POLARIS_SKILL_NAME`, `POLARIS_AGENT_SERVICE` or `POLARIS_MCP_SERVICE`.

If a service is still present, inspect the `Skipped service` reason from
`./cleanup.sh --dry-run --delete-services`, confirm that
`POLARIS_SERVER_ADDRESS`, `POLARIS_CONSOLE_ADDRESS`,
`POLARIS_E2E_NAMESPACE` and the token match the verification run, and execute
the command again. Do not delete resources by bypassing ownership checks.

### Clean Fixtures and Cloud Run Artifacts

Normal non-retain runs delete fixtures created by `run-e2e.sh` at the end
according to `fixtures.json`. With `--retain`,
`./cleanup.sh --force --delete-services` also removes those retained fixtures.
If a run was killed before cleanup or automatic cleanup failed, remove only the
fixtures recorded for that run:

```bash
./fixtures.sh cleanup --state cloud-runs/<run-id>/fixtures.json
```

Cleanup re-checks ownership metadata before deleting. External values passed
through `POLARIS_SKILL_NAME`, `POLARIS_AGENT_SERVICE` or
`POLARIS_MCP_SERVICE` are absent from `created` and are never deleted. Failures
return non-zero and are recorded in `fixtures.json` under `cleanup.errors`, so
the same command can be retried.

Neither `./cleanup.sh`, `./cleanup-monitoring.sh`, nor `./fixtures.sh cleanup`
deletes `cloud-runs/`, log archives or the extracted deployment package. After
downloading and verifying the logs and cleaning remote resources as required,
remove the specific run's artifacts so other runs are not affected:

```bash
rm -rf cloud-runs/<run-id>
rm -f cloud-runs/<run-id>-logs.tar.gz cloud-runs/<run-id>-logs.tar.gz.sha256
```

Before removing an entire extracted deployment package directory, confirm that
the current directory is not inside it and that no logs are waiting to be
returned:

```bash
rm -rf <package-dir>
```

## Source-Only Mode

`--without-runtime` ships source, both local wheels, and locked third-party
requirements. On first run, `run-e2e.sh` or `run-monitoring-e2e.sh` creates a
`uv` environment, installs the third-party dependencies, and installs both
local wheels with `--no-deps`. This preserves the feature-branch SDK without
relying on the published `polaris-python` version constraint.
