# V2 独立运行与恢复

独立服务使用 FastAPI 入口 `v2_mcp:app`，提供 `/mcp`、`/api/health` 和受保护的报告下载。完整项目同时保留已有 Web 和 V2 Web 入口，独立部署上下文仅包含成本服务及组件。V2 设置自己的代码、状态、凭据和端口；本地示例使用 127.0.0.1:18779。

## 部署上下文

在仓库根目录执行。输出路径必须是新目录。

```bash
python deploy/v2/build_context.py .runtime/cloud-context
```

`CONTEXT_MANIFEST.json` 记录被列入上下文的每个文件及 SHA-256。构建上下文包括通用核心、独立 MCP、操作脚本、声明式内置插件及全新行业的合成样例。真实数据、历史模板、用户私有工作区、旧缓存、历史日志和 Git 历史应由保留这些资料的系统独立管理。发往云端前依照 DATA_NOTICE 和 THIRD_PARTY_NOTICES 核实代码和组件许可与目标用途。

## 已授权 Linux 主机

1. 将核准的上下文存为 `/opt/ict-cost-v2/source`，创建专用非登录账号 `ict-cost-v2`。用批准的 CPython 3.13 补丁版本建立 `/opt/ict-cost-v2/.venv`。应用源和虚拟环境由运维账号管理，授予服务账号读、执行权限。
2. 执行 `/opt/ict-cost-v2/.venv/bin/python -m pip install --only-binary=:all: -r /opt/ict-cost-v2/source/deploy/v2/requirements.lock` 并运行 `pip check`。宿主机需要系统已有或授权安装的 Noto CJK 字体以正常显示中文图表。
3. 在受保护目录执行 `python deploy/v2/bootstrap_token.py /root/ict-cost-v2-seed acceptance read write export`。通过安全渠道保存其中的 `bearer.txt`，以权限 0640 将 `token-hashes.json` 安装至 `/etc/ict-cost-v2`，属主 root、属组 ict-cost-v2。按 `runtime.env.example` 填写路径和实际的精确主机名，把 `runtime.env` 设置为 0640。运行账号应能访问环境及哈希文件。
4. 安装 `cost-v2.service` 后，执行 `systemctl daemon-reload` 和 `systemctl enable --now cost-v2.service`。使用 `systemctl status cost-v2.service` 和 `journalctl -u cost-v2.service` 检查启动与脱敏审计。运维监控检查健康响应版本、应用错误率、拒绝访问、操作超时、可用磁盘和最近备份时长。基线和新服务可同时运行。
5. 安装外部访问需要使用经授权的已有域名、服务器和 TLS 配置。将 `Caddyfile.example` 合入已有 Caddy 站点，由既有服务配置提供 `COST_V2_DOMAIN`。先验证配置并查看端口占用，然后仅重载该反代配置。应用端口保留在 loopback，安全组按授权放行 HTTPS。应用内按凭据限流，与单实例运行模型配套。
6. 用 `python deploy/v2/verify_endpoint.py https://<已授权域名> --bearer-file <受保护文件>` 检查严格 TLS、匿名拒绝、握手协议、工具清单、输入校验及结构化工具输出。本机隔离验证可用 `http://127.0.0.1:18779`。

两个 V2 工作区的隔离由 token 哈希记录的 `tenant` 决定。服务端按 `read`、`write`、`export` 限制工具权限。租户复用同一 bearer 会共享工作区。轮替时生成新凭据、原子替换哈希映射、更新 AgentArts 密钥引用，再撤销原记录。HTTPS 证书有效性及工作流凭据绑定需要在部署后单独验证。

## MCP 回包兼容配置

默认提供 MCP 结构化回包（`structuredContent`）。要复现 AgentArts 联调时的回包方式，在服务环境中设置 `COST_V2_MCP_COMPACT=1` 并启动隔离实例。12 个工具的输入参数保持一致，回包使用 MCP 文本内容中的 JSON。 `list_plugins` 只返回插件的 ID、版本、名称、描述、行业域、清单版本和引擎接口版本。完整字段和规则仍由 `get_plugin_schema` 返回。

可用以下命令检查紧凑模式的健康状态、鉴权、工具清单和回包。依赖 `structuredContent` 的既有验收脚本应在默认模式下运行。

```bash
python deploy/v2/verify_endpoint.py https://cost-v2.example.invalid \
  --bearer-file /path/to/bearer.txt --compact
```

## 插件配置

`plugin-builtin` 作为首启时的合成示例配置。新行业 Venue Operations 使用独立的 `plugin-examples/venue-operations/manifest.json`。带服务账号的环境执行以下命令，其中 `<registry>` 是领域插件注册目录，版本值读取 manifest。

```bash
export PYTHONPATH="$PWD/scripts:$PWD/server"
python -m cost_workbench_v2 --root <registry> discover plugin-examples
python -m cost_workbench_v2 --root <registry> install plugin-examples/venue-operations/manifest.json
python -m cost_workbench_v2 --root <registry> enable venue-operations <version>
python -m cost_workbench_v2 --root <registry> history
```

## 备份、恢复及回退

1. 先校验正在操作的实例和状态目录。以计划窗口暂停 V2 服务，运行 `python deploy/v2/state_backup.py backup /var/lib/ict-cost-v2 /受保护备份目录/v2-<时间戳>.tar.gz` 后恢复 V2 服务。冷备包括注册库、工作区、快照及导出文件。独立记录输出的 SHA-256，按账号用途加密存放备份和凭据。哈希配置及反代配置按其权限另外备份。
2. 使用 `state_backup.py restore <archive> <new-directory> <sha256>` 恢复到未使用目录，在隔离端口用同一 V2 代码和适用的测试凭据检查数据集、快照版本、导出文件哈希及另一租户拒绝。恢复脚本要求校验归档哈希、文件类型和相对路径。实例仍运行时避免备份 SQLite 及文件的一致性风险。
3. 正式切换使用已验证的备份或新状态根，保留现状副本。回退时恢复反代到经过验证的上一个版本和相应状态，验证版本及数据后才结束切换。

## 容器候选

用经审核的上下文构建。SWR 基础版镜像仓库的账户权限、地区、平台认证及持久化都需要另行核实。

```bash
docker buildx build --platform linux/arm64 --provenance=false --sbom=false \
  --load -t ict-cost-v2:2.0.0 -f deploy/v2/Dockerfile .
docker image inspect ict-cost-v2:2.0.0 --format '{{.Os}}/{{.Architecture}}'
```

上述构建从 `cloud-context` 执行。Dockerfile 默认使用固定 digest 的 CPython 3.13.18 多架构镜像。为对照 3.13.16 历史锁，可额外传入 `--build-arg PYTHON_BASE=python:3.13.16-slim-bookworm@sha256:73aa5faee130c60da030e105ec971ccf57473fbd22ce73bd6fc9ba99a40b838d` 后分别验证。CI 验收应保存实际镜像 digest、执行环境的 `uname -m`、`python --version`、`pip check` 和 MCP 实测。候选容器使用 UID 10001，监听 8000，启动时要求设置允许的 Host 及外部凭据。容器复用已有持久卷时应保证 UID 10001 的写权限。平台沙箱的默认本地文件系统仅用于临时状态。

一般容器通过只读挂载注入 `COST_V2_MCP_TOKENS` 指向的文件。受管运行时如无密钥文件挂载，可将专用测试 token 的**哈希映射**注入 `COST_V2_MCP_TOKEN_HASHES_JSON`，启动器会在容器内创建私有文件；原始 bearer 另行置于调用方的秘密配置。任何上传以账户授权和安全策略为前提。

## 本地 Linux 演练命令

运行工作目录、应用目录和 V2 私有状态分别提供给独立启动脚本。先在运行目录准备 secret（包含 token-hashes.json 和 bearer.txt）、专用 Python 环境与 plugin registry，再在已有空闲端口演练。脚本在停止前检查所记录进程的可执行文件、工作目录和入口。

```bash
bash deploy/v2/run_isolated_linux.sh start "$run" "$source" "$state" 18779 "$run/.venv/bin/python"
"$run/.venv/bin/python" deploy/v2/venue_acceptance.py http://127.0.0.1:18779 \
  --bearer-file "$run/secret/bearer.txt" --receipt-out "$run/evidence/venue.json"
bash deploy/v2/run_isolated_linux.sh stop "$run" "$source" "$state" 18779 "$run/.venv/bin/python"
```

重启后与恢复后使用 venue_acceptance.py 的 `--receipt-in` 模式重读原快照，验证下载仍与原文件摘要匹配。口令和哈希映射在 archive 状态路径之外。
