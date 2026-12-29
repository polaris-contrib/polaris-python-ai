# AgentScope 集成验证

本目录负责离线和真实服务 E2E 验证。可运行代码保留在
[`../examples`](../examples)，这里只负责 case 编排、fixture、断言、
进程生命周期、日志和清理。

```bash
./integration/verify.sh
./integration/verify.sh --only agentscope/a2a
./integration/verify_e2e.sh --only agentscope/mcp/agent
./integration/verify_e2e.sh --only agentscope --retain
./integration/verify_e2e.sh --only langgraph --retain
./integration/logs.sh --latest --tail 50
./integration/cleanup.sh --dry-run

# 构建自包含云端测试包，并在日志回传后本地导入
./integration/cloud/build-package.sh
./integration/cloud/import-logs.sh <returned-logs.tar.gz>
```

真实验证默认使用 `polaris-python-ai-integration` 命名空间。按所选 case 提供
`POLARIS_SERVER_ADDRESS`、可选服务 token，以及 Published Skill、Mounted Agent
或 MCP fixture。case 启动前会检查自己的前置资源。

每个 case 的产物保存在 `integration/cases/<case>/.logs/`。离线验证只替换
Polaris gRPC 边界；真实验证连接配置的 Polaris 和 Pushgateway。
真实 `verify_e2e.sh --retain` 支持任意单个用例，也支持 `--only agentscope` 和
`--only langgraph` 运行整个框架分组。成功后保留实际 Provider/Server 进程并登记
PID，直到 cleanup。监控运行器同样支持 `--retain`，保留 Provider 和 Pull Caller
进程直到 `integration/monitoring/cleanup.sh` 清理。

执行 `./integration/verify.sh --only langgraph` 可验证 LangGraph A2A 基础调用、
A2A 自动搜索和 RemoteGraph 注册调用。真实环境通过 `verify_e2e.sh` 使用同一选择器。

24 个 E2E 用例及 `agentscope/monitoring`、`langgraph/monitoring` 两个监控用例的
列表、执行过程、断言、环境变量和清理范围见
[`test.md`](test.md) 的“用例总览”。

云端包支持 `run-e2e.sh`（默认运行全部 24 个 E2E 用例及两种框架的监控 Push
验证）和独立的 `run-monitoring-e2e.sh`，并打包本地
`polaris-python-ai` feature wheel 和相邻 `polaris-python` feature wheel。
完整云端测试流程见 [`cloud/test.md`](cloud/test.md)；打包、上传、清理和日志
回传见 [`cloud/README-zh.md`](cloud/README-zh.md)。

验证、日志和清理自动化统一从 `integration/` 执行。

## 调用监控与云端验证

- [`monitoring/`](monitoring/README-zh.md)：基于真实 Polaris 的 A2A/MCP v2
  监控验证；本地默认 Pull，也支持 Push。
- [`cloud/test.md`](cloud/test.md)：云端默认 26 项验证的执行流程、选择规则、
  fixture 生命周期、判定标准和异常清理。
- [`cloud/`](cloud/README-zh.md)：把两个监控分支打成云端部署包，执行全部
  E2E 用例和默认 Push 的监控验证，并回收日志与清理归属资源。
