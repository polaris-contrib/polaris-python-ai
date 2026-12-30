# LangGraph 示例

[English](README.md)

本目录包含 LangGraph 接入 Polaris 的可运行示例。所有示例使用确定性模型或直接
读取 A2A/MCP/Skill 资源，不需要模型 API Key。每个子目录都有独立的 README 和
Makefile，集成验证、日志和清理脚本统一放在
[`../../integration`](../../integration/README-zh.md)。

## 安装依赖

在仓库根目录执行：

```bash
uv sync --all-extras
```

也可以只安装需要的 extras，例如 A2A 基础示例使用
`uv sync --locked --extra langgraph --extra a2a --group dev`。示例统一通过
`uv run --no-sync python -m ...` 启动。

## 示例目录

| 目录 | 作用 | 主要入口 | 对应验证 |
| --- | --- | --- | --- |
| [`a2a/`](a2a/README-zh.md) | 已知服务名的 A2A Provider/Consumer | `examples.langgraph.a2a.provider.main`、`examples.langgraph.a2a.consumer.main` | `langgraph/a2a` |
| [`a2a-auto-discovery/`](a2a-auto-discovery/README-zh.md) | 通过 AI Agent 目录搜索、选择并委派 A2A 服务 | `...a2a-auto-discovery.coordinator.main`、`...a2a-auto-discovery.provider.main` | `langgraph/a2a-auto-discovery` |
| [`remote_graph/`](remote_graph/README-zh.md) | 注册兼容端点并通过原生 `RemoteGraph` 调用 | `...remote_graph.provider.main`、`...remote_graph.consumer.main` | `langgraph/remote_graph` |
| [`mcp/`](mcp/README-zh.md) | 发现 MCP 实例并读取 Service Contract | `examples.langgraph.mcp.main` | `langgraph/mcp` |
| [`mcp/agent/`](mcp/agent/README-zh.md) | 启动 MCP echo Server，由原生图调用 Tool | `examples.langgraph.mcp.agent.main` | `langgraph/mcp/agent` |
| [`skill/published/`](skill/published/README-zh.md) | 在原生图中加载已发布 Skill | `examples.langgraph.skill.published.main` | `langgraph/skill/published` |
| [`skill/mounted/`](skill/mounted/README-zh.md) | 从 Agent 服务快照加载挂载 Skill | `examples.langgraph.skill.mounted.main` | `langgraph/skill/mounted` |
| [`skill/console_agent/`](skill/console_agent/README-zh.md) | 同一张图连续处理多次 Skill 请求 | `examples.langgraph.skill.console_agent.main` | `langgraph/skill/console_agent` |
| [`skill/dynamic_agent/`](skill/dynamic_agent/README-zh.md) | 以 mounted 模式运行 A2A Agent，服务挂载变化热生效 | `examples.langgraph.skill.dynamic_agent.main` | `langgraph/a2a/dynamic_skill` |
| [`monitoring/`](monitoring/caller.py) | LangGraph/RemoteGraph/A2A/MCP 调用监控 Caller | `integration/monitoring/run-local.sh --framework langgraph` | `langgraph/monitoring` |

## A2A 基础调用

[`a2a/`](a2a/README-zh.md) 展示已知服务名的最小链路，`provider` 把原生
`StateGraph` 放入 A2A `AgentExecutor`，`consumer` 在 LangGraph 图节点中按服务名
解析 AgentCard 并发送一次请求。

```bash
export POLARIS_SERVER_ADDRESS='<host>:8091'

uv run --no-sync python -m examples.langgraph.a2a.provider.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-graph-agent --port 8082
```

另一个终端：

```bash
uv run --no-sync python -m examples.langgraph.a2a.consumer.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-graph-agent \
  --message 'Hello LangGraph'
```

预期回复为 `echo-graph-agent: Hello LangGraph`。
[Provider](a2a/provider/README-zh.md) 支持 `--multi-protocol`、`--skill-source
published|mounted`、`--skill-name`、`--skill-version`、`--skill-service`、
`--skill-refresh-interval` 和 `--mcp-service`，可以把 Skill 和 MCP 工具接到同一张
图上。[Consumer](a2a/consumer/README-zh.md) 支持用 `--protocol-binding` 固定
JSONRPC 或 HTTP+JSON。

## A2A 自动搜索

[`a2a-auto-discovery/`](a2a-auto-discovery/README-zh.md) 的协调图通过 Polaris
AI Agent 目录搜索候选，再按 `candidate_id` 委派到 AgentScope 或 LangGraph
Provider。目标环境需要支持 `AI_AGENT` 目录查询和一次性实例查询。

```bash
export POLARIS_NAMESPACE='<namespace>'

# 终端 1：AgentScope 或 LangGraph Provider 之一
uv run --no-sync python -m examples.langgraph.a2a-auto-discovery.provider.main \
  --namespace "$POLARIS_NAMESPACE" --service order-status --port 8081

# 终端 2：协调者
uv run --no-sync python -m examples.langgraph.a2a-auto-discovery.coordinator.main \
  --namespace "$POLARIS_NAMESPACE" --enable-auto-discovery \
  --message 'help with billing refunds and order status'
```

完整 Provider、静态优先、关闭搜索和回退配置见子目录 README。应用接入配置
`PolarisLangGraphConfig.a2a_auto_discovery`，或设置
`POLARIS_AI_LANGGRAPH_A2A_AUTO_DISCOVERY_ENABLED=true`。

## RemoteGraph

[`remote_graph/`](remote_graph/README-zh.md) 注册一个最小 LangGraph Server 兼容
端点，经 Polaris 普通实例发现解析后由原生 `RemoteGraph` 调用。Provider 注册
`ai-agent-name` 和 `langgraph.graph-id` / `langgraph.path` /
`langgraph.protocol` metadata，Consumer 不查询 AI Agent 目录。

```bash
uv run --no-sync python -m examples.langgraph.remote_graph.provider.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-langgraph \
  --graph-id echo-graph --port 8123

uv run --no-sync python -m examples.langgraph.remote_graph.consumer.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-langgraph \
  --graph-id echo-graph --message 'Hello RemoteGraph'
```

预期回复为 `echo-langgraph: Hello RemoteGraph`。

## MCP

[`mcp/`](mcp/README-zh.md) 通过 `examples.langgraph.mcp.main` 从 Polaris 发现
MCP 实例、解析 `/mcp` endpoint 并读取 Service Contract。`--discovery-only` 只
检查实例和契约，不访问 MCP HTTP endpoint。

```bash
uv run --no-sync python -m examples.langgraph.mcp.main \
  --address "$POLARIS_SERVER_ADDRESS" --service inventory-mcp
```

[`mcp/agent/`](mcp/agent/README-zh.md) 启动并注册 MCP echo Server，通过原生
`ToolNode` 调用发现的 Tool，支持 `--transport streamable-http|sse|stdio`。
`--serve-only` 保持 HTTP Server 运行，供其他示例或 `--retain` cleanup 流程复用。

```bash
uv run --no-sync python -m examples.langgraph.mcp.agent.main \
  --address "$POLARIS_SERVER_ADDRESS" --service echo-mcp \
  --transport streamable-http --message hello
```

## Skill

[`skill/`](skill/README-zh.md) 包含四种 Skill 使用方式。示例本身是本地确定性
LangGraph 图或 A2A Provider，单独运行时需要 Polaris 中已有对应 Skill 或挂载
记录；集成验证由 `run-e2e.sh` 在用例前准备共享 Skill fixture。

- [已发布 Skill](skill/published/README-zh.md)：加载指定已发布名称和版本，
  通过 `read_skill` 工具读取正文。

  ```bash
  uv run --no-sync python -m examples.langgraph.skill.published.main \
    --address "$POLARIS_SERVER_ADDRESS" \
    --skill-name weather --message /skill-list --message '/skill weather'
  ```

- [挂载 Skill](skill/mounted/README-zh.md)：从指定服务的
  `EXTENDED_METADATA_SKILL` 读取挂载名称和版本，按挂载版本下载。

  ```bash
  uv run --no-sync python -m examples.langgraph.skill.mounted.main \
    --address "$POLARIS_SERVER_ADDRESS" \
    --skill-service weather-agent --message /skill-list
  ```

- [控制台多请求](skill/console_agent/README-zh.md)：同一 Loader 和编译图复用，
  每条 `--message` 使用自己的当轮 Skill 快照，图使用 `checkpointer=False`。

  ```bash
  uv run --no-sync python -m examples.langgraph.skill.console_agent.main \
    --address "$POLARIS_SERVER_ADDRESS" --skill-name weather \
    --message /skill-list --message '/skill weather'
  ```

- [动态挂载 Agent](skill/dynamic_agent/README-zh.md)：以 mounted 模式启动
  LangGraph A2A Provider，默认每 `500ms` 刷新服务挂载。启动时 `/skill-list`
  返回 `No skills`，通过 Console 或管理 API 给该服务挂载 Skill 后，同一实例
  无需重启即可响应 `/skill-list` 和 `/skill <name>`。

  ```bash
  uv run --no-sync python -m examples.langgraph.skill.dynamic_agent.main \
    --address "$POLARIS_SERVER_ADDRESS" \
    --namespace "$POLARIS_NAMESPACE" \
    --service langgraph-dynamic-skill-agent
  ```

## 调用监控

[`monitoring/`](monitoring/caller.py) 与 AgentScope 监控 Provider 配合，验证
LangGraph 原生 Runs、静态非流式/流式 A2A 和 MCP Tool 的 v2 调用指标。本地默认
Pull：

```bash
./integration/monitoring/run-local.sh --framework langgraph
./integration/monitoring/run-local.sh --framework langgraph --retain
./integration/monitoring/cleanup.sh --dry-run
./integration/monitoring/cleanup.sh
```

加 `--retain` 会保留 Provider 和 Pull Caller 进程及远端资源，直到
`integration/monitoring/cleanup.sh` 清理。云端统一入口
`./run-e2e.sh --only langgraph/monitoring` 默认使用 Push 模式。

## 集成验证与共享 fixture

```bash
# 离线验证全部 LangGraph 用例
./integration/verify.sh --only langgraph

# 真实 Polaris 验证
./integration/verify_e2e.sh --only langgraph

# 保留单个用例的进程；也支持分组、逗号分隔的多个用例和 --all
./integration/verify_e2e.sh --only langgraph/a2a/provider --retain
./integration/verify_e2e.sh --only langgraph --retain
```

`--only langgraph` 包含 10 个 E2E 用例：A2A、自动搜索、RemoteGraph、MCP 发现、
MCP Agent、三个 Skill 用例、动态挂载 Skill 和增强 AgentCard。真实云端入口
`run-e2e.sh` 会在用例前调用 `integration/cloud/fixtures.py prepare`，只创建
一套共享的已发布 Skill、挂载 Agent 和 MCP fixture，供 LangGraph 与 AgentScope
相关用例复用。

LangGraph Skill 三个用例、动态挂载用例和增强 AgentCard 用例会各自创建独立的
`AI_AGENT` 服务，服务名分别形如：

- `langgraph-skill-published-<时间戳>`
- `langgraph-skill-mounted-<时间戳>`
- `langgraph-skill-console-<时间戳>`
- `langgraph-a2a-dynamic-skill-<时间戳>`
- `langgraph-a2a-agentcard-<时间戳>`
- `langgraph-a2a-agentcard-mcp-<时间戳>`

每个 A2A 实例携带 `ai-agent-name`、`ai-agent-card`、`ai-a2a-version` metadata，
注册端口默认为 `1`，业务端口以 AgentCard 的 interface URL 为准。

普通运行结束后 `run-e2e.sh` 按 `fixtures.json` 清理共享 fixture。使用
`--retain` 时，保留进程、服务、共享 Skill 和 fixture，`manifest.json` 记录
`fixtures.retained=true`。停止并清理全部保留资源：

```bash
./cleanup.sh --dry-run
./cleanup.sh --force --delete-services
```

`--delete-services` 会校验归属后清理 E2E 服务、`fixtures.json` 中的共享 fixture
以及监控资源。外部通过 `POLARIS_SKILL_NAME`、`POLARIS_AGENT_SERVICE`、
`POLARIS_MCP_SERVICE` 提供的资源会被复用且不会被删除。需要保留进程继续使用
外部资源时，传入这些环境变量并加 `--no-prepare-fixtures`。

## 通用参数与产物

所有示例接受 `--config`、`--address`、`--skill-address`、`--namespace` 和
`--timeout`。未提供地址时通过环境变量或 `polaris.yaml` 读取。A2A 服务额外支持
`--host`、`--port`、`--registration-port`、`--ttl` 和 `--service-token`；
`--host` 未指定时使用连接 Polaris 选出的本机源 IP。`--multi-protocol` 在同一
监听端口暴露 JSONRPC 1.0、JSONRPC 0.3 兼容和 HTTP+JSON 1.0。

各示例目录提供 `build`、`run`、`package` 和 `clean` Make 目标。运行日志、
`console.log`、`verification.log`、`result.json` 和 SDK 分类日志按用例保存在
`integration/cases/<case>/.logs/` 下；具体断言和资源记录见
[`../../integration/cases/langgraph/test.md`](../../integration/cases/langgraph/test.md)。
