# -*- coding: utf-8 -*-
"""Legacy compatibility implementation; original source materials are not included."""


























from __future__ import annotations

import sys
import math
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cost_core.numbers import as_decimal


def _plot_number(value: Any) -> float:
    """RF display values must become numeric data, never categorical y labels."""
    parsed = as_decimal(value.strip().rstrip("%") if isinstance(value, str) else value)
    return float(parsed) if parsed is not None else math.nan

# ---- 与看板一致的配色（同一套视觉语言，图放进文档里才对得上）----
C_INK = "#1C1917"
C_MUTED = "#78716C"
C_FAINT = "#A8A29E"
C_LINE = "#E7E5E4"
C_ACCENT = "#0F766E"
SERIES_COLORS = ["#0F766E", "#0891B2", "#F59E0B", "#6366F1", "#C2410C"]

# 中文字体候选。Windows 上 msyh(微软雅黑) 最稳；黑体作备选。
_FONT_CANDIDATES = [
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/NotoSansSC-VF.ttf",      # 微软雅黑
    "C:/Windows/Fonts/simhei.ttf",    # 黑体
    "C:/Windows/Fonts/simsun.ttc",    # 宋体
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",   # Linux
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "/mnt/c/Windows/Fonts/NotoSansSC-VF.ttf",
    "/mnt/c/Windows/Fonts/msyh.ttc",
    "/mnt/c/Windows/Fonts/simsun.ttc",
    "/System/Library/Fonts/PingFang.ttc",                       # macOS
]

_font_ready = False


def _font_paths():
    override = os.environ.get("COSTING_CJK_FONT")
    if override:
        return [override]
    discovered = []
    if shutil.which("fc-list"):
        try:
            command = subprocess.run(
                ["fc-list", "-f", "%{file}\\n", ":lang=zh"],
                capture_output=True, check=True, timeout=5, text=True, encoding="utf-8",
            )
            discovered = command.stdout.splitlines()
        except (OSError, subprocess.SubprocessError, UnicodeError):
            pass
    return list(dict.fromkeys([*_FONT_CANDIDATES, *discovered]))


def _setup_font() -> str:
    """
    配置中文字体。**找不到就抛异常**，不静默降级。

    ⚠️ 静默降级的后果很隐蔽：图照常生成、尺寸正常、返回成功，
       但里面所有汉字都是方框——**只有人眼看才发现**。
       宁可在这里失败，也好过产出一份看起来正常、实则不可读的文档。
    """
    global _font_ready
    import matplotlib
    matplotlib.use("Agg")              # 无 GUI 后端；服务器上没有显示器
    from matplotlib import font_manager
    from matplotlib.ft2font import FT2Font

    candidates = _font_paths()
    for p in candidates:
        if Path(p).exists():
            try:
                face = FT2Font(p)
                if not all(face.get_char_index(ord(char)) for char in "成本费用"):
                    continue
                font_manager.fontManager.addfont(p)
                name = font_manager.FontProperties(fname=p).get_name()
                matplotlib.rcParams["font.family"] = [name, "DejaVu Sans"]
                matplotlib.rcParams["axes.unicode_minus"] = False  # 负号不显示成方框
                _font_ready = True
                return name
            except Exception:  # noqa: BLE001
                continue
    raise RuntimeError(
        "找不到可用的中文字体，图表里的汉字会渲染成方框。\n"
        "  可通过 COSTING_CJK_FONT 指定含中文字符的字体文件。已尝试：" + "、".join(candidates))


def _style_axes(ax: Any) -> None:
    """统一坐标轴观感：去掉上/右边框、弱化网格——与看板风格一致。"""
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(C_LINE)
    ax.tick_params(colors=C_FAINT, labelsize=9, length=0)
    ax.grid(axis="y", color="#F0EFED", linestyle="--", linewidth=0.8)
    ax.set_axisbelow(True)


def _save(fig: Any, out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=160, bbox_inches="tight",
                facecolor="white", edgecolor="none")
    import matplotlib.pyplot as plt
    plt.close(fig)
    return out


# ---------------------------------------------------------------------------
# 三张核心图
# ---------------------------------------------------------------------------

def render_trend(series: List[Dict[str, Any]], product: str,
                 out: Path, *, series_keys: Optional[Sequence[Tuple[str, str]]] = None,
                 title: Optional[str] = None) -> Path:
    """
    逐月单位成本趋势（折线）。

    `series` 是 `/api/trend` 那种结构：每项含 月份 / 单位成本 / 单位材料 / …
    """
    _setup_font()
    import matplotlib.pyplot as plt

    keys = list(series_keys) if series_keys is not None else [
        ("单位成本", "单位成本"), ("单位材料", "直接材料"),
        ("单位人工", "直接人工"), ("单位制造费用", "制造费用")]
    xs = [str(r.get("月份", "")) for r in series]

    fig, ax = plt.subplots(figsize=(7.4, 3.0))
    for i, (k, label) in enumerate(keys):
        ys = [_plot_number(r.get(k)) for r in series]
        if all(not math.isfinite(v) for v in ys):
            continue
        ax.plot(xs, ys, marker="o", markersize=4.5, linewidth=2.0,
                color=SERIES_COLORS[i % len(SERIES_COLORS)], label=label,
                markerfacecolor="white", markeredgewidth=1.8)
    ax.set_title(title or f"{product} 逐月单位成本走势", color=C_INK,
                 fontsize=12, fontweight="bold", pad=12)
    ax.set_ylabel("元 / 盒", color=C_MUTED, fontsize=9.5)
    _style_axes(ax)
    if ax.lines:
        ax.legend(frameon=False, fontsize=9, labelcolor=C_MUTED,
                  ncol=len(ax.lines), loc="upper center", bbox_to_anchor=(0.5, -0.16))
    return _save(fig, out)


def render_structure(items: List[Tuple[str, float]], total: float,
                     product: str, unit: str, out: Path, *,
                     period_label: str = "本期") -> Path:
    """
    明确期间口径的成本构成（环形）。

    ⚠️ 环形中心放总额——和看板一致。实心饼图中间空着，
       那个位置正好用来放"总共有多少"，不然读者要自己加。
    """
    _setup_font()
    import matplotlib.pyplot as plt

    labels = [n for n, _ in items]
    vals = [_plot_number(v) for _, v in items]
    total = _plot_number(total)
    if not vals or any(not math.isfinite(v) or v < 0 for v in vals) or sum(vals) <= 0:
        raise ValueError("成本构成含缺失、负数或无正金额，无法绘制环形图")
    if not math.isfinite(total) or total <= 0:
        raise ValueError("成本合计缺失或非正数，无法绘制环形图")
    colors = SERIES_COLORS[:len(items)]

    fig, ax = plt.subplots(figsize=(4.6, 3.4))
    wedges, _texts, autotexts = ax.pie(
        vals, labels=None, autopct="%1.1f%%",
        colors=colors, startangle=90, counterclock=False,
        wedgeprops=dict(width=0.34, edgecolor="white", linewidth=2),
        pctdistance=0.79,
        textprops=dict(color=C_INK, fontsize=9.5, fontweight="bold"))
    for t in autotexts:
        t.set_color(C_INK)
    # 中心总额
    ax.text(0, 0.08, f"{total:.2f}", ha="center", va="center",
            fontsize=19, fontweight="bold", color=C_INK)
    ax.text(0, -0.18, unit, ha="center", va="center",
            fontsize=9, color=C_FAINT)
    ax.set_title(f"{product} {period_label}成本构成", color=C_INK,
                 fontsize=12, fontweight="bold", pad=10)
    ax.legend(wedges, labels, frameon=False, fontsize=9,
              labelcolor=C_MUTED, loc="center left",
              bbox_to_anchor=(0.98, 0.5))
    return _save(fig, out)


def render_peer(rows: List[Dict[str, Any]], product: str, out: Path) -> Path:
    """
    一厂 vs 二厂 成本要素对比（分组柱状）。

    ⚠️ 只画**成本要素**四项，**不画单位成本**——单位成本是三项之和，
       放进去会让它的柱子比别的高两倍多，其余四项被压扁成一条线，
       图就看不出要素间的差别了。合计在表格里已有。
    """
    _setup_font()
    import matplotlib.pyplot as plt

    elems = [r for r in rows if r.get("成本要素") != "单位成本"]
    if not elems:
        elems = rows
    labels = [str(r.get("成本要素", "")) for r in elems]
    a = [_plot_number(r.get("一厂")) for r in elems]
    b = [_plot_number(r.get("二厂")) for r in elems]

    n = len(labels)
    x = list(range(n))
    w = 0.36
    fig, ax = plt.subplots(figsize=(6.6, 3.0))
    ax.bar([i - w / 2 for i in x], a, w, label="中药一厂",
           color=C_ACCENT, zorder=3)
    ax.bar([i + w / 2 for i in x], b, w, label="中药二厂",
           color="#6366F1", zorder=3)
    # 柱顶标数值——比让读者对刻度线估读准得多
    for i, (va, vb) in enumerate(zip(a, b)):
        if math.isfinite(va):
            ax.text(i - w / 2, va, f"{va:.2f}", ha="center", va="bottom",
                    fontsize=8.5, color=C_MUTED)
        if math.isfinite(vb):
            ax.text(i + w / 2, vb, f"{vb:.2f}", ha="center", va="bottom",
                    fontsize=8.5, color=C_MUTED)
    ax.set_xticks(x)
    ax.set_xticklabels(labels, color=C_MUTED, fontsize=9.5)
    ax.set_ylabel("元 / 盒", color=C_MUTED, fontsize=9.5)
    ax.set_title(f"{product}　一厂 vs 二厂 成本要素对比", color=C_INK,
                 fontsize=12, fontweight="bold", pad=12)
    _style_axes(ax)
    ax.legend(frameon=False, fontsize=9, labelcolor=C_MUTED,
              ncol=2, loc="upper right")
    return _save(fig, out)


# ---------------------------------------------------------------------------
# 自测：真的生成三张图，并检查**不是空白**（防止静默产出豆腐块或空图）
# ---------------------------------------------------------------------------

def _selftest() -> int:
    import tempfile
    out_dir = Path(tempfile.mkdtemp())
    print("=" * 70)
    print(f"chart_render 自测 → {out_dir}")
    print("=" * 70)
    try:
        print("  字体:", _setup_font())
    except RuntimeError as e:
        print("  ❌", e)
        return 1

    ok = True
    try:
        p = render_trend(
            [{"月份": f"2026-0{i}", "单位成本": 10 + i * 0.1,
              "单位材料": 6.5 + i * 0.05, "单位人工": 1.5,
              "单位制造费用": 2.3} for i in range(1, 7)],
            "银黄口服液", out_dir / "trend.png")
        print(f"  ✅ 折线 {p.name}  {p.stat().st_size:,} B")
    except Exception as e:  # noqa: BLE001
        print("  ❌ 折线:", e); ok = False

    try:
        p = render_structure(
            [("直接材料", 6.25), ("直接人工", 1.25), ("制造费用", 2.50)],
            10.00, "银黄口服液", "元/盒", out_dir / "donut.png")
        print(f"  ✅ 环形 {p.name}  {p.stat().st_size:,} B")
    except Exception as e:  # noqa: BLE001
        print("  ❌ 环形:", e); ok = False

    try:
        p = render_peer(
            [{"成本要素": "单位成本", "一厂": 10.00, "二厂": 10.20},
             {"成本要素": "直接材料", "一厂": 6.25, "二厂": 6.10},
             {"成本要素": "直接人工", "一厂": 1.25, "二厂": 1.40},
             {"成本要素": "制造费用", "一厂": 2.50, "二厂": 2.70}],
            "银黄口服液", out_dir / "peer.png")
        print(f"  ✅ 柱状 {p.name}  {p.stat().st_size:,} B")
    except Exception as e:  # noqa: BLE001
        print("  ❌ 柱状:", e); ok = False

    # 尺寸检查：纯白图会非常小（压缩率高），能作为"没画出东西"的粗筛
    for f in out_dir.glob("*.png"):
        if f.stat().st_size < 3000:
            print(f"  ⚠️ {f.name} 只有 {f.stat().st_size} B，可能是空白图")

    print("\n" + ("✅ 自测通过" if ok else "❌ 有失败项"))
    print(f"请**打开这几张图肉眼确认**：{out_dir}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(_selftest())
