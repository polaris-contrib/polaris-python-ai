# LangGraph Skill 验证

- [已发布](published/test.md)
- [挂载](mounted/test.md)
- [多请求](console_agent/test.md)

```bash
./integration/verify.sh --only langgraph/skill
./integration/verify_e2e.sh --only langgraph/skill
```

子用例各自记录 `console.log`、`verification.log` 和 `result.json`。
