# LangGraph 搜索并调用 A2A Agent

[English](README.md)

协调者使用原生 `StateGraph`。开启搜索后，模型先从 Polaris 当前命名空间获取候选，再按
`candidate_id` 委派给一个 Agent。命中应用配置的静态目标时直接发 A2A 请求。
默认模型是确定性的，无需模型密钥。

## 运行示例

在仓库根目录安装依赖。LangGraph 自动搜索使用 `polaris-python-ai[langgraph,a2a]`。
以下示例额外安装 AgentScope Provider 和 ASGI 服务依赖。

```bash
uv sync --locked --extra langgraph --extra a2a --extra agentscope --group dev
export POLARIS_SERVER_ADDRESS='<host>:8091'
export POLARIS_NAMESPACE=polaris-python-ai-integration
```

服务端需要支持 `AI_AGENT` 目录查询。启用人工发布的命名空间需将服务发布后才可搜索。
按环境设置 `POLARIS_TOKEN` 和 `POLARIS_SERVICE_TOKEN`。在两个终端分别启动 Provider。

```bash
uv run --no-sync python -m examples.agentscope.a2a-auto-discovery.provider.main \
  --namespace "$POLARIS_NAMESPACE" --service billing-refunds --port 8080

uv run --no-sync python -m examples.langgraph.a2a-auto-discovery.provider.main \
  --namespace "$POLARIS_NAMESPACE" --service order-status --port 8081
```

两个 Provider 都会在 HTTP 就绪后注册实例和 AgentCard。LangGraph Provider 用
`AgentExecutor` 把 A2A 输入交给 `graph.ainvoke()`。真实环境默认以连接 Polaris
时选出的本机源 IP 注册。实例端口为 `1`，业务端口取自 AgentCard。

```bash
uv run --no-sync python -m examples.langgraph.a2a-auto-discovery.coordinator.main \
  --enable-auto-discovery --message 'help with billing refunds and order status'
```

默认显示 `completed: billing-refunds: help with billing refunds and order status`。
加 `--static-service order-status` 可验证配置目标的真实回包，加
`--fallback-service billing-refunds` 可在目录暂时不可用时回退。关闭搜索时，未命中
静态目标的任务由本地模型回答。

## 接入应用

- 配置 `PolarisLangGraphConfig.a2a_auto_discovery`，或设置
  `POLARIS_AI_LANGGRAPH_A2A_AUTO_DISCOVERY_ENABLED=true`。
  `MAX_CANDIDATES` 和 `MAX_HOPS` 使用同一前缀，默认分别为 10 和 3，范围分别为
  1–10 和 1–5。工具省略 `top_k` 时取 5，并受候选上限约束。
- 组合安装 `[langgraph,a2a]` 后，搜索工具要求 `langgraph-prebuilt>=1.0.2`。
  已锁定旧 LangGraph 版本的项目可同时安装 `langgraph>=1.0.2,<2`。
- 把支持 `bind_tools()` 和异步 `ainvoke()` 的模型传给
  `build_coordinator_graph(model, discovery, dispatch_static)`，或调用
  `await main(argv, model=model)`。自建图使用 `TurnContext` 和
  `discovery.tool_node`，在 `discovery.turn(...)` 作用域内调用图。
  使用 `astream()` 时，用 `aclosing()` 先关闭流再退出 `turn()`。
  图还有其他工具时，先把含 A2A 调用的整批请求交给该节点校验，再执行工具。
- `principal`、`tenant` 与静态目标由应用认证和配置。身份在执行期间可能改变时，
  提供 `identity_provider` 返回当前可信身份。继续委派的 A2A 服务应通过
  `wrap_agent_asgi_app(verify_upstream=..., require_chain=True)` 接续已认证的链。
- 参考图使用 `checkpointer=False`，每轮对外仅返回最终答复。委派后直接使用无工具模型
  汇总。应用需要人工确认时，应在运行协调图前完成确认。

[协调图与模型接入](coordinator/main.py) · [离线与真实验证](../../../integration/cases/langgraph/a2a-auto-discovery/test.md)
