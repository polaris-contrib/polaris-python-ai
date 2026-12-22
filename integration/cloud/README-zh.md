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

./run-e2e.sh --server <polaris-host>:8091 --all
```

`--all` 会运行全部 AgentScope case，其中 Skill、MCP 等场景可能需要额外的
fixture 环境变量。验证未上线功能时建议保留默认的自动发现场景。

常用环境变量：

| 变量 | 作用 |
| --- | --- |
| `POLARIS_E2E_NAMESPACE` | 默认 `polaris-python-ai-integration`，不能使用 `default` |
| `POLARIS_TOKEN` | SDK 连接层鉴权 |
| `POLARIS_SERVICE_TOKEN` | 注册、心跳和反注册的服务级 token |
| `POLARIS_E2E_SERVICE_TOKEN` | E2E service token，优先于 `POLARIS_SERVICE_TOKEN` |
| `POLARIS_CONSOLE_ADDRESS` | 管理端地址；默认使用注册中心 host 的 `8090` |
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
