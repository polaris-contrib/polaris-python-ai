# LangGraph Skill 示例

这组示例覆盖 Skill 的发布加载、服务挂载、多请求快照和动态挂载热生效。
真实集成验证在用例运行前准备一套共享已发布 Skill fixture，各 Skill 用例复用
该 Skill；每个 LangGraph 用例的 Agent 服务独立创建并注册。

- [已发布 Skill](published/README-zh.md)：固定名称/版本加载已发布 Skill，
  在原生 LangGraph 图中调用 `read_skill`。
- [挂载 Skill](mounted/README-zh.md)：从 Agent 服务扩展元数据读取挂载名称和
  版本，按挂载版本下载。
- [控制台 Agent](console_agent/README-zh.md)：同一 Loader 和编译图复用，
  每轮 `--message` 使用独立 Skill 快照，复用已安装缓存。
- [动态挂载 Skill Agent](dynamic_agent/README-zh.md)：以 mounted 模式注册真实
  A2A Provider，默认每 `500ms` 刷新服务挂载；初始 `/skill-list` 返回
  `No skills`，写入挂载后同一实例无需重启即可生效。

## 验证命令

```bash
./integration/verify.sh --only langgraph/skill
./integration/verify_e2e.sh --only langgraph/skill
./integration/verify_e2e.sh --only langgraph/a2a/dynamic_skill --retain
```

`--retain` 支持单个用例、`langgraph/skill`、`langgraph/a2a`、`langgraph`
分组、逗号分隔的多个用例以及 `--all`。完整释放资源使用
`./cleanup.sh --force --delete-services`。
