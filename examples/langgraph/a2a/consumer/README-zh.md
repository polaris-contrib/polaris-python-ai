# LangGraph A2A Consumer

该示例把“解析已知 A2A 服务并发送一次请求”封装成一个 LangGraph 图节点。服务端
地址和协议来自实例与 AgentCard，不使用硬编码业务端口。

```bash
uv run --no-sync python -m examples.langgraph.a2a.consumer.main \
  --address 127.0.0.1:8091 \
  --service echo-graph-agent \
  --message 'Hello LangGraph'
```

`--protocol-binding JSONRPC` 或 `--protocol-binding HTTP+JSON` 可固定接口；不传时
选择第一个可用接口。`--invocation-timeout` 控制 A2A 发送超时，默认 30 秒。
