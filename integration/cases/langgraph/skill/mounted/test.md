# 加载挂载 Skill

```bash
./integration/verify.sh --only langgraph/skill/mounted
./integration/verify_e2e.sh --only langgraph/skill/mounted
```

读取服务快照中的挂载列表，按挂载版本下载。离线验证只读取匹配命名空间的挂载。真实模式使用 `POLARIS_AGENT_SERVICE`。

`console.log`、`verification.log`、`result.json` 与 SDK 日志保存在本用例的
`.logs/`。本用例只读取外部挂载元数据和 Skill，不创建服务实例或常驻本地服务进程，
`--retain` 不保留额外服务进程。
