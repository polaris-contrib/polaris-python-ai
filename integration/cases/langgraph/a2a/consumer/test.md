# LangGraph A2A Consumer 子选择器

`--only langgraph/a2a/consumer` 运行完整的 LangGraph A2A Provider/Consumer 配对验证，
由用例自行启动临时 Provider。默认验证后停止 Provider；真实 `--retain` 会保留
服务进程直到 cleanup。断言与清理范围见 [父用例](../test.md)。

```bash
./integration/verify.sh --only langgraph/a2a/consumer
./integration/verify_e2e.sh --only langgraph/a2a/consumer
./integration/verify_e2e.sh --only langgraph/a2a/consumer --retain
```

运行目录保留 `console.log`、`verification.log` 和 `result.json`。

真实环境可单独调用已知 A2A 服务：

```bash
python -m examples.langgraph.a2a.consumer.main \
  --address "$POLARIS_SERVER_ADDRESS" \
  --service echo-graph-agent
```
