# V2.0.0 本地运行和复测

## 仓库目录

- scripts/cost_workbench_v2 包含插件 SDK、SQLite 注册中心、统一工作区服务和版本化数据记录。
- 「插件核算」是 V2 的工作台入口。内置配置和合成示例分别位于 plugin-builtin 和 plugin-examples。
- AgentArts 工作流、提示词与凭据配置见 [AgentArts 接入](AGENTARTS.md) 和 [部署操作](../../deploy/v2/README.md)。
- V1 数据和快照继续由兼容接口访问。新 Web 工作区与 MCP 凭据有独立的私有数据目录。

## 启动 Web

在仓库根目录执行。验证环境为 Linux x86_64 CPython 3.13.16。

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-v2.txt
python -m pip check
export LLM_WIKI_DATA="$PWD/.runtime/web-data"
export COST_V2_PLUGIN_ROOT="$PWD/.runtime/plugin-registry"
export PYTHONPATH="$PWD/scripts:$PWD/server"
python -m uvicorn app:app --host 127.0.0.1 --port 18781
```

访问 http://127.0.0.1:18781/#plugins。注册本地测试账号。选择插件后查看所需文件、字段映射和规则。按逻辑名称上传 CSV，验证后导入，再核算、比对、追溯及导出。普通用例使用声明式插件和合成数据。

## 安装与管理行业插件

在具备插件目录写权限的运维账户下执行。plugin-examples/venue-operations 是外部插件包，主干自动发现命令仅读取 manifest.json。

```bash
python -m cost_workbench_v2 --root "$COST_V2_PLUGIN_ROOT" discover plugin-examples
python -m cost_workbench_v2 --root "$COST_V2_PLUGIN_ROOT" enable venue-operations 1.0.0
python -m cost_workbench_v2 --root "$COST_V2_PLUGIN_ROOT" list
python -m cost_workbench_v2 --root "$COST_V2_PLUGIN_ROOT" history
```

也可用 install 指向一份清单。upgrade 选择已安装的更高版本，rollback 回到上一活动版本，disable 停止新计算。版本内容一经登记不可覆盖。确认依赖版本、规则及目标数据变化后再启用新的生产版本。

## 编写插件

1. 用稳定 ID 和三段式版本号撰写清单，按照 [清单结构](plugin-manifest.schema.json) 声明插件、行业、模型接口、条件和依赖。
2. 已识别的单张成本台账用 mapped_csv。schema.columns 映射字段，row_identity 按来源确定唯一凭证，allocation_rules 明确分摊方式、阶段、动因和舍入。预算、标准、币种和生效日期由规则声明。
3. 多源业务包用 source_bundle 的 raw_composite v4 规则。声明精确的逻辑文件集合、期间、币种和认定口径，并提供输入文件及业务视图规则。业务账必须先完成收入成本口径及资产和结算的识别。
4. 只有设置 allow_user_schema 的插件接受调用者覆盖规则。运行器将插件身份、版本、业务范围和内容校验编入数据集及快照。会计上的无法确认部分通过 contract.limitations 披露。平台对声明式规则、文件和输入进行校验。
5. 分别准备合成输入、独立预期和失败用例。预期至少覆盖累计金额、分摊、期初期末或预算差异、输入缺漏和重复、源凭证。复用现有平台运行器后核对四种报告格式、图表、版本和快照修订。
6. 演出场馆样例完全通过清单和独立表格接入。可用 plugin-examples/venue-operations/ledger.csv 复算 oracle.json 所列预期。规则和配置须由业务人员审核。

## 运行 MCP 和复测

部署文档提供受控令牌生成、HTTPS 入口、单实例运行、状态备份和恢复说明。开发环境可用 scripts/v2_acceptance.py 启动临时环回实例，使用 MCP 官方客户端调用六种合成用例并校验导出摘要。该脚本自行生成一次性本地凭据。

```bash
python scripts/triad_regression.py --evidence .runtime/evidence/retest
python scripts/v2_acceptance.py --evidence .runtime/evidence/retest-mcp
```

V1 两项文档测试需要 Pandoc；新 V2 PDF 由 ReportLab 生成。部署图表需安装中文字体。可设置 COSTING_CJK_FONT 为系统 TTF/TTC 的绝对路径，中文字体与源资料均保留各自许可边界。
