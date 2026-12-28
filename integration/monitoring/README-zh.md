# 监控集成验证

[English](README.md)

本目录使用真实 Polaris 注册发现与真实 Python SDK v2 监控插件验证 A2A 和
MCP 调用指标。本地支持 Pull 与 Push，默认 **Pull**；云端包只允许 **Push**。
云端 `run-e2e.sh` 默认包含本监控用例，并以 Push 模式执行。

监控入口会校验配套 `polaris-python` 是否提供 `PrometheusConfig.report_version`、
`interval` 以及 v2 指标常量。已发布的旧 `0.2.0` wheel 不满足时会在启动阶段给出
明确错误，不会运行到指标校验才出现 `TypeError` 或常量漂移。

完整场景矩阵、七项指标、Pull/Push 断言和产物说明见
[`../test.md`](../test.md) 的“调用监控验证”；云端执行与清理流程见
[`../cloud/test.md`](../cloud/test.md)。

## 本地运行

```bash
# 默认 Pull + mixed 场景（8 组序列 / 56 个样本）
POLARIS_SERVER_ADDRESS=<host>:8091 \
  ./integration/monitoring/run-local.sh

# 只验证四组成功调用
POLARIS_SERVER_ADDRESS=<host>:8091 \
  ./integration/monitoring/run-local.sh --scenario success

# 本地 Push：SDK 先把批次发到本机回环中继，再转发到目标 Pushgateway
POLARIS_SERVER_ADDRESS=<host>:8091 \
POLARIS_PUSHGATEWAY_ADDRESS=http://<pushgateway>:9091 \
  ./integration/monitoring/run-local.sh --mode push

# 验证后保留 Provider 和 Pull Caller 进程，等待 cleanup 停止
POLARIS_SERVER_ADDRESS=<host>:8091 \
  ./integration/monitoring/run-local.sh --framework langgraph --retain
```

选择 `--framework langgraph` 可通过真实 `StateGraph` 和 `ToolNode` 验证静态 A2A 的非流式与流式调用、MCP Tool 调用和原生 RemoteGraph，不依赖 AI Agent 目录快照。原生服务按 `AI_AGENT` 登记并使用 `agent` 指标分组。LangGraph 的 `mixed` 场景输出 10 组 / 70 个样本，`success` 输出 6 组 / 42 个样本。

```bash
./integration/monitoring/run-local.sh --framework langgraph \
  --polaris-server '<host>:8091' --scenario mixed
```

云端包装脚本入口：

```bash
./integration/monitoring/run-cloud-push.sh \
  --polaris-server <host>:8091 \
  --pushgateway-address http://<pushgateway>:9091
```

默认命名空间为 `polaris-python-ai-integration`，不允许使用 `default`。
脚本通过 Console HTTP API（默认同主机 `8090`，可用 `--console-address` 或
`--polaris-http-port` 覆盖）创建本次运行独占的 Agent/MCP 服务和命名空间，
服务 metadata 记录运行归属。验证结束后只删除带匹配归属标记的资源。
`--run-id` 决定运行目录，`--ownership-id` 决定服务名和归属 metadata；后者默认
与前者相同。云端统一入口按框架设置运行目录和归属 ID。
显式 `--run-dir` 必须不存在、为空，或只包含云端 wrapper 预写的
`manifest.json`/`console.log`；不会复用包含旧 receipt 的目录。

Token 只从环境变量读取：
`POLARIS_TOKEN`、`POLARIS_SERVICE_TOKEN`、`POLARIS_CONSOLE_TOKEN`、
`POLARIS_E2E_SERVICE_TOKEN` 和 `PUSHGATEWAY_TOKEN`。

## Pull 校验

Pull 模式下，`caller.py` 暴露真实 `GET /metrics`：

1. 启动确定性 A2A/MCP Provider，并等待真实注册与 Service Contract 可见。
2. 启动调用方，在同一个 SDK Context 中执行 `success` 或 `mixed` 调用。
3. 轮询 `/metrics`，要求响应带 `X-Polaris-Metrics-Window-ID`。
4. 按窗口 ID 保存快照；跨窗口合并时，计数和总耗时求和，最大/最小耗时取
   全局最大/最小。
5. 逐组断言命名空间、服务、实例、类型、方法、Tool、结果、结果码及七项指标，
   同时校验样本总数和单次/多次调用的耗时关系。

Caller 关闭上报队列后会在 `caller.ready.json` 的 `report` 字段写入
`drained`、`dropped`、`delivered`、`stream_errors` 和 `update_failures`。
运行器在指标校验前先检查这些计数，丢数或 SDK 更新失败会直接报告根因。

## Push 校验

Push 模式下，SDK 配置 `reportVersion: 2`，目标地址为脚本启动的
`127.0.0.1:<随机端口>` 回环中继：

- 中继校验 v2 路径、版本头、SDK Context ID、批次号及 UTC 完成分钟。
- 中继把批次转发到真实 Pushgateway；返回 HTTP 200/202 即向 SDK 返回成功。
  若响应带有非空的 `X-Polaris-Metrics-Accepted-Batch-ID`，则必须与原批次号一致。
- 中继把每个已接受批次写入 `push-receipts/`，并分别写
  `push-agent.accepted.json`、`push-mcp.accepted.json`。
- SDK 将 HTTP 200/202 视为接收成功，持久化、跨副本去重和聚合由网关侧负责。
- 验证器等待两类接受记录齐全，合并全部已接受批次，断言 Push 正文不含
  `callee_instance_type` 和 `metric_name`，并核对 8 组/56 样本（`mixed`）
  或 4 组/28 样本（`success`）。
- v1 `/metrics/job/polaris-client/instance/...` 请求返回 HTTP 410 并记录告警，
  不会被误认为已接受。中继串行化同一批次的查重、转发和记录，默认上游超时
  3 秒，低于 SDK 的 5 秒请求超时。
- `--verify-timeout` 是每个串行阶段各自的超时；超时报错会带上阶段名称和已耗时。

## 自动清理

正常运行（包括验证失败）会在退出时发送 SIGTERM 停止调用方和 Provider，
等待 Provider 反注册实例，再删除本次运行创建的服务与 MCP Service Contract。
`--keep-remote` 保留远端资源，本地进程仍会停止。`--retain` 会同时保留
Provider、Pull Caller 和远端资源，运行目录记录 `retained-processes.json`。
之后可执行：

```bash
./integration/monitoring/cleanup.sh --dry-run
./integration/monitoring/cleanup.sh --run-dir integration/monitoring/.logs/<run>
```

## 产物

每次运行输出到 `integration/monitoring/.logs/<run-id>-<mode>/`（可用
`--run-dir` 指定），主要文件：

- `run.log`、`environment.txt`、`manifest.json`、`summary.json`、`analysis.txt`
- `provider.log`、`caller.log`
- Pull：`pull.headers`、`pull.window-ids`、`pull.windows/`、`pull.metrics`、
  `pull.verify.log`
- Push：`push-relay.log`、`push-receipts/`、`push-agent.accepted.json`、
  `push-mcp.accepted.json`、`push.agent.metrics`、`push.mcp.metrics`
- Retain：`retained-processes.json`（cleanup 按 PID、创建时间和命令校验归属，
  停止进程后写入 `cleanup-result.json`）
- `resources.json` 归属记录
