# Polaris Python AI 集成与调用监控测试说明

## 验证入口与覆盖范围

以下命令在仓库根目录执行。本地 E2E 入口运行 25 个 E2E 用例（15 个
AgentScope 和 10 个 LangGraph），不包含调用监控；调用监控由
`integration/monitoring/` 独立运行；云端统一入口 `run-e2e.sh` 默认在
25 个 E2E 后以 Push 模式依次执行 `agentscope/monitoring` 和 `langgraph/monitoring`。

| 入口 | 后端 | 默认覆盖 | 默认模式与说明 |
| --- | --- | --- | --- |
| `./integration/verify.sh` | 进程内 `RegistryStub` | 25 个 E2E | 离线，不包含 monitoring |
| `./integration/verify_e2e.sh` | 真实 Polaris | 25 个 E2E | 不包含 monitoring；部分用例需外部 Skill/MCP fixture |
| `./integration/monitoring/run-local.sh` | 真实 Polaris 与 Console HTTP API | `agentscope/monitoring` | Pull + `mixed`，可用 `--framework langgraph` 切换框架，也可切换 Push 或 `success` |
| `./integration/cloud/run-e2e.sh` | 云端部署包与真实 Polaris | 25 个 E2E + 两种框架的 monitoring | monitoring 固定 Push，默认 `mixed` |
| `./integration/cloud/run-monitoring-e2e.sh` | 云端部署包与真实 Polaris | `agentscope/monitoring` | 固定 Push，默认 `mixed`，可用 `--framework langgraph` 切换框架 |

```bash
./integration/verify.sh
./integration/verify_e2e.sh
./integration/verify_e2e.sh --only agentscope/a2a/provider --retain
POLARIS_SERVER_ADDRESS='<host>:8091' ./integration/monitoring/run-local.sh
./integration/logs.sh --latest --tail 50
./integration/cleanup.sh --dry-run
```

分组选择可以用逗号分隔。A2A provider 和 consumer 是 `agentscope/a2a` 分组的
子选择器，都会运行完整配对验证，不需要手动启动另一个进程。E2E 场景各自启动
子进程，失败后继续其他场景并汇总结果。云端选择规则和完整执行流程见
[`cloud/test.md`](cloud/test.md)。

## 用例总览

下表第 1 至 25 项是 `runner.py` 中 `GROUPS[""]` 的默认 E2E 顺序（15 个
AgentScope 用例和 10 个 LangGraph 用例）。第 26、27 项由本地监控入口执行，
云端 `./run-e2e.sh` 默认追加这两项，合计 27 项。
`agentscope/a2a/provider` 与 `agentscope/a2a/consumer` 是 `agentscope/a2a`
分组的子选择器，默认运行时由该分组覆盖。

| 序号 | 用例与场景 | 验证内容 | 云端全量运行的 fixture 依赖 | 详细说明 |
| ---: | --- | --- | --- | --- |
| 1 | `agentscope/a2a`<br>`--demo a2a` | 标准 A2A Provider/Consumer 完整链路：注册、AgentCard 发现、JSON-RPC/SSE 调用、Echo/流式 Tool 与反注册 | 无（自包含） | [a2a/test.md](cases/agentscope/a2a/test.md) |
| 2 | `agentscope/a2a/streaming_provider`<br>`--demo streaming-provider` | 流式 A2A Provider 与 Consumer/Toolkit 调用，校验流式 Tool 结果 | 无（自包含） | [streaming_provider/test.md](cases/agentscope/a2a/streaming_provider/test.md) |
| 3 | `agentscope/a2a/console_consumer`<br>`--demo streaming-provider` | A2A Console Consumer 非交互路径调用 | 无（自包含） | [console_consumer/test.md](cases/agentscope/a2a/console_consumer/test.md) |
| 4 | `agentscope/a2a/state_resume`<br>`--demo state-resume` | 两次 A2A 交互通过状态文件恢复同一个 `context_id` | 无（自包含） | [state_resume/test.md](cases/agentscope/a2a/state_resume/test.md) |
| 5 | `agentscope/a2a-auto-discovery`<br>`--demo auto-discovery` | 协调者搜索 AI Agent 目录、按候选 ID 一次性查询实例并委派下游 Agent；离线还覆盖静态优先、静态回退和隐藏服务 | 无（自包含） | [a2a-auto-discovery/test.md](cases/agentscope/a2a-auto-discovery/test.md) |
| 6 | `agentscope/a2a/skill`<br>`--demo skill-a2a` | A2A Agent 加载 Skill 并通过 `/skill-list`、`/skill <name>` 回答 | 已发布 Skill；设置 `POLARIS_AGENT_SERVICE` 时优先使用挂载 Skill | [a2a/skill/test.md](cases/agentscope/a2a/skill/test.md) |
| 7 | `agentscope/a2a/dynamic_skill`<br>`--demo dynamic-skill-a2a` | Provider 注册后动态写入挂载元数据，同一实例无需重启即可加载 Skill | 已发布 Skill（动态写入本次自建服务的挂载） | [a2a/dynamic_skill/test.md](cases/agentscope/a2a/dynamic_skill/test.md) |
| 8 | `agentscope/mcp`<br>`--demo mcp` | 发现健康 MCP 实例、解析 `/mcp` endpoint、读取 Service Contract 的禁用 Tool 列表 | `POLARIS_MCP_SERVICE`（MCP 服务、实例与 Service Contract） | [mcp/test.md](cases/agentscope/mcp/test.md) |
| 9 | `agentscope/mcp/agent`<br>`--demo mcp-agent` | 自建 MCP HTTP Server，Agent 发现并实际执行 `tools/list`、`tools/call echo_text` | 无（自包含） | [mcp/agent/test.md](cases/agentscope/mcp/agent/test.md) |
| 10 | `agentscope/runtime`<br>`--demo runtime` | `PolarisAgentRuntime` 借用 Context，装配 Skill/A2A 适配器并加载 Skill | 已发布 Skill | [runtime/test.md](cases/agentscope/runtime/test.md) |
| 11 | `agentscope/runtime/multi_agent`<br>`--demo runtime-multi` | 单 Runtime 多 Agent 共享 Toolkit/Skill，并分别返回 Skill 名称和说明 | 已发布 Skill | [runtime/multi_agent/test.md](cases/agentscope/runtime/multi_agent/test.md) |
| 12 | `agentscope/skill/published`<br>`--demo published` | 分页列出已发布 Skill、下载并读取 ZIP、校验缓存复用与临时目录清理 | 已发布 Skill | [skill/published/test.md](cases/agentscope/skill/published/test.md) |
| 13 | `agentscope/skill/mounted`<br>`--demo mounted` | 从 `POLARIS_AGENT_SERVICE` 的服务扩展元数据加载挂载 Skill，不调用已发布列表 | `POLARIS_AGENT_SERVICE`（带 Skill 挂载元数据的 AI Agent 服务） | [skill/mounted/test.md](cases/agentscope/skill/mounted/test.md) |
| 14 | `agentscope/skill/console_agent`<br>`--demo skill-console` | Console Agent 通过 Skill loader/Toolkit 处理 `/skill-list` 和 `/skill <name>` | 已发布 Skill | [skill/console_agent/test.md](cases/agentscope/skill/console_agent/test.md) |
| 15 | `agentscope/agent_service`<br>`--demo agent-service` | 启动 Agent Service，HTTP `/health`、两次 `/chat` 校验 Skill/Echo 与 session，并验证停服后反注册 | 已发布 Skill | [agent_service/test.md](cases/agentscope/agent_service/test.md) |
| 16 | `langgraph/a2a`<br>`--demo langgraph-a2a` | LangGraph Provider 注册 AgentCard、心跳，LangGraph Consumer 图按已知服务名解析并调用 | 无（自包含） | [LangGraph A2A](cases/langgraph/a2a/test.md) |
| 17 | `langgraph/a2a-auto-discovery`<br>`--demo langgraph-auto-discovery` | 原生协调图验证静态 A2A、关闭开关、两候选择一及 AgentScope 和 LangGraph Provider 回包 | 无（自包含） | [LangGraph 自动搜索](cases/langgraph/a2a-auto-discovery/test.md) |
| 18 | `langgraph/remote_graph`<br>`--demo langgraph-remote-graph` | 注册 `StateGraph` 端点，经 Polaris 健康解析后由原生 `RemoteGraph` 调用并上报，不依赖 AI Agent 目录 | 无（自包含） | [LangGraph RemoteGraph](cases/langgraph/remote_graph/test.md) |
| 19 | `langgraph/mcp`<br>`--demo langgraph-mcp` | MCP 实例发现、契约读取与禁用 Tool 校验（离线严格断言） | 已注册 MCP 服务 | [用例](cases/langgraph/mcp/test.md) |
| 20 | `langgraph/mcp/agent`<br>`--demo langgraph-mcp-agent` | 原生图调用真实 MCP Server | 无 | [用例](cases/langgraph/mcp/agent/test.md) |
| 21 | `langgraph/skill/published`<br>`--demo langgraph-published` | 自建独立 LangGraph Agent 服务，从共享已发布 Skill 加载并通过 A2A 返回列表和正文 | 已发布 Skill | [用例](cases/langgraph/skill/published/test.md) |
| 22 | `langgraph/skill/mounted`<br>`--demo langgraph-mounted` | 自建独立 LangGraph Agent 服务，把共享 Skill 挂到本服务后按挂载版本加载 | 已发布 Skill | [用例](cases/langgraph/skill/mounted/test.md) |
| 23 | `langgraph/skill/console_agent`<br>`--demo langgraph-skill-console` | 自建独立 LangGraph Agent 服务，同一张图连续处理四次共享 Skill 请求 | 已发布 Skill | [用例](cases/langgraph/skill/console_agent/test.md) |
| 24 | `langgraph/a2a/dynamic_skill`<br>`--demo langgraph-dynamic-skill-a2a` | 自建 LangGraph Agent 服务，动态挂载共享 Skill 并在同一实例热生效 | 已发布 Skill | [用例](cases/langgraph/a2a/dynamic_skill/test.md) |
| 25 | `langgraph/a2a/agentcard`<br>`--demo langgraph-agentcard` | 自建 Agent/MCP，挂载共享 Skill，验证显式 AgentCard 发布和跨框架多协议调用 | 已发布 Skill | [用例](cases/langgraph/a2a/agentcard/test.md) |
| 26 | `agentscope/monitoring`<br>`--scenario mixed` | A2A/MCP v2 调用监控，校验 7 项指标、序列标签、样本数、耗时关系和 Push 回执 | 无，运行器自建并清理独占 AI Agent 与 MCP 服务 | [调用监控验证](#调用监控验证) |
| 27 | `langgraph/monitoring`<br>`--framework langgraph` | 静态非流式和流式 A2A、MCP Tool、原生 Runs 的 v2 Pull 和 Push 指标，不依赖 AI Agent 目录 | 无，运行器自建并清理独占 AI Agent 与 MCP 服务 | [调用监控验证](#调用监控验证) |

云端 `run-e2e.sh` 默认全量（或显式 `--all`）在运行验证前自动准备并校验
已发布 Skill、带挂载元数据的 AI Agent 服务和可发现 MCP 服务，验证结束后按
`fixtures.json` 清理本次创建的资源；预置的外部 fixture 不会修改或删除。

## 离线验证

`verify.sh` 运行 15 个 AgentScope 和 10 个 LangGraph E2E 用例。
调用监控使用真实 Polaris，本地 Pull/Push 入口见[调用监控验证](#调用监控验证)。

覆盖标准/流式 A2A、A2A 状态恢复、A2A 动态 Skill 挂载、MCP Tool 调用、已发布/挂载 Skill、
Skill Console、单 Runtime 多 Agent 和精简 Agent Service。具备自注册能力的 case
检查注册、调用与反注册；心跳等待和端口探测按各子用例执行。A2A 默认注册端口为 1，
多 interface 使用同一个实例，调用端口从 AgentCard 获取。

只替换 Polaris 的 protobuf gRPC 调用边界，SDK Context、插件、自动心跳、
缓存、日志和 AgentScope 都使用真实实现。A2A HTTP 服务使用本机动态端口，
没有外部注册中心依赖，也不需要模型 API 密钥。Skill ZIP 使用有 name 和 description
front matter 的 SKILL.md 以及可读取的 references.txt，不能以空列表作为验证通过条件。
loader 关闭后临时目录必须删除，借用的 Context 在应用显式 destroy 前保持可用。

## 远端验证

```bash
export POLARIS_SERVER_ADDRESS='<host>:8091'
export POLARIS_SKILL_NAME='<published-skill>'
export POLARIS_AGENT_SERVICE='<service-with-mounted-skills>'
export POLARIS_MCP_SERVICE='<existing-mcp-service>'
export POLARIS_E2E_NAMESPACE=polaris-python-ai-integration
./integration/verify_e2e.sh
```

A2A 服务 token 可为空。未设置 `POLARIS_SKILL_NAME` 时，新增 Skill 场景会
自动读取目标命名空间中的已发布 Skill；AgentScope 的 `mounted` 和 `a2a/skill`
挂载来源需要预先挂载的 `POLARIS_AGENT_SERVICE`。LangGraph 三个 Skill 用例和
两个框架的动态挂载用例以及 `langgraph/a2a/agentcard` 都会创建自己的 AI_AGENT
服务，并复用共享已发布 Skill fixture；`langgraph/skill/mounted` 和动态挂载用例
把共享 Skill 写入自建服务挂载，不再读取 `POLARIS_AGENT_SERVICE`。
MCP 解析 case 需要已有的 `POLARIS_MCP_SERVICE`。
每个场景只检查自己需要的变量，缺失时失败退出，
不会悄悄切回离线替身。Skill loader 场景只读取和下载，不上传、不发布；动态
Skill 场景和 LangGraph Skill 用例只给本次自建服务写入挂载元数据，不修改共享
Skill 资源。
标准及 Skill A2A case 注册实例后发现它，校验三个 metadata 键、空 protocol、
注册端口 1 和同端口多 interface，再保持超过两个 TTL 并反注册。
流式及状态恢复 case 的等待和断言范围见各自说明。
真实 Skill 验证已有 ZIP、Toolkit 说明、同版本缓存和 loader 关闭后的目录清理，
不在远端运行离线的错误注入与固定版本矩阵。

可选环境变量：

- POLARIS_E2E_NAMESPACE：请求命名空间，默认 polaris-python-ai-integration；default 会被拒绝。
- POLARIS_E2E_SERVICE_TOKEN：优先于 POLARIS_SERVICE_TOKEN。
- POLARIS_TOKEN：SDK connector 接入 token，由 SDK 读取，与服务 token 分开。
- POLARIS_SKILL_SERVER_ADDRESS：覆盖 Skill 地址；设置 --address 时示例默认使用同主机 8094。
- POLARIS_SKILL_VERSION：指定 Skill 下载版本；挂载版本仍优先。
- POLARIS_E2E_CONFIG：真实验证使用的 polaris.yaml 绝对路径，便于配置 TLS 等。
- POLARIS_PYTHON：指定已安装依赖的 Python 解释器。

这些 E2E 辅助变量由 integration 消费，不是额外 SDK YAML 字段。
真实场景同时启用事件 Pushgateway，使用注册中心 host 的 9091 端口。
POLARIS_EVENT_REPORTER_* 配置在示例公共入口应用，事件上报错误可从 event 日志查看；
本验证不以独立事件服务存在作为断言前提。

## 调用监控验证

两个监控用例使用真实 Polaris 注册发现和 Python SDK v2 Prometheus 插件。
AgentScope 验证 A2A 和 MCP 调用。LangGraph 使用确定性 `StateGraph` 和
`ToolNode` 验证静态 A2A 的 `SendMessage` / `SendStreamingMessage`、MCP Tool
调用和原生 Runs，不依赖 AI Agent 目录快照。
本地入口支持 Pull（默认）和 Push，云端包固定 Push。

### 前置条件

- 真实 Polaris gRPC 地址（默认端口 `8091`）以及 Console HTTP API（默认同主机
  `8090`，可用 `POLARIS_CONSOLE_ADDRESS` 或 `--console-address` 覆盖）。
- 目标 namespace 不能是 `default`，默认 `polaris-python-ai-integration`。
- 目标服务端支持 `SERVICE_TYPE_AI_AGENT`、`SERVICE_TYPE_MCP_SERVER` 以及
  MCP Service Contract 的上报和删除。运行器会确保 namespace 存在，创建带运行
  归属 metadata 的独占服务与实例，并在结束时清理。LangGraph 监控还需实例级
  AgentCard、Runs 实例和 MCP Service Contract 可见；目录查询仅用于独立的
  A2A 自动搜索 E2E 用例。
- Push 模式还需要可达的 Pushgateway（云端默认同主机 `9091`，可用
  `--pushgateway-address` 或 `POLARIS_PUSHGATEWAY_ADDRESS` 覆盖），并能处理
  v2 `PUT /metrics/job/polaris-client/callee_instance_type/{agent|mcp}`。
- Token 只从环境变量读取：`POLARIS_TOKEN`、`POLARIS_SERVICE_TOKEN`、
  `POLARIS_E2E_SERVICE_TOKEN`、`POLARIS_CONSOLE_TOKEN`、`PUSHGATEWAY_TOKEN`。

### 场景与预期序列

下表的序列数按 AgentScope 统计。

| `--scenario` | A2A 调用 | MCP `tools/call` 调用 | 预期序列 / 样本 |
| --- | --- | --- | --- |
| `success`（简化场景） | `SendMessage` 成功 1 次；`SendStreamingMessage` 成功 1 次 | `search` 成功 1 次；`lookup` 成功 1 次 | 4 / 28 |
| `mixed`（默认） | `SendMessage` 成功 2 次（快/慢）；HTTP 403 1 次；HTTP 503 1 次；`SendStreamingMessage` 成功 1 次 | `search` 成功 2 次（快/慢）；HTTP 403 1 次；HTTP 503 1 次；`lookup` 返回 HTTP 200 Tool Error 1 次 | 8 / 56 |

LangGraph 在上述场景各增加一次 `langgraph.invoke` 和 `langgraph.stream`，
两次调用都归入 `agent`。LangGraph 的流式 A2A 直接使用实例 AgentCard 的
streaming 能力发起，与 AgentScope 一样不查询 AI Agent 目录。
LangGraph 的 `success` 为 6 组 / 42 样本，`mixed` 为 10 组 / 70 样本。

每个序列包含 7 项 v2 指标，耗时单位为毫秒。

| 指标 | 含义与断言 |
| --- | --- |
| `upstream_rq_total` | 总调用次数，必须与场景矩阵一致 |
| `upstream_rq_success` | 成功次数，必须与场景矩阵一致 |
| `upstream_rq_4xx` | 4xx 失败次数，403 用例计入此项 |
| `upstream_rq_5xx` | 5xx 失败次数，503 用例计入此项 |
| `upstream_rq_timeout` | 窗口内调用耗时总和，必须大于 0 |
| `upstream_rq_max_timeout` | 窗口内最大调用耗时，必须大于 0 |
| `upstream_rq_min_timeout` | 窗口内最小调用耗时，必须大于 0 |

Pull 序列必须包含 `callee_namespace`、`callee_service`、`callee_method`、
`callee_tool`、`callee_instance`、`callee_instance_type`、`callee_result_code`、
`callee_result`、`caller_labels`、`caller_namespace`、`caller_service`、
`caller_ip` 和 `metric_name`；Push 序列包含同样标签，但必须省略
`callee_instance_type` 和 `metric_name`。验证器还会断言 namespace、服务名、
非空实例、方法、Tool、结果和结果码；单次调用序列满足 `sum=max=min`，
多次调用序列满足 `max>min`、`sum>max` 且 `sum>=max+min`。

### Pull 执行过程

```bash
POLARIS_SERVER_ADDRESS='<host>:8091' \
  ./integration/monitoring/run-local.sh

POLARIS_SERVER_ADDRESS='<host>:8091' \
  ./integration/monitoring/run-local.sh --framework langgraph --scenario success
```

1. 运行器通过 Console API 确保 namespace 存在，创建本次运行独占的 `AI_AGENT`
   和 `MCP_SERVER` 服务，并写入运行归属 metadata。
2. 启动确定性 Provider：注册 1 个 A2A 实例（注册端口 `1`、TTL `5`）和 1 个
   MCP 实例（实际动态端口、protocol `mcp-streamable-http`、TTL `5`），并为
   MCP 服务上报包含 `search` 和 `lookup` 的 Service Contract。LangGraph
   还会为 Runs 创建一个 `AI_AGENT` 服务，并登记实际监听端口。
3. Caller 在同一个真实 SDK Context 中启用 `reportVersion: 2` 的 Pull reporter，
   暴露本地 `GET /metrics`，执行 `success` 或 `mixed` 调用后保持进程运行。
4. 运行器轮询 `http://127.0.0.1:<metrics_port>/metrics`，要求 HTTP 200 且响应
   头包含 `X-Polaris-Metrics-Window-ID`。
5. 每个新的窗口 ID 保存一份快照到 `pull.windows/` 并合并：计数和
   `upstream_rq_timeout` 求和，`upstream_rq_max_timeout` 取最大值，
   `upstream_rq_min_timeout` 取最小值。合并结果写入 `pull.metrics` 后逐组断言。
6. Caller 和 Provider 退出后反注册实例，运行器删除本次有归属记录的服务和
   MCP Service Contract。

### Push 执行过程

```bash
POLARIS_SERVER_ADDRESS='<host>:8091' \
POLARIS_PUSHGATEWAY_ADDRESS='http://<pushgateway>:9091' \
  ./integration/monitoring/run-local.sh --mode push
```

1. 服务创建、Provider 注册和确定性调用序列与 Pull 相同。
2. 运行器先启动仅监听 `127.0.0.1:<随机端口>` 的回环中继，再把中继地址作为
   Caller 的 Push 目标。
3. Caller 使用 `reportVersion: 2` 把批次推送到中继。中继校验 v2 路径、版本头、
   SDK Context ID、Batch ID、UTC 完成分钟和正文，再转发到真实 Pushgateway。
4. Pushgateway 返回 HTTP 200 或 202 才视为接收成功；若响应携带非空
   `X-Polaris-Metrics-Accepted-Batch-ID`，必须与请求的 Batch ID 一致。
5. 中继把每个已接受批次写入 `push-receipts/`，并分别生成
   `push-agent.accepted.json` 和 `push-mcp.accepted.json`。
6. 运行器等待两类接受标记齐全，按 `(instance_type, sdk_context_id, batch_id)`
   合并已接受批次，再按 Push 标签要求断言 7 项指标、样本数、失败码和耗时关系。
   旧版 v1 `/metrics/job/polaris-client/instance/...` 请求返回 HTTP 410 并记录告警，
   不会被误认为已接受；v2 中继会串行化同一批次并设置 3 秒上游超时。

云端 `run-e2e.sh` 默认以 Push 模式执行本用例，`run-monitoring-e2e.sh` 也可单独
执行；云端完整步骤、选择规则和清理方式见 [`cloud/test.md`](cloud/test.md)。

## 云端部署验证

```bash
./integration/cloud/build-package.sh
```

部署包同时构建本地 `polaris-python` 与 `polaris-python-ai` feature wheel，
默认携带 Linux x86_64、Python 3.12 运行时。云端入口默认执行全部 25 个
E2E 用例和两种框架的监控用例。云端监控使用 Push，Pushgateway 默认取
`http://<polaris-host>:9091`。

```bash
./run-e2e.sh --server <host>:8091

# 只运行监控（云端固定 Push）
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --only langgraph/monitoring

# 显式全量（与默认一致）
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --namespace polaris-python-integration \
  --all
```

运行产物写入 `cloud-runs/<run-id>/`，包括 case 日志、运行记录、
`monitoring-agentscope/`、`monitoring-langgraph/` 监控产物、`summary.json` 和 `analysis.txt`；结束后自动生成
日志包。部署包不会部署 Polaris Server，目标测试环境必须支持 AI Agent 目录
和一次性实例查询才能运行全量自动搜索 E2E，监控用例本身不依赖目录快照。
完整测试流程见 [`cloud/test.md`](cloud/test.md)；
打包、上传和清理参数见 [`cloud/README-zh.md`](cloud/README-zh.md)。

默认全量、`--all` 或选择依赖 Skill/MCP 的场景时，`run-e2e.sh` 会先准备并
校验已发布 Skill、带 Skill 挂载元数据的 AI Agent 服务和带 Service Contract
的 MCP 服务，并设置 `POLARIS_SKILL_NAME`、`POLARIS_AGENT_SERVICE`、
`POLARIS_MCP_SERVICE`；运行结束后按 `fixtures.json` 自动清理本次创建的
fixture。预置的同名环境变量会复用且不删除，`--no-prepare-fixtures` 可关闭
自动准备。

## 执行产物与解读

每次执行在对应场景目录创建 .logs/verify-时间-编号/ 或
.logs/verify-e2e-时间-编号/，并保留：

- console.log：子进程合并输出和最后的验证 JSON。
- provider.log / retained-provider.log：保留的独立 Provider 进程持续输出。
- verification.log：验证输出、异常和 traceback。
- result.json：exit_code、timed_out、interrupted 和 action。
- polaris/log/：按 provider、consumer、probe 等组件隔离的 SDK 分类日志。
- polaris/backup/：当前运行的实例缓存与 Skill 备份。
- work/：运行工作目录，与源码目录隔离。

只有退出码为 0、未超时且未中断才判定通过。离线默认每场景 180 秒；
真实验证默认 300 秒，可传 --timeout 60 覆盖。先看 result.json，再看
verification.log、console.log 和 SDK 分类日志。E2E 用例的所有 Context 都验证
独立 clientId 与销毁后的后台线程停止，失败也通过 finally 关闭。

本地监控产物写入 `integration/monitoring/.logs/<run-id>-<mode>/`，可用
`--run-dir` 指定。云端统一入口在 `cloud-runs/<run-id>/` 下按框架写入各自的监控
目录。除通用的 `run.log`
（云端入口另有 `console.log`）、`environment.txt`、`manifest.json`、
`summary.json`、`analysis.txt`、`resources.json`、`provider.log` 和
`caller.log` 外：

- Pull 额外保留 `pull.headers`、`pull.window-ids`、`pull.windows/`、
  `pull.metrics` 和 `pull.verify.log`。
- Push 额外保留 `push-relay.log`、`push-receipts/`、
  `push-agent.accepted.json`、`push-mcp.accepted.json`、`push.agent.metrics`、
  `push.mcp.metrics` 和 `push.acceptance.log`。

监控用例只有在进程退出码为 0、`summary.json` 中 `metrics_verified` 为
`true`、序列数和样本数与所选场景一致，且 `cleanup.ok` 为 `true` 时才判定通过。

## 进程与组件

入口脚本进入 `integration/runner.py`，默认按顺序运行 25 个 E2E case；
云端入口随后追加运行两种框架的监控用例。每个 case
另起一个 `python integration/scenarios.py --demo <场景>` 子进程，真实验证追加
`--real`；任一时刻只运行一个 case。Provider、Consumer、Probe、Agent、
Uvicorn 和 SDK 后台线程均在该子进程内，不是独立业务进程。
`verify_e2e.sh --retain` 支持单个用例、多个用例、分组和全量选择，对展开后的每个
成功用例分别生效。每个带常驻服务的用例都会保留自己的实际 Provider/Server 进程
及其 SDK Context、线程和连接，并在 case 的
`.runtime/processes` 登记 PID、创建时间和命令，等待 cleanup 停止。
其中同进程启动的 Provider/Server 由保留的 `scenarios.py` 进程承载，MCP Agent
使用独立 `--serve-only` 进程，标准 A2A 使用独立多协议 Provider 进程。
AgentScope Skill loader、Runtime 和外部 MCP 解析等没有自建服务进程的用例也
接受 `--retain`，但没有本地服务进程可保留。三个 LangGraph Skill 用例和
LangGraph 动态 Skill 用例会自建并注册独立 A2A Provider。

- A2A：同进程启动 HTTP Provider、Consumer 和独立 SDK Probe；流式 Provider、
  Console Consumer 和 Dynamic Skill 用例各自重新启动一套组件。
- A2A 自动搜索：同进程启动两个下游 Provider，协调者用固定输出模型执行
  搜索、选择与委派，Probe 通过 AgentDiscoveryAPI 等待目录可见。
- LangGraph A2A 自动搜索：同进程启动 AgentScope 与 LangGraph Provider，
  LangGraph 协调者使用确定性模型验证静态调用、动态选人和跨框架回包。
- LangGraph A2A 基础调用：同进程启动 LangGraph A2A Provider、Consumer 图和
  Probe，验证已知服务解析、调用和心跳反注册。
- LangGraph RemoteGraph：同进程启动最小 LangGraph Server 兼容端点和消费者，
  验证原生 `RemoteGraph` 的 Polaris 发现与调用。
- MCP：解析用例只启动客户端逻辑；Agent 用例在同进程启动 MCP HTTP Server
  和调用它的 Agent。
- Skill / Runtime：运行 loader、Toolkit 或本地 Agent，不启动业务监听器。
- Agent Service：同进程启动 FastAPI/Uvicorn、HTTP 验证客户端和退出探针。
- 调用监控：运行器启动确定性 `examples.agentscope.monitoring.provider` 和对应
  框架的 Caller 子进程（`examples.agentscope.monitoring.caller` 或
  `examples.langgraph.monitoring.caller`），Provider 同时监听 A2A 与 MCP，
  LangGraph 场景额外注册原生 Runs；Push 模式额外启动
  `integration.monitoring.relay` 回环中继，Pull 模式不启动中继。

离线 Polaris/Skill RPC 由进程内 `RegistryStub` 替代，没有注册中心子进程。
真实 Polaris、Skill 服务、Pushgateway，以及前置 MCP/挂载 Skill 服务须由外部
环境提供，脚本不会拉起它们。所有 E2E 用例默认在结束时关闭自建进程。真实 E2E
传 `--retain` 后保留自建服务进程直到 cleanup。监控运行器传 `--retain` 时保留
Provider 和 Pull Caller 进程，同时保留远端服务和 MCP Service Contract，由
`integration/monitoring/cleanup.sh` 统一停止进程并清理资源；`--keep-remote`
只保留远端服务，本地进程仍在验证退出时停止。

## 注册服务与实例

真实验证默认命名空间为 `polaris-python-ai-integration`。新建服务的时间戳为
`YYYYMMDDhhmmssffffff`，共 20 位；默认 25 个 E2E case 运行时共有 21 个新建
服务注册：

- 标准 A2A：`agentscope-a2a-<时间戳>`，1 个实例。
- Streaming Provider / Console Consumer：各建一个
  `agentscope-a2a-streaming-<时间戳>` 服务，各 1 个实例。
- 状态恢复：`agentscope-a2a-state-resume-<时间戳>`，1 个实例。
- A2A Skill：`agentscope-a2a-skill-<时间戳>`，1 个实例。
- A2A Dynamic Skill：`agentscope-a2a-dynamic-skill-<时间戳>`，1 个实例。
- MCP Agent：`agentscope-mcp-agent-<时间戳>`，1 个实例。
- Agent Service：`agentscope-agent-service-<时间戳>`，1 个实例。
- A2A 自动搜索：`billing-refunds-auto-<时间戳>`、`order-status-auto-<时间戳>`，
  各 1 个实例。
- LangGraph A2A 自动搜索：`billing-refunds-lg-<随机后缀>`、
  `order-status-lg-<随机后缀>`，各 1 个实例。
- LangGraph A2A 基础调用：`langgraph-a2a-<随机后缀>`，1 个实例。
- LangGraph RemoteGraph：`langgraph-remote-<随机后缀>`，1 个实例。
- LangGraph Skill：`langgraph-skill-published-<时间戳>`、
  `langgraph-skill-mounted-<时间戳>`、`langgraph-skill-console-<时间戳>`，
  各 1 个实例；三个用例各自创建独立的 AI_AGENT 服务。
- LangGraph A2A Dynamic Skill：`langgraph-a2a-dynamic-skill-<时间戳>`，1 个实例。
- 共享 Skill：`polaris-ai-e2e-skill-<fixture_id>@1.0.0`，运行前由
  `fixtures.py` 创建并发布，供 LangGraph Skill/动态挂载/AgentCard 和
  AgentScope 相关用例复用；`--retain` 时保留到 cleanup。
- LangGraph MCP Agent 自建一个 echo Server；增强 AgentCard 用例另建
  `langgraph-a2a-agentcard-<时间戳>` A2A Provider 服务和
  `langgraph-a2a-agentcard-mcp-<时间戳>` MCP 服务。每个服务注册 1 个实例。

A2A 实例使用本机连接 Polaris 的源 IP、空 protocol 和独立注册端口。基础用例默认
端口 `1`，增强卡片用例使用 `18101`。实例上报业务版本和心跳 TTL，三个 metadata 键为 `ai-agent-name`、`ai-agent-card`、
`ai-a2a-version`。一个 AgentCard 对应一个实例，多 interface 不增加实例；
消费者使用卡片 URL 中的 HTTP 动态端口发起业务请求。
MCP Agent 使用同一源 IP 与实际动态监听端口，protocol 为
`mcp-streamable-http`、version `1.0.0`、TTL `1`。Agent Service 也使用连接
Polaris 的本机源 IP 与实际动态监听端口，protocol `http`、version `1.0.0`、
TTL `1`，不采用 A2A 的注册端口；离线 Stub 才使用 `127.0.0.1`。

MCP 解析 case 只读 `POLARIS_MCP_SERVICE` 的已有实例；AgentScope 挂载 Skill
用例只读 `POLARIS_AGENT_SERVICE` 的服务扩展元数据。LangGraph 三个 Skill 用例
各自创建独立的 AI_AGENT 服务：`published` 加载共享 Skill，`mounted` 把共享
Skill 写入本服务挂载，`console_agent` 复用同一服务处理多次 A2A 请求。
LangGraph 动态挂载、AgentScope 动态挂载和增强 AgentCard 用例挂载同一个共享
Skill fixture。其余 Skill/Runtime case 只读取已有资源，不注册服务或发布 Skill。
离线对应资源仅存在于每个 case 的独立 Stub，不会在真实 Polaris 创建；具体固定
服务名见各 case 文档。
自建实例结束时反注册，远端服务对象可能保留并记录在各 case `.runtime/resources`；
共享 fixture 在非 retain 运行结束时按 `fixtures.json` 自动删除，`--retain` 时
保留，由 `cleanup.sh --delete-services` 按归属清理。外部服务、实例和 Skill 不删除。

监控运行器通过 Console HTTP API 为每次运行创建带归属 metadata 的 A2A Agent
和 MCP 服务。LangGraph 另建一个原生 Runs 的 `AI_AGENT` 服务，服务 metadata 包含
`ai-agent-protocols=langgraph`。Runs 实例包含 `ai-agent-name`、实际监听端口及
`langgraph.*`，A2A 实例包含自己的 AgentCard。实例和 MCP Service Contract
随各自用例完成后按归属记录清理。

## 访问与验证链路

- A2A：Provider 注册并心跳 → Probe/Consumer 从 Polaris 发现实例及 AgentCard
  → Consumer 根据卡片 URL 调用本机 JSON-RPC/SSE → 校验 Echo、流式 Tool
  结果或 Skill 回复 → 取消 Provider 并确认实例消失。多 interface 的 REST
  URL 在普通 case 只检查 metadata；retain 模式实际调用 JSONRPC 1.0、
  JSONRPC 0.3 和 HTTP+JSON 1.0，并保留 Provider 直到 cleanup。
- 状态恢复：两次创建客户端并读写 `work/a2a-state.json`，确认同一个
  `context_id` 延续；当前是同进程两次初始化，不是跨进程重启验证。
- MCP 解析：发现已有实例 → 拼接 `/mcp` URL → 读取契约的禁用 Tool 列表；
  不连接 MCP HTTP。MCP Agent：注册自建 Server → 发现 → MCP 初始化及
  `tools/list` → Agent 实际 `tools/call echo_text` → 校验回复后反注册。
- Skill：查询已发布列表或读取服务挂载元数据 → Skill RPC 下载 ZIP →
  loader/Toolkit 读取说明、缓存并清理临时资源。Dynamic Skill 额外验证：
  Provider 启动后对自建服务写入挂载，同一实例的 `/skill-list` 和
  `/skill <name>` 无需重启即可生效。AgentScope 与 LangGraph 各有一个动态挂载
  示例和用例；LangGraph 三个 Skill 用例都创建并发现独立 A2A Agent 服务。
- Runtime：共享 loader/Toolkit 给本地 Agent，验证适配器装配或 Skill 回复；
  不产生新的 A2A/MCP 业务调用。
- Agent Service：读 ready 文件取得 URL → `GET /health`、两次 `POST /chat`
  → 校验 Skill/Echo 回复及两个 session → 停服后用 Polaris Probe 检查反注册。
- 调用监控 Pull：Provider 注册 A2A/MCP 与 Service Contract → Caller 在同一
  SDK Context 执行固定调用并开放本地 `GET /metrics` → 运行器按
  `X-Polaris-Metrics-Window-ID` 收集并合并新窗口 → 断言 7 项指标、序列和耗时。
- 调用监控 Push：Provider 注册与调用同上 → Caller 把 v2 批次发送到本机回环
  中继 → 中继校验批次并转发真实 Pushgateway，要求 HTTP 200/202 及匹配的批次
  回执 → 运行器合并已接受批次并断言 7 项指标、序列和耗时。

事件上报是各 SDK Context 到外部 Pushgateway 的独立支路，不是 Consumer
访问 Provider 的业务链路。各子用例的断言和资源明细见相应 `test.md`。

## 清理

```bash
./integration/cleanup.sh --dry-run
./integration/cleanup.sh --force --keep-logs
./integration/cleanup.sh --force
```

清理仅操作 integration/cases 下有 PID、进程创建时间和命令身份记录的进程以及
.logs/.runtime，
防止 PID 重用误杀。--keep-logs 只停止进程并保留产物；--dry-run 只预览。
retained 进程必须先通过 dry-run 确认记录可见，再由 `--force` 停止并触发反注册；
停止后对应 `.runtime/processes` 记录会删除。
只有显式 --delete-services 才请求 Polaris 删除本次真实验证持久化记录的注册中心、
管理端点、namespace/service、服务创建 ID 和实例；删除前会重新核对全部身份，
任一不匹配或发现未记录实例即跳过。普通本地 cleanup 只删除 `.logs` 和
`.runtime/processes`，保留 `.runtime/resources` 供后续远端清理。管理端点可用
POLARIS_CONSOLE_ADDRESS 覆盖，默认同主机 8090。不会按名称前缀删除服务，也不会
删除 polaris-python 的 E2E 服务、预先挂载的服务、发布的共享 fixture Skill、
源码、YAML 或外部缓存目录。

监控验证默认在退出时停止 Provider、Caller 和 Push 中继（Push 模式），
反注册实例并删除本次创建且归属匹配的服务和 MCP Service Contract。
使用 `--retain` 时保留 Provider 和 Pull Caller 进程及远端服务，运行目录写入
`retained-processes.json`，之后先预览再精确清理：

```bash
# 本地监控
./integration/monitoring/cleanup.sh --dry-run \
  --run-dir integration/monitoring/.logs/<run-id>-<mode>
./integration/monitoring/cleanup.sh \
  --run-dir integration/monitoring/.logs/<run-id>-<mode>

# 云端监控（在解压后的部署包根目录执行；仓库内使用 integration/cloud 下的同名脚本）
./cleanup-monitoring.sh --dry-run --run-dir cloud-runs/<run-id>
./cleanup-monitoring.sh --run-dir cloud-runs/<run-id>
./cleanup-monitoring.sh --dry-run --run-dir cloud-runs/<run-id>/monitoring-agentscope
./cleanup-monitoring.sh --run-dir cloud-runs/<run-id>/monitoring-agentscope
./cleanup-monitoring.sh --dry-run --run-dir cloud-runs/<run-id>/monitoring-langgraph
./cleanup-monitoring.sh --run-dir cloud-runs/<run-id>/monitoring-langgraph
```

云端部署包的 `./cleanup.sh --delete-services` 会先处理普通 E2E 记录的远端
服务，再按 `cloud-runs/*/fixtures.json` 清理 `--retain` 保留的共享 fixture
（共享 Skill、挂载 Agent、MCP 服务及契约），再调用
`cleanup-monitoring.sh`，按运行归属清理监控 Agent、MCP、
LangGraph Remote 服务和 MCP Service Contract，并停止 `retained-processes.json`
中身份匹配的 Provider/Caller 进程。`--dry-run --delete-services` 会同时预览
三类资源。不带 `--delete-services` 时不会删除任何远端服务、共享 fixture 或
监控资源。
仓库内直接执行的 `./integration/cleanup.sh` 仍只处理普通 E2E。普通 E2E 的实例
在用例结束或 retained 进程被 cleanup 停止时反注册，但远端服务对象可能保留，
需显式使用 `./cleanup.sh --dry-run --delete-services` 预览后清理。
