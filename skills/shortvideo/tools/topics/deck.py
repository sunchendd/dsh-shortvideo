"""deck：数据驱动的通用分镜题材包。

不写 Python 也能出片：content.json 里用 `deck` 描述每个镜头画什么，这个题材包负责渲染。
（对应"创意 → 视频"这一步：创意总监只要产出 narration + deck，流水线就能出片。）

支持的 kind：
  big      大字入场（1~3 行 + 可选副标）—— 钩子/结论
  cards    1~4 张卡片（序号 + 标题 + 说明），依次点亮 —— 规则/要点
  bars     条形对比（按数值比例），可选结论注 —— 数据/对比
  compare  左右两栏对比（大数值 + 标签），带 VS —— 反常识/翻倍
  formula  公式块（词块 + 等号）—— 原理/定理
  steps    竖排序号步骤，当前步高亮 —— 流程/实战
  list     逐条出现的清单 —— 三条建议/清单
  bits     格子阵（0/1、开/关），按 items 填色 —— 二进制/开关类

deck 写法（content.json 顶层）：
  "deck": {
    "hook":   {"kind": "big", "lines": ["0.1 + 0.2", "≠ 0.3"], "sub": "为什么？"},
    "rule":   {"kind": "cards", "items": [{"t": "0.1", "d": "二进制里是无限循环"}, ...]},
    "insight":{"kind": "bars", "items": [{"label": "0.1", "v": 1.0}, ...], "note": "..."},
    "reveal": {"kind": "formula", "parts": ["0.1+0.2", "=", "0.30000000000000004"]},
    "solve":  {"kind": "steps", "items": [{"t": "比较用容差"}, ...]}
  }
"""
import math

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + "/..")

from shortvideo import runtime as R
from shortvideo.scenes import SceneAPI as S  # noqa: F401  (供 scene_fn 签名使用)


def prepare(ctx):
    """把 deck 规范挂到 ctx 上，返回给 make.py 合并。"""
    content = ctx.get("content") or {}
    deck = ctx.get("deck") or content.get("deck") or {}
    return {"deck": deck}


# ---------------------------------------------------------------- 工具

def _note(img, text, y=None, size=None, alpha=1.0, color=None):
    """镜头注脚：放在字幕区上方（y≈1430），字号比字幕小、颜色更淡。

    字号 42→48：42px 在 240px 信息流缩略图里只有 **9.3px**、笔画 0.78px，是糊的；
    48px 对应 10.7px。9 个镜头种类共用这个入口，所以加**自动收缩**兜住长注脚，
    宁可个别长句缩回 40，也不让短句跟着一起看不清。
    横屏：默认字号经 R.fs() 折算（48→37），显式传 size 的调用方自己负责折算。
    """
    if not text or alpha <= 0.02:
        return
    if size is None:
        size = R.fs(48)
    y = int(R.H * 0.745) if y is None else y
    text = str(text)
    max_w = R.W - 2 * R.GUTTER
    while size > 40 and R.font(size).getlength(text) > max_w:
        size -= 2
    S.text(img, (R.W / 2, y), text, size, fill=tuple(color or R.DIM),
           bold=False, anchor="mm", alpha=alpha)


def _ease(p):
    return 1 - (1 - R.clamp(p)) ** 3


def _appear(p, start, dur=0.18):
    """第 start 比例处开始出现，dur 比例内淡入完。返回 0~1 透明度。"""
    if p <= start:
        return 0.0
    return R.clamp((p - start) / max(1e-6, dur))


def _fade_frac(dur, seconds=0.22):
    """把"秒"换算成"镜头进度比例"：镜头越长，同一段动画占的比例越小。

    直接用 0.14 这种固定比例，在 7 秒镜头里就是 1 秒的缓慢淡入——开头又是空画面。
    """
    return min(0.5, max(0.04, seconds / max(0.5, dur)))


_CUR_DUR = 1.0          # 由 build() 在每个镜头开始前写入，用于算"元素到场窗口"


def _default_span():
    """元素到场的默认窗口。

    长镜头按比例走（0.5 = 一半时长内全部到场）；**短镜头改成按绝对时间**
    （1.7 秒内到场）：4.9 秒的镜头若按 0.5 比例，第二个元素要 2.5 秒才出现，
    而短版总共只有 18 秒——前 1 秒几乎是空画面，直接伤完播。
    """
    if _CUR_DUR < 6.0:
        return (0.0, max(0.30, min(0.50, 1.7 / max(_CUR_DUR, 0.1))))
    return (0.00, 0.50)


def _seq_at(i, n, p, span=None):
    """第 i/n 个元素的出现起点（默认：第一个 0.0 就出现）。

    早先的默认值是 (0.10, 0.78)：镜头开头 1~2 秒画面是空的（只剩字幕），
    实测被 qa.py 判为"画面太空"，直接伤完播。所以第一个元素必须立刻可见。
    """
    a, b = span or _default_span()
    return a + (b - a) * (i / max(1, n if n > 1 else 1))


def _fit_size(text, max_w, size, bold=True, min_size=24):
    s = size
    while s > min_size:
        if R.font(s, bold=bold).getlength(text) <= max_w:
            return s
        s -= 2
    return min_size


# ---------------------------------------------------------------- 各 kind

def _big(img, t, dur, spec):
    lines = [str(x) for x in (spec.get("lines") or [spec.get("text") or ""]) if str(x).strip()][:3]
    if not lines:
        return
    p = t / dur if dur else 1
    n = len(lines)
    # 字号先"撑满宽度"再取最小值：原来 1 行封顶 260px、多行 200px（3 行 156），
    # 结果「男 8 个」这种四字钩子只占半幅宽（画面墨量 1.53%，门槛 1.8% 不过）。
    # 竖屏大字报的规矩是短句要大到接近满宽，长句才靠自动收缩。
    # 横屏（fs 折算后 203/156/122）：宽度翻倍不再喂给字号——省出的宽度给元素（v3），
    # 钩子大字也按密度系数收缩（用户要求：缩小字体，靠画面元素补信息量）。
    cap = {1: R.fs(260), 2: R.fs(200)}.get(n, R.fs(156))
    sizes = [_fit_size(ln, R.W - 200, cap) for ln in lines]
    size = min(sizes)
    line_h = int(size * 1.24)
    y0 = int(R.H * 0.40 - line_h * n / 2)
    accent = tuple(spec.get("accent") or R.ACCENT)
    # 错峰间隔要跟镜长走：固定 0.12s 时，7s 长的钩子镜会在 0.8s 后就没动静了
    # （hookaudit 实测前 3 秒有 1.4s 像素零变化）。按镜长给间隔，第二行在长镜里
    # 1.5~1.8s 才砸进来，正好补上死区。
    # 错峰上限 1.1s：首行改成 t=0 完成态之后，若第二行 1.75s 才来，
    # 前 3 秒会出现 1.4s 的像素静止段（hookaudit 阈值 1.2s，实测 5 条片子踩线）。
    # 1.1s 让第 2 行在 1.1s 内落地，静帧回到 1.0s 以内。
    stagger = min(1.1, max(0.12, dur * 0.16)) if dur else 0.12
    # 预滚 0.18s：第一行在 t=0 就已经砸到一半（alpha≈0.7），而不是从全黑开始。
    # 动机是实测：checklist 用 1fps 采样，t=0 那帧几乎空白，前 0.5s 平均墨量 1.60~1.77%
    # 压线不过（门槛 1.8%）。观众侧的感受也对——开场第一帧就该有内容。
    for i, ln in enumerate(lines):
        S.kinetic_text(img, (R.W / 2, y0 + line_h * i + line_h / 2), ln, size,
                       fill=tuple(spec.get("color") or R.TEXT),
                       # 第一行给一个"已完成"的 t（动画早已播完）：首帧就是完整大字。
                       # 实测 checklist 用 1fps 采样，只看 t=0 那一帧；从 0 开始砸的话
                       # 首帧只有半个字，前 0.5s 墨量 1.53%（门槛 1.8%）。
                       # 动效交给第 2、3 行的错峰砸入 + 中段扫线，不靠首帧。
                       t=(10.0 if i == 0 else t - i * stagger + 0.26), dur=0.30,
                       style=spec.get("style") or "slam",
                       stroke=tuple(spec.get("stroke") or R.BG_BOT), stroke_w=max(3, size // 22),
                       # 阴影是给深色底做的"压边"，白底上会变成一圈灰糊（实测标题发脏）
                       shadow=0.0 if R.LIGHT else 0.8)
    # 第二拍：中段（约 35% 处）从中间向两边扫出一条强调下划线。
    # 钩子镜常 7s 长，大字 0.7s 就砸完了，中段没有任何变化——hookaudit 实测
    # 12/27 条在前 3 秒有 0.9~1.4s 像素零变化。这条"扫线"既是设计语言也是第二拍。
    # 扫线要"慢慢拉长"而不是"唰一下就完"：钩子镜 7s 长，字幕按词高亮会出现
    # 1.4s 完全不变的窗口（实测 19 号 1.7~3.1s 像素零变化），
    # 把扫线时长拉到镜长的 55%，这段就一直在动。
    # 扫线要"铺满镜长"：长镜（7s）用 0.15~0.70，短镜（3.7s）用 0.32~0.95，
    # 否则短镜的扫线在 1.5s 就跑完，后面 1.3s 画面完全静止（short-07 实测）。
    short_shot = (dur or 9.0) < 5.0
    sweep_at = float(spec.get("sweep_at") or (0.32 if short_shot else 0.15))
    sw = R.clamp((p - sweep_at) / float(spec.get("sweep_span") or (0.62 if short_shot else 0.55)))
    if sw > 0:
        y_line = int(y0 + line_h * n - line_h * 0.12)
        # 缓出（1-(1-sw)^3）而不是 smoothstep：smoothstep 两头都慢，
        # 6px 高的扫线在 4.8s 里只长几十像素，10fps 采样下前后帧像素完全相同，
        # hookaudit 仍然判"1.4s 静止"。缓出把运动集中在开头 1s，才真的看得见。
        half = (R.W * 0.30) * (1 - (1 - sw) ** 3)
        S.highlight_bar(img, int(R.W / 2 - half), int(R.W / 2 + half),
                        y_line, 6, p=1.0, color=accent, radius=3, alpha=0.95)
    if spec.get("sub"):
        # 副标按**绝对时间**入场（t≥1.1s），不用 p*dur：
        # 钩子镜往往 7s 长，按 45% 算要到 3.3s 才动，于是 1.7~3.1s 画面完全静止——
        # 实测 27 条里有 12 条在前 3 秒存在 0.9~1.4s 的静止段（hookaudit 查出来的）。
        # 短镜头的副标要更晚：3.7s 的钩子镜里，扫线（6px 细线）在手机上根本看不出动，
        # 必须有一个"整块元素出现"才算第二拍。按镜长给到 55%，长镜仍是 1.05s。
        # 2.0s 的第三拍：副标用 kinetic 砸入（整块元素），而不是淡入。
        # 起因：hookaudit 量的是"画面变化量"，发丝级的扫线增长（前后帧均值差 0.09%）
        # 不算变化，08/13/22 三条因此判 1.4s 静止。副标砸入是整块像素在动。
        # 短镜也一样放 2.0s：short-07 的钩子 4.2s，副标 1.05s 入场后 1.8~3.1s 又静止了。
        sub_at = 2.0
        a = R.clamp((t - sub_at) / 0.40)
        _note(img, spec["sub"], y=int(y0 + line_h * n + 96), size=int(size * 0.34),
              alpha=a, color=accent)


def _cards(img, t, dur, spec):
    items = spec.get("items") or []
    if not items:
        return
    p = t / dur if dur else 1
    n = len(items)
    top, bottom = int(R.H * 0.30), int(R.H * 0.78)
    row_h = min(int((bottom - top) / n), 210)
    total_h = row_h * n
    y = top + ((bottom - top) - total_h) // 2
    for i, it in enumerate(items):
        a = _appear(p, _seq_at(i, n, p))
        if a <= 0:
            continue
        cy = y + row_h * i + row_h / 2
        col = R.ACCENT if i % 2 == 0 else R.TILE_ON
        S.number_badge(img, 150, cy, i + 1, r=int(row_h * 0.24), color=col, alpha=a)
        title = str(it.get("t") or "")
        size = _fit_size(title, R.W - 380, int(row_h * 0.36))
        S.text(img, (240, cy - row_h * 0.12), title, size, fill=R.TEXT, bold=True,
               anchor="lm", alpha=a)
        if it.get("d"):
            S.text(img, (240, cy + row_h * 0.24), str(it["d"]), int(row_h * 0.24),
                   fill=R.DIM, bold=False, anchor="lm", alpha=a * 0.95)
        # 全部卡片出完之后，一条细亮线在卡片区缓缓扫过，避免整段画面凝固
        if spec.get("sweep", True) and p > 0.58:
            _sweep_line(img, (150, y + 6, R.W - 120, y + 14), p,
                        color=col, alpha=0.28, from_p=0.58)
    if spec.get("note"):
        _note(img, spec["note"], y=int(R.H * 0.80), alpha=_appear(p, 0.5))


def _bars(img, t, dur, spec):
    """横向条形对比：左侧标签、条、右侧数值；最长的一条用强调色。"""
    items = spec.get("items") or []
    if not items:
        return
    p = t / dur if dur else 1
    # 条长满用 2.4 秒（原来按比例 0.55 走，8.6 秒的镜头要 4.7 秒才长完，太磨）
    reveal = _ease(R.clamp((p - 0.05) / max(0.001, min(0.55, 2.4 / max(dur, 0.1)))))
    vals = [float(it.get("v", 0)) for it in items]
    vmax = max(vals) or 1.0
    n = len(items)
    top = int(R.H * 0.34)
    row_h = min(int(R.H * 0.44 / max(1, n)), 150)
    x0, x1 = 110, R.W - 110
    track_w = x1 - x0
    peak = max(range(n), key=lambda i: vals[i])
    for i, (it, v) in enumerate(zip(items, vals)):
        a = _appear(p, _seq_at(i, n, p), _fade_frac(dur))
        if a <= 0:
            continue
        cy = top + row_h * i + row_h / 2
        col = R.ACCENT if i == peak else R.TILE_ON
        S.text(img, (x0, cy - row_h * 0.24), str(it.get("label", "")), R.fs(40),
               fill=R.DIM, bold=True, anchor="lm", alpha=a)
        if it.get("value"):
            # 数值右对齐在同一行的右端：两根条的数值成列，不跟着条长跑
            S.text(img, (x1, cy - row_h * 0.24), str(it["value"]), R.fs(44),
                   fill=col, bold=True, anchor="rm", alpha=a)
        bh = int(row_h * 0.28)
        S.panel(img, (x0, cy + 8, x1, cy + 8 + bh), fill=(255, 255, 255), alpha=0.06 * a,
                radius=bh // 2)
        fill_w = (track_w - 4) * (v / vmax) * reveal
        if fill_w > 2:
            S.panel(img, (x0 + 2, cy + 10, x0 + 2 + fill_w, cy + 6 + bh),
                    fill=col, alpha=0.95 * a, radius=bh // 2)
            # 长满之后（p>0.62）一道慢扫光：约 4 秒走完全长，肉眼几乎察觉不到，
            # 但整段画面不会变成一张静止图
            if spec.get("sweep", True) and p > 0.62:
                sp = R.clamp((p - 0.62) / 0.38)
                sw = 90
                sx = x0 + 2 + sp * (fill_w + sw) - sw
                left, right = max(x0 + 2, sx), min(x0 + 2 + fill_w, sx + sw)
                if right - left > 4:
                    S.panel(img, (left, cy + 10, right, cy + 6 + bh),
                            fill=(255, 255, 255), alpha=0.16 * a, radius=bh // 2)

    if spec.get("note"):
        _note(img, spec["note"], y=int(R.H * 0.70), alpha=_appear(p, 0.5))


def _sweep_line(img, box, p, color=None, alpha=0.35, from_p=0.55, vertical=False):
    """在 box 里画一道随时间横向移动的细亮线（8px 高）。

    用途：内容元素出现完之后画面不要变成静止图。成本只有一次 panel 绘制，
    肉眼几乎察觉不到"在动"，但同一镜头内的两帧不会像素一致。
    """
    x0, y0, x1, y1 = box
    sp = R.clamp((p - from_p) / max(0.01, 1.0 - from_p))
    if vertical:
        # 细横线沿链向下扫（不用大色块：实测 760x120 的色块差异 16 万像素，
        # 已经不是"察觉不到的微动"，而是"有东西在滑下来"）
        if y1 - y0 < 60:
            return
        y = y0 + sp * (y1 - y0)
        S.panel(img, (x0, y - 4, x1, y + 4), fill=color or (255, 255, 255),
                alpha=alpha, radius=4)
        return
    if x1 - x0 < 40:
        return
    w = 140
    x = x0 + sp * ((x1 - x0) + w) - w
    left, right = max(x0, x), min(x1, x + w)
    if right - left > 6:
        S.panel(img, (left, y0, right, y1), fill=color or (255, 255, 255), alpha=alpha, radius=4)


def _compare(img, t, dur, spec):
    left, right = spec.get("left") or {}, spec.get("right") or {}
    p = t / dur if dur else 1
    # 两栏尽快出现（只留一点点错峰），否则前半段画面是"半张脸"
    a1 = _appear(p, 0.02)
    a2 = _appear(p, 0.14)
    cy = int(R.H * 0.46)
    bw, bh = int(R.W * 0.40), int(R.H * 0.40)
    for side, box, a, col in (
            (left, (int(R.W * 0.05), cy - bh // 2), a1, R.TILE_ON),
            (right, (int(R.W * 0.55), cy - bh // 2), a2, R.ACCENT)):
        x0, y0 = box
        S.panel(img, (x0, y0, x0 + bw, y0 + bh), fill=(10, 14, 26), alpha=0.55 * a,
                radius=28, outline=col)
        S.text(img, (x0 + bw / 2, y0 + bh * 0.26), str(side.get("label", "")), 40,
               fill=R.DIM, bold=True, anchor="mm", alpha=a)
        S.text(img, (x0 + bw / 2, y0 + bh * 0.58), str(side.get("value", "")), 118,
               fill=col, bold=True, anchor="mm", alpha=a)
        if side.get("note"):
            S.text(img, (x0 + bw / 2, y0 + bh * 0.85), str(side["note"]), 36,
                   fill=R.TEXT, bold=False, anchor="mm", alpha=a)
    # 中间分隔线：两栏之间加一条竖线，视觉上把 0.26H~0.66H 撑起来
    S.panel(img, (int(R.W / 2) - 2, cy - bh // 2 + 10, int(R.W / 2) + 2, cy + bh // 2 - 10),
            fill=(255, 255, 255), alpha=0.12 * min(a1, a2), radius=2)
    S.kinetic_text(img, (R.W / 2, cy), "VS", 70, fill=R.TEXT, t=t - 0.35, dur=0.4,
                   style="pop", stroke=R.BG_BOT, stroke_w=4, shadow=0.9)
    if spec.get("note"):
        _note(img, spec["note"], alpha=_appear(p, 0.6))


def _formula(img, t, dur, spec):
    """公式块：自动缩字号，太宽自动拆两行（长数字串很常见）。"""
    parts = [str(x) for x in (spec.get("parts") or []) if str(x).strip()]
    if not parts:
        return
    # 手动断行：parts 里写 "|" 表示强制换行（箭头/等号挂在行首不好看时用）
    forced = spec.get("break_before") or []
    for i, x in enumerate(parts):
        if str(x).strip() in forced and i:      # 在该片段前断行
            pass
    p = t / dur if dur else 1
    a = _appear(p, 0.0, _fade_frac(dur))
    max_w = R.W - 160

    def mk(chunk, size):
        ps = []
        for i, x in enumerate(chunk):
            opts = set(x.strip())
            if opts and opts <= set("+-*/=<>≈≠"):
                x = f" {x.strip()} "        # 运算符两侧留气口
            ps.append((x, size, (R.ACCENT if i % 2 else R.TEXT),
                       any(c.isdigit() or c in "+-*/=.<>" for c in x), 0))
        return ps

    def width(chunk, size):
        return sum(R.font(sz, math=m).getlength(x) for x, sz, _c, m, _d in mk(chunk, size))

    # 贪心断行 × 字号搜索：优先大字，其次行数
    def wrap_at(size):
        out, cur = [], []
        for x in parts:
            if str(x).strip() == "|":           # 手动断行标记
                if cur:
                    out.append(cur)
                    cur = []
                continue
            cand = cur + [x]
            if cur and width(cand, size) > max_w:
                out.append(cur)
                cur = [x]
            else:
                cur = cand
        if cur:
            out.append(cur)
        return out

    size, lines = R.fs(96), wrap_at(R.fs(96))
    while size > 40 and (len(lines) > 3 or max(width(ch, size) for ch in lines) > max_w):
        size -= 4
        lines = wrap_at(size)
    cy0 = int(R.H * 0.42) - (len(lines) - 1) * size * 0.7
    for i, ch in enumerate(lines):
        S.formula(img, R.W / 2, int(cy0 + i * size * 1.4), mk(ch, size), alpha=a)
    if spec.get("note"):
        _note(img, spec["note"], y=int(R.H * 0.66), alpha=_appear(p, 0.45))


def _steps(img, t, dur, spec):
    items = spec.get("items") or []
    if not items:
        return
    p = t / dur if dur else 1
    n = len(items)
    top = int(R.H * 0.32)
    row_h = min(int(R.H * 0.42 / max(1, n)), R.fs(140))
    cur = min(n - 1, int(R.clamp(p * 1.15) * n))
    for i, it in enumerate(items):
        y = top + row_h * i
        on = i <= cur
        col = R.ACCENT if i == cur else (R.TILE_ON if on else R.FAINT)
        S.number_badge(img, 150, y + row_h / 2, i + 1, r=R.fs(38), color=col,
                       alpha=1.0 if on else 0.45)
        S.text(img, (230, y + row_h / 2), str(it.get("t") or it), R.fs(46),
               fill=R.TEXT if on else R.DIM, bold=on, anchor="lm",
               alpha=1.0 if on else 0.55)
    if spec.get("note"):
        _note(img, spec["note"], alpha=_appear(p, 0.7))


def _list(img, t, dur, spec):
    _cards(img, t, dur, {"items": [{"t": x} if isinstance(x, str) else x
                                   for x in (spec.get("items") or [])],
                         "note": spec.get("note")})


def _bits(img, t, dur, spec):
    items = spec.get("items") or []
    if not items:
        return
    p = t / dur if dur else 1
    n = len(items)
    # per_line：一排放几个。用来表达"分组"——比如一个汉字占 3 个字节，
    # 就设 per_line=3，每行正好是一个字，语义一眼可见（否则 12 个格子看着像重复）
    cols = int(spec.get("per_line") or 0) or (n if n <= 7 else 6)
    rows = math.ceil(n / cols)
    gap = 16
    # 横屏格子同时被宽高夹住（宽 1920 富余，高 1080 才是约束），字号随 cell 缩放
    cell = min(int(spec.get("cell") or R.fs(150)),
               int((R.W - 220 - gap * (cols - 1)) / cols),
               int((R.H * 0.46 - gap * (rows - 1)) / rows))
    gx = R.W / 2 - (cell * cols + gap * (cols - 1)) / 2
    gy = int(R.H * 0.40) - (cell * rows + gap * (rows - 1)) / 2
    # 格子是同质小元素，没必要按镜头比例慢慢铺：2.2 秒内全部到位就够
    span = (0.0, min(0.5, 2.2 / max(dur, 0.1)))
    for i, it in enumerate(items):
        a = _appear(p, _seq_at(i, n, p, span), _fade_frac(dur))
        if a <= 0:
            continue
        r_, c_ = divmod(i, cols)
        x = gx + c_ * (cell + gap)
        y = gy + r_ * (cell + gap)
        on = bool(it.get("on", it.get("v", 1)))
        # 点亮的格子给一层淡强调色底：只用描边+单字时画面墨量只有 2% 左右，
        # 是全部版式里最薄的开场。加淡底之后一格=一块色，一眼看得出"哪些位是 1"。
        S.panel(img, (x, y, x + cell, y + cell),
                fill=(R.ACCENT[0] // 6, R.ACCENT[1] // 6, R.ACCENT[2] // 6) if on else (10, 14, 26),
                alpha=(0.85 if on else 0.35) * a, radius=14,
                outline=R.ACCENT if on else R.FAINT)
        S.text(img, (x + cell / 2, y + cell / 2), str(it.get("label", "1" if on else "0")),
               int(cell * 0.46), fill=R.ACCENT if on else R.DIM, bold=True,
               anchor="mm", alpha=a)
    if spec.get("note"):
        _note(img, spec["note"], y=int(R.H * 0.72), alpha=_appear(p, 0.6))


def _digits(img, t, dur, spec):
    """数字/二进制串：等宽逐字排，可高亮重复段、可在某处画"截断"标记。

    spec: {"text": "0.0001100110011…", "highlight": "0011", "cut": 20,
           "note": "...", "size": 64}
    """
    text = str(spec.get("text") or "")
    if not text:
        return
    p = t / dur if dur else 1
    a = _appear(p, 0.0, _fade_frac(dur))
    hl = spec.get("highlight") or ""
    cut = spec.get("cut")
    size = int(spec.get("size") or R.fs(64))
    # per_line 默认随画幅宽给：横屏一行能容纳更多字符（宽度自适应收缩兜底）
    per_line = int(spec.get("per_line") or (24 if R.LAND else 18))
    max_w = R.W - 200
    # 按字符宽度自适应字号
    while size > 26 and R.font(size, bold=True).getlength("0" * min(per_line, len(text))) > max_w:
        size -= 2
    f = R.font(size, bold=True)
    chunk = max(6, int(max_w // max(1, f.getlength("0"))))
    lines = [text[i:i + chunk] for i in range(0, len(text), chunk)][:3]
    line_h = int(size * 1.5)
    y0 = int(R.H * 0.40 - line_h * len(lines) / 2)
    hl_ranges = []
    if hl:
        start = 0
        while True:
            k = text.find(hl, start)
            if k < 0:
                break
            hl_ranges.append((k, k + len(hl)))
            start = k + len(hl)
    idx = 0
    for li, ln in enumerate(lines):
        x = R.W / 2 - f.getlength(ln) / 2
        y = y0 + li * line_h
        for ch in ln:
            on = any(a0 <= idx < a1 for a0, a1 in hl_ranges)
            col = R.AMBER if on else R.TEXT
            if cut is not None and idx >= cut:
                col = R.FAINT
            S.text(img, (x, y), ch, size, fill=col, bold=True, anchor="lm", alpha=a)
            x += f.getlength(ch)
            idx += 1
    if cut is not None:
        # 截断处的竖线 + 标记
        cut_line = [i for i, ln in enumerate(lines)
                    if cut <= sum(len(x) for x in lines[:i + 1]) and cut > sum(len(x) for x in lines[:i])]
        if cut_line:
            li = cut_line[0]
            off = cut - sum(len(x) for x in lines[:li])
            seg = lines[li][:off]
            x = R.W / 2 - f.getlength(lines[li]) / 2 + f.getlength(seg)
            y = y0 + li * line_h
            S.panel(img, (x - 3, y - size * 0.72, x + 3, y + size * 0.72),
                    fill=R.ACCENT, alpha=0.95 * a, radius=2)
    if spec.get("note"):
        S.caption(img, str(spec["note"]), _appear(p, 0.5), y=int(R.H * 0.66), size=R.fs(int(R.TS["label"])))


def _stat(img, t, dur, spec):
    """巨型数字 + 单位 + 说明（数字冲击镜；带滚动计数动画）。"""
    value = spec.get("value")
    if value is None:
        return
    p = t / dur if dur else 1
    a = _appear(p, 0.04, 0.25)
    try:
        target = float(str(value).replace(",", ""))
        pct = _ease(R.clamp((p - 0.04) / 0.7))
        # 从 60% 起数，而不是从 0：从 0 数起时前 0.5 秒屏幕上是"0"，钩子镜头等于空着。
        # 60% 起数既保留"数字在跳"的感觉，首帧又有足够的信息量（实测开场墨量翻倍）。
        shown = target * (0.60 + 0.40 * pct)
        text = (f"{shown:.{spec.get('digits', 2) if target % 1 else 0}f}"
                if spec.get("count", True) else str(value))
        if spec.get("count", True) and target % 1 == 0:
            text = f"{int(round(shown))}"
    except ValueError:
        text = str(value)
    unit = str(spec.get("unit") or "")
    size = 200
    while size > 60 and R.font(size, bold=True).getlength(text + unit) > R.W - 160:
        size -= 6
    # 数完之后不能"死"在那儿：最后 45% 的时间里极缓慢放大 2.5%，
    # 观众察觉不到"在动"，但画面不会像一张截图（实测能明显降低"是否卡了"的错觉）
    hold = R.clamp((p - 0.55) / 0.45)
    if spec.get("breathe", True):
        # 线性而不是 ease_out：ease_out 在 hold 前段就基本到顶，后段等于没动
        size = int(size * (1.0 + 0.04 * hold))
    S.kinetic_text(img, (R.W / 2, int(R.H * 0.38)), text, size, fill=tuple(spec.get("color") or R.ACCENT),
                   t=t - 0.05, dur=0.45, style="slam", stroke=R.BG_BOT,
                   stroke_w=max(4, size // 24), shadow=0.9, alpha=a)
    if unit:
        S.text(img, (R.W / 2, int(R.H * 0.38) + size * 0.62), unit, int(size * 0.30),
               fill=R.TEXT, bold=True, anchor="mm", alpha=a)
    if spec.get("label"):
        S.text(img, (R.W / 2, int(R.H * 0.38) + size * 0.62 + 90), str(spec["label"]),
               int(size * 0.24), fill=R.DIM, bold=False, anchor="mm", alpha=_appear(p, 0.25))
    if spec.get("note"):
        _note(img, spec["note"], alpha=_appear(p, 0.55))


def _timeline(img, t, dur, spec):
    """时间轴：≤4 个节点走竖版（铺满竖屏），≥5 个节点走横版。

    竖屏 9:16 里横排时间轴只能占中间一条横带，上下全空——这正是 pace.py 报的
    "画面墨量偏薄"。节点少的时候改竖排，纵向从 0.26H 铺到 0.74H。
    """
    items = spec.get("items") or []
    if not items:
        return
    p = t / dur if dur else 1
    n = len(items)
    layout = str(spec.get("layout") or "")
    # 竖版判定：显式 layout=="v" 永远竖版；否则只有竖屏才因"节点少"转竖版——
    # 横屏宽度足够，≤4 节点也横排（竖排会浪费左右两翼）。
    want_v = layout == "v" or (not R.LAND and layout != "h" and n <= 4)
    if want_v:
        return _timeline_v(img, t, dur, spec)
    y = int(R.H * 0.44)
    x0, x1 = 140, R.W - 140
    step = (x1 - x0) / max(1, n - 1) if n > 1 else 0
    cur = min(n - 1, int(R.clamp(p * 1.1) * n))
    S.panel(img, (x0 - 20, y - 3, x1 + 20, y + 3), fill=(255, 255, 255), alpha=0.10, radius=3)
    grown = x0 + step * (cur + R.clamp((p * 1.1 * n) - cur))
    S.panel(img, (x0 - 20, y - 3, max(x0, grown), y + 3), fill=R.ACCENT, alpha=0.9, radius=3)
    for i, it in enumerate(items):
        cx = x0 + step * i
        done = i <= cur
        r = 26 if i == cur else 18
        col = R.ACCENT if i == cur else (R.TILE_ON if done else R.FAINT)
        S.panel(img, (cx - r, y - r, cx + r, y + r), fill=col, alpha=1.0 if done else 0.5, radius=r)
        S.text(img, (cx, y), str(it.get("k", it.get("at", i + 1))), R.fs(30),
               fill=R.BG_BOT if done else R.DIM, bold=True, anchor="mm")
        a = _appear(p, _seq_at(i, n, p), _fade_frac(dur))
        S.text(img, (cx, y + 74), str(it.get("t", "")), R.fs(38),
               fill=R.TEXT if done else R.DIM, bold=(i == cur), anchor="mm", alpha=max(a, 0.25))
        if it.get("d"):
            S.text(img, (cx, y + 122), str(it["d"]), R.fs(28), fill=R.DIM, bold=False,
                   anchor="mm", alpha=max(a, 0.2))
    if spec.get("note"):
        _note(img, spec["note"], alpha=_appear(p, 0.6))


def _timeline_v(img, t, dur, spec):
    """竖版时间轴：左侧竖轨 + 节点，右侧标题与说明。"""
    items = spec.get("items") or []
    n = len(items)
    p = t / dur if dur else 1
    x = 168
    top, bottom = int(R.H * 0.255), int(R.H * 0.745)
    step = (bottom - top) / max(1, n - 1) if n > 1 else 0
    cur = min(n - 1, int(R.clamp(p * 1.08) * n))
    # 竖轨
    S.panel(img, (x - 4, top - 24, x + 4, bottom + 24), fill=(255, 255, 255),
            alpha=0.09, radius=4)
    grown_to = top + step * (cur + R.clamp((p * 1.08 * n) - cur)) if n > 1 else top
    S.panel(img, (x - 4, top - 24, x + 4, max(top - 24, grown_to)), fill=R.ACCENT,
            alpha=0.85, radius=4)
    for i, it in enumerate(items):
        cy = top + step * i
        done = i <= cur
        r = 34 if i == cur else 24
        col = R.ACCENT if i == cur else (R.TILE_ON if done else R.FAINT)
        a = _appear(p, _seq_at(i, n, p), _fade_frac(dur))
        S.panel(img, (x - r, cy - r, x + r, cy + r), fill=col,
                alpha=1.0 if done else 0.45, radius=r)
        S.text(img, (x, cy), str(it.get("k", it.get("at", i + 1))), R.fs(34),
               fill=R.BG_BOT if done else R.DIM, bold=True, anchor="mm")
        tx, ty = x + 92, cy
        S.text(img, (tx, ty - (26 if it.get("d") else 0)), str(it.get("t", "")), R.fs(48),
               fill=R.TEXT if done else R.DIM, bold=(i == cur), anchor="lm",
               alpha=max(a, 0.3))
        if it.get("d"):
            S.text(img, (tx, ty + 30), str(it["d"]), R.fs(30), fill=R.DIM, bold=False,
                   anchor="lm", alpha=max(a, 0.25))
    if spec.get("note"):
        _note(img, spec["note"], y=int(R.H * 0.80), alpha=_appear(p, 0.6))


def _flow(img, t, dur, spec):
    """竖向因果链：A → B → C，逐级点亮（讲机制/推理用）。"""
    items = spec.get("items") or []
    if not items:
        return
    p = t / dur if dur else 1
    n = len(items)
    row_h = min(300, int(R.H * 0.62 / max(1, n)))
    top = int(R.H * 0.42 - row_h * n / 2)
    bw = R.W - 260
    for i, it in enumerate(items):
        a = _appear(p, _seq_at(i, n, p), _fade_frac(dur))
        if a <= 0:
            continue
        y = top + row_h * i
        box_h = row_h * 0.78
        col = R.ACCENT if i == n - 1 else R.TILE_ON
        S.panel(img, (130, y, 130 + bw, y + box_h), fill=(10, 14, 26), alpha=0.62 * a,
                radius=26, outline=col)
        if it.get("d"):
            S.text(img, (130 + bw / 2, y + box_h * 0.33), str(it.get("t", "")), 46,
                   fill=R.TEXT, bold=True, anchor="mm", alpha=a)
            S.text(img, (130 + bw / 2, y + box_h * 0.70), str(it["d"]), 30,
                   fill=R.DIM, bold=False, anchor="mm", alpha=a)
        else:
            S.text(img, (130 + bw / 2, y + box_h / 2), str(it.get("t", "")), 48,
                   fill=R.TEXT, bold=True, anchor="mm", alpha=a)
        if i < n - 1:
            ay = y + box_h
            S.arrow(img, (130 + bw / 2, ay + 8), (130 + bw / 2, ay + row_h * 0.22),
                    color=col, width=5, head=16, alpha=a)
    # 全部盒子到位后，一条细亮线沿链从上往下缓缓走一遍：
    # 因果链是"逐级点亮"，点亮完就静止最像 PPT，这道扫光把"还在推理"的感觉留住
    if spec.get("sweep", True) and p > 0.6 and n > 1:
        _sweep_line(img, (130, top, 130 + bw, top + row_h * (n - 1) + row_h * 0.78),
                    p, color=R.ACCENT, alpha=0.18, from_p=0.6, vertical=True)
    if spec.get("note"):
        _note(img, spec["note"], alpha=_appear(p, 0.7))


_KINDS = {
    "stat": _stat, "timeline": _timeline, "flow": _flow,"big": _big, "cards": _cards, "bars": _bars, "compare": _compare,
          "formula": _formula, "steps": _steps, "list": _list, "bits": _bits,
          "digits": _digits}

# deck v2 覆盖：compare / flow / cards / stat 换成编辑化版式（无圆角面板、左对齐、单强调色）。
# 放在文件末尾覆盖，调用契约 (img, t, dur, spec) 完全一致，渲染管线不用改。
try:
    from .deck2 import REPLACEMENTS as _V2

    _KINDS.update(_V2)
except Exception as _e:  # noqa: BLE001
    import sys as _sys
    print(f"[deck] v2 版式加载失败，退回 v1：{_e}", file=_sys.stderr)

# deck v3 新增：table / kpi / line / split / diagram —— 横屏信息密度版式
# （图表/表格/指标盘/模块图/主侧栏），默认横屏后的主力版式，见 docs/design/landscape-density.md。
try:
    from .deck3 import KINDS as _V3

    _KINDS.update(_V3)
except Exception as _e:  # noqa: BLE001
    import sys as _sys
    print(f"[deck] v3 版式加载失败：{_e}", file=_sys.stderr)


# ---------------------------------------------------------------- 背景水印

def _ghost(img, spec, p):
    """背景大字水印：一个超大、低对比的主视觉元素，用来托住"太空"的画面。

    为什么有用：竖屏前 3 秒如果只有两行白字漂在黑底上，视觉重量很轻；
    垫一个 400px 级别的水印字/数字，画面立刻"满"起来，但不抢主文案。
    """
    txt = spec.get("ghost")
    if not txt:
        return
    # 水印字和标题重复时不要：19 号钩子标题已经写了 1.3%，背后再垫一个 1.3 只是噪声。
    # 水印的正面价值是"托住画面 + 缓慢呼吸补充动效"，这两条由标题动效和扫线承担。
    _txt = str(txt).strip().rstrip("%")
    _lines = " ".join(str(x) for x in (spec.get("lines") or [spec.get("text") or ""]))
    if _txt and _txt in _lines:
        return
    a = _appear(p, 0.0, 0.25) * float(spec.get("ghost_alpha", 1.0))
    if a <= 0.01:
        return
    size = int(spec.get("ghost_size") or R.W * 0.42)
    f = R.font(size, bold=True)
    w = f.getlength(str(txt))
    if w > R.W * 1.02:                      # 太宽就等比缩
        size = int(size * R.W * 1.02 / w)
        f = R.font(size, bold=True)
    # 缓慢"呼吸"：水印字在整镜里极慢地从 0.97 长到 1.03，再保持。
    # 动机：hookaudit 实测 12/27 条在前 3 秒存在 0.9~1.4s 像素零变化的静止段——
    # 钩子镜往往 7s 长，而大字砸入 0.7s 就结束了，中段完全死掉。
    # 幅度必须小（3%），大了会晕；目的只是让画面"活着"。
    p_breath = R.clamp(p / 0.9)
    size = int(size * (0.97 + 0.06 * p_breath))
    # 默认用一个"比底色略亮的深蓝"，像设计稿里的水印字，而不是荧光色（会抢主文案）
    color = spec.get("ghost_color") or (44, 58, 82)
    # 放在副标题下方：水印要"托住"画面，不能压到副标题的阅读
    S.text(img, (R.W / 2, int(spec.get("ghost_y") or R.H * 0.665)), str(txt), size,
           fill=color, bold=True, anchor="mm", alpha=a)


# ---------------------------------------------------------------- 题材包入口

def build(ctx):
    deck = ctx.get("deck") or {}
    out = {}
    for idx, (shot_id, spec) in enumerate(deck.items(), 1):
        # 页眉标签：序号 + 镜头角色（钩子/规则/原理/高潮/实战），页眉才不是纯装饰
        label = f"{idx:02d} / " + {"hook": "钩子", "rule": "规则", "insight": "原理",
                                    "reveal": "高潮", "solve": "实战"}.get(str(shot_id), str(shot_id))
        spec = dict(spec or {})
        spec.setdefault("_label", label)
        if str(spec.get("kind")) == "fx":
            # htmlfx 镜头：画面 = 整幅 HTML 动效截帧（自带完整构图与底色），
            # 所以不叠 deck 页眉、不垫 ghost 水印，字幕/进度条仍照常叠加。
            from shortvideo.htmlfx import make_fx_scene
            cfg = ctx.get("content") or {}
            w, h = (cfg.get("size") or (1080, 1920))[:2]
            fn = make_fx_scene(spec, str(ctx.get("slug") or ""),
                               str(shot_id), int(w), int(h),
                               fps=int(cfg.get("fps") or 30))
        else:
            fn = _KINDS.get(str(spec.get("kind") or "big"))
            if fn is None:
                fn = _big

        def _draw(img, t, dur, _ctx, _S, f=fn, s=spec):
            global _CUR_DUR
            _CUR_DUR = dur or 1.0
            p = t / dur if dur else 1
            # 统一页眉：所有镜头共用一条基线 + 左侧「序号 / 角色」小标。
            # 既是视觉语法（一套片子的秩序感），也补开场墨量——去掉幽灵数字后
            # 5 条片子前 0.5s 墨量掉到 1.16~1.73%（门槛 1.8%）。
            if str(s.get("kind")) != "fx":
                try:
                    from .deck2 import head as _head
                    _head(img, str(s.get("_label") or ""), _appear(p, 0.0, 0.2))
                except Exception:  # noqa: BLE001
                    pass
                _ghost(img, s or {}, p)
            f(img, t, dur, s)

        out[shot_id] = _draw
    return out
