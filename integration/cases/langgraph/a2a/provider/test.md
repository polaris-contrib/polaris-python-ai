# LangGraph A2A Provider 子选择器

`--only langgraph/a2a/provider` 运行完整的 LangGraph A2A Provider/Consumer 配对验证，
不会只保留 Provider 进程。断言与清理范围见 [父用例](../test.md)。

```bash
./integration/verify.sh --only langgraph/a2a/provider
./integration/verify_e2e.sh --only langgraph/a2a/provider
```

运行目录保留 `console.log`、`verification.log` 和 `result.json`。

真实环境可单独启动示例 Provider：

```bash
python -m examples.langgraph.a2a.provider.main \
  --address "$POLARIS_SERVER_ADDRESS" \
  --service echo-graph-agent
```
