# 独立 LangGraph Agent 多请求调用 Skill

```bash
./integration/verify.sh --only langgraph/skill/console_agent
./integration/verify_e2e.sh --only langgraph/skill/console_agent
```

本用例创建一个独立的 `langgraph-skill-console-<20位微秒时间戳>` AI_AGENT
服务，启动 LangGraph A2A Provider，并由同一个 Provider 进程、同一个 Loader
和同一张编译图连续处理四次 A2A 调用：
`/skill-list`、`/skill <name>`、`/skill-list`、`/skill <name>`。

真实模式复用运行前准备的共享已发布 Skill fixture。每次 A2A 调用建立当轮 Skill
快照，首次快照下载并安装 Skill，后续请求复用安装缓存；图使用
`checkpointer=False`，
不跨请求保存会话消息。断言两轮列表都返回 Skill 名称、两轮正文都非空，并确认
全部请求由同一健康实例完成。

`console.log`、`verification.log`、`result.json` 与 SDK 日志保存在本用例的
`.logs/`。真实模式记录服务归属，结束时停止 Provider 并验证实例反注册；
`--retain` 会保留 Provider 进程、实例和共享 fixture 直到 cleanup。
