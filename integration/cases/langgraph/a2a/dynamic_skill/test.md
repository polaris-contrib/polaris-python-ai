# LangGraph A2A 动态 Skill 挂载测试

```bash
./integration/verify.sh --only langgraph/a2a/dynamic_skill
./integration/verify_e2e.sh --only langgraph/a2a/dynamic_skill
```

## 验证目标

`examples/langgraph/skill/dynamic_agent/main.py` 以 `mounted` 模式启动
LangGraph A2A Provider，并把自身服务名作为挂载来源。Provider 注册时服务
没有 Skill 挂载，`/skill-list` 返回 `No skills`。随后通过 Polaris 管理
API 向该服务写入挂载，同一实例在刷新周期后通过 `/skill-list` 和
`/skill <name>` 返回新 Skill，无需重启，注册实例 ID、注册端口和业务端口
保持不变。

## 真实环境

真实模式创建 `langgraph-a2a-dynamic-skill-<20位微秒时间戳>` AI_AGENT 服务。
执行顺序：

1. 读取 `POLARIS_SKILL_NAME`，未设置时选择目标命名空间已发布的共享
   Skill，并取得资源 ID、描述和 active 版本。
2. 创建空的 AI_AGENT 服务并启动动态挂载示例。
3. 等待实例注册、AgentCard 三个元数据键和健康实例校验通过。
4. 调用 `/skill-list`，断言回复为 `No skills`，并确认 AgentCard 不含 Skill。
5. 通过 `PUT /naming/v1/services` 写入 `EXTENDED_METADATA_SKILL` 挂载记录。
6. 重新调用同一 A2A 实例的 `/skill-list` 与 `/skill <name>`，断言名称和正文。
7. 重新发现服务，断言实例 ID、注册 host、注册端口和业务端口均未变化，
   并确认 TTL 1 的自心跳仍保持实例健康。

## 离线环境

`RegistryStub` 初始不返回该服务的挂载项，基线回复仍为 `No skills`。验证器
在 Provider 注册后把服务加入 `mounted_services`，再验证 `weather@mounted-v2`
对同一实例生效，并检查一次注册/反注册、无残留实例及心跳停止。

## 产物与源码

每次运行保留 `console.log`、`verification.log`、`result.json`、SDK/AI 分类
日志和运行工作目录。实现位于
`integration/scenarios.py::verify_langgraph_dynamic_skill_a2a`、
`examples/langgraph/skill/dynamic_agent/main.py` 与
`integration/support.py::update_service_skill_mounts`。
`--retain` 会保留 Provider 进程、Agent 服务和共享 fixture，cleanup 校验归属后清理。
