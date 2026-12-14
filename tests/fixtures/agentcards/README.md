# AgentCard 兼容性 Fixture

这些 JSON 文件是语言中立的实例级 AgentCard 样本，供 Python、Java 和 Go 的
Consumer/codec 读取同一份内容。Python 侧由 `tests/test_agent_card_fixtures.py`
验证解码、实例映射和协议选择。

| 文件 | 覆盖内容 |
| --- | --- |
| `legacy-03.json` | 0.3 顶层 `url` / `preferredTransport` / `protocolVersion` |
| `v1-multi-interface.json` | 同一 IP、不同业务端口，JSONRPC 1.0、HTTP+JSON 0.3、JSONRPC 0.3 |
| `v1-signed.json` | `signatures` 及 `header` 结构，原始签名文档必须保持不变 |
| `v1-optional-fields.json` | provider、documentationUrl、iconUrl、tenant、可选能力和默认端口 URL |

使用方式：

1. 注册侧把文件内容写入实例 metadata `ai-agent-card`，`ai-a2a-version` 取
   `0.3` 或 `1.0`，`ai-agent-name` 等于卡片 `name`。
2. 消费侧从发现结果读取 metadata，用各自的 AgentCard codec 解码。
3. 显式 binding 只选择匹配接口；未指定 binding 时按卡片顺序选择首个可调用接口。
4. 调用使用卡片 URL。`v1-optional-fields.json` 故意使用无显式端口的
   `https://10.0.0.1/a2a`，用于确认各语言对协议默认端口的处理。

Java 和 Go 侧应在各自仓库读取本目录的同一份文件；在补齐对应消费测试前，
不要把跨语言互通标记为已验证。
