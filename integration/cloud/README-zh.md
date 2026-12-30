# Polaris Python AI 云端部署、自动搜索与调用监控验证

[English](README.md)

这套脚本把当前 checkout 的本地 SDK、示例和集成验证打成自包含部署包，
上传到测试环境后连接真实 Polaris 完成两套云端验证：

- `run-e2e.sh`：统一云端入口。默认运行全部 25 个 E2E 用例（含 10 个 LangGraph
  用例），并包含 `agentscope/monitoring` 和 `langgraph/monitoring` 监控验证；
  监控在云端默认使用 Push 模式。
- `run-monitoring-e2e.sh`：A2A/MCP v2 调用监控 Push 验证。注册确定性的
  Agent 与 MCP Provider，经回环中继把批次推送到真实 Pushgateway，校验批次接收结果
  与七项指标。

两种入口都会回收日志、结果摘要和资源归属记录。

部署包不会部署 Polaris Server。自动搜索 E2E 要求测试环境的服务端支持 AI Agent
目录查询、按 token 过滤可见服务和一次性实例查询；监控用例与 RemoteGraph 基础
调用只依赖实例 AgentCard、MCP Service Contract 和原生 Runs 实例，不依赖目录
快照。服务端不支持目录时自动搜索场景明确失败，不会回退到离线 Stub。

完整云端测试流程、默认 27 项用例、fixture 生命周期、判定标准和异常清理见
部署包内（与仓库路径相同）的 `integration/cloud/test.md`。本文档重点说明
打包、上传、运行选项、资源清理和日志回传。

## 本地打包

在 `polaris-python-ai` 仓库根目录执行：

```bash
./integration/cloud/build-package.sh
```

默认输出：

```text
integration/cloud/dist/polaris-python-ai-cloud-<version>-<commit>[-dirty]-<time>.tar.gz
integration/cloud/dist/polaris-python-ai-cloud-<version>-<commit>[-dirty]-<time>.tar.gz.sha256
```

默认包面向 **Linux x86_64、Python 3.12**，并携带第三方依赖运行时。打包机
需要 `uv`、Python 3 和两个本地 checkout。核心仓库默认只使用
`../polaris-python`；使用其他 feature worktree 时必须通过
`--polaris-python-root` 或 `POLARIS_PYTHON_ROOT` 显式指定，打包内容不再依赖
开发者本地的目录命名：

```text
../polaris-python
../polaris-python-ai
```

脚本会分别构建两个 wheel，并校验 wheel 内确实包含：

- `polaris.api.agent_discovery`、目录 flow 和模型。
- `polaris_ai.a2a.auto_discovery`、链路上下文和 AgentScope 工具中间件。
- `polaris_ai.langgraph` 的注册、解析、`RemoteGraph`、自动搜索及原生工具。
- Core v2 监控 reporter、Prometheus 插件和配置。
- `polaris_ai.monitoring`、`metrics`、A2A/MCP observation。

常用选项：

```bash
# 指定 polaris-python feature checkout
./integration/cloud/build-package.sh \
  --polaris-python-root /path/to/polaris-python

# 云端使用 aarch64 Linux
./integration/cloud/build-package.sh \
  --python-platform aarch64-manylinux_2_28

# 不携带依赖运行时；云端需要 uv 和依赖源
./integration/cloud/build-package.sh --without-runtime

# 指定输出目录和包名
./integration/cloud/build-package.sh \
  --output-dir /tmp/polaris-ai-dist \
  --name polaris-python-ai-cloud-test

# 清理本地打包产物
./integration/cloud/build-package.sh --clean
```

`manifest.json` 记录两个仓库的版本、分支、commit、dirty 状态、目标 Python、
目标平台、wheel 文件名和构建时间。包内不含 token、`.env`、`.git`、历史
`.logs` 或 `.runtime`。

## 上传与解压

```bash
scp integration/cloud/dist/<package>.tar.gz \
    integration/cloud/dist/<package>.tar.gz.sha256 \
    <user>@<cloud-host>:~/
```

云端：

```bash
sha256sum -c <package>.tar.gz.sha256
tar xzf <package>.tar.gz
cd <package>
```

macOS 没有 `sha256sum` 时可在云端使用 `shasum -a 256 -c`。

## 监控调用云端 Push 验证

`run-e2e.sh` 默认会包含监控用例；`run-monitoring-e2e.sh` 仍可单独运行监控
验证。监控入口只支持 Push，未指定 Pushgateway 时默认使用
`http://<polaris-host>:9091`：

```bash
POLARIS_SERVICE_TOKEN=<optional-service-token> \
POLARIS_TOKEN=<optional-sdk-token> \
./run-monitoring-e2e.sh \
  --server <polaris-host>:8091
```

常用选项：

```bash
# success：4 组序列 / 28 个样本
./run-monitoring-e2e.sh \
  --server <polaris-host>:8091 \
  --pushgateway-address http://<pushgateway>:9091 \
  --scenario success

# 自定义命名空间、超时和输出目录
./run-monitoring-e2e.sh \
  --server <polaris-host>:8091 \
  --pushgateway-address http://<pushgateway>:9091 \
  --namespace polaris-python-ai-integration \
  --timeout 120 --runs-root /data/monitoring-runs
```

- 只验证 LangGraph 可运行 `./run-e2e.sh --only langgraph/monitoring --server '<host>:8091'`。
  独立入口使用 `--framework langgraph`，并支持 `--retain` 保留进程和资源。
  LangGraph 的 `mixed` 输出 10 组 / 70 个样本，`success` 输出 6 组 / 42 个样本。
- 默认场景为 `mixed`，产生 8 组序列 / 56 个样本，覆盖 Agent
  `SendMessage`、`SendStreamingMessage`、MCP `search`/`lookup`、HTTP 403/503
  和 HTTP 200 Tool Error。
- 传入 `--mode pull` 会被拒绝；Pull 验证在本地通过
`integration/monitoring/run-local.sh` 执行，默认即 Pull。
- SDK 的 v2 批次先发到本机回环中继，再由中继转发到
  `--pushgateway-address`。Pushgateway 返回 HTTP 200/202 即视为接收成功；
  若返回非空的 `X-Polaris-Metrics-Accepted-Batch-ID`，则必须与批次号一致。
- 脚本会创建并清理本次运行独占的 `AI_AGENT`、`MCP_SERVER` 服务和
  Service Contract；失败时同样自动清理。`--keep-remote` 或 `--retain`
  保留资源后，可用
  `./cleanup-monitoring.sh --run-dir cloud-runs/<run-id>` 精确删除，详见
  [清理监控验证资源](#清理监控验证资源)。
- 运行产物包括 `provider.log`、`caller.log`、`push-relay.log`、
  `push-agent.accepted.json`、`push-mcp.accepted.json`、`push-receipts/`、
  `push.agent.metrics`、`push.mcp.metrics`、`summary.json` 和 `analysis.txt`。

## 云端运行

默认运行 15 个 AgentScope 和 10 个 LangGraph E2E 用例，再执行两个框架的
监控 Push 用例。

```bash
POLARIS_SERVICE_TOKEN=<optional-service-token> \
POLARIS_TOKEN=<optional-sdk-token> \
./run-e2e.sh --server <polaris-host>:8091
```

监控在云端默认使用 Push 模式，Pushgateway 地址默认取
`http://<polaris-host>:9091`，可通过 `--pushgateway-address` 或
`POLARIS_PUSHGATEWAY_ADDRESS` 覆盖。`--only` 可手动指定部分用例或分组，
也支持单独选择 `agentscope/monitoring` 或 `langgraph/monitoring`。

```bash
# 只运行指定 E2E 用例或分组
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --only agentscope/a2a,agentscope/a2a-auto-discovery \
  --timeout 600

# 只运行监控（云端固定 Push，默认 mixed 场景）
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --only langgraph/monitoring \
  --pushgateway-address http://<pushgateway>:9091

# 显式指定 --all 与默认行为相同：运行全部 E2E 用例和监控 Push 验证
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --namespace polaris-python-integration \
  --all

# 保留单个 E2E 用例及其监控资源
./run-e2e.sh --server <polaris-host>:8091 \
  --only agentscope/a2a/provider,agentscope/monitoring --retain

# 保留整组 LangGraph E2E 与监控进程和资源
./run-e2e.sh --server <polaris-host>:8091 \
  --only langgraph --retain
```

`--retain` 会同时透传到 E2E 和监控阶段。E2E 阶段保留自建 Provider/Server
进程，监控阶段保留 Provider 进程与独占的远端服务和 MCP Service Contract。
`--retain` 支持单个用例、逗号分隔的多个用例、框架或父分组以及 `--all`。分组会
展开成多个用例，每个成功且启动服务的用例各自留下一个完整验证进程及其 SDK
Context、线程和连接，进程分别记录在对应 case 的 `.runtime/processes` 下。
`--retain` 下自动准备的共享 E2E fixture（包括共享已发布 Skill）也会保留，
LangGraph Skill/动态挂载/AgentCard 和 AgentScope 相关用例继续复用同一个
Skill，因此挂载关系保持有效并在技能管理页面可见。验证结束后用
`./cleanup.sh --force --delete-services` 停止全部进程并统一清理普通 E2E 服务、
保留的共享 fixture 与监控资源。只需清理单个监控
运行时，使用 `./cleanup-monitoring.sh --run-dir cloud-runs/<run-id>`。仍可通过
环境变量传入外部 Skill、Agent 或 MCP 资源，并使用 `--no-prepare-fixtures` 跳过
自动准备。

默认全量或 `--all` 会先调用 `integration/cloud/fixtures.py` 在目标
namespace 准备并校验；`--only` 选择依赖 Skill/MCP 的 case（例如
`agentscope/mcp`、`agentscope/skill`、`agentscope/runtime`、
`agentscope/agent_service`）时同样会准备。只选择不依赖这些资源的 case
（例如 `agentscope/a2a-auto-discovery`、`agentscope/monitoring`）时不会创建
fixture。自动准备的内容包括：

1. 一个已发布、可通过 SDK 读取和下载 ZIP 的多文件 Skill。
2. 一个带 `EXTENDED_METADATA_SKILL` 挂载元数据和健康实例的 `AI_AGENT` 服务，
   并把服务名导出为 `POLARIS_AGENT_SERVICE`。
3. 一个带健康 MCP 实例和 Service Contract 的 `MCP_SERVER` 服务，并把服务名
   导出为 `POLARIS_MCP_SERVICE`；契约包含一个启用 Tool 和一个禁用 Tool。

创建的 Skill 名称写入 `POLARIS_SKILL_NAME`，版本写入
`POLARIS_SKILL_VERSION`。fixture 名称带 UTC 时间和随机后缀，服务/技能记录
`polaris.python.ai.e2e.owner` 与 `fixture_id` 归属元数据。`run-e2e.sh` 把
创建的资源记录在 `cloud-runs/<run-id>/fixtures.json`，验证结束后（包括验证
失败）自动删除；使用 `--retain` 时保留到显式 cleanup，不再随退出删除。准备阶段
失败时不会启动验证，并会清理已创建的部分资源。

已有的外部资源不会被覆盖或删除：

| 变量 | 行为 |
| --- | --- |
| `POLARIS_SKILL_NAME` | 复用该已发布 Skill；挂载场景会读取其 active version 或 `POLARIS_SKILL_VERSION` |
| `POLARIS_AGENT_SERVICE` | 复用已有挂载 Skill 的 AI Agent 服务，不创建也不删除 |
| `POLARIS_MCP_SERVICE` | 复用已有 MCP 服务，不创建也不删除 |

`--no-prepare-fixtures` 关闭自动准备；`--prepare-fixtures` 强制准备。
`--fixture-timeout` 设置单个 fixture 的可见/可下载/可发现等待时间，默认
`60` 秒。验证未上线功能时可使用 `--only agentscope/a2a-auto-discovery`
避免创建 fixture。

也可以在运行 `verify_e2e.sh` 前单独准备 fixture：

```bash
./fixtures.sh prepare \
  --server <polaris-host>:8091 \
  --namespace polaris-python-integration \
  --state /tmp/polaris-fixtures.json \
  --env-file /tmp/polaris-fixtures.env
set -a; source /tmp/polaris-fixtures.env; set +a
POLARIS_SERVER_ADDRESS=<polaris-host>:8091 \
POLARIS_E2E_NAMESPACE=polaris-python-integration \
  ./integration/verify_e2e.sh
./fixtures.sh cleanup --state /tmp/polaris-fixtures.json
```

以上 `./fixtures.sh` 命令在解压后的部署包根目录执行，会使用包内 Python
运行时；在仓库 checkout 中可执行
`./integration/cloud/fixtures.sh ...` 或
`.venv/bin/python integration/cloud/fixtures.py ...`。

常用环境变量：

| 变量 | 作用 |
| --- | --- |
| `POLARIS_E2E_NAMESPACE` | 默认 `polaris-python-ai-integration`，不能使用 `default` |
| `POLARIS_TOKEN` | SDK 连接层鉴权 |
| `POLARIS_SERVICE_TOKEN` | 注册、心跳和反注册的服务级 token |
| `POLARIS_E2E_SERVICE_TOKEN` | E2E service token，优先于 `POLARIS_SERVICE_TOKEN` |
| `POLARIS_CONSOLE_ADDRESS` | 管理端地址；默认使用注册中心 host 的 `8090` |
| `POLARIS_SKILL_SERVER_ADDRESS` | Skill gRPC 地址；fixture 准备与示例默认使用同主机 `8094` |
| `POLARIS_PUSHGATEWAY_ADDRESS` | 云端监控 Push 的 Pushgateway 地址；默认使用注册中心 host 的 `9091` |
| `POLARIS_E2E_CONFIG` | 可选 `polaris.yaml` 绝对路径 |
| `CLOUD_PYTHON` | 指定包运行时使用的 Python |

脚本只在 `environment.txt` 中记录 token 是否设置，不记录 token 内容。

## 用例总览

`./run-e2e.sh` 默认（以及显式 `--all`）按以下顺序运行 25 个真实 Polaris
E2E 用例和 2 个云端 Push 监控用例。E2E 用例在独立子进程中执行并追加
`--real`。用例的完整断言与资源说明见 [总说明的用例总览](../test.md)
及每个用例链接的 `test.md`。

| 顺序 | 用例 | 验证内容 | 自动准备的 fixture |
| ---: | --- | --- | --- |
| 1 | `agentscope/a2a` | 标准 A2A 注册、AgentCard 发现、JSON-RPC/SSE 调用与反注册 | 无 |
| 2 | `agentscope/a2a/streaming_provider` | 流式 A2A Provider 与 Consumer 调用，校验流式 Tool 结果 | 无 |
| 3 | `agentscope/a2a/console_consumer` | A2A Console Consumer 非交互调用路径 | 无 |
| 4 | `agentscope/a2a/state_resume` | 两次 A2A 交互通过状态文件延续 `context_id` | 无 |
| 5 | `agentscope/a2a-auto-discovery` | AI Agent 目录搜索、候选 ID 一次性实例查询与委派调用 | 无 |
| 6 | `agentscope/a2a/skill` | A2A Agent 使用 Skill 回答 `/skill-list`、`/skill <name>` | 已发布 Skill；有 `POLARIS_AGENT_SERVICE` 时优先挂载 |
| 7 | `agentscope/a2a/dynamic_skill` | Provider 注册后动态写入挂载元数据并验证热生效 | 已发布 Skill |
| 8 | `agentscope/mcp` | 发现 MCP 实例、解析 `/mcp` endpoint 并读取 Service Contract | `POLARIS_MCP_SERVICE` |
| 9 | `agentscope/mcp/agent` | 自建 MCP Server，Agent 实际执行 `tools/list`、`tools/call` | 无 |
| 10 | `agentscope/runtime` | Runtime 借用 Context、装配 Skill/A2A 适配器并加载 Skill | 已发布 Skill |
| 11 | `agentscope/runtime/multi_agent` | 单 Runtime 多 Agent 共享 Toolkit/Skill | 已发布 Skill |
| 12 | `agentscope/skill/published` | 列出并下载已发布 Skill，校验内容、缓存和临时目录清理 | 已发布 Skill |
| 13 | `agentscope/skill/mounted` | 从 AI Agent 服务挂载元数据加载 Skill | `POLARIS_AGENT_SERVICE` |
| 14 | `agentscope/skill/console_agent` | Console Agent 加载 Skill 并回答 `/skill-list`、`/skill <name>` | 已发布 Skill |
| 15 | `agentscope/agent_service` | Agent Service `/health`、多 session `/chat` 与反注册验证 | 已发布 Skill |
| 16 | `langgraph/a2a` | LangGraph A2A Provider/Consumer 已知服务注册、AgentCard 发现与调用 | 无 |
| 17 | `langgraph/a2a-auto-discovery` | 静态 A2A 调用、动态选人及 AgentScope 和 LangGraph Provider 回包 | 无 |
| 18 | `langgraph/remote_graph` | graph 注册、健康解析、原生 `RemoteGraph` 调用与指标归属，不依赖 AI Agent 目录 | 无 |
| 19 | `langgraph/mcp` | MCP 实例发现、契约读取与禁用 Tool 校验（离线严格断言） | 已注册 MCP 服务 |
| 20 | `langgraph/mcp/agent` | 原生图调用真实 MCP Server | 无 |
| 21 | `langgraph/skill/published` | 自建独立 LangGraph Agent 服务，从共享 Skill 加载并通过 A2A 返回列表和正文 | 已发布 Skill |
| 22 | `langgraph/skill/mounted` | 自建独立 LangGraph Agent 服务，挂载共享 Skill 并按挂载版本加载 | 已发布 Skill |
| 23 | `langgraph/skill/console_agent` | 自建独立 LangGraph Agent 服务，同一张图连续处理四次共享 Skill 请求 | 已发布 Skill |
| 24 | `langgraph/a2a/dynamic_skill` | 自建 LangGraph Agent 服务，动态挂载共享 Skill 并验证热生效 | 已发布 Skill |
| 25 | `langgraph/a2a/agentcard` | 自建 Agent/MCP，挂载共享 Skill 并验证显式 AgentCard 发布和跨框架调用 | 已发布 Skill |
| 26 | `agentscope/monitoring` | A2A/MCP v2 七项调用指标云端 Push 验证（默认 `mixed`，8 组/56 样本） | 无 |
| 27 | `langgraph/monitoring` | A2A/MCP/RemoteGraph v2 七项调用指标云端 Push 验证（默认 `mixed`，10 组/70 样本） | 无 |

单独运行 LangGraph 用例可执行
`./run-e2e.sh --server <host>:8091 --only langgraph`，或用
`--only langgraph/a2a`、`--only langgraph/a2a-auto-discovery`、
`--only langgraph/remote_graph` 或 `--only langgraph/monitoring` 选择单项。
用例自行启动 Provider。
[LangGraph 验证步骤](../cases/langgraph/test.md)

`agentscope/a2a/provider` 与 `agentscope/a2a/consumer` 是 `agentscope/a2a`
分组的子选择器，不在默认 27 项中单独重复执行。各 E2E 用例的详细文档位于
`integration/cases/<framework>/<case>/test.md`。

## 运行产物

每次运行创建：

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

`fixtures-cleanup.log` 仅在非 `--retain` 的自动清理阶段生成；`--retain` 时
`manifest.json` 记录 `fixtures.retained=true`，共享 fixture 留待
`cleanup.sh --force --delete-services` 清理。

`summary.json` 汇总每个 case 的退出码、超时和中断状态，并在监控选中时包含
`metrics_verified`、`series`、`samples` 汇总。建议排查顺序：

1. `analysis.txt`
2. `summary.json`
3. case 下的 `result.json`
4. `verification.log`
5. `console.log`
6. `polaris/log/ai/a2a/`
7. `polaris/backup/`

`run-e2e.sh` 结束后默认自动生成：

```text
cloud-runs/<run-id>-logs.tar.gz
cloud-runs/<run-id>-logs.tar.gz.sha256
```

## 清理

### 清理本地 dist 目录

本地打包会生成两个目录：

```text
integration/cloud/dist/    # 部署包 .tar.gz 和对应的 .sha256
integration/cloud/.build/  # 临时构建目录、wheel、requirements 和 staging runtime
```

需要清空本地打包产物时，在仓库根目录执行：

```bash
./integration/cloud/build-package.sh --clean
```

该命令会直接删除 `integration/cloud/.build` 和 `integration/cloud/dist`，
包括其中所有历史部署包和校验文件，且不会二次确认。确认已不再需要这些包、
或已完成上传和本地备份后再执行；不要在打包任务运行期间执行。

如果打包时自定义了输出目录或构建目录，`--clean` 需要带上相同的参数，
否则不会清理自定义目录：

```bash
./integration/cloud/build-package.sh --clean \
  --output-dir /tmp/polaris-ai-dist \
  --build-root /tmp/polaris-ai-build
```

另外，使用默认包名成功构建新包时，会移除 `dist` 中同一版本和 commit 的旧
时间戳包；指定 `--name` 或 `--keep-old` 构建时会保留旧包。

### 清理监控验证资源

两个监控用例创建的 Agent/MCP 服务和 MCP Service
Contract 记录在对应运行目录的 `resources.json` 中，由
`cleanup-monitoring.sh` 清理。`./cleanup.sh --delete-services` 会先清理普通
E2E，再调用 `cleanup-monitoring.sh`，因此一条命令即可覆盖两类资源。只需清理
监控资源或指定单个监控运行时，仍可直接使用 `cleanup-monitoring.sh`。

监控验证正常结束（包括验证失败）时会自动反注册实例并删除归属资源，无需手工
清理。只有使用 `./run-e2e.sh --retain`、`./run-monitoring-e2e.sh --retain`
或 `./run-monitoring-e2e.sh --keep-remote` 保留了资源，或验证进程被强制中断、
自动清理未完成时，才需要手工执行清理。请在运行该次验证的同一解压部署包目录中
执行以下命令。

先预览将要删除的资源（`--dry-run` 不修改远端）：

```bash
# 扫描 cloud-runs 下所有带 resources.json 的监控运行
./cleanup-monitoring.sh --dry-run

# 单独运行 run-monitoring-e2e.sh 时，运行目录为 cloud-runs/<run-id>
./cleanup-monitoring.sh --dry-run --run-dir cloud-runs/<run-id>

# 通过 run-e2e.sh 运行 LangGraph 时，子目录为 monitoring-langgraph。AgentScope 为 monitoring-agentscope
./cleanup-monitoring.sh --dry-run --run-dir cloud-runs/<run-id>/monitoring-langgraph
```

确认预览结果后去掉 `--dry-run` 执行删除：

```bash
./cleanup-monitoring.sh
./cleanup-monitoring.sh --run-dir cloud-runs/<run-id>
./cleanup-monitoring.sh --run-dir cloud-runs/<run-id>/monitoring-langgraph
```

统一命令会同时预览或清理普通 E2E 与监控资源：

```bash
./cleanup.sh --dry-run --delete-services
./cleanup.sh --force --delete-services
```

`--dry-run` 会透传给监控清理。不带 `--delete-services` 时，`cleanup.sh` 不会
扫描监控运行目录，也不会删除监控远端资源。普通 E2E 清理失败后，脚本仍会
尝试监控清理，并优先返回 E2E 的失败状态。

`cleanup-monitoring.sh` 会读取运行目录中的 `manifest.json` 和
`resources.json`，只删除归属 metadata 匹配的 Agent/MCP 服务和 MCP Service
Contract，并在运行目录写入 `cleanup-result.json`。它不会删除 namespace、外部
预置服务、日志或 `cloud-runs/` 目录；服务已不存在时重复执行是安全的。

脚本优先使用 `manifest.json` 中记录的 `server` 和 `console_address`；若该
文件缺少地址，可在环境中设置 `POLARIS_SERVER_ADDRESS`、
`POLARIS_CONSOLE_ADDRESS`。开启了鉴权时，请在当前 shell 提供与运行验证
一致的 `POLARIS_CONSOLE_TOKEN`、`POLARIS_SERVICE_TOKEN`（或
`POLARIS_E2E_SERVICE_TOKEN`）和 `POLARIS_TOKEN`。

### 清理普通 E2E 与监控的远端 Polaris 资源

普通 E2E 用例会反注册自己启动的 Provider 实例，但默认保留远端
服务对象，其归属记录位于 `integration/cases/**/.runtime/resources`。监控归属
记录位于 `cloud-runs/**/resources.json`，监控清理还会停止
`retained-processes.json` 中 PID、创建时间和命令仍匹配的保留进程。执行前需要
先指向本次验证的注册中心和 namespace，并进入运行该次 `run-e2e.sh` 的同一
解压目录：

```bash
cd <运行验证时使用的部署包目录>
export POLARIS_SERVER_ADDRESS=<polaris-host>:8091
export POLARIS_E2E_NAMESPACE=polaris-python-integration

# 管理端不是默认的 8090 时按需设置
# export POLARIS_CONSOLE_ADDRESS=http://<polaris-host>:8090

# 开启鉴权时使用与运行验证一致的服务 token
# export POLARIS_SERVICE_TOKEN=<service-token>
# export POLARIS_E2E_SERVICE_TOKEN=<e2e-service-token>  # 优先于 POLARIS_SERVICE_TOKEN
```

`run-e2e.sh` 只把 `POLARIS_SERVER_ADDRESS`、`POLARIS_E2E_NAMESPACE` 导出给
验证子进程，不会修改新终端的全局环境；手工执行 `cleanup.sh` 时如果漏设
这两个变量，或 `POLARIS_CONSOLE_ADDRESS` 与运行时不匹配，服务会因归属校验
不通过而被跳过。

先预览再执行：

```bash
./cleanup.sh --dry-run --delete-services
./cleanup.sh --force --delete-services
```

`cleanup.sh` 的行为边界：

- 不带 `--delete-services` 时只停止有归属记录的本地进程并清理本地
  `.logs`、`.runtime/processes`，远端服务、共享 fixture 和实例不会
  删除；加 `--keep-logs` 则只停止进程并保留日志。此时不会扫描监控运行目录。
- 带 `--delete-services` 时，会重新核对每条记录中的注册中心、管理端、
  namespace、service ID 和实例列表；任一身份不一致或发现未记录实例时跳过
  该服务，并在输出中显示 `Skipped service: ...`，不会按名称前缀批量删除。
- 同时核对并删除 `cloud-runs/<run-id>/fixtures.json` 中因 `--retain` 保留的
  共享 Skill、挂载
  Agent、MCP 服务及契约；归属不匹配的记录会跳过。
- 普通 E2E 清理完成后，`--delete-services` 会继续扫描 `cloud-runs` 下的监控
  资源，停止身份匹配的保留进程，并删除有归属记录的 Agent、MCP、LangGraph
  Remote 服务和 MCP Service Contract。
- `--dry-run` 只打印普通 E2E、保留 fixture 和监控范围内将要处理的进程、目录、
  服务和共享 Skill，不修改任何资源。`--force` 只跳过普通 E2E 的交互确认，不会绕过
  归属校验。
- 清理脚本不会删除 namespace，也不会删除外部预置的
  `POLARIS_SKILL_NAME`、`POLARIS_AGENT_SERVICE`、`POLARIS_MCP_SERVICE`。

如果服务仍未被删除，先检查 `./cleanup.sh --dry-run --delete-services` 的
`Skipped service` 原因，确认命令使用的 `POLARIS_SERVER_ADDRESS`、
`POLARIS_CONSOLE_ADDRESS`、`POLARIS_E2E_NAMESPACE` 和 token 与运行验证时
一致，再重新执行；不要通过绕过归属校验的方式直接删除。

### 清理 fixture 和云端运行产物

普通非 retain 运行会在结束时按 `fixtures.json` 自动删除自动准备的 fixture。
使用 `--retain` 时，`./cleanup.sh --force --delete-services` 会同时清理
`cloud-runs` 下保留的 fixture。如运行被强制中断或自动清理失败，使用该次运行的
`fixtures.json` 手工清理：

```bash
./fixtures.sh cleanup --state cloud-runs/<run-id>/fixtures.json
```

清理前会再次核对资源归属；外部传入的 `POLARIS_SKILL_NAME`、
`POLARIS_AGENT_SERVICE`、`POLARIS_MCP_SERVICE` 不会出现在
`fixtures.json` 的 `created` 中，因此不会被删除。若删除失败，脚本返回非零
并把错误写入 `fixtures.json` 的 `cleanup.errors`，重新执行同一命令即可重试。

`./cleanup.sh`、`./cleanup-monitoring.sh` 和 `./fixtures.sh cleanup` 都不会
删除部署包中的 `cloud-runs/`、日志归档或解压目录。确认本次日志已下载并校验、
远端资源已按要求清理后，可按具体 run 手工删除，避免误删其他运行记录：

```bash
rm -rf cloud-runs/<run-id>
rm -f cloud-runs/<run-id>-logs.tar.gz cloud-runs/<run-id>-logs.tar.gz.sha256
```

如需删除整个解压后的部署包目录，先确认当前目录不在其中且没有待回传日志：

```bash
rm -rf <package-dir>
```

## 日志回传与本地导入

云端手动打包：

```bash
./pack-logs.sh --run-dir cloud-runs/<run-id>
./pack-logs.sh --all
```

下载后在本机执行：

```bash
scp <user>@<cloud-host>:~/cloud-runs/<run-id>-logs.tar.gz \
    <user>@<cloud-host>:~/cloud-runs/<run-id>-logs.tar.gz.sha256 .
sha256sum -c <run-id>-logs.tar.gz.sha256
./integration/cloud/import-logs.sh ./<run-id>-logs.tar.gz
```

必须同时拷贝 `.tar.gz` 和 `.sha256` 并先校验；只拷贝 tar 文件时，传输中断会留下
截断的 gzip，导入脚本会报告 `invalid or truncated log archive`。

默认解压到：

```text
integration/.logs/imported/<archive-name>/
```

导入脚本会校验相邻 `.sha256`，拒绝绝对路径、`..` 路径和链接，并刷新
`analysis.txt`。

## 源码包模式

`--without-runtime` 只携带源码、两个本地 wheel 和锁定的第三方依赖清单。
云端首次运行时，`run-e2e.sh` 或 `run-monitoring-e2e.sh` 会用 `uv` 创建
`.venv`，安装第三方依赖，再以 `--no-deps` 安装两个本地 wheel。这样可以保留
feature 分支 SDK，而不依赖已发布的 `polaris-python` 版本约束。

运行时包不需要云端访问 PyPI；源码包模式需要 `uv` 和依赖源。
