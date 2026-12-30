# A2A 动态 Skill 挂载测试

```bash
./integration/verify.sh --only agentscope/a2a/dynamic_skill
./integration/verify_e2e.sh --only agentscope/a2a/dynamic_skill
```

## 验证目标

`examples/agentscope/skill/dynamic_agent/main.py` 以 `mounted` 模式启动
AgentScope A2A Provider，并把自身服务名作为 `--skill-service`。启动时该服务
没有任何 Skill 挂载；注册成功后通过控制面
动态写入一个挂载，再向同一个 A2A 实例发送 `/skill-list` 和
`/skill <name>`，验证 Agent 无需重启即可使用新 Skill。

本 case 只验证运行行为热生效，不要求已注册的 AgentCard `skills` 字段同步
刷新；AgentCard 仍是 Provider 启动时生成的快照。
初始无挂载时卡片不包含 `skills`，当前 A2A SDK 会输出一条必填字段警告，但仍
允许该 Provider 启动并调用；本 case 保留这一真实行为，不把它伪装成卡片已刷新。

## 真实环境

真实模式创建 `agentscope-a2a-dynamic-skill-<20位微秒时间戳>` 服务。执行顺序：

1. 读取 `POLARIS_SKILL_NAME`，未设置时选择目标命名空间已发布的共享 Skill，
   并取得资源 ID、描述和 active 版本。
2. 通过管理 API 创建空的 AI_AGENT 服务，再启动动态挂载示例；初始加载结果为空，
   随后注册 A2A 实例。
3. A2A client 调用 `/skill-list`，断言回复为 `No skills`，并确认初始
   AgentCard 没有 Skill。
4. 通过 `PUT /naming/v1/services` 给刚注册的服务写入
   `EXTENDED_METADATA_SKILL` 挂载记录。
5. A2A client 再次发送 `/skill-list` 和 `/skill <name>`，断言名称和说明正文。
6. 重新发现服务，断言实例 ID、注册 host、注册端口和业务端口均未变化，
   Provider 任务仍运行；默认随后检查心跳、反注册和监听器关闭，
   真实 `--retain` 则保留 Provider 进程直到 cleanup。

Skill 下载走独立 Skill RPC。该 case 不上传、发布或删除 Skill，只修改本次
自建服务的挂载元数据；服务对象和挂载记录按资源归属记录保留，供显式
`--delete-services` 清理。

## 离线环境

`RegistryStub` 初始不返回该服务的挂载项，基线回复仍为 `No skills`。验证器
在 Provider 注册后把服务加入 `mounted_services`，再验证
`weather@mounted-v2` 对同一实例生效。结束时检查一次注册/反注册、无残留实例
及心跳停止。

## 产物与源码

每次运行保留 `console.log`、`verification.log`、`result.json`、SDK/AI 分类
日志和运行工作目录。实现位于
`examples/agentscope/skill/dynamic_agent/main.py`、
`integration/scenarios.py::verify_dynamic_skill_a2a` 与
`integration/support.py::update_service_skill_mounts`。
`--retain` 会保留 Provider 进程、Agent 服务和共享 fixture，cleanup 校验归属后清理。
