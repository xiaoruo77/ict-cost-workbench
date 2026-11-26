# 通用成本分析工作台

成本工作台通过行业插件定义输入、核算对象和分摊规则。导入账本后，可以核算、复核、追溯原始凭证，并按同一快照生成报告。核算可脱离模型运行，金额由确定性成本引擎计算。

当前主分支是 **V2.0.0 公开版**。[V1.0.0 公开快照](https://github.com/xiaoruo77/ict-cost-workbench/tree/v1.0.0-github)仍可访问。V2 增加了「插件核算」页面、插件注册与版本管理、新版报告导出和独立 MCP 服务。

## 本机运行

建议使用独立 Python 环境。依赖锁定以 Linux x86_64 / CPython 3.13 为基准。以下命令从仓库根目录运行。

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-v2.txt
export LLM_WIKI_DATA="$PWD/.runtime/web-data"
export COST_V2_PLUGIN_ROOT="$PWD/.runtime/plugin-registry"
python -m uvicorn --app-dir server app:app --host 127.0.0.1 --port 18781
```

打开[本机工作台](http://127.0.0.1:18781/#plugins)，注册本地测试账号，进入「插件核算」。选插件并查看字段规则，上传合成 CSV，校验后导入，再核算、查看差异、回查凭证和导出报告。V2 支持 JSON、Excel、Word 和 PDF。PDF 图表使用中文时需配置本机中文字体。

- [本地运行、插件安装和复测](docs/v2/START_HERE.md)
- [场馆合成账本及独立预期](plugin-examples/venue-operations/)
- [V2 设计、快照和工作区](docs/v2/AUDIT_AND_DESIGN.md)

如需使用原工作台的国民经济行业目录，可运行 `python scripts/setup_industry_catalog.py`。已有[国家统计局发布页](https://www.stats.gov.cn/sj/tjbz/gjtjbz/202302/t20230213_1902779.html)对应的附件 2 时，可用 `--from-file` 指定本地文件。

## MCP 与 AgentArts

独立服务通过 Streamable HTTP 提供 12 个工具，并提供鉴权报告下载。按[独立部署说明](deploy/v2/README.md)配置本机实例，查看[AgentArts 接入步骤和示例蓝图](docs/v2/AGENTARTS.md)。服务默认保留结构化工具回包，也可显式开启联调时使用过的紧凑回包格式。

参赛验收在华为云西南-贵阳一完成。AgentArts 通过受保护的 HTTPS 地址调用团队自管的 MCP 源站。工作流草稿用新合成场馆账本跑通选插件、导入、核算、审核、追溯和 Word 导出。历史试运行的 21 个工作流节点、11 次 MCP 调用均成功，账本核算额为 4,093.04 元。这里提供可自行配置的源码和蓝图。私有服务入口、运行状态、凭据及控制台应用由各部署环境单独管理。AgentArts 正式发布和华为云托管运行时仍待验收。

## 源码与数据范围

公开仓库包括项目代码、合成样例、通用部署模板和复测脚本。受限旧资料、内部报告模板、真实账簿和运行数据保留在原工作区。代码来源和依赖许可见 [DATA_NOTICE.md](DATA_NOTICE.md) 与 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。[RELEASE-SCOPE.json](RELEASE-SCOPE.json) 记录公开快照范围和文件摘要。
