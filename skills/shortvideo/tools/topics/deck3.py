#!/usr/bin/env python3
"""deck v3 —— 横屏信息密度版式（图表 / 表格 / 指标盘 / 模块图 / 主侧栏 / 图标要点 / 引用卡）。

## 为什么要有 v3

竖屏大字报的路子（一行大字 + 留白）在横屏 1920×1080 上会退化成"半屏空镜子"：
宽度是竖屏的 1.78 倍，字却不能跟着放大（字幕区、240px 缩略图可读性都卡着）。
省出来的宽度应该**给元素、不给字**——2026-11-07 用户反馈的原话：
「画面除了标题就不应该是纯文字」。

设计规格唯一出处：docs/design/landscape-info-density.md（PPT 制作大师提炼，
12 列栅格 / 字号阶梯 / 7 种 kind / 图表规范 / 12 条反模式）。实现遵循它的口径：
- 字号一律 R.fs()（横屏 ×0.75）；正文折算后 ≥28px、注脚 ≥24px；
- 编辑化语言（deck2 纪律）：细线、左对齐、单强调色、无圆角面板堆叠；
- 图表：横向网格 only、数据标签只标首/尾/极值、每图必有单位；
- 溢出不许静默：表格 >7 行、donut >5 段自动收敛并打 [deck3] 警告行。

## spec 速查（schema 细节见设计文档 §C）

  table        {"columns":[{"k":"模型","w":4},{"k":"P99","w":2,"align":"r"}],
                "rows":[{"cells":["v1","38"],"hl":false}]}        # rows 也兼容字符串数组
  chart        {"subtype":"area","points":[…],"labels":[…],"unit":"万 QPS"}
               {"subtype":"donut","items":[{"name":"A","v":38}],"center":{"v":"38","t":"总计"}}
  kpi          {"items":[{"t":"P99","v":"38","unit":"ms","delta":-12,"good":false}]}
  split        {"left":{"mode":"stat","v":"70","unit":"%"},"right":{"items":[{"t","d"}]}}
  diagram      {"nodes":[{"id":"a","t":"Encoder","col":0,"row":1,"tag":"7B"}],
                "edges":[{"from":"a","to":"b","label":"KV"}]}     # 无 col/row 时自动分层
  iconcallout  {"items":[{"icon":"gear","t":"零拷贝","d":"说明"}]}
  quote        {"text":"……","source":"ISO 2533:1975","hl":["标准大气"]}
  line         chart/area 的旧别名，仍可用
"""
from __future__ import annotations

import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PIL import Image, ImageDraw

from shortvideo import runtime as R
from shortvideo.scenes import SceneAPI as S

from .deck import _appear, _ease, _fade_frac, _fit_size, _seq_at
from .deck2 import _hair, _mono

_WARNED = set()


def _warn(key, msg):
    """同一进程只警告一次的版式收敛提示（渲染日志里可见，不静默吞）。"""
    if key in _WARNED:
        return
    _WARNED.add(key)
    print(f"[deck3] [!] {msg}")


def _band():
    """内容区四界 (top, bottom, left, right)：横屏走 GRID 栅格，竖屏回退老区间。"""
    if R.LAND:
        g = R.GRID
        return g["content_top"], g["content_bottom"], g["margin"], R.W - g["margin"]
    return int(R.H * 0.30), int(R.H * 0.78), R.GUTTER, R.W - R.GUTTER


def _note_band(img, text, alpha):
    """注脚统一放注脚区（横屏 y744–792；竖屏 0.745H），不压图表与字幕。"""
    if not text:
        return
    from .deck import _note
    y = R.GRID["content_bottom"] + 44 if R.LAND else int(R.H * 0.745)
    _note(img, text, y=y, alpha=alpha)


# ---------------------------------------------------------------- 表格

def _table(img, t, dur, spec):
    """数据表：mono 表头 + 2px 强调底线 + 斑马纹 + 单行实填高亮（规格 §C1）。

    schema：columns=[{k,w,align,unit}]，w 是 12 栏栅格的跨列数（总和 12）；
    rows=[{cells:[...], hl:bool}] 或纯字符串数组。>7 行自动收敛并警告（拆镜）。
    """
    cols = spec.get("columns") or spec.get("cols") or []
    raw_rows = spec.get("rows") or []
    if not cols or not raw_rows:
        return
    rows = []
    for x in raw_rows:
        if isinstance(x, dict):
            rows.append(([str(c) for c in (x.get("cells") or [])], bool(x.get("hl"))))
        else:
            rows.append(([str(c) for c in x], False))
    rows = [(list(cells), hl) for cells, hl in rows if any(str(v).strip() for v in cells)]
    if not rows:
        return
    if len(rows) > 7:
        _warn("table-rows", f"表格 {len(rows)} 行 > 7 行上限（规格 §E6：拆镜或转 chart），只渲染前 7 行")
        rows = rows[:7]
    p = t / dur if dur else 1
    top, bottom, left, right = _band()
    ws = [float(c.get("w") or 1) for c in cols]
    total = sum(ws)
    col_x = [left]
    for w in ws:
        col_x.append(col_x[-1] + (right - left) * w / total)
    head_h = int(R.fs(64))
    n = len(rows)
    row_h = min(int(R.fs(120)), int((bottom - top - head_h) / n))
    # 表块在内容区内垂直居中（3 行以下的表不顶格，下半屏留给注脚呼吸）
    table_h = head_h + row_h * n
    top += max(0, int(((bottom - top) - table_h) / 2))
    hl_row = next((ri for ri, (_c, hl) in enumerate(rows) if hl), None)

    # 表头：label 字号 + BRAND.500 底线（规格：表头行高 56、底线 2px）
    head_a = _appear(p, 0.02)
    for ci, c in enumerate(cols):
        align = str(c.get("align") or ("r" if ci else "l"))
        anchor = "la" if align == "l" else "ra"
        x = col_x[ci] if align == "l" else col_x[ci + 1] - 24
        S.text(img, (x, top + head_h * 0.52), str(c.get("k", "")), R.fs(36),
               fill=tuple(R.ACCENT), bold=True, anchor=anchor, alpha=head_a)
    _hair(img, left, top + head_h, right, top + head_h, color=R.ACCENT,
          alpha=150 * head_a, width=2)

    for ri, (cells, is_hl) in enumerate(rows):
        a = _appear(p, _seq_at(ri, n, p, (0.08, min(0.6, 2.0 / max(dur, 0.1)))),
                    _fade_frac(dur))
        if a <= 0:
            continue
        y = top + head_h + row_h * ri
        if is_hl:
            # 高亮行：BRAND.700 实填 + 白字（规格 §C1）；只允许一行
            S.panel(img, (left, y + 3, right, y + row_h - 3),
                    fill=tuple(R.BRAND["700"]), alpha=235 * a, radius=8)
        elif spec.get("zebra", True) and ri % 2 == 1:
            S.panel(img, (left, y + 3, right, y + row_h - 3),
                    fill=tuple(R.INK["800"]), alpha=128 * a, radius=8)
        body = int(R.fs(44)) if not is_hl else int(R.fs(46))
        for ci, cell in enumerate(cells[:len(cols)]):
            c = cols[ci]
            align = str(c.get("align") or ("r" if ci else "l"))
            anchor = "lm" if align == "l" else "rm"
            x = col_x[ci] + (0 if align == "l" else -24)
            if is_hl:
                col = R.INK["0"]
            elif ci == 0:
                col = R.INK["50"] if hasattr(R, "INK") and "50" in R.INK else R.TEXT
            else:
                col = R.INK["200"]
            S.text(img, (x, y + row_h / 2), str(cell), body, fill=col,
                   bold=(ci == 0 or is_hl), anchor=anchor, alpha=a)
        if ri < n - 1 and not is_hl:
            _hair(img, left, y + row_h, right, y + row_h, alpha=22 * a)
    _note_band(img, spec.get("note"), _appear(p, 0.6))


# ---------------------------------------------------------------- 图表（area / donut）

def _chart(img, t, dur, spec):
    subtype = str(spec.get("subtype") or ("donut" if spec.get("items") else "area"))
    if subtype == "donut":
        return _chart_donut(img, t, dur, spec)
    return _chart_area(img, t, dur, spec)


def _chart_area(img, t, dur, spec):
    """趋势面积图：横向 4 网格线、折线生长、只标首/尾/峰值（规格 §C2 / §D）。

    schema：points=[…]；labels=[x 轴标签 ≤8]；unit（必填口径）；y_min/y_max；
    peak_label（峰值标注文字，缺省用数值）；conclusion（右上角结论数，AMBER）。
    """
    try:
        pts = [float(v) for v in (spec.get("points") or spec.get("series") and
                                  spec["series"][0].get("points") or [])]
    except (TypeError, ValueError):
        pts = []
    if len(pts) < 2:
        return
    p = t / dur if dur else 1
    top, bottom, left, right = _band()
    if not spec.get("unit"):
        _warn("chart-unit", "折线图缺 unit（规格 §E2：无单位不上屏），标注将用裸数值")
    labels = [str(x) for x in (spec.get("labels") or [])][:8]
    x0 = left + int(R.fs(88))            # y 轴标签列
    x1 = right - 24
    y0, y1 = top + R.fs(48), bottom - R.fs(56)
    vmin = spec.get("y_min")
    vmin = float(vmin) if vmin is not None else min(pts)
    vmax = float(spec.get("y_max") or max(pts))
    if vmax <= vmin:
        vmax = vmin + 1.0
    pad = (vmax - vmin) * 0.08
    vmin2, vmax2 = vmin - pad, vmax + pad

    def px(i):
        return x0 + (x1 - x0) * i / (len(pts) - 1)

    def py(v):
        return y1 - (y1 - y0) * (v - vmin2) / (vmax2 - vmin2)

    # 网格：横向细线落在"整数刻度"上（nice ticks），标签 = 刻度真值，不误导
    def _ticks(lo, hi, want=4):
        import math as _m
        span = (hi - lo) or 1.0
        raw = span / want
        mag = 10 ** _m.floor(_m.log10(raw)) if raw > 0 else 1.0
        step = next(f * mag for f in (1, 2, 2.5, 5, 10) if f * mag >= raw)
        start = _m.ceil(lo / step) * step
        out, v = [], start
        while v <= hi + 1e-9:
            out.append(v)
            v += step
        return out

    grid_a = _appear(p, 0.04)
    for gv in _ticks(vmin, vmax):
        gy = py(gv)
        _hair(img, x0, gy, x1, gy, alpha=38 * grid_a, width=1)
        S.text(img, (x0 - 14, gy), f"{gv:g}", R.fs(24), fill=R.INK["400"],
               anchor="rm", alpha=grid_a * 0.9)
    _hair(img, x0, y0 - R.fs(30), x0, y1, alpha=64 * grid_a, width=2)
    _hair(img, x0, y1, x1, y1, alpha=64 * grid_a, width=2)
    if spec.get("unit"):
        S.text(img, (x0, y0 - R.fs(54)), str(spec["unit"]), R.fs(26),
               fill=R.INK["400"], bold=True, anchor="lm", alpha=_appear(p, 0.15))

    reveal = _ease(R.clamp((p - 0.06) / max(0.001, min(0.55, 1.6 / max(dur, 0.1)))))
    full = [(px(i), py(v)) for i, v in enumerate(pts)]
    drawn = full[:max(2, int(2 + (len(full) - 2) * reveal))]
    if len(drawn) >= 2:
        # 面积填充闭合到 x 轴基线 y1（fill_to 基线，不闭到首点高度）
        S.poly(img, drawn, color=R.ACCENT, width=max(4, R.fs(6)),
               alpha=0.95 * _appear(p, 0.08), fill_alpha=0.12 * _appear(p, 0.2),
               fill_to=y1)
    n = len(pts)
    # 数据点与标签：只标首 / 尾 / 峰值三点（规格 §E9）；
    # 结论数与峰值都指同一点时只留结论（右上角），避免同一数字上屏两遍
    peak = max(range(n), key=lambda i: pts[i])
    dedup_peak = bool(spec.get("conclusion")) and peak == n - 1
    marks = sorted({0, n - 1, peak})
    for i in range(min(n, len(drawn))):
        a = _appear(p, _seq_at(i, n, p, (0.06, min(0.5, 1.8 / max(dur, 0.1)))))
        if a <= 0:
            continue
        if i in marks:
            S.panel(img, (px(i) - 7, py(pts[i]) - 7, px(i) + 7, py(pts[i]) + 7),
                    fill=tuple(R.ACCENT), alpha=255 * a, radius=7)
            if i == peak and dedup_peak:
                continue
            lab = str(spec.get("peak_label") or pts[i]) if i == peak else f"{pts[i]:g}"
            S.text(img, (px(i), py(pts[i]) - R.fs(38)), lab, R.fs(30),
                   fill=R.ACCENT if i == peak else R.INK["200"], bold=(i == peak),
                   anchor="mb", alpha=a)
        else:
            S.ring(img, px(i), py(pts[i]), R.fs(6), R.INK["400"], a, width=max(2, R.fs(3)))
    for i, lab in enumerate(labels[:n]):
        S.text(img, (px(i), y1 + R.fs(38)), lab, R.fs(26), fill=R.INK["300"],
               anchor="mm", alpha=_appear(p, 0.3))
    # 结论数（可选）：右上角 AMBER 一处
    if spec.get("conclusion"):
        S.text(img, (x1, y0 - R.fs(40)), str(spec["conclusion"]), R.fs(72),
               fill=tuple(R.AMBER), bold=True, anchor="rm", alpha=_appear(p, 0.45))
    _note_band(img, spec.get("note"), _appear(p, 0.6))


_DONUT_COLORS = ("500", "600", None, None, None)  # 段色取法见下


def _chart_donut(img, t, dur, spec):
    """环形占比：≤5 段（超出并入「其他」）、中心总数、右栏图例（规格 §C2）。

    schema：items=[{name,v}]；center={v,t}；unit；段色 BRAND500→600→STATE500→AMBER500→GREEN500。
    """
    items = [(str(it.get("name") or it.get("t") or ""), float(it.get("v") or 0))
             for it in (spec.get("items") or []) if it.get("v") is not None]
    items = [(nm, v) for nm, v in items if v > 0]
    if not items:
        return
    if len(items) > 5:
        _warn("donut-seg", f"环形图 {len(items)} 段 > 5 段上限，多余并入「其他」")
        head, tail = items[:4], items[4:]
        items = head + [("其他", sum(v for _n, v in tail))]
    p = t / dur if dur else 1
    top, bottom, left, right = _band()
    cy = (top + bottom) / 2
    cx = left + int((right - left) * 0.30)
    r_out = min(int(R.fs(240)), int((bottom - top) / 2) - R.fs(20))
    r_in = int(r_out * 0.62)
    total = sum(v for _n, v in items) or 1.0
    seg_cols = [R.BRAND["500"], R.BRAND["600"], R.STATE["500"], R.AMBER, R.GREEN]
    start = -90.0
    arc_a = _appear(p, 0.05)
    sweep = _ease(R.clamp((p - 0.05) / max(0.001, min(0.6, 1.8 / max(dur, 0.1)))))
    total_deg = 360.0 * sweep
    acc = 0.0
    legend = []
    for i, (nm, v) in enumerate(items):
        frac = v / total
        deg = 360.0 * frac
        a0, a1 = start + acc, start + min(acc + deg, total_deg)
        acc += deg
        if a1 - a0 > 0.5:
            S.arc(img, (cx - r_out, cy - r_out, cx + r_out, cy + r_out),
                  start=a0, end=a1, color=seg_cols[i % len(seg_cols)],
                  width=r_out - r_in, alpha=arc_a)
        legend.append((nm, v, seg_cols[i % len(seg_cols)]))
    # 中心：总值 + 标签
    ctext = str((spec.get("center") or {}).get("v") if spec.get("center") else
                (f"{total:.0f}" if total % 1 == 0 else f"{total:g}"))
    clabel = str((spec.get("center") or {}).get("t") or (spec.get("unit") or ""))
    cs = _fit_size(ctext, r_out * 1.6, R.fs(72), min_size=R.fs(36))
    S.text(img, (cx, cy - (R.fs(20) if clabel else 0)), ctext, cs,
           fill=R.INK["0"], bold=True, anchor="mm", alpha=_appear(p, 0.35))
    if clabel:
        S.text(img, (cx, cy + cs * 0.62), clabel, R.fs(36), fill=R.INK["300"],
               anchor="mm", alpha=_appear(p, 0.35))
    # 图例：右栏（色块 + 名称 + 百分比右对齐）
    lx = left + int((right - left) * 0.62)
    lw = right - lx
    n = len(items)
    row_h = min(R.fs(84), (bottom - top) / n)
    ly = cy - row_h * n / 2
    for i, (nm, v, col) in enumerate(legend):
        a = _appear(p, _seq_at(i, n, p, (0.2, min(0.5, 1.4 / max(dur, 0.1)))))
        if a <= 0:
            continue
        yy = ly + row_h * i + row_h / 2
        S.panel(img, (lx, yy - R.fs(9), lx + R.fs(18), yy + R.fs(9)),
                fill=tuple(col), alpha=255 * a, radius=3)
        S.text(img, (lx + R.fs(34), yy), nm, R.fs(36), fill=R.INK["100"],
               bold=True, anchor="lm", alpha=a)
        S.text(img, (right, yy), f"{v / total * 100:.0f}%", R.fs(36),
               fill=R.INK["200"], bold=False, anchor="rm", alpha=a)
        if i < n - 1:
            _hair(img, lx, yy + row_h / 2, right, yy + row_h / 2, alpha=18 * a)
    _note_band(img, spec.get("note"), _appear(p, 0.6))


# ---------------------------------------------------------------- 指标盘

def _kpi(img, t, dur, spec):
    """KPI 指标盘：1×2~4 或 2×2（6 个）分栏；竖分隔线分栏，不画卡框（规格 §C4）。

    schema：items=[{t(指标名), v, unit, delta(数值,正=升), suffix("%"), good(bool)}]；
    涨跌色只按语义：正向 GREEN.500、负向 STATE.500、中性 INK.300。
    """
    items = [it for it in (spec.get("items") or []) if isinstance(it, dict)]
    if not items:
        return
    p = t / dur if dur else 1
    n = min(len(items), 6)
    items = items[:n]
    if len(items) > 4:
        _warn("kpi-count", f"kpi {len(items)} 项按 2×2 排布（>4 时）")
    top, bottom, left, right = _band()
    if n <= 4:
        cols_n, rows_n = n, 1
    else:
        cols_n, rows_n = 2, math.ceil(n / 2)
    col_w = (right - left) / cols_n
    band_h = bottom - top
    row_h = band_h / rows_n
    for i, it in enumerate(items):
        r_i, c_i = divmod(i, cols_n)
        a = _appear(p, _seq_at(i, n, p, (0.05, min(0.4, 1.2 / max(dur, 0.1)))),
                    _fade_frac(dur))
        if a <= 0:
            continue
        x0 = left + col_w * c_i
        y0 = top + row_h * r_i
        if c_i:
            _hair(img, x0 - R.fs(14), y0 + R.fs(12), x0 - R.fs(14), y0 + row_h - R.fs(12),
                  alpha=34 * a)
        if r_i and c_i == 0:
            _hair(img, x0, y0 - R.fs(10), right, y0 - R.fs(10), alpha=26 * a)
        cx = x0 + R.fs(40)
        cyc = y0 + row_h / 2
        # 指标名 → 数值 → 单位 → 环比（自上而下）
        label = str(it.get("t") or it.get("label") or "")
        if label:
            _mono(img, (cx, cyc - R.fs(78)), label, R.fs(30), R.INK["300"],
                  gap_ratio=0.08, alpha=a)
        val = str(it.get("v", ""))
        unit = str(it.get("unit") or "")
        vs = _fit_size(val, col_w - R.fs(110), R.fs(104), min_size=R.fs(56))
        S.text(img, (cx, cyc + R.fs(6)), val, vs, fill=R.INK["0"], bold=True,
               alpha=a, anchor="lm")
        ux = cx + R.font(vs, bold=True).getlength(val) + 12
        if unit:
            S.text(img, (ux, cyc + R.fs(6) + vs * 0.10), unit, R.fs(36),
                   fill=R.DIM, bold=True, alpha=a, anchor="lm")
            ux += R.font(R.fs(36), bold=True).getlength(unit) + R.fs(20)
        # 环比：delta 数值 + good 语义色；字符串 delta 兼容旧写法
        delta = it.get("delta")
        if delta is not None:
            good = it.get("good")
            if good is None:
                good = (float(delta) >= 0) if not isinstance(delta, str) else "down" not in delta
            dcol = (R.GREEN if good else R.STATE["500"]) if isinstance(delta, (int, float)) \
                else R.INK["200"]
            txt = (f"{float(delta):+g}{it.get('suffix') or '%'}"
                   if isinstance(delta, (int, float)) else str(delta))
            direction = ("up" if (float(delta) >= 0) else "down") \
                if isinstance(delta, (int, float)) else ("down" if "down" in delta else "up")
            S.tri(img, ux + R.fs(11), cyc + R.fs(6) + vs * 0.10, R.fs(11),
                  dcol, alpha=a, direction=direction)
            S.text(img, (ux + R.fs(30), cyc + R.fs(6) + vs * 0.10), txt, R.fs(30),
                   fill=dcol, bold=True, alpha=a, anchor="lm")
    _note_band(img, spec.get("note"), _appear(p, 0.6))


# ---------------------------------------------------------------- 主侧栏

def _split(img, t, dur, spec):
    """主侧栏 8/4（非对称，规格禁恒等对称）：左侧一个主角，右侧要点细线分隔。

    schema：left={"mode":"stat","v","unit","t"} 或 {"mode":"big","big":[...]}；
    right={"items":[{t,d}]}；旧写法 main=/side= 兼容。
    """
    left_spec = spec.get("left") or spec.get("main") or {}
    side = (spec.get("right") or {}).get("items") if isinstance(spec.get("right"), dict) \
        else spec.get("side")
    side = [x for x in (side or []) if x] if side else []
    if not left_spec and not side:
        return
    p = t / dur if dur else 1
    top, bottom, left, right = _band()
    mid = left + int((right - left) * 0.67)   # ≈8/4 栏
    cy = (top + bottom) / 2
    a = _appear(p, 0.02, _fade_frac(dur))
    mode = str(left_spec.get("mode") or ("stat" if left_spec.get("value") is not None
                                         or left_spec.get("v") is not None else "big"))
    if mode == "stat":
        val = str(left_spec.get("v") if left_spec.get("v") is not None
                  else left_spec.get("value") or "")
        vs = _fit_size(val, mid - left - 120, R.fs(152), min_size=R.fs(96))
        _hair(img, left, cy - vs * 0.62, mid - 40, cy - vs * 0.62, alpha=40 * a)
        S.text(img, (left, cy - R.fs(16)), val, vs,
               fill=tuple(left_spec.get("color") or R.ACCENT), bold=True, alpha=a, anchor="lm")
        unit = str(left_spec.get("unit") or "")
        if unit:
            S.text(img, (left + R.font(vs, bold=True).getlength(val) + 16, cy - R.fs(16) + vs * 0.16),
                   unit, R.fs(52), fill=R.DIM, bold=True, alpha=a, anchor="lm")
        lab = str(left_spec.get("t") or left_spec.get("label") or "")
        if lab:
            _mono(img, (left, cy + vs * 0.55), lab, R.fs(30), R.INK["300"],
                  gap_ratio=0.05, alpha=a)
        if left_spec.get("sub"):
            S.text(img, (left, cy + vs * 0.55 + R.fs(52)), str(left_spec["sub"]),
                   R.fs(32), fill=R.INK["300"], anchor="lm", alpha=_appear(p, 0.3))
    else:
        lines = [str(x) for x in (left_spec.get("big") or left_spec.get("lines") or [])][:3]
        lh = R.fs(64)
        y = cy - lh * (len(lines) - 1) / 2
        for i, ln in enumerate(lines):
            sz = _fit_size(ln, mid - left - 60, R.fs(120), min_size=R.fs(44))
            S.text(img, (left, y + lh * i), ln, sz,
                   fill=R.ACCENT if i == len(lines) - 1 else R.INK["0"],
                   bold=True, anchor="lm", alpha=a)
    if side:
        rx = mid + R.fs(24)
        # 右栏顶部 2px 强调短线起头（规格 §C6）
        _hair(img, rx, top + R.fs(6), rx + R.fs(56), top + R.fs(6),
              color=R.ACCENT, alpha=200 * _appear(p, 0.12), width=2)
        n = len(side)
        row_h = min(R.fs(170), (bottom - top) / n)
        y = cy - row_h * n / 2
        for i, it in enumerate(side):
            a2 = _appear(p, _seq_at(i, n, p, (0.15, min(0.6, 1.6 / max(dur, 0.1)))),
                         _fade_frac(dur))
            if a2 <= 0:
                continue
            tt = str(it.get("t") if isinstance(it, dict) else it)
            sz = _fit_size(tt, right - rx - 20, R.fs(44), min_size=R.fs(30))
            S.text(img, (rx, y + row_h * i), tt, sz, fill=R.INK["0"],
                   bold=True, anchor="la", alpha=a2)
            d = str(it.get("d") or "") if isinstance(it, dict) else ""
            if d:
                S.text(img, (rx, y + row_h * i + sz + R.fs(12)), d,
                       R.fs(30), fill=R.INK["300"], anchor="la", alpha=a2 * 0.95)
            if i < n - 1:
                _hair(img, rx, y + row_h * (i + 1) - R.fs(22), right,
                      y + row_h * (i + 1) - R.fs(22), alpha=26 * a2)
    # 全出后右栏一次细扫线（规格动效）
    if side and spec.get("sweep", True) and p > 0.62:
        sp = R.clamp((p - 0.62) / 0.38)
        rx = mid + R.fs(24)
        _hair(img, rx, top + R.fs(10), rx + (right - rx) * sp, top + R.fs(10),
              color=R.ACCENT, alpha=90, width=2)
    _note_band(img, spec.get("note"), _appear(p, 0.6))


# ---------------------------------------------------------------- 模块图

def _diagram(img, t, dur, spec):
    """模块图：直角块 + 曼哈顿走线 + 端口方点 + 边标签（规格 §C3）。

    schema：nodes=[{id,t,d?,tag?,col?,row?,w?,h?}]（col/row 是 12×5 栅格坐标，
    缺省自动按依赖深度分层）；edges=[{from,to,label?}] 或 [["a","b"]]。
    """
    nodes = {str(n.get("id")): n for n in (spec.get("nodes") or []) if n.get("id")}
    raw_edges = spec.get("edges") or []
    edges = []
    for e in raw_edges:
        if isinstance(e, dict):
            if str(e.get("from")) in nodes and str(e.get("to")) in nodes:
                edges.append((str(e["from"]), str(e["to"]), str(e.get("label") or "")))
        elif len(e) == 2 and str(e[0]) in nodes and str(e[1]) in nodes:
            edges.append((str(e[0]), str(e[1]), ""))
    if not nodes:
        return
    p = t / dur if dur else 1
    top, bottom, left, right = _band()
    # 布局：按依赖深度分列，列宽 = 内容宽均分；节点宽按 12 栏栅格折算（w=3 → 3/12），
    # 在所属列内水平居中。此前按 12 栏单元推进列位置、盒子却有 3 栏宽 → 相邻盒子重叠。
    depth = {nid: 0 for nid in nodes}
    for _ in range(len(nodes)):
        for a, b, _l in edges:
            depth[b] = max(depth[b], depth[a] + 1)
    cols_n = max([int(nodes[nid].get("col") if nodes[nid].get("col") is not None else depth[nid])
                  for nid in nodes]) + 1
    col_w = (right - left) / cols_n
    order = sorted(nodes, key=lambda k: (depth[k], str(nodes[k].get("col") is None)))
    per_col = {}
    for nid in order:
        c = int(nodes[nid]["col"]) if nodes[nid].get("col") is not None else depth[nid]
        per_col.setdefault(c, []).append(nid)
    pos, size = {}, {}
    band_h = bottom - top
    for c, ids in per_col.items():
        m = len(ids)
        row_h = band_h / max(m, 1)
        for k, nid in enumerate(ids):
            nd = nodes[nid]
            w_px = int((right - left) * float(nd.get("w") or 3) / R.GRID["cols"])
            w_px = min(w_px, int(col_w) - R.fs(40))
            h = max(int(row_h - R.fs(56)) if m > 1 else int(R.fs(170)), int(R.fs(110)))
            size[nid] = (w_px, h)
            x = left + col_w * c + (col_w - w_px) / 2
            y = top + row_h * k + (row_h - h) / 2
            pos[nid] = (x, y)
    outs = {}
    for a, b, _l in edges:
        outs[a] = outs.get(a, 0) + 1
    sinks = {b for _a, b, _l in edges} - {a for a, _b, _l in edges}
    n_total = len(pos) + len(edges)
    idx = 0
    for nid in order:
        x, y = pos[nid]
        w, h = size[nid]
        nd = nodes[nid]
        a = _appear(p, _seq_at(idx, n_total, p, (0.02, min(0.45, 1.4 / max(dur, 0.1)))),
                    _fade_frac(dur))
        idx += 1
        if a <= 0:
            continue
        is_sink = outs.get(nid, 0) == 0 and nid in sinks
        col = R.ACCENT if is_sink else R.INK["600"]
        S.panel(img, (x, y, x + w, y + h), fill=tuple(R.INK["900"]), alpha=0.92 * a,
                radius=4, outline=col, outline_w=3 if is_sink else 2)
        t_size = _fit_size(str(nd.get("t", nid)), w - R.fs(52), R.fs(44), min_size=R.fs(24))
        S.text(img, (x + R.fs(26), y + h * (0.38 if (nd.get("d") or nd.get("tag")) else 0.5)),
               str(nd.get("t", nid)), t_size, fill=R.INK["50"], bold=True,
               anchor="lm", alpha=a)
        if nd.get("tag"):
            S.text(img, (x + w - R.fs(20), y + R.fs(24)), str(nd["tag"]), R.fs(24),
                   fill=tuple(R.ACCENT), bold=True, anchor="rm", alpha=a)
        if nd.get("d"):
            d_size = _fit_size(str(nd["d"]), w - R.fs(52), R.fs(28), min_size=R.fs(20))
            S.text(img, (x + R.fs(26), y + h * 0.74), str(nd["d"]), d_size,
                   fill=R.INK["300"], anchor="lm", alpha=a * 0.95)
    for ei, (a_id, b_id, elab) in enumerate(edges):
        ax, ay = pos[a_id]
        aw, ah = size[a_id]
        bx, by = pos[b_id]
        bw, bh = size[b_id]
        ea = _appear(p, _seq_at(idx + ei, n_total, p, (0.3, min(0.5, 1.2 / max(dur, 0.1)))),
                     _fade_frac(dur))
        if ea <= 0:
            continue
        p0 = (ax + aw, ay + ah / 2)
        p1 = (bx, by + bh / 2)
        col = R.INK["200"]
        # 端口方点 8px（出发/到达）
        for (px_, py_) in (p0, p1):
            S.panel(img, (px_ - 4 if (px_, py_) == p1 else px_ - 4,
                          py_ - 4, px_ + 4, py_ + 4),
                    fill=tuple(col), alpha=200 * ea, radius=2)
        if abs(ay - by) < 4:
            S.arrow(img, (p0[0] + R.fs(6), p0[1]), (p1[0] - R.fs(10), p1[1]),
                    color=col, width=max(3, R.fs(4)), head=R.fs(15), alpha=0.85 * ea)
            midx = (p0[0] + p1[0]) / 2
        else:
            mx = (p0[0] + p1[0]) / 2
            S.poly(img, [p0, (mx, p0[1]), (mx, p1[1]), (p1[0] - R.fs(8), p1[1])],
                   color=col, width=max(3, R.fs(4)), alpha=0.8 * ea)
            midx = mx
        if elab:
            # 边标签只在箭头通道放得下时上屏（规格 §D：元素间要留气口，挤进盒子=脏）
            gap_w = (p1[0] - R.fs(12)) - (p0[0] + R.fs(12))
            lab_w = R.font(R.fs(24), bold=True).getlength(str(elab))
            if gap_w > lab_w + R.fs(16):
                S.text(img, (midx, (p0[1] + p1[1]) / 2 - R.fs(30)), str(elab), R.fs(24),
                       fill=tuple(R.BRAND["400"] if hasattr(R, "BRAND") else R.ACCENT),
                       bold=True, anchor="mm", alpha=ea)
    _note_band(img, spec.get("note"), _appear(p, 0.65))


# ---------------------------------------------------------------- 图标要点

def _icon_layer(size_px, draw_fn):
    """4× 超采样画图标再缩小（规格 §D：抗锯齿是图标体面的底线）。"""
    ss = 4
    big = size_px * ss
    layer = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    def P(x, y):
        return (x * big, y * big)
    draw_fn(d, P, big)
    return layer.resize((size_px, size_px), Image.LANCZOS)


def _draw_icon(d, P, big, name, col):
    """线宽 big/14 的描边图标；col 是 (r,g,b) 三元组。坐标全部 0..1 相对。"""
    w = max(3, big // 14)
    c = tuple(col)
    if name == "gear":
        import math as m
        cx = cy = big / 2
        r_out, r_in = big * 0.42, big * 0.30
        pts = []
        teeth = 10
        for i in range(teeth * 2):
            ang = m.pi * i / teeth
            r = r_out if i % 2 == 0 else r_in
            pts.append((cx + r * m.cos(ang), cy + r * m.sin(ang)))
        d.polygon(pts, outline=c + (255,), width=w)
        d.ellipse((cx - big * 0.12, cy - big * 0.12, cx + big * 0.12, cy + big * 0.12),
                  outline=c + (255,), width=w)
    elif name == "drop":
        d.pieslice((big * 0.2, big * 0.32, big * 0.8, big * 0.92), 180, 360, fill=c + (255,))
        d.polygon([(big * 0.2, big * 0.62), (big * 0.5, big * 0.12), (big * 0.8, big * 0.62)],
                  fill=c + (255,))
        d.ellipse((big * 0.36, big * 0.5, big * 0.48, big * 0.66), fill=(0, 0, 0, 90))
    elif name == "bolt":
        d.polygon([(big * 0.55, big * 0.05), (big * 0.2, big * 0.55), (big * 0.45, big * 0.55),
                   (big * 0.35, big * 0.95), (big * 0.8, big * 0.42), (big * 0.52, big * 0.42)],
                  fill=c + (255,))
    elif name == "chip":
        d.rounded_rectangle((big * 0.22, big * 0.22, big * 0.78, big * 0.78), radius=w * 2,
                            outline=c + (255,), width=w)
        d.rectangle((big * 0.38, big * 0.38, big * 0.62, big * 0.62), outline=c + (255,), width=w)
        for k in (0.32, 0.5, 0.68):
            d.line([(big * k, 0), (big * k, big * 0.22)], fill=c + (255,), width=w)
            d.line([(big * k, big * 0.78), (big * k, big)], fill=c + (255,), width=w)
            d.line([(0, big * k), (big * 0.22, big * k)], fill=c + (255,), width=w)
            d.line([(big * 0.78, big * k), (big, big * k)], fill=c + (255,), width=w)
    elif name == "db":
        d.ellipse((big * 0.2, big * 0.08, big * 0.8, big * 0.30), outline=c + (255,), width=w)
        d.line([(big * 0.2, big * 0.19), (big * 0.2, big * 0.81)], fill=c + (255,), width=w)
        d.line([(big * 0.8, big * 0.19), (big * 0.8, big * 0.81)], fill=c + (255,), width=w)
        d.arc((big * 0.2, big * 0.42, big * 0.8, big * 0.64), 0, 180, fill=c + (255,), width=w)
        d.arc((big * 0.2, big * 0.70, big * 0.8, big * 0.92), 0, 180, fill=c + (255,), width=w)
    elif name == "shield":
        d.polygon([(big * 0.5, big * 0.08), (big * 0.85, big * 0.22), (big * 0.82, big * 0.55),
                   (big * 0.5, big * 0.92), (big * 0.18, big * 0.55), (big * 0.15, big * 0.22)],
                  outline=c + (255,), width=w)
        d.line([(big * 0.35, big * 0.5), (big * 0.46, big * 0.62), (big * 0.68, big * 0.36)],
               fill=c + (255,), width=w)
    elif name == "clock":
        d.ellipse((big * 0.12, big * 0.12, big * 0.88, big * 0.88), outline=c + (255,), width=w)
        d.line([(big * 0.5, big * 0.5), (big * 0.5, big * 0.26)], fill=c + (255,), width=w)
        d.line([(big * 0.5, big * 0.5), (big * 0.70, big * 0.58)], fill=c + (255,), width=w)
    elif name in ("arrow-up", "arrow-down"):
        up = name == "arrow-up"
        y_sh_a, y_sh_b = (big * 0.62, big * 0.92) if up else (big * 0.08, big * 0.38)
        d.rectangle((big * 0.42, y_sh_a, big * 0.58, y_sh_b), fill=c + (255,))
        if up:
            d.polygon([(big * 0.5, big * 0.08), (big * 0.2, big * 0.42), (big * 0.8, big * 0.42)],
                      fill=c + (255,))
        else:
            d.polygon([(big * 0.5, big * 0.92), (big * 0.2, big * 0.58), (big * 0.8, big * 0.58)],
                      fill=c + (255,))
    elif name == "eye":
        d.arc((big * 0.1, big * 0.2, big * 0.9, big * 1.0), 200, 340, fill=c + (255,), width=w)
        d.arc((big * 0.1, big * 0.0, big * 0.9, big * 0.8), 20, 160, fill=c + (255,), width=w)
        d.ellipse((big * 0.4, big * 0.4, big * 0.6, big * 0.6), outline=c + (255,), width=w)
    elif name == "lock":
        d.rounded_rectangle((big * 0.2, big * 0.45, big * 0.8, big * 0.9), radius=w * 2,
                            outline=c + (255,), width=w)
        d.arc((big * 0.32, big * 0.1, big * 0.68, big * 0.55), 180, 360, fill=c + (255,), width=w)
        d.ellipse((big * 0.45, big * 0.58, big * 0.55, big * 0.70), fill=c + (255,))
    elif name == "scale":
        d.line([(big * 0.5, big * 0.1), (big * 0.5, big * 0.8)], fill=c + (255,), width=w)
        d.line([(big * 0.2, big * 0.24), (big * 0.8, big * 0.24)], fill=c + (255,), width=w)
        for hx in (0.2, 0.8):
            d.polygon([(big * hx, big * 0.24), (big * (hx - 0.11), big * 0.52),
                       (big * (hx + 0.11), big * 0.52)], outline=c + (255,), width=w)
        d.line([(big * 0.3, big * 0.88), (big * 0.7, big * 0.88)], fill=c + (255,), width=w)
    else:  # 兜底：环形节点（总比空白好）
        d.ellipse((big * 0.15, big * 0.15, big * 0.85, big * 0.85), outline=c + (255,), width=w)
        d.ellipse((big * 0.42, big * 0.42, big * 0.58, big * 0.58), fill=c + (255,))


def _iconcallout(img, t, dur, spec):
    """图标要点：几何符号 + 标题 + 说明；符号先行 pop，文字延 80ms（规格 §C5）。

    schema：items=[{icon:"gear|drop|bolt|chip|db|shield|clock|arrow-up|arrow-down|eye|lock|scale",
             t,d}]；cols 缺省 3（>3 自动两行）。图标描边 BRAND.500。
    """
    items = [it for it in (spec.get("items") or []) if isinstance(it, dict)]
    if not items:
        return
    p = t / dur if dur else 1
    n = min(len(items), 6)
    items = items[:n]
    top, bottom, left, right = _band()
    cols_n = int(spec.get("cols") or (3 if n > 2 else n))
    cols_n = min(cols_n, 3)
    rows_n = math.ceil(n / cols_n)
    cell_w = (right - left) / cols_n
    cell_h = (bottom - top) / rows_n
    icon_px = int(R.fs(112))
    for i, it in enumerate(items):
        r_i, c_i = divmod(i, cols_n)
        a = _appear(p, _seq_at(i, n, p, (0.04, min(0.4, 1.2 / max(dur, 0.1)))),
                    _fade_frac(dur))
        if a <= 0:
            continue
        x0 = left + cell_w * c_i
        y0 = top + cell_h * r_i
        # 图标：格内左上；4× 超采样后一次 paste（带淡入 alpha）
        name = str(it.get("icon") or "chip")
        col = tuple(R.ACCENT) if i == n - 1 else tuple(R.INK["400"])
        ic = _icon_layer(icon_px, lambda dd, pp, bg, _n=name, _c=col: _draw_icon(dd, pp, bg, _n, _c))
        if a < 1:
            ic = Image.eval(ic, lambda v: v)  # 保持通道；alpha 在 paste 时乘
        alpha_img = Image.new("RGBA", ic.size, (0, 0, 0, 0))
        alpha_img.paste(ic, (0, 0), ic)
        if a < 1:
            r, g, b, al = alpha_img.split()
            al = al.point(lambda v: int(v * a))
            alpha_img = Image.merge("RGBA", (r, g, b, al))
        ix = x0 + R.fs(8)
        iy = y0 + cell_h / 2 - icon_px / 2
        img.paste(alpha_img, (int(ix), int(iy)), alpha_img)
        tx = ix + icon_px + R.fs(28)
        ty = y0 + cell_h / 2
        tt = str(it.get("t") or "")
        sz = _fit_size(tt, x0 + cell_w - tx - R.fs(16), R.fs(44), min_size=R.fs(28))
        S.text(img, (tx, ty - (R.fs(26) if it.get("d") else 0)), tt, sz,
               fill=R.INK["0"], bold=True, anchor="lm", alpha=a)
        if it.get("d"):
            S.text(img, (tx, ty + R.fs(30)), str(it["d"]), R.fs(28),
                   fill=R.INK["300"], anchor="lm", alpha=a * 0.95)
    _note_band(img, spec.get("note"), _appear(p, 0.6))


# ---------------------------------------------------------------- 引用卡

def _quote(img, t, dur, spec):
    """引用卡：大引号字位 + 引文 ≤3 行 + 关键词下划线 + 来源行（规格 §C7）。

    schema：{"text":"……","source":"ISO 2533:1975","hl":["关键词"]}
    禁左侧竖色条（anti-slope）；引号是几何字位（240px BRAND.500 alpha0.15）。
    """
    text = str(spec.get("text") or "").strip()
    if not text:
        return
    p = t / dur if dur else 1
    top, bottom, left, right = _band()
    a = _appear(p, 0.02, _fade_frac(dur))
    # 引号字形：用字体的左双引号，超大低对比
    S.text(img, (left + R.fs(10), top + R.fs(30)), "“", R.fs(240),
           fill=tuple(R.ACCENT), bold=True, anchor="la", alpha=0.15 * a)
    measure = min(right - left, int(R.fs(900)))
    qy = top + R.fs(150)
    size = R.fs(52)
    lines = S.wrap(text, size, measure)
    while len(lines) > 3 and size > R.fs(34):
        size -= 2
        lines = S.wrap(text, size, measure)
    hl = [str(x) for x in (spec.get("hl") or [])]
    for i, ln in enumerate(lines):
        la = _appear(p, 0.15 + i * 0.08, _fade_frac(dur))
        y = qy + (i + 0.5) * size * 1.5
        runs = SceneAPI._emphasis_runs(ln, hl)
        x = left
        for seg, on in runs:
            seg_w = R.font(size, bold=True).getlength(seg)
            S.text(img, (x, y), seg, size, fill=R.TEXT, bold=True, anchor="lm", alpha=la)
            if on:
                S.highlight_bar(img, int(x), int(x + seg_w), int(y + size * 0.62),
                                6, p=1.0, color=tuple(R.AMBER), radius=3,
                                alpha=0.9 * la)
            x += seg_w
    src = str(spec.get("source") or "")
    if src:
        sy = top + R.fs(150) + len(lines) * size * 1.5 + R.fs(70)
        sa = _appear(p, 0.5)
        _hair(img, left, sy - R.fs(12), left + R.fs(48), sy - R.fs(12),
              color=R.ACCENT, alpha=200 * sa, width=3)
        S.text(img, (left + R.fs(64), sy), src, R.fs(24), fill=R.INK["300"],
               anchor="lm", alpha=sa)
    _note_band(img, spec.get("note"), _appear(p, 0.65))


KINDS = {
    "table": _table,
    "chart": _chart,
    "line": _chart,          # 旧别名（area）
    "area": _chart,          # 显式别名
    "kpi": _kpi,
    "split": _split,
    "diagram": _diagram,
    "iconcallout": _iconcallout,
    "quote": _quote,
}
