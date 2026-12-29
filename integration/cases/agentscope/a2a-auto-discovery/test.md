# A2A 自动搜索集成测试说明

## 脚本作用

本用例验证协调者按任务搜索 Polaris AI Agent 目录、拿到候选 ID 后再委派给下游 Agent 的完整链路。
从仓库根目录执行：

```bash
./integration/verify.sh --only agentscope/a2a-auto-discovery
./integration/verify_e2e.sh --only agentscope/a2a-auto-discovery
```

统一入口运行 `scenarios.py --demo auto-discovery`，并保存 console.log、result.json 与 verification.log。
离线时只替换 Polaris 的 protobuf gRPC 边界，AgentScope、A2A HTTP 服务、目录缓存与工具调用均为真实实现。

## 测试拓扑

### 拉起进程

| 阶段 | 进程与生命周期 |
| --- | --- |
| 离线 | 1 个验证子进程；两个 Provider、多个协调者 SDK Context、Probe Context 与 RegistryStub 都在该子进程内。 |
| 远端 | 1 个验证子进程；两个 `examples/agentscope/a2a-auto-discovery/provider` 实例在子进程内启动并注册，协调者以示例入口运行。 |

### 创建服务与实例

| 阶段 | 服务 | 实例 |
| --- | --- | --- |
| 离线 | `polaris-python-ai-integration/billing-refunds`、`order-status`，均为 AI Agent 服务。 | 各 1 个实例，host `127.0.0.1`，注册端口 `1`，携带实例级 AgentCard metadata。 |
| 远端 | `billing-refunds-auto-<时间戳>`、`order-status-auto-<时间戳>`。 | 各 1 个实例，host 为连接 Polaris 的本机源 IP，注册端口 `1`，TTL `1`。 |

### 访问关系与验证内容

| 访问关系 | 验证内容 |
| --- | --- |
| 协调者 → Agent 目录缓存 | `discover_agents` 读取本地目录快照，按关键词排序并给候选发随机 ID。 |
| 协调者 → 选中服务实例 | `invoke_agent` 用候选 ID 换取真实服务名，一次性查询该服务实例。 |
| 协调者 → 下游 A2A 服务 | 从实例 metadata 读取 AgentCard 并发送一次 A2A 请求，返回结构化结果。 |
| Probe → AgentDiscoveryAPI | 等待服务出现在目录中，真实环境下一次查询实例并记录归属。 |
| Stub → 场景断言 | 记录目录与实例请求次数，校验搜索不发实例请求、静态优先不触发目录读取。 |

### 排序匹配取舍

目录排序按分隔符拆分名称、Skill、Tag 和描述。ASCII token 必须匹配完整单词；
长度至少为 3 的纯字母 token 可以匹配更长单词的前缀，用于保留
`refund` → `refunds` 这类词形。短词、数字和混合 token 不做子串匹配，因此
`me` 不会命中 `resume`，`123` 不会命中时间戳或 `order-123456`。非 ASCII token
和中文 bigram 继续使用子串匹配，因为中文文本没有稳定的空格分词边界。

该规则优先避免陈旧目录项因偶然子串获得高分。代价是 `db` 不会命中
`mongodb-cluster`、`gpt4` 不会命中 `gpt4o-agent`；需要这类召回时应使用完整
token 或至少 3 个纯字母字符的前缀。

## 离线验证

1. 启动两个 Provider（`billing-refunds`、`order-status`）并等待 `AgentDiscoveryAPI` 的目录快照同时包含它们。
2. 使用 `PolarisAutoDiscovery` 直接验证候选代次：重新搜索后旧 `candidate_id` 调用返回
   `candidate_expired`，且实例请求数不增加；已到跳数上限的链返回 `hop_limit_exceeded` 且不发请求。
3. 协调者收到 `help me refund order 123`，模型调用 `discover_agents` 后通过 `invoke_agent`
   委派给 `billing-refunds`，断言结果为 `completed: billing-refunds: help me refund order 123`；
   断言只对选中的 `billing-refunds` 发了一次一次性实例请求且请求不带 revision，`order-status` 未收到请求。
4. 传入 `--static-service static` 后，模型看到的工具不含自动发现工具，本轮不产生目录或实例请求，
   返回静态路径结果。
5. 清除本地目录备份并让目录请求返回错误，验证使用原始任务执行一次静态回退并返回
   `fallback: billing-refunds: ...`。
6. 在 Stub 中隐藏 `billing-refunds` 并递增目录修订号，重新运行协调者，断言它只能搜到并委派给
   `order-status`。
7. 默认模式结束前断言两个 Provider 已反注册，所有 SDK Context 均已销毁且后台线程停止，AI 日志包含 `base` 与 `a2a` 分类；真实 `--retain` 保留两个 Provider 直到 cleanup。

## 执行产物与解读

每次运行在 `integration/cases/agentscope/a2a-auto-discovery/.logs/` 下创建
`verify-时间-编号/`，包含 console.log、verification.log、result.json，
以及 `polaris/log/`、`polaris/log/ai/` 与 `polaris/backup/`。
result.json 的 exit_code 为 0、未超时且未中断才判定通过。
console.log 最后一行包含 `reply`、`static_reply`、`fallback_reply` 与 `deregistered`。

## 注册服务与实例

离线两个 Provider 的服务名固定为 `billing-refunds` 与 `order-status`，每个 1 个实例，
仅记录在进程内 RegistryStub。真实环境使用带时间戳的两个服务名，host 为连接 Polaris 的
本机源 IP，注册端口 `1`，实例 version 与 AgentCard 一致，TTL `1` 并由自动心跳维持。
默认验证结束取消 Provider 任务并反注册实例，不保留业务进程。真实 `--retain`
保留两个目录 Provider 进程直到 cleanup 停止。

## 远端验证

远端验证不替换 gRPC，要求目标 Polaris 支持按类型查询 AI Agent 目录并按 token 过滤可见服务：

```bash
export POLARIS_SERVER_ADDRESS=<host>:8091
export POLARIS_SERVICE_TOKEN=<service-token>
export POLARIS_TOKEN=<sdk-token>
export POLARIS_E2E_NAMESPACE=polaris-python-ai-integration
./integration/verify_e2e.sh --only agentscope/a2a-auto-discovery
```

验证器注册两个 Provider，使用 Probe 等待目录可见，再运行协调者完成一次“搜索 → 选择 → 委派”，
断言返回的文本来自选中的下游 Agent。目标环境不支持目录查询时直接失败并说明原因。
可选环境变量与其它 AgentScope 场景一致：`POLARIS_E2E_SERVICE_TOKEN`、`POLARIS_E2E_CONFIG`、
`POLARIS_PYTHON`；失败与清理细节见 `integration/cases/agentscope/test.md`。
