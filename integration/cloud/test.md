# Polaris Python AI 云端测试说明

本文面向在云端机器上执行部署包验证的人员，说明会运行哪些测试、如何准备和执行、
如何判定通过、产物在哪里以及异常时如何清理。

打包、上传、清理选项和日志回传的完整参数见
[`README-zh.md`](README-zh.md)；25 个 E2E 用例的详细断言和资源说明见
[`../test.md`](../test.md) 及各用例的 `test.md`；监控指标、Pull/Push 步骤见
[`../monitoring/README-zh.md`](../monitoring/README-zh.md)。

## 测试范围与环境要求

部署包同时包含 `polaris-python-ai` 和配套 `polaris-python` feature wheel，
默认面向 Linux x86_64、Python 3.12，并内置第三方运行时。部署包不会部署
Polaris Server。云端默认验证以下 27 项：

- 15 个连接真实 Polaris 的 AgentScope E2E 用例。
- 10 个连接真实 Polaris 的 LangGraph E2E 用例。
- 2 个监控用例，覆盖 AgentScope 的 A2A 和 MCP，以及 LangGraph 的 A2A、MCP 和
  原生 RemoteGraph Push 指标。

目标环境必须满足：

- Polaris 支持 25 个 E2E 中的自动搜索用例所需的 AI Agent 目录查询、按 token
  过滤可见服务、一次性实例查询。两个监控用例只依赖实例 AgentCard、MCP
  Service Contract 和原生 Runs 实例，不依赖目录快照。
- Polaris 支持 `AI_AGENT`、`MCP_SERVER` 服务类型和 MCP Service Contract
  的上报、查询与删除。
- Console HTTP API 可访问，用于准备 fixture、监控服务和清理归属资源。
- 选择监控用例时，Pushgateway 支持 v2
  `PUT /metrics/job/polaris-client/callee_instance_type/{agent|mcp}`，并返回
  HTTP 200 或 202。
- 自动准备 Skill fixture 时，Skill gRPC 服务可访问；若复用外部 Skill、挂载
  AI Agent 和 MCP 服务，则由环境变量指向已有资源。

默认连接地址：

| 组件 | 默认地址 | 用途 | 覆盖方式 |
| --- | --- | --- | --- |
| Polaris gRPC | `<polaris-host>:8091` | 注册、发现、A2A/MCP 调用与指标上报 | `--server` 或 `POLARIS_SERVER_ADDRESS` |
| Console HTTP API | `http://<polaris-host>:8090` | namespace、服务、实例、Service Contract 管理 | `POLARIS_CONSOLE_ADDRESS` |
| Skill gRPC | `<polaris-host>:8094` | Skill fixture 准备与 E2E Skill 读取 | `POLARIS_SKILL_SERVER_ADDRESS` |
| Pushgateway | `http://<polaris-host>:9091` | 云端监控 Push 接收与回执 | `--pushgateway-address` 或 `POLARIS_PUSHGATEWAY_ADDRESS` |

## 打包与上传

在本地仓库根目录构建云端包：

```bash
./integration/cloud/build-package.sh
```

默认输出：

```text
integration/cloud/dist/polaris-python-ai-cloud-<version>-<commit>[-dirty]-<time>.tar.gz
integration/cloud/dist/polaris-python-ai-cloud-<version>-<commit>[-dirty]-<time>.tar.gz.sha256
```

构建脚本会构建并校验两个 feature wheel、导出锁定依赖并写入
`manifest.json`。`manifest.json` 记录目标 Python、目标平台、`default_selection`、
`monitoring_default_mode`、两个仓库的分支和 commit、wheel 名称等信息。
`default_only` 保留为兼容字段，值为历史 `agentscope` 选择器；默认全量由
`default_selection=all` 表示。`suites` 由 `integration/case_registry.py`
推导为默认 27 项，不在打包脚本中
重复硬编码。
核心仓库默认只使用 `../polaris-python`；使用其他 feature worktree 时必须通过
`--polaris-python-root` 或 `POLARIS_PYTHON_ROOT` 显式指定。
跨平台构建、无运行时包和自定义输出目录选项见
[`README-zh.md`](README-zh.md)。

上传并校验后解压：

```bash
scp integration/cloud/dist/<package>.tar.gz \
    integration/cloud/dist/<package>.tar.gz.sha256 \
    <user>@<cloud-host>:~/

# 在云端执行
sha256sum -c <package>.tar.gz.sha256
tar xzf <package>.tar.gz
cd <package>
```

解压后的部署包内，本说明位于 `integration/cloud/test.md`，总说明位于
`integration/test.md`。先查看入口参数：

```bash
./run-e2e.sh --help
./run-monitoring-e2e.sh --help
```

## 执行前检查

1. 确认当前机器可以访问 Polaris gRPC、Console HTTP API、Pushgateway，以及
   自动准备 fixture 时所需的 Skill gRPC。
2. 确认 `--namespace` 不是 `default`。默认值为
   `polaris-python-ai-integration`。
3. 在需要鉴权的环境中导出与服务端一致的 token 环境变量。脚本只在
   `environment.txt` 中记录 token 是否设置，不记录 token 内容。
4. 确认区分两套 fixture：
   - 普通 E2E 的 Skill、挂载 AI Agent、MCP Service Contract 由
     `integration/cloud/fixtures.py` 准备，或者通过环境变量复用外部资源。
   - 两个监控用例分别通过 Console API 创建本次运行独占的 Agent/MCP 服务和
     MCP Service Contract。LangGraph 另建一个原生 Runs Agent 服务。
5. 如显式指定 Pushgateway，确认地址以 `http://` 或 `https://` 开头，且服务端
   支持 v2 Push 路径和回执头。

常用环境变量：

| 变量 | 作用 |
| --- | --- |
| `POLARIS_TOKEN` | SDK connector 连接层鉴权 |
| `POLARIS_SERVICE_TOKEN` | 注册、心跳、反注册的服务 token |
| `POLARIS_E2E_SERVICE_TOKEN` | E2E 服务 token，优先于 `POLARIS_SERVICE_TOKEN` |
| `POLARIS_CONSOLE_TOKEN` | Console HTTP API token |
| `PUSHGATEWAY_TOKEN` | Push 中继转发到 Pushgateway 时使用的 Bearer token |
| `POLARIS_E2E_NAMESPACE` | E2E 与监控使用的 namespace，默认 `polaris-python-ai-integration` |
| `POLARIS_CONSOLE_ADDRESS` | 覆盖 Console HTTP API 地址 |
| `POLARIS_SKILL_SERVER_ADDRESS` | 覆盖 Skill gRPC 地址 |
| `POLARIS_PUSHGATEWAY_ADDRESS` | 覆盖云端监控 Pushgateway 地址 |
| `POLARIS_SKILL_NAME` | 复用已有已发布 Skill，不创建也不删除 |
| `POLARIS_SKILL_VERSION` | 指定 Skill 版本 |
| `POLARIS_AGENT_SERVICE` | 复用已有带挂载 Skill 元数据的 AI Agent 服务 |
| `POLARIS_MCP_SERVICE` | 复用已有可发现且带 Service Contract 的 MCP 服务 |
| `POLARIS_E2E_CONFIG` | 可选 `polaris.yaml` 绝对路径，用于 TLS 等配置 |
| `CLOUD_PYTHON` | 指定部署包使用的 Python 解释器 |

## 测试入口与选择规则

### 统一入口 run-e2e.sh

```bash
# 默认执行 25 个 E2E + monitoring Push
./run-e2e.sh --server <polaris-host>:8091

# 与默认相同
./run-e2e.sh --server <polaris-host>:8091 --all

# 只运行一个 E2E 用例
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --only agentscope/a2a-auto-discovery

# 只运行 LangGraph A2A 自动搜索用例
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --only langgraph/a2a-auto-discovery

# 运行全部 LangGraph E2E 和 monitoring 用例
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --only langgraph

# 只运行监控（云端固定 Push，默认 mixed）
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --only langgraph/monitoring

# 组合多个用例或分组
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --only agentscope/a2a,agentscope/monitoring \
  --pushgateway-address http://<pushgateway>:9091
```

选择规则：

- 默认或使用 `--all` 时，运行 25 个 E2E 和 2 个监控用例，并准备 E2E fixture。
- 使用 `--only agentscope/monitoring` 或 `--only langgraph/monitoring` 时，
  监控用例自行准备所需服务。
- 使用 `--only agentscope` 时，运行 15 个 AgentScope E2E 用例和该框架的监控用例。
- 使用 `--only langgraph` 时，运行 10 个 LangGraph E2E 用例和该框架的监控用例。
- 指定其他 E2E 用例或分组时，只运行匹配的用例。
- `--only` 以逗号分隔；`agentscope/a2a/provider`、`agentscope/a2a/consumer`
  是 `agentscope/a2a` 的子选择器，会运行完整配对验证。

常用选项：

| 选项 | 作用 |
| --- | --- |
| `--server ADDRESS` | Polaris 注册中心地址，默认读取 `POLARIS_SERVER_ADDRESS` |
| `--namespace NS` | 使用的 namespace，默认读取 `POLARIS_E2E_NAMESPACE` 或 `polaris-python-ai-integration` |
| `--pushgateway-address URL` | 监控 Pushgateway 地址，默认 `http://<server-host>:9091` |
| `--timeout SEC` | E2E 每个 case 的超时，同时作为监控每个阶段的验证超时 |
| `--fixture-timeout SEC` | 每个 fixture 的可见、可下载、可发现等待时间，默认 `60` |
| `--prepare-fixtures` | 强制准备缺失的 E2E fixture |
| `--no-prepare-fixtures` | 不自动创建 fixture，只使用已有资源或环境变量 |
| `--retain` | 保留所选单个用例、多个用例、分组或全量用例的 E2E Provider/Server 和监控 Provider 进程及监控独占资源，直到 cleanup |
| `--run-id ID` | 指定运行目录名 |
| `--runs-root DIR` | 指定运行产物根目录，默认 `<package>/cloud-runs` |
| `--no-archive` | 不自动生成日志归档 |
| `--python PATH` | 指定包运行时 Python |

### 独立监控入口 run-monitoring-e2e.sh

```bash
POLARIS_SERVICE_TOKEN=<optional-service-token> \
POLARIS_TOKEN=<optional-sdk-token> \
./run-monitoring-e2e.sh --server <polaris-host>:8091

# 简化成功场景
./run-monitoring-e2e.sh \
  --server <polaris-host>:8091 \
  --framework langgraph --scenario success

# 指定 Pushgateway、namespace、超时和运行目录
./run-monitoring-e2e.sh \
  --server <polaris-host>:8091 \
  --pushgateway-address http://<pushgateway>:9091 \
  --namespace polaris-python-ai-integration \
  --timeout 120 \
  --runs-root /data/monitoring-runs
```

该入口通过 `--framework agentscope|langgraph` 选择框架，默认 `agentscope`。
支持 `--scenario success|mixed`（默认 `mixed`）、`--pushgateway-address`、
`--timeout`（默认 `90`）、`--keep-remote`、`--retain`、
`--run-id`、`--ownership-id`、`--runs-root`、`--no-archive`。`--run-id` 决定运行
目录，`--ownership-id` 决定服务名和归属 metadata，默认与 `--run-id` 相同。
显式 `--run-dir` 必须不存在、为空，或只包含云端 wrapper 预写的
`manifest.json`/`console.log`，避免复用旧 receipt 导致假通过。
`--mode pull` 会被拒绝；
`--mode push` 是唯一允许的值。

## 默认测试清单

`./run-e2e.sh` 默认按以下顺序执行 25 个 E2E 用例，再执行
`agentscope/monitoring` 和 `langgraph/monitoring`：

| 顺序 | 用例 | 验证内容 | 自动准备的 fixture | 详细说明 |
| ---: | --- | --- | --- | --- |
| 1 | `agentscope/a2a` | 标准 A2A 注册、AgentCard 发现、JSON-RPC/SSE 调用和反注册 | 无 | [`../cases/agentscope/a2a/test.md`](../cases/agentscope/a2a/test.md) |
| 2 | `agentscope/a2a/streaming_provider` | 流式 A2A Provider 与 Consumer/Toolkit 调用，校验流式 Tool 结果 | 无 | [`../cases/agentscope/a2a/streaming_provider/test.md`](../cases/agentscope/a2a/streaming_provider/test.md) |
| 3 | `agentscope/a2a/console_consumer` | A2A Console Consumer 非交互调用路径 | 无 | [`../cases/agentscope/a2a/console_consumer/test.md`](../cases/agentscope/a2a/console_consumer/test.md) |
| 4 | `agentscope/a2a/state_resume` | 两次 A2A 交互通过状态文件延续同一个 `context_id` | 无 | [`../cases/agentscope/a2a/state_resume/test.md`](../cases/agentscope/a2a/state_resume/test.md) |
| 5 | `agentscope/a2a-auto-discovery` | AI Agent 目录搜索、候选 ID 一次性实例查询与委派调用 | 无 | [`../cases/agentscope/a2a-auto-discovery/test.md`](../cases/agentscope/a2a-auto-discovery/test.md) |
| 6 | `agentscope/a2a/skill` | A2A Agent 通过 `/skill-list`、`/skill <name>` 使用 Skill | 已发布 Skill；设置 `POLARIS_AGENT_SERVICE` 时优先使用挂载 Skill | [`../cases/agentscope/a2a/skill/test.md`](../cases/agentscope/a2a/skill/test.md) |
| 7 | `agentscope/a2a/dynamic_skill` | Provider 注册后动态写入挂载元数据，同一实例无需重启即可生效 | 已发布 Skill | [`../cases/agentscope/a2a/dynamic_skill/test.md`](../cases/agentscope/a2a/dynamic_skill/test.md) |
| 8 | `agentscope/mcp` | 发现 MCP 实例、解析 `/mcp` endpoint、读取 Service Contract 的禁用 Tool 列表 | `POLARIS_MCP_SERVICE` | [`../cases/agentscope/mcp/test.md`](../cases/agentscope/mcp/test.md) |
| 9 | `agentscope/mcp/agent` | 自建 MCP Server，Agent 实际执行 `tools/list`、`tools/call echo_text` | 无 | [`../cases/agentscope/mcp/agent/test.md`](../cases/agentscope/mcp/agent/test.md) |
| 10 | `agentscope/runtime` | Runtime 借用 Context，装配 Skill/A2A 适配器并加载 Skill | 已发布 Skill | [`../cases/agentscope/runtime/test.md`](../cases/agentscope/runtime/test.md) |
| 11 | `agentscope/runtime/multi_agent` | 单 Runtime 多 Agent 共享 Toolkit/Skill | 已发布 Skill | [`../cases/agentscope/runtime/multi_agent/test.md`](../cases/agentscope/runtime/multi_agent/test.md) |
| 12 | `agentscope/skill/published` | 分页列出已发布 Skill，下载并校验内容、缓存与临时目录清理 | 已发布 Skill | [`../cases/agentscope/skill/published/test.md`](../cases/agentscope/skill/published/test.md) |
| 13 | `agentscope/skill/mounted` | 从 AI Agent 服务挂载元数据加载 Skill | `POLARIS_AGENT_SERVICE` | [`../cases/agentscope/skill/mounted/test.md`](../cases/agentscope/skill/mounted/test.md) |
| 14 | `agentscope/skill/console_agent` | Console Agent 通过 Skill loader/Toolkit 处理 `/skill-list` 和 `/skill <name>` | 已发布 Skill | [`../cases/agentscope/skill/console_agent/test.md`](../cases/agentscope/skill/console_agent/test.md) |
| 15 | `agentscope/agent_service` | Agent Service `/health`、两次 `/chat` 校验 session，并验证停服后反注册 | 已发布 Skill | [`../cases/agentscope/agent_service/test.md`](../cases/agentscope/agent_service/test.md) |
| 16 | `langgraph/a2a` | LangGraph A2A Provider/Consumer 已知服务注册、AgentCard 发现与调用 | 无 | [`../cases/langgraph/a2a/test.md`](../cases/langgraph/a2a/test.md) |
| 17 | `langgraph/a2a-auto-discovery` | 原生协调图验证静态 A2A、关闭开关、动态选人和 AgentScope/LangGraph Provider 回包 | 无 | [`../cases/langgraph/a2a-auto-discovery/test.md`](../cases/langgraph/a2a-auto-discovery/test.md) |
| 18 | `langgraph/remote_graph` | graph 注册、健康解析、原生 `RemoteGraph` 调用与指标归属，不依赖 AI Agent 目录 | 无 | [`../cases/langgraph/remote_graph/test.md`](../cases/langgraph/remote_graph/test.md) |
| 19 | `langgraph/mcp` | MCP 实例发现、契约读取与禁用 Tool 校验（离线严格断言） | 已注册 MCP 服务 | [用例](../cases/langgraph/mcp/test.md) |
| 20 | `langgraph/mcp/agent` | 原生图调用真实 MCP Server | 无 | [用例](../cases/langgraph/mcp/agent/test.md) |
| 21 | `langgraph/skill/published` | 自建独立 LangGraph Agent 服务，从共享 Skill 加载并经 A2A 返回列表和正文 | 已发布 Skill | [用例](../cases/langgraph/skill/published/test.md) |
| 22 | `langgraph/skill/mounted` | 自建独立 LangGraph Agent 服务，挂载共享 Skill 后按版本加载 | 已发布 Skill | [用例](../cases/langgraph/skill/mounted/test.md) |
| 23 | `langgraph/skill/console_agent` | 自建独立 LangGraph Agent 服务，同一张图连续处理四次共享 Skill 请求 | 已发布 Skill | [用例](../cases/langgraph/skill/console_agent/test.md) |
| 24 | `langgraph/a2a/dynamic_skill` | 自建 LangGraph Agent 服务，动态挂载共享 Skill 并验证热生效 | 已发布 Skill | [用例](../cases/langgraph/a2a/dynamic_skill/test.md) |
| 25 | `langgraph/a2a/agentcard` | 自建 Agent/MCP，挂载共享 Skill 并验证显式 AgentCard 发布和跨框架调用 | 已发布 Skill | [用例](../cases/langgraph/a2a/agentcard/test.md) |
| 26 | `agentscope/monitoring` | A2A/MCP v2 七项调用指标云端 Push 验证（默认 `mixed`，8 组/56 样本） | 无（监控运行器自建独占服务） | [`../monitoring/README-zh.md`](../monitoring/README-zh.md) |
| 27 | `langgraph/monitoring` | A2A/MCP/RemoteGraph v2 七项调用指标云端 Push 验证（默认 `mixed`，10 组/70 样本） | 无（监控运行器自建独占服务） | [`../monitoring/README-zh.md`](../monitoring/README-zh.md) |

`agentscope/a2a/provider` 与 `agentscope/a2a/consumer` 是 `agentscope/a2a`
分组内的选择器，不在默认 27 项中单独重复执行。各 E2E 用例的具体断言、注册资源
和清理边界以对应 `test.md` 为准。

## Fixture 准备与生命周期

默认全量、`--all` 或选择依赖 Skill/MCP 的 E2E 用例时，`run-e2e.sh` 在运行验证
前调用 `integration/cloud/fixtures.py`，在目标 namespace 准备并校验：

1. 一个已发布、可读取和下载 ZIP 的多文件 Skill。
2. 一个带 Skill 挂载元数据和健康实例的 `AI_AGENT` 服务。
3. 一个带健康实例和可读 Service Contract 的 `MCP_SERVER` 服务；契约包含
   `search_docs` 和 `disabled_tool` 两个 Tool，其中 `disabled_tool` 为禁用状态。

准备逻辑会等待资源可下载、实例可发现并校验 Service Contract 身份；服务端返回
feature 明细时严格校验 `disabled_tool`，若服务端只返回契约身份而不返回 feature
明细，会在日志中记录该断言限制。创建的资源带
`polaris.python.ai.e2e.owner` 和 `fixture_id` 归属 metadata，并写入运行目录的
`fixtures.json`。

触发自动 fixture 准备的选择包括：`agentscope`、`agentscope/a2a`、
`agentscope/a2a/skill`、`agentscope/a2a/dynamic_skill`、`agentscope/mcp`、
`agentscope/runtime`、`agentscope/runtime/multi_agent`、`agentscope/skill`、
`agentscope/skill/published`、`agentscope/skill/mounted`、
`agentscope/skill/console_agent` 和 `agentscope/agent_service`。全量运行或
`--all` 也属于自动准备范围；若同时传入 `--no-prepare-fixtures`，则不自动创建。
LangGraph 的 `langgraph`、`langgraph/a2a`、`langgraph/a2a/agentcard`、
`langgraph/a2a/dynamic_skill`、`langgraph/mcp`、`langgraph/skill` 及各 Skill
用例会准备并复用共享 fixture。

行为规则：

- 默认自动创建缺失的 fixture；准备失败时跳过验证阶段，并清理已创建的部分资源。
- 通过 `POLARIS_SKILL_NAME`、`POLARIS_AGENT_SERVICE`、`POLARIS_MCP_SERVICE`
  提供的资源会先校验后复用，不会删除。
- 三个资源全部通过环境变量提供时，不创建新 fixture。
- `--no-prepare-fixtures` 完全跳过自动准备；所选 case 需要的资源必须已存在。
- 非 retain 运行在验证阶段结束后（包括验证失败）按 `fixtures.json` 清理本次创建
  的资源，日志写入 `fixtures-prepare.log` 和 `fixtures-cleanup.log`；`--retain`
  运行保留 fixture，由 `cleanup.sh --delete-services` 后续清理。

普通 E2E 用例还会为自己启动的 Provider 注册实例并在用例结束时反注册；其远端
服务对象可能保留，详见“清理与异常恢复”。

## 云端统一执行流程

`./run-e2e.sh` 的实际执行顺序：

1. 解析参数并确定选择集合。未指定 `--only` 或指定 `--all` 时选择全部 27 项；
   指定 `--only` 时拆分逗号列表并判断是否运行 E2E、是否运行监控。
2. 校验 `--server`、namespace（不能为 `default`）、Pushgateway 地址格式和运行 ID。
   根据 `manifest.json` 选择包内 Python 运行时；源码包模式会在首次运行时安装依赖。
3. 如果选择监控，确定 Pushgateway 地址：优先使用 `--pushgateway-address`，
   其次 `POLARIS_PUSHGATEWAY_ADDRESS`，否则派生为
   `http://<server-host>:9091`。
4. 创建 `cloud-runs/<run-id>/`，写入 `run.log`、`manifest.json` 和
   `environment.txt`。`environment.txt` 只记录 token 是否设置，不记录明文。
5. 按“Fixture 准备与生命周期”准备 E2E fixture。若准备失败，写入错误日志并
   跳过后续验证。
6. 如选中 E2E，调用 `integration/verify_e2e.sh`，按顺序以真实模式运行选中的
   case；每个 case 使用独立子进程，失败后继续其余 case。所有新产生的 case 日志
   和运行归属记录会复制到本次运行目录。
7. 如选中监控，调用 `integration/cloud/run-monitoring-e2e.sh`，以 Push 模式
   分别在 `monitoring-agentscope/` 和 `monitoring-langgraph/` 运行所选框架的监控用例，并使用
   `monitoring-<framework>-${RUN_ID}` 作为服务归属 ID。E2E 阶段失败不会跳过已选择的监控阶段。
8. 非 retain 运行清理本次自动准备的 E2E fixture，记录 `fixtures-cleanup.log` 和
   清理结果。`--retain` 时保留共享 fixture，在 `manifest.json` 中记录
   `fixtures.retained=true`，留待 `cleanup.sh --delete-services` 清理。清理失败
   不会改变测试阶段退出码，但会写入日志，并在 `manifest.json` 中记录
   `fixtures_cleanup_exit_code` 或 `fixtures.cleanup_errors`，需要人工检查。
9. 收集 `result.json` 与监控 `summary.json`，生成合并的 `summary.json` 和
   `analysis.txt`。默认再生成 `cloud-runs/<run-id>-logs.tar.gz` 与 `.sha256`；
   `--no-archive` 可关闭归档。

`run-e2e.sh` 的退出码由 E2E 验证阶段和监控验证阶段决定；任一阶段失败即返回
非零。通过判定还需核对 fixture 清理日志和清理状态字段。

`--retain` 会透传到两个验证阶段，并支持单个用例、逗号分隔的多个用例、框架或
父分组以及 `--all`。分组会展开成多个用例，每个成功且启动服务的用例各自留下
一个完整验证进程及其 SDK Context、线程和连接，进程分别记录在对应 case 的
`.runtime/processes` 下。E2E 阶段保留自建 Provider/Server 进程，监控阶段同时
保留 Provider 进程、独占服务与 MCP Service Contract。自动准备的共享 E2E
fixture（包括共享已发布 Skill）也随 `--retain` 保留，不执行退出清理，
LangGraph Skill、动态挂载、AgentCard 和 AgentScope 相关用例继续复用它。需要保留进程
使用外部 Skill、Agent 或 MCP 资源时，仍可通过环境变量传入并使用
`--no-prepare-fixtures`。

## 云端 Push 监控验证

两个框架的监控用例在云端使用 Push 模式，默认场景为 `mixed`。监控运行器
不需要 LLM API，调用由确定性 A2A/MCP Provider 和 Caller 完成。

### 执行步骤

1. 运行器读取 Console HTTP API 地址（默认 `http://<host>:8090`），确保目标
   namespace 存在，并创建带运行归属 metadata 的独占 `AI_AGENT` 和
   `MCP_SERVER` 服务。服务名包含本次 ownership ID；统一入口使用
   `monitoring-<framework>-${RUN_ID}`，避免并发运行或中断遗留资源被错误认领。
2. 启动确定性 Provider：注册一个 A2A 实例（注册端口 `1`、TTL `5`）和一个
   MCP 实例（实际动态端口、protocol `mcp-streamable-http`、TTL `5`），并为
   MCP 服务上报包含 `search`、`lookup` 的 Service Contract。
3. 启动只监听 `127.0.0.1:<随机端口>` 的回环 Push 中继，把中继地址配置为
   Caller 的 Push 目标。
4. Caller 在真实 SDK Context 中启用 `reportVersion: 2` 的 Push reporter，
   执行 `success` 或 `mixed` 调用序列，随后 flush 并退出。
5. SDK 将批次发送到中继。中继校验 v2 路径
   `/metrics/job/polaris-client/callee_instance_type/{agent|mcp}`、版本头、
   SDK Context ID、Batch ID、UTC 完成分钟和正文，再转发到真实 Pushgateway。
6. Pushgateway 返回 HTTP 200 或 202 才视为接受；若响应包含非空
   `X-Polaris-Metrics-Accepted-Batch-ID`，必须与请求 Batch ID 一致。中继将每个
   已接受批次写入 `push-receipts/`，并分别生成 `push-agent.accepted.json` 和
   `push-mcp.accepted.json`。
7. 运行器等待 Agent 和 MCP 两类接受标记齐全，按
   `(instance_type, sdk_context_id, batch_id)` 合并已接受批次，再校验 Push 正文
   不含 `callee_instance_type` 和 `metric_name`，并断言七项指标、序列数、样本数、
   失败码和耗时关系。
8. 验证结束或失败后停止 Caller、Provider 和中继，反注册实例，删除本次创建的
   MCP Service Contract、`AI_AGENT` 服务和 `MCP_SERVER` 服务；namespace 保留。

旧版 v1 `/metrics/job/polaris-client/instance/...` 请求返回 HTTP 410 并记录告警，
不会被当作已接受批次。中继通过同一临界区串行化同一批次的查重、转发和记录，
默认以 3 秒超时访问 Pushgateway，低于 SDK 的 5 秒请求超时。

### 场景与预期

| 场景 | A2A 调用 | MCP `tools/call` 调用 | 预期序列 / 样本 |
| --- | --- | --- | --- |
| `success` | `SendMessage` 成功 1 次；`SendStreamingMessage` 成功 1 次 | `search` 成功 1 次；`lookup` 成功 1 次 | 4 / 28 |
| `mixed`（默认） | `SendMessage` 成功 2 次（快/慢）；HTTP 403 1 次；HTTP 503 1 次；`SendStreamingMessage` 成功 1 次 | `search` 成功 2 次（快/慢）；HTTP 403 1 次；HTTP 503 1 次；`lookup` 返回 HTTP 200 Tool Error 1 次 | 8 / 56 |

LangGraph 在上述场景中额外产生 `langgraph.invoke` 和 `langgraph.stream` 各一组，
因此 `success` 为 6 组 / 42 个样本，`mixed` 为 10 组 / 70 个样本。LangGraph
监控使用静态非流式与流式 A2A 调用，不需要 AI Agent 目录快照。

每个调用序列必须恰好包含以下七项指标：

- `upstream_rq_total`：总调用次数。
- `upstream_rq_success`：成功次数。
- `upstream_rq_4xx`：4xx 失败次数。
- `upstream_rq_5xx`：5xx 失败次数。
- `upstream_rq_timeout`：窗口内调用耗时总和（毫秒）。
- `upstream_rq_max_timeout`：窗口内最大调用耗时（毫秒）。
- `upstream_rq_min_timeout`：窗口内最小调用耗时（毫秒）。

Push 序列必须包含 `callee_namespace`、`callee_service`、`callee_method`、
`callee_tool`、`callee_instance`、`callee_result_code`、`callee_result`、
`caller_labels`、`caller_namespace`、`caller_service` 和 `caller_ip`，并不得包含
`callee_instance_type`、`metric_name`。验证器还断言 namespace、服务名、非空
实例、方法、Tool、结果和结果码；单次调用序列满足 `sum=max=min`，多次调用序列
满足 `max>min`、`sum>max` 且 `sum>=max+min`。

### 常用命令

```bash
# 通过统一入口只运行监控（Push）
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --pushgateway-address http://<pushgateway>:9091 \
  --only langgraph/monitoring

# 通过独立入口使用默认 mixed 场景
./run-monitoring-e2e.sh \
  --server <polaris-host>:8091 \
  --pushgateway-address http://<pushgateway>:9091

# 使用 success 场景
./run-monitoring-e2e.sh \
  --server <polaris-host>:8091 \
  --pushgateway-address http://<pushgateway>:9091 \
  --framework langgraph --scenario success
```

## 结果、判定标准与产物

统一运行目录结构：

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
│   └── <case>/<verify-e2e-run>/
├── monitoring-agentscope/
├── monitoring-langgraph/
│   ├── manifest.json
│   ├── environment.txt
│   ├── summary.json
│   ├── analysis.txt
│   ├── run.log
│   ├── console.log
│   ├── provider.log
│   ├── provider.ready.json
│   ├── provider/
│   ├── caller.log
│   ├── caller.ready.json
│   ├── caller/
│   ├── resources.json
│   ├── push-relay.address         # Push 模式
│   ├── push-relay.log              # Push 模式
│   ├── push-receipts/              # Push 模式
│   ├── push-agent.accepted.json    # Push 模式
│   ├── push-mcp.accepted.json      # Push 模式
│   ├── push.agent.metrics          # Push 模式
│   ├── push.mcp.metrics            # Push 模式
│   └── push.acceptance.log         # Push 模式
└── runtime-records/
```

未选择普通 E2E fixture 或未选择监控时，对应的文件和目录不会生成。

判定标准：

- `run-e2e.sh` 返回退出码 `0`，且 `summary.json` 中 `failed` 为 `0`。
- 每个选中的 E2E 用例：对应 `result.json` 的 `exit_code` 为 `0`、
  `timed_out` 为 `false`、`interrupted` 为 `null`。
- 选中的监控用例：`<监控子目录>/summary.json` 中 `metrics_verified` 为 `true`，
  `series` / `samples` 与所选场景一致（`success` 为 `4 / 28`，`mixed` 为
  `8 / 56`），且 `cleanup.ok` 为 `true`。
- 非 retain 自动准备 fixture 时，`fixtures-cleanup.log` 无错误，`manifest.json`
  中的 `fixtures_cleanup_exit_code` 为 `0`（或省略）且 `fixtures.cleanup_errors`
  为空；retain 运行时 `manifest.json` 中 `fixtures.retained` 为 `true`，且不生成
  `fixtures-cleanup.log`。

建议排查顺序：

1. `analysis.txt`
2. `summary.json`
3. 普通 E2E：`logs/<case>/<run>/result.json` → `verification.log` →
   `console.log` → `polaris/log/`。
4. 监控：`<监控子目录>/analysis.txt` → `<监控子目录>/summary.json` →
   `<监控子目录>/run.log` → `provider.log` → `caller.log` →
   `push-relay.log` / `push.acceptance.log`。
5. 资源与清理：`fixtures-prepare.log`、`fixtures-cleanup.log`、
   `fixtures.json`、`<监控子目录>/resources.json`，以及手动执行监控清理后的
   `<监控子目录>/cleanup-result.json`。
   `fixtures-cleanup.log` 只在非 retain 自动清理时生成；retain 运行查看
   `manifest.json` 的 `fixtures.retained`。

默认归档位于 `cloud-runs/<run-id>-logs.tar.gz`，同时生成 `.sha256`。手工重新
打包或导入日志：

```bash
./pack-logs.sh --run-dir cloud-runs/<run-id>
./integration/cloud/import-logs.sh ./<run-id>-logs.tar.gz
```

## 清理与异常恢复

### 正常运行后的边界

- 普通非 retain 运行的自动准备 E2E fixture（共享 Skill、挂载 AI Agent、MCP
  服务及契约）由 `run-e2e.sh` 按 `fixtures.json` 自动清理；`--retain` 时保留到
  `cleanup.sh --delete-services` 清理，外部预置资源不删除。
- 两个监控用例的独占 Agent/MCP 服务、实例和 MCP Service Contract
  由监控运行器自动清理；namespace 不删除。
- 普通 E2E 用例结束时反注册自己启动的实例，但远端服务对象可能保留。
- `cloud-runs/`、日志归档和解压后的部署包目录不会自动删除。

### 自动清理失败或进程被中断

1. fixture 清理：重新执行

```bash
./fixtures.sh cleanup --state cloud-runs/<run-id>/fixtures.json
```

清理前会核对归属 metadata；失败结果写入 `fixtures.json` 的 `cleanup.errors`，
修复后用同一命令重试。

2. 监控资源清理：先用 `--dry-run` 预览，再执行删除。独立监控运行的目录为
   `cloud-runs/<run-id>`，统一运行的监控子目录为
   `cloud-runs/<run-id>/monitoring-agentscope` 或 `cloud-runs/<run-id>/monitoring-langgraph`。

```bash
./cleanup-monitoring.sh --dry-run --run-dir cloud-runs/<run-id>
./cleanup-monitoring.sh --run-dir cloud-runs/<run-id>

./cleanup-monitoring.sh --dry-run --run-dir cloud-runs/<run-id>/monitoring-langgraph
./cleanup-monitoring.sh --run-dir cloud-runs/<run-id>/monitoring-langgraph
```

使用 `run-monitoring-e2e.sh --keep-remote`、`run-monitoring-e2e.sh --retain`
或 `run-e2e.sh --retain` 保留监控资源时，同样按上述命令清理。
需要同时清理普通 E2E 和监控资源时，使用下一节的统一命令。不带
`--delete-services` 时不会扫描监控运行目录或删除监控远端资源。

3. 普通 E2E 与监控统一清理：在运行验证时使用的同一解压部署包目录中执行，并
   确保普通 E2E 使用的环境变量与当时一致：

```bash
export POLARIS_SERVER_ADDRESS=<polaris-host>:8091
export POLARIS_E2E_NAMESPACE=polaris-python-ai-integration

# 复杂鉴权环境按需设置：
# export POLARIS_SERVICE_TOKEN=<service-token>
# export POLARIS_E2E_SERVICE_TOKEN=<e2e-service-token>
# export POLARIS_CONSOLE_ADDRESS=http://<polaris-host>:8090

./cleanup.sh --dry-run --delete-services
./cleanup.sh --force --delete-services
```

`--delete-services` 先清理普通 E2E，再扫描 `cloud-runs/**/resources.json` 清理
监控服务、MCP Service Contract 和身份匹配的保留进程。`--dry-run` 会同时预览
两类资源。普通 E2E 清理失败后仍会尝试监控清理，并优先返回 E2E 的失败状态。
两个清理阶段都只删除具有归属记录且身份复核一致的资源。遇到未记录实例、身份
不一致或 token/地址不匹配时会跳过并打印原因，不会按名称前缀批量删除。

### 日志与运行目录

确认日志已回传并校验、远端资源已按要求清理后，可按具体运行目录删除：

```bash
rm -rf cloud-runs/<run-id>
rm -f cloud-runs/<run-id>-logs.tar.gz cloud-runs/<run-id>-logs.tar.gz.sha256
```

删除前确认目录名和归属，避免影响其他运行记录。部署包本身、打包机上的
`integration/cloud/dist/` 与 `.build/` 的清理方式见
[`README-zh.md`](README-zh.md)。
