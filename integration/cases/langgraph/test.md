# LangGraph 集成验证

```bash
./integration/verify.sh --only langgraph
./integration/verify_e2e.sh --only langgraph
```

该分组运行 LangGraph A2A 自动搜索用例。每次执行在用例的 `.logs/` 下记录
`console.log`、`verification.log` 和 `result.json`。 [用例步骤与通过标准](a2a-auto-discovery/test.md)
