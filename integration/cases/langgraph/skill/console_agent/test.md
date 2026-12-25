# Skill 多请求调用

```bash
./integration/verify.sh --only langgraph/skill/console_agent
./integration/verify_e2e.sh --only langgraph/skill/console_agent
```

同一张图接收 `/skill-list` 和 `/skill <name>`，校验摘要和图内工具输出。真实模式复用已发布 Skill。

`console.log`、`verification.log`、`result.json` 与 SDK 日志保存在本用例的 `.logs/`。独占实例由用例反注册，真实服务的资源归属按集成运行器记录。
