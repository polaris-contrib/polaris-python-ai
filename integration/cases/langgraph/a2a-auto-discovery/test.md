# LangGraph A2A 自动搜索验证

```bash
./integration/verify.sh --only langgraph/a2a-auto-discovery
./integration/verify_e2e.sh --only langgraph/a2a-auto-discovery
```

## 测试拓扑

| 角色 | 资源与行为 |
| --- | --- |
| AgentScope Provider | `billing-refunds`，启动 A2A HTTP 服务，注册实例和 AgentCard，回显服务名和任务 |
| LangGraph Provider | `order-status`，通过 `AgentExecutor` 调用原生 `StateGraph`，注册同样的 A2A 元数据 |
| LangGraph 协调者 | 以确定性模型分别走静态、关闭和动态搜索路径。动态模型记录候选名与选择 |
| Probe | 等待两个服务同时在 AI Agent 目录出现。真实模式记录服务和实例归属 |

验证器在一个子进程内启动两个临时 HTTP Provider。离线替换 Polaris gRPC 边界并用
`127.0.0.1` 注册。真实模式使用带随机后缀的服务名、注册端口 `1`、TTL `1` 和
连接 Polaris 时的本机源 IP。两个实例分别在服务就绪后注册；默认在用例退出时
反注册，真实 `--retain` 则保留两个 Provider 直到 cleanup 停止。

## 用例和通过标准

1. **静态优先。** 开启搜索并配置 `order-status` 为静态目标。返回 LangGraph
   Provider 的回显，Provider 收到一次跳数为 1 的业务 POST，离线目录请求增量为 0。
2. **关闭开关。** 以新 Context 运行未命中静态目标的任务。模型返回本地答复，
   目录、实例查询和 A2A 请求增量均为 0。
3. **两个候选择一。** 用同时命中两个服务名的任务触发搜索。模型看到两个
   候选并委派给 AgentScope Provider。离线断言实例查询增量为 1，服务为
   `billing-refunds` 且 revision 为空。Provider 只收到一次跳数为 1 的业务 POST，
   AgentCard GET 次数为 0。
4. **调用 LangGraph Provider。** 从同一候选集合选 `order-status`。验证它收到一次
   业务 POST，回包来自其 `StateGraph` 执行结果。再从 AgentScope 协调者搜索并调用
   同一 Provider，验证反向互通。
5. **关闭资源。** 验证离线实例集合为空，各 SDK Context 和后台线程均关闭。
   `result.json` 的退出码为 0，未超时且未中断。

自动化测试还通过原生图运行验证非法参数、整批拒绝、候选过期、并发轮次隔离、
链路跳数、目录回退、身份变化与提前关闭流。 [LangGraph 适配测试](../../../../tests/test_langgraph_auto_discovery.py)

## 真实环境

```bash
export POLARIS_SERVER_ADDRESS='<host>:8091'
export POLARIS_E2E_NAMESPACE=polaris-python-ai-integration
./integration/verify_e2e.sh --only langgraph/a2a-auto-discovery
```

按环境设置 `POLARIS_TOKEN`、`POLARIS_SERVICE_TOKEN` 或 `POLARIS_E2E_SERVICE_TOKEN`。
命名空间须允许测试 Provider 注册并被目录发现。使用人工发布的命名空间时，需发布
验证日志中的两个服务，或者选择支持自动发布的测试命名空间。该用例启动自己的
Provider，可单独运行。云端解包后执行
`./run-e2e.sh --server <host>:8091 --only langgraph/a2a-auto-discovery`。
真实 `--retain` 保留两个目录 Provider 及其健康实例直到 cleanup，cleanup 停止
进程后触发反注册。

验证报告位于本目录下的 `.logs/verify-*` 或 `.logs/verify-e2e-*`，含
`console.log`、`verification.log` 和 `result.json`。`console.log` 中的场景 JSON
记录候选名、应答、Provider 请求方法和跳数。RPC 次数在离线由 stub 校验，真实模式
可对照服务端 gRPC 日志。真实模型选人、隐藏与恢复时延、商业权限、多进程跳数和
热搜索性能需要对应环境与独立测量。
