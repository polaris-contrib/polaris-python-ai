# 全部 AgentScope 场景测试说明

## 脚本作用

四个脚本统一放在 integration 根目录，从任意工作目录使用绝对路径也可执行。
以下命令在仓库根目录执行：

```bash
./integration/verify.sh
./integration/verify_e2e.sh
./integration/verify_e2e.sh --only agentscope/a2a/provider --retain
./integration/logs.sh --latest --tail 50
./integration/cleanup.sh --dry-run
```

分组选择可以用逗号分隔。A2A provider 和 consumer 选择器都运行完整配对验证，
不会要求手动启动另一个进程。所有场景各自启动子进程，失败后继续其他场景，最后汇总。

## 用例总览

以下 15 个 case 是 `runner.py` 中 `GROUPS[""]` 的默认全量顺序；云端
`./run-e2e.sh` 默认还会额外执行 `agentscope/monitoring`（Push），合计 16 项。
每个 case 的详细断言和资源说明见“详细说明”列；`agentscope/a2a/provider` 与
`agentscope/a2a/consumer` 是 `agentscope/a2a` 分组的子选择器，不在默认
16 项中单独重复执行。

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

云端 `run-e2e.sh` 默认全量（或显式 `--all`）在运行验证前自动准备并校验
已发布 Skill、带挂载元数据的 AI Agent 服务和可发现 MCP 服务，验证结束后按
`fixtures.json` 清理本次创建的资源；预置的外部 fixture 不会修改或删除。

## 离线验证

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
自动读取目标命名空间中的已发布 Skill；挂载 Skill 需预先挂载的
`POLARIS_AGENT_SERVICE`。MCP 解析 case 需要已有的 `POLARIS_MCP_SERVICE`。
每个场景只检查自己需要的变量，缺失时失败退出，
不会悄悄切回离线替身。静态 Skill 场景只读取和下载，不上传、不发布；动态
Skill 场景只给本次自建服务写入挂载元数据，不修改 Skill 资源。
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

## 云端部署验证

```bash
./integration/cloud/build-package.sh
```

部署包同时构建本地 `polaris-python` 与 `polaris-python-ai` feature wheel，
默认携带 Linux x86_64、Python 3.12 运行时。云端入口默认执行全部 15 个
E2E 用例和 `agentscope/monitoring`；监控在云端默认使用 Push 模式，
Pushgateway 默认取 `http://<polaris-host>:9091`：

```bash
./run-e2e.sh --server <host>:8091

# 只运行监控（云端固定 Push）
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --only agentscope/monitoring

# 显式全量（与默认一致）
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --namespace polaris-python-integration \
  --all
```

运行产物写入 `cloud-runs/<run-id>/`，包括 case 日志、运行记录、
`monitoring/` 监控产物、`summary.json` 和 `analysis.txt`；结束后自动生成
日志包。部署包不会部署 Polaris Server，目标测试环境必须支持 AI Agent 目录
和一次性实例查询。完整流程见
[`cloud/README-zh.md`](cloud/README-zh.md)。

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
- provider.log：A2A retain 模式独立 Provider 进程的持续输出。
- verification.log：验证输出、异常和 traceback。
- result.json：exit_code、timed_out、interrupted 和 action。
- polaris/log/：按 provider、consumer、probe 等组件隔离的 SDK 分类日志。
- polaris/backup/：当前运行的实例缓存与 Skill 备份。
- work/：运行工作目录，与源码目录隔离。

只有退出码为 0、未超时且未中断才判定通过。离线默认每场景 180 秒；
真实验证默认 300 秒，可传 --timeout 60 覆盖。先看 result.json，再看
verification.log、console.log 和 SDK 分类日志。所有 Context 都验证独立 clientId
与销毁后的后台线程停止，失败也通过 finally 关闭。

## 进程与组件

入口脚本进入 `integration/runner.py`，默认按顺序运行 15 个 case。每个 case
另起一个 `python integration/scenarios.py --demo <场景>` 子进程，真实验证追加
`--real`；任一时刻只运行一个 case。Provider、Consumer、Probe、Agent、
Uvicorn 和 SDK 后台线程均在该子进程内，不是独立业务进程。
仅 `--retain` A2A Provider 模式会在成功验证后保留独立 Provider 进程，并在
case 的 `.runtime/processes` 登记 PID、创建时间和命令，等待 cleanup 停止。

- A2A：同进程启动 HTTP Provider、Consumer 和独立 SDK Probe；流式 Provider、
  Console Consumer 和 Dynamic Skill 用例各自重新启动一套组件。
- A2A 自动搜索：同进程启动两个下游 Provider，协调者用固定输出模型执行
  搜索、选择与委派，Probe 通过 AgentDiscoveryAPI 等待目录可见。
- MCP：解析用例只启动客户端逻辑；Agent 用例在同进程启动 MCP HTTP Server
  和调用它的 Agent。
- Skill / Runtime：运行 loader、Toolkit 或本地 Agent，不启动业务监听器。
- Agent Service：同进程启动 FastAPI/Uvicorn、HTTP 验证客户端和退出探针。

离线 Polaris/Skill RPC 由进程内 `RegistryStub` 替代，没有注册中心子进程。
真实 Polaris、Skill 服务、Pushgateway，以及前置 MCP/挂载 Skill 服务须由外部
环境提供，脚本不会拉起它们。所有 case 结束时关闭自建组件，不保留业务进程。
`--retain` 是唯一例外，必须由 cleanup 显式结束。

## 注册服务与实例

真实验证默认命名空间为 `polaris-python-ai-integration`。新建服务的时间戳为
`YYYYMMDDhhmmssffffff`，共 20 位；默认全部 case 成功时有 10 次新建服务注册：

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

A2A 实例均为本机连接 Polaris 的源 IP、注册端口 `1`、空 protocol、
version `1.0.0`、TTL `1`，三个 metadata 键为 `ai-agent-name`、`ai-agent-card`、
`ai-a2a-version`。一个 AgentCard 对应一个实例，多 interface 不增加实例；
HTTP 动态端口在卡片 URL 中，不能拿注册端口 `1` 发业务请求。
MCP Agent 使用同一源 IP 与实际动态监听端口，protocol 为
`mcp-streamable-http`、version `1.0.0`、TTL `1`。Agent Service 也使用连接
Polaris 的本机源 IP 与实际动态监听端口，protocol `http`、version `1.0.0`、
TTL `1`，不采用 A2A 的注册端口；离线 Stub 才使用 `127.0.0.1`。

MCP 解析 case 只读 `POLARIS_MCP_SERVICE` 的已有实例；挂载 Skill 只读
`POLARIS_AGENT_SERVICE` 的服务扩展元数据。其他 Skill/Runtime case 不注册服务
或实例，也不上传、发布 Skill。离线对应资源仅存在于每个 case 的独立 Stub，
不会在真实 Polaris 创建；具体固定服务名见各 case 文档。
自建实例结束时反注册，真实服务对象仍可能保留；外部服务、实例和 Skill 不删除。
retain A2A 服务在验证成功后继续保持健康和自动心跳，直到 cleanup 终止 Provider。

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
  `/skill <name>` 无需重启即可生效。
- Runtime：共享 loader/Toolkit 给本地 Agent，验证适配器装配或 Skill 回复；
  不产生新的 A2A/MCP 业务调用。
- Agent Service：读 ready 文件取得 URL → `GET /health`、两次 `POST /chat`
  → 校验 Skill/Echo 回复及两个 session → 停服后用 Polaris Probe 检查反注册。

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
retain Provider 必须先通过 dry-run 确认记录可见，再由 `--force` 停止并触发反注册。
只有显式 --delete-services 才请求 Polaris 删除本次真实验证持久化记录的注册中心、
管理端点、namespace/service、服务创建 ID 和实例；删除前会重新核对全部身份，
任一不匹配或发现未记录实例即跳过。普通本地 cleanup 只删除 `.logs` 和
`.runtime/processes`，保留 `.runtime/resources` 供后续远端清理。管理端点可用
POLARIS_CONSOLE_ADDRESS 覆盖，默认同主机 8090。不会按名称前缀删除服务，也不会
删除 polaris-python 的 E2E 服务、预先挂载的服务、发布的 Skill、源码、YAML
或外部缓存目录。
