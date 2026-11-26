# 华为云 AgentArts 接入及验收

参赛试运行使用西南-贵阳一（`cn-southwest-2`）。本页给出可复用配置，目标账户的区域、权限与免费额度以控制台实时状态为准。

## 路线与费用

| 路线 | 前置条件 | 用途与费用核对 |
| --- | --- | --- |
| 自定义 MCP，Streamable HTTP | AgentArts 可访问的自管运行主机、持久化存储和 HTTPS 域名 | 优先复用同一主机的 FastAPI MCP 与报告下载。在云端先检查 ECS、盘、域名、公网带宽和现有服务预算。若需新增资源，按实际规格、时长、网络方式和区域确认报价，并取得授权。核对自定义 MCP、本次模型调用及关联服务的计费方式。 |
| AgentArts 运行时托管 MCP | 可用运行时额度，同区 SWR 基础版，真实 ARM64 镜像，验证持久化与双层认证 | 运行时消耗 CPU 和内存 CU，SWR 费用按目标区域、版本和实际订阅核对。正式业务的跨会话状态需经验证的外部后端或挂载与并发方案。 |
| UVX | 可被运行环境安装的 Python 包，当前受控包源可用，服务数据库和报告持久化另有可靠入口 | UVX 在 AgentArts 中启动 Stdio 进程，适合代理型 MCP 的原型。应另外验证安装、联网、重启后上下文和凭据隔离。 |
| 隔离实例和 AgentArts 预览 | 隔离测试实例，以及账户可用的调测额度 | 本地可以独立验证 Web/MCP。可达的受控 HTTPS 就绪后才能在 AgentArts 预览验证这条业务链路。|

实际控制台先核对资源与订阅、SWR、ECS、磁盘、OBS、适用的模型额度、KMS 与余额/代金券。华为官方文档列出体验版基础限额 20 CU，预置模型调测和试运行默认赠送 2,000,000 tokens；平台赠送模型额度不适用已发布应用的 API 调用。某些官方开通说明还记载已有体验版升级会自动开通 CU 按需计费，因此以当前账户的订阅、按需状态及账单为准。受管运行时可按 1 CU/(vCPU·h) 和 0.1 CU/(GiB·h) 折算，人民币费用以本账户规格和计费页面为准。KMS 默认加密调用有免费额度，模型、日志、存储和公网资源可能另收费。本路线不依赖新增收费数据库。 [开通与版本](https://support.huaweicloud.com/qs-agentarts/agentarts_04_0000.html) · [计费项](https://support.huaweicloud.com/price-agentarts/agentarts_08_0003.html) · [模型额度](https://support.huaweicloud.com/lowcode-agentarts/agentarts_05_0186.html) · [SWR产品费用](https://support.huaweicloud.com/productdesc-swr/swr_03_0001.html)

托管 MCP 的官方规格为 ARM64、`0.0.0.0:8000/mcp`、无状态 Streamable HTTP，并允许平台插入 `Mcp-Session-Id`。AgentArts 托管网关的 API Key 自身使用 `Authorization: Bearer`，与应用当前的授权头重名。若转向托管路径，需在登录后验证网关转发、独立的应用凭据传递、持久化和报告的可用授权入口。受管运行时的沙箱可能回收或扩容；会话存储、SFS Turbo 和 OBS 的语义各异，需按实际授权方案验证。 [托管规格](https://support.huaweicloud.com/highcode-agentarts/agentarts_10_069.html) · [调用托管 MCP](https://support.huaweicloud.com/highcode-agentarts/agentarts_10_067.html) · [运行时存储](https://support.huaweicloud.com/highcode-agentarts/agentarts_10_124.html)

## 配置和工具连接

1. 进入同区目标空间，确认已开通、有创建 MCP、任务工作流和多智能体的权限。创建可独立识别的合成验收空间或应用版本，检查关联服务的计费和权限之后再提交。
2. 在 MCP 自定义接入界面配置项目名 `cost-workbench-v2`，传输 `Streamable HTTP`，URL 为经授权的 `https://<业务域名>/mcp`，请求头按实际表单设置 `Authorization: Bearer <租户密钥>`。凭据在平台专用鉴权字段和部署密钥存储中录入。MCP 使用专用合成验收租户；真实多用户发布需每个工作区单独配置凭据，或验证由已登录用户身份建立租户凭据绑定。
3. 保存并调试工具，确认 `list_plugins`、`get_plugin_schema` 的 JSON 内容。使用紧凑回包时，读取 MCP 文本内容中的 JSON。记录环境、时间、MCP 协议版本、服务版本及调试 ID。浏览器截图应遮蔽头字段、密钥、真实业务数据和身份信息。 [自定义接入](https://support.huaweicloud.com/lowcode-agentarts/agentarts_05_0136.html) · [配置 MCP 工作流节点](https://support.huaweicloud.com/lowcode-agentarts/agentarts_05_0139.html)

## 实际试运行

参赛草稿曾通过外部自管 MCP 完成一次新合成场馆账本的全流程试运行。工作流验证了插件选择、校验导入、核算、审核、追溯和 Word 报告生成。平台记录 21 个成功节点，源站记录 11 次成功 MCP 调用。试运行使用控制台体验版的 DeepSeek-V4.1-Flash-1017 解释核算结果。浏览器端报告下载、正式发布和云托管仍需验收。

恢复接入时同时调整了外部转发链路和 MCP 回包。服务支持可选的 `COST_V2_MCP_COMPACT=1` 配置，便于复现当时的文本 JSON 回包与插件摘要。当时的排查记录尚未确认历史超时的单一原因。部署参数见 [独立运行说明](../../deploy/v2/README.md)。

## 可复现编排

使用 `deploy/v2/agentarts.blueprint.json` 作人工配置规格。工作流平台原生导出由应用在控制台创建后生成。把用户请求识别与解释交给模型，MCP 确定性核算走固定顺序。先在任务型工作流录入原始 UTF-8 CSV 字符串，并用工具检查；原始文件上传接入时用受控解析插件或前端将 UTF-8 CSV 映射到工作流的 `files` 对象。保留逗号、引号、换行和原始数字。每个文件的逻辑名来自插件 Schema。整个文档解析或下载环节需按合成样例实测。 [开始节点输入](https://support.huaweicloud.com/lowcode-agentarts/agentarts_05_0060.html) · [文件调试](https://support.huaweicloud.com/lowcode-agentarts/agentarts_05_0051.html)

1. 创建 `cost-intake-calculate` 工作流，为数据接入和核算子智能体服务。工具依次为 `list_plugins`、`get_plugin_schema`、`validate_input`、`import_dataset`、`run_cost_analysis`。在 `validate_input.valid`、`ledger_reconciled` 和 `allocations_reconciled` 均为真时继续。未知插件、多候选冲突、缺字段和校验错误均退回补充数据。导入调用携带由客户端生成、重试时保留的 `idempotency_key`。计算返回 `analysis_id` 与 `revision` 后保存，异步/超时恢复时用已保存标识查询。
2. 创建 `cost-review-report` 工作流，为审核、解读和报告子智能体服务。固定传入同一 `analysis_id` 与 `revision`，依次读取 `get_analysis_result`、`analyze_variance`、`detect_anomalies`、`trace_evidence`。审核余额、分摊、覆盖状态及凭证。仅审核通过时调用 `export_report`，输出报告哈希和租户认证下载路径。审核异常时返回证据编号和阻塞原因，优先展示可验证的实际数据。
3. 为一次完整核算建立 `cost-full-run` 工作流，用平台子工作流节点连接两阶段，对外统一返回状态、快照标识、金额依据、风险提示和报告文件标识。必要时将审核和解释分成条件节点，按用户所需报告格式调用一次。角色分工和工作流版本使用同一快照契约。
4. 创建多智能体应用 `ict-cost-controller-v2`。将完整流程和复核流程配置为子智能体意图，添加已发布的工作流版本，配置主控提示词和路由。测试只核算、只复核已有快照、补资料、单次完整业务的路由。参赛方案使用经授权的 Flash 模型。在当前工作空间核对实际模型标识和可用额度后再预览，或者先调试无模型 MCP 节点。知识库以 [合成验收知识库](AGENTARTS_KNOWLEDGE.md) 为起点，收录项目规范、字段字典和合成样例口径说明。
5. 在试运行中确认平台能建立稳定的节点变量映射和工具凭据传递。提交不可变应用版本，按实际授信或获准的外部模型配置 API 发布，再用受控制的调用凭据验证 API。保存可复用的工作流和多智能体导出，定位发布渠道和实际调用 ID。 [多智能体配置](https://support.huaweicloud.com/lowcode-agentarts/agentarts_05_0106.html) · [查看试运行调用链](https://support.huaweicloud.com/lowcode-agentarts/agentarts_05_0107.html) · [多智能体发布 API](https://support.huaweicloud.com/lowcode-agentarts/agentarts_05_0108.html)

## 云端证据

| 用例 | 需保存的实际证据 | 验收核对 |
| --- | --- | --- |
| 已有行业示例 | 一个内置插件的合成输入、Schema、实际工具调用链 | 数据导入和因素分摊通过；金额与合成输入的独立预期相符；期间费用、资产和现金边界清楚。 |
| 全新行业 | `plugin-examples/venue-operations` 的清单、注册历史、原始账簿、oracle、工具返回 | 以原核心完成独立接入、分摊、预算和标准差异、异常、凭证及下载。 |
| 自定义数据 | `generic-csv` 的用户配置和一个合法自定义 CSV，再提交一个缺字段变体 | 有效数据形成新快照；无效数据被拒绝且工作区无新导入。 |
| 认证及并发 | 无凭据、读范围凭据、两个独立租户、并发及超时的返回状态和请求 ID | 未认证被拒；跨租户快照和制品不可读；超时后的重试保持相同导入键。 |
| 重启及恢复 | 启动日志、健康检查实测、重启前后同一快照的修订号和制品 SHA-256 | 重启可读、恢复可读，报告以及工件哈希一致。 |

每次完整业务验证记录 AgentArts 调度轨迹和业务端审计请求 ID，下载真实文件并比对服务计算快照。金额正确、鉴权正确、持久化、数据隔离及云端可达性分别以各自对应的实测为准。
