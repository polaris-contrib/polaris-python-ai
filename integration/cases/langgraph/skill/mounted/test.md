# 独立 LangGraph Agent 加载挂载 Skill

```bash
./integration/verify.sh --only langgraph/skill/mounted
./integration/verify_e2e.sh --only langgraph/skill/mounted
```

本用例创建一个独立的 `langgraph-skill-mounted-<20位微秒时间戳>` AI_AGENT
服务，并把目标 Skill 预挂载到该服务，再启动 LangGraph A2A Provider 注册实例。
真实模式复用运行前准备的共享已发布 Skill fixture（或 `POLARIS_SKILL_NAME`／
`POLARIS_SKILL_VERSION` 指定的 Skill），把该 Skill 写入自建服务挂载，不依赖
外部 `POLARIS_AGENT_SERVICE`。

执行顺序：

1. 通过管理 API 创建 AI_AGENT 服务，并用
   `PUT /naming/v1/services` 写入 `EXTENDED_METADATA_SKILL` 挂载记录。
2. Provider 以 `--skill-source mounted --skill-service <本用例服务名>` 启动，
   从服务快照读取挂载名称与版本，再按挂载版本从 Skill RPC 下载 ZIP。
3. 发现并校验实例三个 AgentCard 元数据键、注册端口与业务端口。
4. 通过 A2A 调用 `/skill-list` 与 `/skill <name>`，断言加载到挂载版本并返回正文。
5. 确认同一实例仍健康，结束时反注册并记录服务归属。

`console.log`、`verification.log`、`result.json` 与 SDK 日志保存在本用例的
`.logs/`。离线模式把本用例服务标记为挂载 `weather@mounted-v2`，并确认没有调用
已发布 Skill 列表接口；`--retain` 会保留 Provider 进程、实例和共享 fixture
直到 cleanup。
