# 独立 LangGraph Agent 加载已发布 Skill

```bash
./integration/verify.sh --only langgraph/skill/published
./integration/verify_e2e.sh --only langgraph/skill/published
```

本用例创建一个独立的 `langgraph-skill-published-<20位微秒时间戳>` AI_AGENT
服务，并启动 `examples/langgraph/a2a/provider/main.py` 注册真实 LangGraph
A2A Provider 实例。真实模式复用运行前准备的共享已发布 Skill fixture：
优先读取 `POLARIS_SKILL_NAME`／`POLARIS_SKILL_VERSION`，未设置时从目标命名
空间已发布列表中解析，再让 Provider 从 Skill RPC 下载和加载。

执行顺序：

1. 通过管理 API 创建空的 AI_AGENT 服务，记录服务归属。
2. Provider 以 `--skill-source published` 和共享 Skill 名称/版本启动，通过
   Skill RPC 下载并解压 ZIP，把公开 Skill 写入 AgentCard 的 `skills`。
3. 通过 Polaris 发现实例，断言 `ai-agent-name`、`ai-agent-card`、
   `ai-a2a-version` 三个元数据键，以及实例 ID、注册端口和 AgentCard 业务端口。
4. 通过 A2A JSONRPC 1.0 调用 `/skill-list` 与 `/skill <name>`，由图内
   `read_skill` 读取正文，断言列表为 Skill 名称且正文非空。
5. 确认同一实例仍健康，结束时停止 Provider 并验证实例反注册。

`console.log`、`verification.log`、`result.json` 与 SDK 日志保存在本用例的
`.logs/`。真实模式的服务对象带有本用例归属记录；`--retain` 会保留 Provider
进程、实例和共享 fixture，直到 cleanup 停止并清理。
