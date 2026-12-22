# Polaris Python AI 云端部署与 A2A 自动搜索验证

[English](README.md)

这套脚本用于把 `feat/a2a-auto-discovery` 的本地 SDK、示例和集成验证打成
自包含部署包，上传到测试环境后连接真实 Polaris 完成：

1. 注册两个 A2A Agent。
2. 从 AI Agent 目录搜索候选。
3. 使用候选 ID 查询选中服务的实例。
4. 从实例 AgentCard 发起真实 A2A 调用。
5. 回收日志、结果摘要和资源归属记录。

部署包不会部署 Polaris Server。测试环境的服务端必须已经支持 AI Agent
目录查询、按 token 过滤可见服务，以及选中服务的一次性实例查询；否则场景会
明确失败，不会回退到离线 Stub。

## 本地打包

在 `polaris-python-ai` 仓库根目录执行：

```bash
./integration/cloud/build-package.sh
```

默认输出：

```text
integration/cloud/dist/polaris-python-ai-cloud-<version>-<commit>[-dirty]-<time>.tar.gz
integration/cloud/dist/polaris-python-ai-cloud-<version>-<commit>[-dirty]-<time>.tar.gz.sha256
```

默认包面向 **Linux x86_64、Python 3.12**，并携带第三方依赖运行时。打包机
需要 `uv`、Python 3 和以下两个本地 feature checkout：

```text
../polaris-python
../polaris-python-ai
```

脚本会分别构建两个 wheel，并校验 wheel 内确实包含：

- `polaris.api.agent_discovery`、目录 flow 和模型。
- `polaris_ai.a2a.auto_discovery`、链路上下文和 AgentScope 工具中间件。

常用选项：

```bash
# 指定 polaris-python feature checkout
./integration/cloud/build-package.sh \
  --polaris-python-root /path/to/polaris-python

# 云端使用 aarch64 Linux
./integration/cloud/build-package.sh \
  --python-platform aarch64-manylinux_2_28

# 不携带依赖运行时；云端需要 uv 和依赖源
./integration/cloud/build-package.sh --without-runtime

# 指定输出目录和包名
./integration/cloud/build-package.sh \
  --output-dir /tmp/polaris-ai-dist \
  --name polaris-python-ai-cloud-test

# 清理本地打包产物
./integration/cloud/build-package.sh --clean
```

`manifest.json` 记录两个仓库的版本、分支、commit、dirty 状态、目标 Python、
目标平台、wheel 文件名和构建时间。包内不含 token、`.env`、`.git`、历史
`.logs` 或 `.runtime`。

## 上传与解压

```bash
scp integration/cloud/dist/<package>.tar.gz \
    integration/cloud/dist/<package>.tar.gz.sha256 \
    <user>@<cloud-host>:~/
```

云端：

```bash
sha256sum -c <package>.tar.gz.sha256
tar xzf <package>.tar.gz
cd <package>
```

macOS 没有 `sha256sum` 时可在云端使用 `shasum -a 256 -c`。

## 云端运行

默认只运行 A2A 自动搜索场景：

```bash
POLARIS_SERVICE_TOKEN=<optional-service-token> \
POLARIS_TOKEN=<optional-sdk-token> \
./run-e2e.sh --server <polaris-host>:8091
```

指定其他场景或运行全部场景：

```bash
./run-e2e.sh \
  --server <polaris-host>:8091 \
  --only agentscope/a2a,agentscope/a2a-auto-discovery \
  --timeout 600

./run-e2e.sh \
  --server 172.16.0.23:8091 \
  --namespace polaris-python-integration \
  --all
```

默认只选择 `agentscope/a2a-auto-discovery`，不会创建任何 fixture。使用
`--all` 或选择依赖 Skill/MCP 的 case（例如 `agentscope/mcp`、
`agentscope/skill`、`agentscope/runtime`、`agentscope/agent_service`）时，
脚本会先调用 `integration/cloud/fixtures.py` 在目标 namespace 准备并校验：

1. 一个已发布、可通过 SDK 读取和下载 ZIP 的多文件 Skill。
2. 一个带 `EXTENDED_METADATA_SKILL` 挂载元数据和健康实例的 `AI_AGENT` 服务，
   并把服务名导出为 `POLARIS_AGENT_SERVICE`。
3. 一个带健康 MCP 实例和 Service Contract 的 `MCP_SERVER` 服务，并把服务名
   导出为 `POLARIS_MCP_SERVICE`；契约包含一个启用 Tool 和一个禁用 Tool。

创建的 Skill 名称写入 `POLARIS_SKILL_NAME`，版本写入
`POLARIS_SKILL_VERSION`。fixture 名称带 UTC 时间和随机后缀，服务/技能记录
`polaris.python.ai.e2e.owner` 与 `fixture_id` 归属元数据。`run-e2e.sh` 把
创建的资源记录在 `cloud-runs/<run-id>/fixtures.json`，验证结束后（包括验证
失败）自动删除；准备阶段失败时不会启动验证，并会清理已创建的部分资源。

已有的外部资源不会被覆盖或删除：

| 变量 | 行为 |
| --- | --- |
| `POLARIS_SKILL_NAME` | 复用该已发布 Skill；挂载场景会读取其 active version 或 `POLARIS_SKILL_VERSION` |
| `POLARIS_AGENT_SERVICE` | 复用已有挂载 Skill 的 AI Agent 服务，不创建也不删除 |
| `POLARIS_MCP_SERVICE` | 复用已有 MCP 服务，不创建也不删除 |

`--no-prepare-fixtures` 关闭自动准备；`--prepare-fixtures` 强制准备。
`--fixture-timeout` 设置单个 fixture 的可见/可下载/可发现等待时间，默认
`60` 秒。验证未上线功能时仍建议保留默认的自动发现场景。

也可以在运行 `verify_e2e.sh` 前单独准备 fixture：

```bash
./fixtures.sh prepare \
  --server 172.16.0.23:8091 \
  --namespace polaris-python-integration \
  --state /tmp/polaris-fixtures.json \
  --env-file /tmp/polaris-fixtures.env
set -a; source /tmp/polaris-fixtures.env; set +a
POLARIS_SERVER_ADDRESS=172.16.0.23:8091 \
POLARIS_E2E_NAMESPACE=polaris-python-integration \
  ./integration/verify_e2e.sh
./fixtures.sh cleanup --state /tmp/polaris-fixtures.json
```

以上 `./fixtures.sh` 命令在解压后的部署包根目录执行，会使用包内 Python
运行时；在仓库 checkout 中可执行
`./integration/cloud/fixtures.sh ...` 或
`.venv/bin/python integration/cloud/fixtures.py ...`。

常用环境变量：

| 变量 | 作用 |
| --- | --- |
| `POLARIS_E2E_NAMESPACE` | 默认 `polaris-python-ai-integration`，不能使用 `default` |
| `POLARIS_TOKEN` | SDK 连接层鉴权 |
| `POLARIS_SERVICE_TOKEN` | 注册、心跳和反注册的服务级 token |
| `POLARIS_E2E_SERVICE_TOKEN` | E2E service token，优先于 `POLARIS_SERVICE_TOKEN` |
| `POLARIS_CONSOLE_ADDRESS` | 管理端地址；默认使用注册中心 host 的 `8090` |
| `POLARIS_SKILL_SERVER_ADDRESS` | Skill gRPC 地址；fixture 准备与示例默认使用同主机 `8094` |
| `POLARIS_E2E_CONFIG` | 可选 `polaris.yaml` 绝对路径 |
| `CLOUD_PYTHON` | 指定包运行时使用的 Python |

脚本只在 `environment.txt` 中记录 token 是否设置，不记录 token 内容。

## 运行产物

每次运行创建：

```text
cloud-runs/<run-id>/
├── manifest.json
├── environment.txt
├── run.log
├── summary.json
├── analysis.txt
├── fixtures.json
├── fixtures.env
├── fixtures-prepare.log
├── fixtures-cleanup.log
├── fixtures-sdk/
├── logs/
│   └── agentscope/a2a-auto-discovery/verify-e2e-.../
└── runtime-records/
```

`summary.json` 汇总每个 case 的退出码、超时和中断状态。建议排查顺序：

1. `analysis.txt`
2. `summary.json`
3. case 下的 `result.json`
4. `verification.log`
5. `console.log`
6. `polaris/log/ai/a2a/`
7. `polaris/backup/`

`run-e2e.sh` 结束后默认自动生成：

```text
cloud-runs/<run-id>-logs.tar.gz
cloud-runs/<run-id>-logs.tar.gz.sha256
```

## 清理

场景会反注册 Provider 实例，但默认保留远端服务对象和运行产物。需要清理
本次明确归属的资源时执行：

```bash
./cleanup.sh --dry-run --delete-services
./cleanup.sh --force --delete-services
```

只有带 `--delete-services` 时才会删除远端服务；脚本会重新核对注册中心、
管理端、namespace、service ID 和实例归属。

`run-e2e.sh` 自动准备的 fixture（Skill、带挂载元数据的 AI Agent 服务、
MCP 服务及其 Service Contract 与实例）不属于上面的通用服务清理范围，会在
每次运行结束时按 `fixtures.json` 精确删除。如运行被强制中断，可使用该次
运行的 `fixtures.json` 手工清理：

```bash
./fixtures.sh cleanup --state cloud-runs/<run-id>/fixtures.json
```

清理前会再次核对资源归属；外部传入的 `POLARIS_SKILL_NAME`、
`POLARIS_AGENT_SERVICE`、`POLARIS_MCP_SERVICE` 不会出现在
`fixtures.json` 的 `created` 中，因此不会被删除。若删除失败，脚本返回非零
并把错误写入 `fixtures.json` 的 `cleanup.errors`，重新执行同一命令即可重试。

## 日志回传与本地导入

云端手动打包：

```bash
./pack-logs.sh --run-dir cloud-runs/<run-id>
./pack-logs.sh --all
```

下载后在本机执行：

```bash
scp <user>@<cloud-host>:~/cloud-runs/<run-id>-logs.tar.gz \
    <user>@<cloud-host>:~/cloud-runs/<run-id>-logs.tar.gz.sha256 .
sha256sum -c <run-id>-logs.tar.gz.sha256
./integration/cloud/import-logs.sh ./<run-id>-logs.tar.gz
```

必须同时拷贝 `.tar.gz` 和 `.sha256` 并先校验；只拷贝 tar 文件时，传输中断会留下
截断的 gzip，导入脚本会报告 `invalid or truncated log archive`。

默认解压到：

```text
integration/.logs/imported/<archive-name>/
```

导入脚本会校验相邻 `.sha256`，拒绝绝对路径、`..` 路径和链接，并刷新
`analysis.txt`。

## 源码包模式

`--without-runtime` 只携带源码、两个本地 wheel 和锁定的第三方依赖清单。
云端首次运行时，`run-e2e.sh` 会用 `uv` 创建 `.venv`，安装第三方依赖，再以
`--no-deps` 安装两个本地 wheel。这样可以保留 feature 分支 SDK，而不依赖
已发布的 `polaris-python` 版本约束。

运行时包不需要云端访问 PyPI；源码包模式需要 `uv` 和依赖源。
