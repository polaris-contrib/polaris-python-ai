# 加载已发布 Skill

```bash
./integration/verify.sh --only langgraph/skill/published
./integration/verify_e2e.sh --only langgraph/skill/published
```

通过 Skill RPC 下载 ZIP，图调用 `read_skill` 读取正文。真实模式使用 `POLARIS_SKILL_NAME`／`POLARIS_SKILL_VERSION` 或已发布列表。

`console.log`、`verification.log`、`result.json` 与 SDK 日志保存在本用例的
`.logs/`。本用例不创建服务实例或常驻本地服务进程，`--retain` 不保留额外服务进程。
