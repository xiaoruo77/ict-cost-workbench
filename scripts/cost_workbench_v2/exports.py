"""Workbook and portable PDF rendering of sealed costing snapshots."""
from __future__ import annotations

import itertools
import json
import os
from pathlib import Path
import re
import tempfile
from xml.sax.saxutils import escape

import costing_outputs
from .model import cost_totals

_XLSX_MAX_TEXT = 32767
_XML_CONTROL = re.compile(r"[\x00-\x08\x0B-\x0C\x0E-\x1F]")


def _text_value(value):
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, str):
        value = _XML_CONTROL.sub(lambda match: "\\u%04x" % ord(match[0]), value)
        # Keep continuation data in the JSON output. A cell cannot store more.
        if len(value) > _XLSX_MAX_TEXT:
            value = value[:_XLSX_MAX_TEXT - 20] + "… 完整值见 JSON"
    return value


def _workbook(snapshot, destination):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    workbook.remove(workbook.active)
    result, context = snapshot["result"], snapshot["context"]
    model = result.get("platform_contract", {})

    def sheet(title, headers, rows):
        tab = workbook.create_sheet(title)
        tab.append(headers)
        widest = [len(value) for value in headers]
        for row_number, row in enumerate(rows, 2):
            for index, value in enumerate(row, 1):
                value = _text_value(value)
                cell = tab.cell(row_number, index, value)
                if isinstance(value, str):
                    cell.data_type = "s"   # User values remain strings even if they start with '='.
                    widest[index - 1] = max(widest[index - 1], min(60, len(value)))
                cell.alignment = Alignment(vertical="top", wrap_text=True)
        for cell in tab[1]:
            cell.fill = PatternFill("solid", fgColor="0F625D")
            cell.font = Font(color="FFFFFF", bold=True)
        for index, width in enumerate(widest, 1):
            tab.column_dimensions[get_column_letter(index)].width = min(65, max(13, width + 3))
        tab.freeze_panes = "A2"
        tab.auto_filter.ref = tab.dimensions

    sheet("汇总", ["指标", "值"], [
        ("分析编号", snapshot["analysis_id"]), ("结果修订", snapshot["revision"]),
        ("数据集", context["dataset_label"]), ("核算期间", result["period"]),
        ("情景", result["scenario"]), ("币种", result["currency"]),
        ("插件", result["plugin_id"]), ("插件版本", model.get("plugin_version")),
        ("模型版本", model.get("model_version")), ("计算规则", model.get("calculation_rule_version")),
        ("配置校验值", model.get("configuration_sha256")),
        ("金额精度", "金额保留十进制文本原值，避免电子表格截断有效数字。"),
        *result["totals"].items(), *model.get("cost_classification", {}).items(),
        ("总账守恒", result["ledger_reconciled"]), ("分摊完成", model.get("allocations_reconciled")),
        ("假设", model.get("assumptions")), ("已知限制", model.get("limitations")),
    ])
    fields = ("object_id", "name", "kind", "quantity", "quantity_unit", "total_cost", "unit_cost",
              "direct_cost", "indirect_cost", "fixed_cost", "variable_cost", "revenue", "unallocated_cost")
    sheet("成本对象", list(fields), (
        [{**row, **cost_totals(row)}.get(key) for key in fields]
        for row in result["objects"]
    ))
    sheet("成本构成", ["成本对象", "成本项目", "金额"], (
        (row["object_id"], item, value)
        for row in result["objects"] for item, value in row["cost_structure"].items()
    ))
    allocation_fields = ("event_id", "stage", "pool_id", "from_object", "to_object", "amount",
                         "driver_id", "formula", "rounding_method")
    sheet("分摊", list(allocation_fields), (
        [row.get(key) for key in allocation_fields] for row in result["allocations"]
    ))
    benchmark_fields = ("object_id", "scenario", "actual_cost", "benchmark_cost", "variance", "variance_pct")
    sheet("实际与基准", list(benchmark_fields), (
        [row.get(key) for key in benchmark_fields] for row in result["benchmarks"]
    ))
    standard_fields = ("object_id", "element_id", "standard_quantity", "standard_rate", "actual_cost",
                       "price_variance", "usage_variance", "total_variance")
    sheet("标准成本差异", list(standard_fields), (
        [row.get(key) for key in standard_fields] for row in result["standard_variances"]
    ))
    sheet("质量与异常", ["代码", "对象", "说明", "数值", "阈值"], (
        [row.get(key) for key in ("code", "object_id", "message", "value", "threshold")] for row in result["quality"]
    ))
    sheet("原始凭证", ["证据编号", "来源", "字段", "选择器", "核对状态", "SHA-256", "记录或配置"], (
        [ev.get(key) for key in ("evidence_id", "source_uri", "field", "selector", "status", "sha256")]
        + [ev.get("rows") or ev.get("mapping") or ev.get("text")]
        for ev in snapshot["evidence"]
    ))
    detail = {key: result[key] for key in ("recognition", "business_views", "coverage") if result.get(key)}
    if detail:
        sheet("会计口径与控制", ["模块", "字段", "值"], (
            (section, key, value) for section, fields in detail.items() for key, value in fields.items()
        ))
    workbook.save(destination)


def _pdf(snapshot, destination):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Image, LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

    from reportlab.pdfbase.ttfonts import TTFError

    override = os.environ.get("COSTING_CJK_FONT")
    embedded_fonts = [Path(path) for path in (
        override, "C:/Windows/Fonts/NotoSansSC-VF.ttf",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    ) if path]
    font = "CostingChinese"
    registered = pdfmetrics.getRegisteredFontNames()
    if font not in registered:
        for path in embedded_fonts:
            if not path.is_file():
                continue
            try:
                candidate = TTFont(font, str(path))
            except (OSError, TTFError):
                continue
            if all(ord(char) in candidate.face.charWidths for char in "成本CNY012."):
                pdfmetrics.registerFont(candidate)
                break
        else:
            font = "STSong-Light"
            if font not in registered:
                pdfmetrics.registerFont(UnicodeCIDFont(font))
    pale = colors.HexColor("#E9F4F2")
    ink = colors.HexColor("#172B29")
    accent = colors.HexColor("#0F625D")
    base = ParagraphStyle("CostReport", fontName=font, fontSize=9.5, leading=14,
                          textColor=ink, wordWrap="CJK", alignment=TA_LEFT, spaceAfter=4)
    heading = ParagraphStyle("CostHeading", parent=base, fontSize=13, leading=19,
                             textColor=accent, spaceBefore=9, keepWithNext=True)
    title = ParagraphStyle("CostTitle", parent=heading, fontSize=18, leading=25)
    cell_style = ParagraphStyle("CostCell", parent=base, fontSize=8, leading=12, spaceAfter=0)
    doc = SimpleDocTemplate(str(destination), pagesize=A4, leftMargin=40, rightMargin=40,
                            topMargin=38, bottomMargin=40,
                            title=f"成本分析报告 {snapshot['analysis_id']}",
                            author="通用成本工作台")

    def paragraph(value, style=base):
        return Paragraph(escape(_XML_CONTROL.sub("", value)), style)

    def chart_flowables():
        for chart in costing_outputs._charts(snapshot, destination.parent):
            image = Image(str(chart["path"]))
            image._restrictSize(doc.width - 20, 260)
            story.extend((Spacer(1, 5), image, paragraph(chart["caption"])))

    story = []
    lines = snapshot["report"]["markdown"].splitlines()
    for table_rows, group in itertools.groupby(lines, key=lambda line: line.startswith("|")):
        if table_rows:
            rows = [line[1:-1].split("|") for line in group if not re.fullmatch(r"\|[|:\s-]+\|", line)]
            if not rows:
                continue
            width = max(len(row) for row in rows)
            column_width = (doc.width - 12) / width
            cells = [[paragraph(cell.strip(), cell_style) for cell in row] for row in rows]
            table = LongTable(cells, colWidths=[column_width] * width, repeatRows=1, hAlign="LEFT", splitInRow=1)
            table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), pale),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LINEBELOW", (0, 0), (-1, 0), 0.6, accent),
                ("LINEBELOW", (0, 1), (-1, -1), 0.2, colors.HexColor("#CED9D8")),
            ]))
            story.extend((table, Spacer(1, 6)))
        else:
            for line in group:
                if not line.strip():
                    continue
                if line.startswith("## 四、"):
                    chart_flowables()
                if line.startswith("# "):
                    story.append(paragraph(line[2:], title))
                elif line.startswith("##"):
                    story.append(paragraph(line.lstrip("# "), heading))
                else:
                    # Long configuration evidence can flow over more than one page.
                    story.append(paragraph(line))
    def footer(canvas, document):
        canvas.setFont(font, 8)
        canvas.setFillColor(ink)
        canvas.drawString(40, 22, "通用成本工作台　" + snapshot["analysis_id"])
        canvas.drawRightString(A4[0] - 40, 22, str(document.page))

    doc.build(story, onFirstPage=footer, onLaterPages=footer)


def export_report(snapshot, format, output_dir):
    if format in ("json", "md", "docx"):
        return costing_outputs.export_snapshot(snapshot, format, output_dir)
    if format not in ("xlsx", "pdf"):
        raise ValueError("format must be json, md, xlsx, docx or pdf")
    workspace = Path(tempfile.mkdtemp(prefix=snapshot["analysis_id"] + "-", dir=output_dir))
    destination = workspace / ("cost-report-" + snapshot["analysis_id"][:12] + "." + format)
    try:
        renderer = _workbook if format == "xlsx" else _pdf
        renderer(snapshot, destination)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return destination
