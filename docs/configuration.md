# polaris-python-ai 功能与完整配置指引

本文面向应用开发者，说明 `polaris-python-ai` 当前支持的功能、配置层级、全部应用侧参数、
环境变量和日志行为。

## 1. 配置分层

项目有三层独立配置：

| 层级 | 配置入口 | 负责内容 |
| --- | --- | --- |
| Core SDK | `polaris.yaml` / `Configuration` / `log_options` | 注册中心连接、TLS、超时、缓存、Core SDK 分类日志 |
| AI 应用 | `PolarisAgentConfig` / `PolarisAgentRuntime` | Skill、A2A、MCP 和 AgentScope 装配 |
| AI 日志 | `PolarisAILogOptions` / `ai_log_options` | AI 扩展自己的分类日志文件 |

这些配置不会互相合并：

- AgentScope、Skill、A2A、MCP 参数不写入 `polaris.yaml`。
- AI 日志不读取 Core SDK 的 `POLARIS_LOG_LEVEL`、`POLARIS_LOG_PATH`。
- Core SDK 的 `log_options` 和 AI 扩展的 `ai_log_options` 是两个参数。
- 通过 `sdk_context` 传入已有 Context 时，该 Context 被视为借用对象，不会被 Runtime 修改或销毁。

## 2. 快速开始

```python
from polaris_ai.agentscope import PolarisAgentConfig, PolarisAgentRuntime

config = PolarisAgentConfig(
    namespace="default",
    addresses=("127.0.0.1:8091",),
    connector_token="",
    service_token="",
)

async with PolarisAgentRuntime(config) as runtime:
    loader = runtime.skill_loader
    resolver = runtime.resolver
    registrar = runtime.registrar
    mcp_resolver = runtime.mcp_resolver
```

默认行为：

- 已发布 Skill 加载启用。
- A2A 注册和发现启用。
- MCP 解析禁用。
- AI 文件日志禁用，继续使用应用 Python logging 配置。

## 3. Core SDK 配置

Core SDK 继续使用 `polaris-python` 的 `polaris.yaml`、`Configuration` 和
`LogOptions`。AI 扩展不复制这些配置模型。

最小 `polaris.yaml`：

```yaml
global:
  serverConnector:
    addresses:
      - ${POLARIS_SERVER_ADDRESS:127.0.0.1:8091}
    token: ${POLARIS_TOKEN:}
  api:
    timeout: 5s
  statReporter:
    enable: false
```

使用已有 Context：

```python
from polaris.api.config import init_context_by_file
from polaris_ai.agentscope import PolarisAgentConfig, PolarisAgentRuntime

sdk_context = init_context_by_file("polaris.yaml")
runtime = PolarisAgentRuntime(
    PolarisAgentConfig(
        namespace="default",
        addresses=("ignored-when-context-is-borrowed:8091",),
    ),
    sdk_context=sdk_context,
)
```

借用 Context 时，Runtime 不读取或修改其连接、TLS、缓存和 Core SDK 日志配置。应用负责最终销毁
`sdk_context`。

Core SDK `LogOptions` 字段：

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `level` | 环境变量或 `info` | `debug/info/warn/error` |
| `file_path` | 无 | 显式基础文件名 |
| `log_dir` | `./polaris/log` | Core SDK 日志根目录 |
| `max_bytes` | 50MB | 单文件滚动大小 |
| `backup_count` | 5 | 编号备份数量 |
| `max_age_days` | 30 | 备份保留天数，0 关闭年龄清理 |

Core SDK 的 `file_path` 和 `log_dir` 互斥。详细 YAML、TLS、缓存和日志配置以
`polaris-python` 项目文档为准。

## 4. PolarisAgentRuntime 配置

```python
PolarisAgentRuntime(
    config: PolarisAgentConfig,
    *,
    sdk_context=None,
    log_options: LogOptions | None = None,
    ai_log_options: PolarisAILogOptions | None = None,
)
```

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `config` | 是 | AI 应用配置 |
| `sdk_context` | 否 | 借用已有 Core SDK Context |
| `log_options` | 否 | 自建 Core SDK Context 时使用的 Core 日志配置 |
| `ai_log_options` | 否 | 启用 AI 扩展分类文件日志 |

生命周期：

- Runtime 拥有自己创建的 Context，并负责关闭。
- Runtime 借用 `sdk_context` 时只关闭 Skill、A2A、MCP 和日志资源，不销毁 Context。
- Runtime 关闭后不能再创建 Agent 或使用已关闭适配器。
- 在运行中的事件循环里调用 `close()` 会启动一个统一关闭任务；随后 `await async_close()` 会等待
  MCP 连接池和 watch 清理完成，再销毁 Runtime 自有的 Context。

## 5. 应用总配置

`PolarisAgentConfig` 位于 `polaris_ai.agentscope.config`。

| 字段 | 默认值 | 环境变量 | 说明 |
| --- | --- | --- | --- |
| `enabled` | `True` | `POLARIS_AI_ENABLED` | 关闭后 Runtime 拒绝启动 |
| `namespace` | `default` | `POLARIS_AI_NAMESPACE` | 注册发现和 Skill 命名空间 |
| `addresses` | `("127.0.0.1:8091",)` | `POLARIS_AI_ADDRESS` / `POLARIS_AI_ADDRESSES` | 注册中心地址，逗号分隔 |
| `connector_token` | 空 | `POLARIS_AI_CONNECTOR_TOKEN` | SDK 接入鉴权 token |
| `service_token` | 空 | `POLARIS_AI_SERVICE_TOKEN` | 注册、心跳和反注册服务 token |
| `skill` | 默认对象 | - | Skill 子配置 |
| `a2a` | 默认对象 | - | A2A 子配置 |
| `mcp` | 默认对象 | - | MCP 子配置 |

`from_env()` 的旧变量回退：

| 新变量 | 回退变量 |
| --- | --- |
| `POLARIS_AI_ADDRESS` / `POLARIS_AI_ADDRESSES` | `POLARIS_SERVER_ADDRESS` / `POLARIS_SERVER_ADDRESSES` |
| `POLARIS_AI_CONNECTOR_TOKEN` | `POLARIS_TOKEN` |
| `POLARIS_AI_SERVICE_TOKEN` | `POLARIS_SERVICE_TOKEN` |
| `POLARIS_AI_SKILL_ADDRESS` | `POLARIS_SKILL_SERVER_ADDRESS` |

`POLARIS_AI_*` 优先于旧变量。直接构造 `PolarisAgentConfig` 不读取环境变量；只有调用
`PolarisAgentConfig.from_env()` 时才按上表解析。

```python
from polaris_ai.agentscope import PolarisAgentConfig
from polaris_ai.agentscope.config import (
    PolarisA2AConfig,
    PolarisA2ADiscoveryConfig,
    PolarisA2ARegistryConfig,
    PolarisMCPConfig,
    PolarisSkillConfig,
)

config = PolarisAgentConfig(
    namespace="production",
    addresses=("polaris-a:8091", "polaris-b:8091"),
    connector_token="connector-token",
    service_token="service-token",
    skill=PolarisSkillConfig(
        names=("weather",),
        version="",
        attach_to_agent=True,
    ),
    a2a=PolarisA2AConfig(
        registry=PolarisA2ARegistryConfig(ttl=5),
        discovery=PolarisA2ADiscoveryConfig(enabled=True),
    ),
    mcp=PolarisMCPConfig(
        enabled=True,
        scheme="https",
        timeout=10,
    ),
)
```

布尔环境变量支持：

```text
true false 1 0 yes no on off
```

## 6. Skill 配置

`PolarisSkillConfig` 位于 `PolarisAgentConfig.skill`。

| 字段 | 默认值 | 环境变量 | 说明 |
| --- | --- | --- | --- |
| `enabled` | `True` | `POLARIS_AI_SKILL_ENABLED` | 启用 Skill loader |
| `addresses` | 空 | `POLARIS_AI_SKILL_ADDRESS` | SkillAPI 地址；为空时由发现地址推导 8094 端口 |
| `names` | 空 | `POLARIS_AI_SKILL_NAMES` | 指定 Skill 名称，逗号分隔；非空时跳过列表 |
| `version` | 空 | `POLARIS_AI_SKILL_VERSION` | 固定版本；空表示服务端 active 版本 |
| `list_limit` | `50` | `POLARIS_AI_SKILL_LIST_LIMIT` | 分页大小，必须大于 0 |
| `max_skills` | `100` | `POLARIS_AI_SKILL_MAX_SKILLS` | 最大加载数量，必须大于 0 |
| `refresh_interval` | `30.0` | `POLARIS_AI_SKILL_LIST_REFRESH_INTERVAL_SECONDS` | 列表缓存秒数，0 表示不缓存 |
| `failure_threshold` | 空 | `POLARIS_AI_SKILL_FAILURE_THRESHOLD` | 一批加载可容忍的失败数；空表示跳过失败项，`0` 表示首个失败终止，`N` 表示最多容忍 `N` 个 |
| `cache_max_age` | `0.0` | `POLARIS_AI_SKILL_CACHE_MAX_AGE_SECONDS` | 已安装目录的最大年龄秒数，0 表示不按年龄刷新 |
| `mounted_enabled` | `False` | `POLARIS_AI_MOUNTED_SKILL_ENABLED` | 只读取服务挂载的 Skill |
| `mounted_service_name` | 空 | `POLARIS_AI_MOUNTED_SKILL_SERVICE` | 挂载服务名 |
| `attach_to_agent` | `True` | `POLARIS_AI_SKILL_ATTACH_TO_AGENT` | Runtime 创建 Agent 时挂载 Skill Toolkit 和刷新中间件 |

挂载服务名在 `from_env()` 中按以下顺序回退：

```text
POLARIS_AI_MOUNTED_SKILL_SERVICE
POLARIS_AI_A2A_CARD_NAME
POLARIS_AI_AGENT_NAME
from_env(agent_name=...)
```

`names` 与 `mounted_enabled` 不能同时使用。

Skill 行为：

- 已发布 Skill 按 namespace 分页读取。
- 挂载 Skill 读取服务 `extended_metadata`。
- 挂载名按第一个冒号解析为 `namespace:skillName`。
- 版本优先级：挂载版本、配置版本、服务端 active 版本。
- 固定版本按 `(name, version)` 缓存。
- 缓存命中时检查安装目录和 `SKILL.md`；目录缺失或内容损坏会重新下载并原子替换。
- `cache_max_age > 0` 时，超过年龄的缓存会刷新；刷新失败保留最近一次可用安装。
- 从 SDK 磁盘备份安装的 Skill 会在后续访问时尝试在线刷新，不受本地安装年龄限制。
- `SkillDownloadResponse.loaded_from_file=True` 表示内容来自 SDK 本地备份，会记录为离线归档安装。
- 空版本每次重新确认 active 版本，并按服务端返回实际版本物化缓存。
- ZIP 支持平铺或单一顶层目录，限制 64MiB、2048 项，拒绝路径越界、链接和重复条目。
- 一批加载默认跳过失败项并继续；配置 `failure_threshold` 后按阈值终止，全部失败时显式报错。
- Skill 写、删除和上传不支持。

## 7. A2A 配置

### 7.1 A2A 总开关

`PolarisA2AConfig` 位于 `PolarisAgentConfig.a2a`。

| 字段 | 默认值 | 环境变量 | 说明 |
| --- | --- | --- | --- |
| `enabled` | `True` | `POLARIS_AI_A2A_ENABLED` | A2A 注册和发现总开关 |
| `registry.enabled` | `True` | `POLARIS_AI_A2A_REGISTRY_ENABLED` | 创建 A2A registrar |
| `registry.ttl` | `5` | `POLARIS_AI_A2A_TTL` | 自动心跳 TTL，正整数秒 |
| `registry.registration_port` | `1` | `POLARIS_AI_A2A_REGISTRATION_PORT` | 实例注册身份端口，范围 1..65535 |
| `discovery.enabled` | `True` | `POLARIS_AI_A2A_DISCOVERY_ENABLED` | 创建 A2A resolver |
| `discovery.fallback_ttl` | `30.0` | `POLARIS_AI_A2A_FALLBACK_TTL_SECONDS` | 发现失败时允许复用最近成功卡片的秒数 |
| `discovery.max_callers` | `1024` | `POLARIS_AI_A2A_MAX_CALLERS` | caller 状态总量上限，超过后淘汰最久未使用项 |

`service_token` 用于注册、心跳和反注册。它和 connector token 独立，可以为空；服务端是否允许
空 token 由注册中心鉴权策略决定。

### 7.2 A2A 行为

- 一张实例级 AgentCard 注册为一个实例，卡片内 interface 必须属于同一 IP。
- 实例 metadata 严格写入 `ai-agent-name`、`ai-agent-card`、`ai-a2a-version`。
- `ai-a2a-version` 是 AgentCard schema 版本，取值为 `0.3` 或 `1.0`。
- 实例 `protocol` 为空；transport、path、scheme 和真实端口从 AgentCard 读取。
- 默认 `registration_port=1`，它不是 Agent 实际监听和调用端口。
- 同 service、同 IP、同注册端口重复注册时覆盖最新 AgentCard。
- 同 IP 并行版本必须使用不同 `registration_port`。
- 注册失败会回滚本次唯一实例。
- 反注册失败保留在 `registered`，可以再次关闭重试。
- Resolver 按 `(protocol binding, agent)` 隔离状态，每个 `caller_key` 有独立粘性实例；未传时使用 `default`。
- 支持的 binding 为 `JSONRPC`、`HTTP+JSON`；显式 binding 只选择匹配接口，未指定时按卡片顺序选择首个可调用接口。
- 实例校验三键齐全、`ai-agent-name == AgentCard.name == service`、接口 host 与实例 host 一致、业务版本一致、schema 版本合法。
- 首次选择按 instanceId 稳定排序，并用 caller key 的 FNV-1a 散列取模；同一 caller 优先沿用健康实例。
- 成功空发现、坏卡片、实例隔离/离线或 binding 不再支持时清除受影响状态；只有超时、网络和服务端错误可复用最近成功卡片。
- fallback 按同一实例卡片的最后在线观察时间计时；命中或读取 SDK 磁盘备份都不续期。只从磁盘读到的卡片不会再作为 AI 层 fallback，超过 `fallback_ttl` 后返回 `AgentCardNotFoundError`。
- `PolarisA2AAgent` 每次调用前刷新发现结果，比较实例、接口和卡片内容；相同则复用客户端，变化则重建并保持业务错误不切换。
- 网络失败且尚未收到 A2A 协议响应时，跳过失败实例并优先使用兼容副本；单实例服务允许最后重试该实例。重试保留本轮输入和已观察消息，不迁移远端会话或任务 ID。切换 tenant 时也不迁移远端会话。
- 调用上报使用本次实际尝试的注册实例身份；官方 `A2AClientTimeoutError` 按 timeout 指标上报。
- A2A 调用以 `SendMessage` / `SendStreamingMessage` 为 method 上报，并携带最后一次实际 Send POST 的 `http_status`、完成时间 `completed_at` 与纳秒耗时 `delay_ns`。
- `PolarisA2AAgent` 支持 `caller_key`、`protocol_binding` 和 `refresh_interval`（0 表示每次调用都刷新）。

## 8. MCP 配置

`PolarisMCPConfig` 位于 `PolarisAgentConfig.mcp`。

| 字段 | 默认值 | 环境变量 | 说明 |
| --- | --- | --- | --- |
| `enabled` | `False` | `POLARIS_AI_MCP_ENABLED` | 启用 MCP resolver |
| `protocol_version` | 空 | `POLARIS_AI_MCP_PROTOCOL_VERSION` | 允许的协议版本，可逗号分隔 |
| `scheme` | 空 | `POLARIS_AI_MCP_SCHEME` | `http/https`；空时使用实例 metadata |
| `timeout` | `30.0` | `POLARIS_AI_MCP_TIMEOUT` | MCP HTTP 超时秒数 |
| `idle_timeout` | `0.0` | `POLARIS_AI_MCP_IDLE_TIMEOUT_SECONDS` | Runtime 自动回收空闲连接的秒数，0 表示关闭 |
| `filter_contract` | `True` | `POLARIS_AI_MCP_FILTER_CONTRACT` | 按服务契约禁用 Tool |
| `headers` | 空 | `POLARIS_AI_MCP_HEADERS` | 逗号分隔的 `name=value` |
| `caller_service` | 空 | `POLARIS_AI_MCP_CALLER_SERVICE` | 调用指标中的 caller service |
| `labels` | 空 | `POLARIS_AI_MCP_LABELS` | 调用指标 labels |

MCP 行为：

- 只选择健康且未隔离的实例。
- 支持 `mcp-streamable-http` 和 `mcp-sse`。
- 从 metadata 读取协议版本、endpoint path 和 scheme。
- SSE 使用有状态连接，streamable HTTP 使用无状态配置。
- `async_create_toolkit_client()` 返回稳定的逻辑客户端，Toolkit 只绑定一次，底层连接可随副本切换。
- 候选副本完成初始化和 `tools/list` 后，比较 Tool 名称、描述、input/output Schema；键序变化不算差异，重复名称或不兼容定义会被拒绝。
- 切换后新调用走新副本，在途调用保留原连接直到结束；失败调用只上报本次结果，不自动重放有副作用的 Tool。
- ClientPool 通过 watch 感知实例变化；实例身份、endpoint、transport 或版本变化时更新底层连接。
- Toolkit 列举和执行 Tool 时独立刷新禁用名单，不依赖实例 watch，也不为契约变化重建连接。读取失败时保留最后一次成功的名单；此前取得的 Tool 也受新名单限制。
- `idle_timeout > 0` 时 Runtime 回收空闲物理连接和发现订阅，保留逻辑客户端和已发布 Tool；下次调用重新发现并校验。
- 多个 Toolkit 共享同一逻辑客户端时使用 `retain()`/`release()` 计数，最后一个引用释放后关闭其自有连接池。Runtime 关闭时会主动关闭它创建的池和 watch，即使仍有 Toolkit 引用。
- 本地 stdio 使用 `PolarisStdioMCPClient` 或 `runtime.create_stdio_client()`，只管理子进程启动、超时和关闭，不构造 Polaris 网络实例。
- MCP Tool 调用以 `tools/call`、`tool_name=<原 Tool 名>` 和 `instance_type="mcp"` 上报；`http_status` 取最后一次实际 `tools/call` POST 的状态，无效或超长 Tool 名分别归并为 `__invalid__` / `__overflow__`。

### 8.1 完整 MCP 契约

完整 Tools/Resources/Prompts 契约上报和查询依赖 Core SDK 的服务契约模型扩展。当前扩展继续使用最小契约和
`filter_contract`；在目标部署验证完整字段前，不要假设契约响应一定包含禁用状态。

## 9. AI 日志配置

不传 `ai_log_options` 时，不创建 Polaris AI 文件，模块日志交给应用 Python logging。

```python
from polaris_ai import PolarisAILogOptions

ai_options = PolarisAILogOptions(
    level="info",
    log_dir="./polaris/log/ai",
    max_bytes=50 * 1024 * 1024,
    backup_count=5,
    max_age_days=30,
    capture_agentscope=False,
    warning_throttle_seconds=30,
)
```

| 字段 | 默认值 | 环境变量 | 说明 |
| --- | --- | --- | --- |
| `level` | `info` | `POLARIS_AI_LOG_LEVEL` | `debug/info/warn/warning/error` |
| `log_dir` | `./polaris/log/ai` | `POLARIS_AI_LOG_PATH` | 分类日志根目录 |
| `file_path` | 空 | `POLARIS_AI_LOG_PATH` | 显式基础文件名，与 `log_dir` 互斥 |
| `max_bytes` | 50MB | 无 | 单文件滚动大小 |
| `backup_count` | 5 | 无 | 编号备份数 |
| `max_age_days` | 30 | 无 | 备份保留天数，0 关闭 |
| `capture_agentscope` | `False` | `POLARIS_AI_LOG_CAPTURE_AGENTSCOPE` | 桥接 AgentScope `"as"` logger |
| `warning_throttle_seconds` | 30 | 无 | warning 聚合周期，0 关闭 |

优先级：

```text
PolarisAILogOptions 显式值 > POLARIS_AI_LOG_* > 默认值
```

`log_dir` 和 `file_path` 互斥：

- `log_dir` 模式会在文件名中追加稳定 `clientId`。
- `file_path` 模式不追加 `clientId`，适合由部署系统提供唯一文件路径的场景。
- `POLARIS_AI_LOG_PATH` 指向已有目录、无扩展名路径或以 `/`、`\` 结尾时按 `log_dir` 处理；
  有扩展名时按 `file_path` 处理。

分类：

- `base`：Runtime 生命周期和配置摘要。
- `agentscope`：Agent、Toolkit、中间件和 Skill 快照。
- `skill`：列表、缓存、下载、版本和解压。
- `a2a`：注册、反注册、发现、卡片和重试。
- `mcp`：候选、契约、连接池和关闭。
- `metrics`：A2A/MCP 调用结果上报失败。

默认目录：

```text
./polaris/log/ai/
  base/polaris-ai-base-<clientId>.log
  agentscope/polaris-ai-agentscope-<clientId>.log
  skill/polaris-ai-skill-<clientId>.log
  a2a/polaris-ai-a2a-<clientId>.log
  mcp/polaris-ai-mcp-<clientId>.log
  metrics/polaris-ai-metrics-<clientId>.log
```

每个分类按首次使用创建，默认最多保留一个活动文件、5 个编号备份，并清理 30 天以前备份。

日志级别策略：

- `INFO`：生命周期和状态集合变化。
- `DEBUG`：分页、缓存命中、候选过滤、地址选择和重试细节。
- `WARNING`：可恢复错误，按 key 和 `warning_throttle_seconds` 聚合。
- `ERROR`：初始化失败或无法恢复错误。

Warning 聚合期结束后的下一条日志会附带：

```text
[suppressed N similar warnings]
```

AgentScope `"as"` logger 是进程级全局对象。同一进程同一时刻只允许一个活动 Runtime 启用
`capture_agentscope`，且不会调用 `agentscope.setup_logger()`。

## 10. AI 指标

`polaris_ai.metrics.get_ai_metrics()` 提供进程内计数器，Runtime、A2A、MCP 和 Skill 自动上报：

| 计数器 | 标签 | 说明 |
| --- | --- | --- |
| `a2a_discovery_total` | `namespace`、`service`、`binding`、`reason` | A2A 发现成功或失败 |
| `a2a_invalid_instance_total` | `namespace`、`service`、`reason` | 坏卡片、host/version 不符等被跳过的实例 |
| `a2a_fallback_total` | `namespace`、`service`、`binding` | 使用最近成功卡片 |
| `a2a_fallback_expired_total` | `namespace`、`service`、`binding` | fallback 超过 TTL |
| `a2a_instance_switch_total` | `namespace`、`service`、`binding` | 粘性实例切换 |
| `a2a_retry_total` | `service`、`binding` | 网络失败后的客户端重建 |
| `mcp_replica_switch_total` | `service` | MCP 副本切换 |
| `mcp_replica_rejected_total` | `service`、`reason` | 不兼容或初始化失败的副本 |
| `mcp_replica_connect_failure_total` | `service`、`reason` | 连接失败并被跳过的副本，下一次服务变更会重试 |
| `skill_load_failure_total` | `namespace`、`skill`、`reason` | Skill 加载失败 |

标签不包含 `caller_key`、完整 URL 或 AgentCard 内容。`PolarisAIMetrics.snapshot()` 返回当前计数副本。

## 11. 环境变量总表

### 连接

| 变量 | 说明 |
| --- | --- |
| `POLARIS_AI_ADDRESS` | 注册中心地址，优先于 `POLARIS_AI_ADDRESSES` |
| `POLARIS_AI_ADDRESSES` | 注册中心地址列表 |
| `POLARIS_AI_NAMESPACE` | 命名空间 |
| `POLARIS_AI_CONNECTOR_TOKEN` | connector token |
| `POLARIS_AI_SERVICE_TOKEN` | service token |
| `POLARIS_SERVER_ADDRESS` / `POLARIS_SERVER_ADDRESSES` | 地址回退 |
| `POLARIS_TOKEN` | connector token 回退 |
| `POLARIS_SERVICE_TOKEN` | service token 回退 |

### Skill

| 变量 | 说明 |
| --- | --- |
| `POLARIS_AI_SKILL_ENABLED` | Skill 总开关 |
| `POLARIS_AI_SKILL_ADDRESS` | SkillAPI 地址 |
| `POLARIS_AI_SKILL_NAMES` | 指定名称列表 |
| `POLARIS_AI_SKILL_VERSION` | 固定版本 |
| `POLARIS_AI_SKILL_LIST_LIMIT` | 分页大小 |
| `POLARIS_AI_SKILL_MAX_SKILLS` | 最大数量 |
| `POLARIS_AI_SKILL_LIST_REFRESH_INTERVAL_SECONDS` | 列表刷新间隔 |
| `POLARIS_AI_SKILL_FAILURE_THRESHOLD` | 一批加载的失败阈值 |
| `POLARIS_AI_SKILL_CACHE_MAX_AGE_SECONDS` | 已安装目录刷新年龄 |
| `POLARIS_AI_MOUNTED_SKILL_ENABLED` | 挂载模式 |
| `POLARIS_AI_MOUNTED_SKILL_SERVICE` | 挂载服务名 |
| `POLARIS_AI_SKILL_ATTACH_TO_AGENT` | 自动接入 Agent |
| `POLARIS_AI_A2A_CARD_NAME` | 挂载服务名回退 |
| `POLARIS_AI_AGENT_NAME` | 挂载服务名回退 |
| `POLARIS_SKILL_SERVER_ADDRESS` | Skill 地址回退 |

### A2A

| 变量 | 说明 |
| --- | --- |
| `POLARIS_AI_A2A_ENABLED` | A2A 总开关 |
| `POLARIS_AI_A2A_REGISTRY_ENABLED` | 注册开关 |
| `POLARIS_AI_A2A_DISCOVERY_ENABLED` | 发现开关 |
| `POLARIS_AI_A2A_TTL` | 心跳 TTL |
| `POLARIS_AI_A2A_REGISTRATION_PORT` | 实例注册身份端口 |
| `POLARIS_AI_A2A_FALLBACK_TTL_SECONDS` | fallback 有效秒数 |
| `POLARIS_AI_A2A_MAX_CALLERS` | caller 状态总量上限 |

### MCP

| 变量 | 说明 |
| --- | --- |
| `POLARIS_AI_MCP_ENABLED` | MCP 开关 |
| `POLARIS_AI_MCP_PROTOCOL_VERSION` | 协议版本 |
| `POLARIS_AI_MCP_SCHEME` | HTTP scheme |
| `POLARIS_AI_MCP_TIMEOUT` | 请求超时 |
| `POLARIS_AI_MCP_IDLE_TIMEOUT_SECONDS` | 空闲连接回收秒数 |
| `POLARIS_AI_MCP_FILTER_CONTRACT` | 契约过滤 |
| `POLARIS_AI_MCP_HEADERS` | headers |
| `POLARIS_AI_MCP_CALLER_SERVICE` | caller service |
| `POLARIS_AI_MCP_LABELS` | labels |

### LangGraph

| 变量 | 说明 |
| --- | --- |
| `POLARIS_AI_LANGGRAPH_ENABLED` | LangGraph 配置总开关 |
| `POLARIS_AI_LANGGRAPH_ADDRESS` | 注册中心地址 |
| `POLARIS_AI_LANGGRAPH_NAMESPACE` | 命名空间 |
| `POLARIS_AI_LANGGRAPH_GRAPH_ID` | LangGraph graph/assistant ID |
| `POLARIS_AI_LANGGRAPH_SERVICE` | Polaris service，空时等于 graph ID |
| `POLARIS_AI_LANGGRAPH_PATH` | LangGraph Server base path |
| `POLARIS_AI_LANGGRAPH_PROTOCOL` | `http` 或 `https` |
| `POLARIS_AI_LANGGRAPH_API_KEY` | RemoteGraph API key |
| `POLARIS_AI_LANGGRAPH_HEADERS` | `name=value` header 列表 |
| `POLARIS_AI_LANGGRAPH_REGISTRY_ENABLED` | 注册开关 |
| `POLARIS_AI_LANGGRAPH_TTL` | 自动心跳 TTL |
| `POLARIS_AI_LANGGRAPH_DISCOVERY_ENABLED` | 发现开关 |
| `POLARIS_AI_LANGGRAPH_DISCOVERY_TIMEOUT` | 发现超时毫秒 |
| `POLARIS_AI_LANGGRAPH_CALLER_SERVICE` | 调用结果 caller service |
| `POLARIS_AI_LANGGRAPH_LABELS` | 调用结果 labels |

### 日志

| 变量 | 说明 |
| --- | --- |
| `POLARIS_AI_LOG_LEVEL` | AI 日志级别 |
| `POLARIS_AI_LOG_PATH` | AI 日志目录或基础文件 |
| `POLARIS_AI_LOG_CAPTURE_AGENTSCOPE` | AgentScope logger 桥接 |
| `POLARIS_LOG_LEVEL` | Core SDK 日志级别 |
| `POLARIS_LOG_PATH` | Core SDK 日志路径 |

## 12. 环境变量示例

```bash
export POLARIS_AI_ADDRESS=127.0.0.1:8091
export POLARIS_AI_NAMESPACE=default
export POLARIS_AI_CONNECTOR_TOKEN=
export POLARIS_AI_SERVICE_TOKEN=

export POLARIS_AI_SKILL_ENABLED=true
export POLARIS_AI_SKILL_NAMES=weather,calculator
export POLARIS_AI_SKILL_ATTACH_TO_AGENT=true

export POLARIS_AI_A2A_ENABLED=true
export POLARIS_AI_A2A_REGISTRY_ENABLED=true
export POLARIS_AI_A2A_DISCOVERY_ENABLED=true
export POLARIS_AI_A2A_TTL=5

export POLARIS_AI_MCP_ENABLED=false

export POLARIS_AI_LOG_LEVEL=info
export POLARIS_AI_LOG_PATH=./polaris/log/ai
export POLARIS_AI_LOG_CAPTURE_AGENTSCOPE=false
```

```python
config = PolarisAgentConfig.from_env(agent_name="weather-agent")
runtime = PolarisAgentRuntime(
    config,
    ai_log_options=PolarisAILogOptions(),
)
```

## 13. 直接使用适配器

不使用 `PolarisAgentRuntime` 时，可以单独创建适配器。

### 共享 Context

`PolarisAgentContext`：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `namespace` | `default` | 默认请求 namespace |
| `address` | `127.0.0.1:8091` | 单个地址或地址列表 |
| `connector_token` | 空 | SDK 接入 token |
| `skill_address` | 空 | SkillAPI 地址；空时从发现地址推导 8094 |
| `log_options` | 无 | Core SDK 日志配置 |
| `sdk_context` | 无 | 借用已有 Context |

自建 Context 会关闭 stat reporter 和 provider lossless；借用 Context 保持原配置。

### Skill

`PolarisSkillLoader` 主要参数：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `namespace` | `default` | Skill namespace |
| `service_name` | 空 | 挂载服务名 |
| `version` | 空 | 固定版本 |
| `names` | 空 | 指定 Skill |
| `list_limit` | 50 | 分页大小 |
| `max_skills` | 100 | 最大数量 |
| `refresh_interval` | 30.0 | 列表缓存秒数 |
| `timeout` | 0 | Skill 请求超时毫秒 |

### A2A

| 类 | 主要参数 | 说明 |
| --- | --- | --- |
| `PolarisA2ARegistrar` | `namespace`、`service_token`、`ttl`、`registration_port` | AgentCard 实例注册、心跳、反注册 |
| `PolarisA2AResolver` | `namespace`、`timeout`（毫秒） | 发现和粘性选实例 |
| `PolarisA2AAgent` | `agent_name`、`agent_factory`、`reporter`、`caller_service`、`labels` | 原生 A2A Agent 包装和重试 |
| `PolarisA2AServerRegistration` | `agent_card`、`a2a_version`、`server_ready` | 服务就绪后注册，退出时反注册 |

`register()` / `async_register()` 接收实例级 AgentCard，并通过
`a2a_version="0.3" | "1.0"` 指定 schema。0.3 使用顶层 `url`、
`preferredTransport`、`protocolVersion` 和 `additionalInterfaces`；1.0 使用
`supportedInterfaces`。

`A2ATransport` 仅保留为迁移兼容类型，并在使用时发出 `DeprecationWarning`。
兼容入口最多接受一个 transport，其 host 必须与 AgentCard IP 一致；多个 transport
直接报错，不再产生多个实例。

`server_ready` 支持 `asyncio.Event`、awaitable 或返回 awaitable 的 callable。

### MCP

`PolarisMCPResolver` 主要参数已经列在 MCP 配置章节。额外的代码参数：

- `client_factory`：自定义 MCP Client 工厂。
- `logger`：MCP 分类日志实例。
- `metrics_logger`：调用上报日志实例。

`PolarisMCPClientPool` 提供：

- `start()`：首次加载并订阅 watch。
- `refresh()`：手动原子刷新。
- `choose_client()`：轮询选择客户端。
- `close()`：停止刷新、解除 watch、关闭全部客户端。

构造池时可以覆盖 resolver 默认值：

```python
pool = PolarisMCPClientPool(
    resolver,
    "search-mcp",
    protocol_version="2025-06-18",
    scheme="https",
    timeout=10,
    headers={"X-Client": "my-agent"},
    filter_contract=True,
)
```

### AgentCard

`PolarisAgentCardTemplate`：

| 字段 | 默认值 |
| --- | --- |
| `description` | 空 |
| `version` | `1.0.0` |
| `protocol_binding` | `JSONRPC` |
| `protocol_version` | `1.0` |
| `input_modes` | `("text/plain",)` |
| `output_modes` | `("text/plain",)` |
| `streaming` | `True` |
| `skills` | 空 |

### LangGraph

LangGraph 适配位于单一 `polaris-python-ai` 包中，通过
`pip install "polaris-python-ai[langgraph]"` 安装可选依赖。

`PolarisLangGraphRegistrar`：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `namespace` | `default` | 实例命名空间 |
| `service_token` | 空 | 无鉴权服务可为空 |
| `ttl` | 5 | 自动心跳 TTL 秒数 |

`LangGraphTransport`：

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `host` | 必填 | 已监听 LangGraph Server 的业务地址 |
| `port` | 必填 | Server 端口 |
| `path` | `/` | Server base path，必须是绝对路径 |
| `graph_id` | 空 | 空时使用注册 service 名作为 graph ID |
| `support_tls` | `False` | 是否注册为 HTTPS |

`PolarisLangGraphResolver` 的参数为 `namespace` 和毫秒级 `timeout`。
`PolarisRemoteGraph` 支持 `graph_id`、`service`、`api_key`、`headers`、
`graph_factory`、`reporter`、`caller_service`、`labels`；调用入口为
`invoke`、`ainvoke`、`stream` 和 `astream`。

### LangGraph MCP、Skill 和 A2A Provider

| 入口 | 用法 |
| --- | --- |
| `PolarisLangGraphMCPClient(polaris, service, ...)` | 安装 `[langgraph,langgraph-mcp]`，通过已注册服务实例发现 Streamable HTTP 或 SSE。 `contract_type` 应匹配上报的契约身份，默认为服务名。 `timeout`、`close_timeout` 和 `idle_timeout` 使用秒。通过 `from_stdio` 可调用本地 MCP 子进程。 |
| `PolarisLangGraphSkillLoader(polaris, ...)` | 安装 `[langgraph,langgraph-skill]`。传 `names`／`version` 选择已发布的 Skill，或传 `service_name` 从 Agent 服务读取挂载。 `refresh_interval` 默认 30 秒。图运行期间通过 `async with loader.snapshot()` 持有快照。 |
| `PolarisLangGraphTools` | 把 `loader.tools` 等本地工具以及本轮 Context 的 `mcp_tools` 同时交给模型和工具节点。启用 A2A 自动发现时传入对应的 `PolarisLangGraphAutoDiscovery`，并把它创建的原始 `TurnContext` 传给图。 |
| `create_langgraph_a2a_app(graph, card, ...)` | 安装 `[langgraph,a2a]` 与 `a2a-sdk[http-server]`。支持 JSONRPC 1.0、JSONRPC 0.3 兼容与 HTTP+JSON 1.0。使用 `build_agent_card(streaming=False, ...)` 配置标准卡片字段，从真实监听接口生成 URL。 |

MCP 服务标注只读的工具默认可调用。可用 `allow_tools` 显式授权原始工具名，
或用 `authorize_tool(name, arguments)` 接入应用的授权与确认。服务契约禁用优先。
MCP 和 Skill 适配器借用 `PolarisLangGraphContext`，应在该 Context 关闭前完成图调用
并退出适配器。使用持久化图时，可在 `checkpointer=False` 的子图中读取和消费 Skill 正文。

应用可将 `PolarisA2AServerRegistration` 绑定到 `app.state.registration`。
`async_update_card(card)` 以同实例身份提交新卡，公开 GET 在发现确认后返回新内容。
`visibility_pending` 可以用同一张卡重新调用以核对发现结果。`outcome_unknown` 表示
服务端写入仍未确认，当前注册会保留最近确认的公开卡并暂停后续覆盖。
应用将鉴权扩展卡与 `authorize_extended` 一起传入 Provider。
[LangGraph Provider 示例](../examples/langgraph/a2a/provider/README-zh.md)

## 14. 功能边界

当前支持：

- AgentScope 和 LangGraph Skill 已发布和挂载读取。
- Skill Toolkit、动态刷新和快照降级。
- A2A 注册、心跳、发现、AgentCard、黏性路由和重试。
- MCP 发现、契约过滤、ClientPool watch、客户端重建。
- A2A/MCP 调用结果上报。
- LangGraph 实例注册、健康发现、RemoteGraph 同步/异步路由和调用结果上报。
- 多 Context 配置、连接、日志和资源隔离。
- AI 分类日志、滚动、保留、文件锁和 warning 聚合。

当前不支持：

- Skill 保存、删除、发布和上传。
- 服务治理规则拉取，包括限流、路由、熔断和无损规则。
- watch 事件用于通用 Skill 刷新 API。
- 自定义日志 formatter 和按分类级别。
- 多 Runtime 同时桥接 AgentScope `"as"` logger。

## 15. 安全检查

不要写入日志或提交到仓库：

- connector token
- service token
- MCP Authorization header
- 完整 AgentCard 中的私有业务信息
- Skill ZIP 内容
- 业务请求和响应正文

Skill 和 MCP 日志只记录服务、实例、版本、数量、状态和错误类型，不记录 token 或 headers
明文。
