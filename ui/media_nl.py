#!/usr/bin/env python3
"""视频工作台 · 中文自然语言指令解析（规则式，零外部模型）。

把一句话解析成对**上传视频时间线**的操作。刻意不做 LLM：
- 本仓库的诚实约束是"没有生成式模型"，解析器也一样——只认写得出来的句式；
- 认不出就明说没听懂，并回显能听懂的句式，绝不猜一个动作糊弄过去。

## 用法

    from media_nl import parse
    r = parse("把第2段剪掉前3秒", ctx)
    # r = {"ok": True, "reply": "...", "clips": [...], "actions": [...]}

ctx::

    {"clips": [{"id","media","in","out"}], "sel": 0, "playhead": 3.2,
     "media": [{"id","name","dur"}], "total": 12.5}

改动时间线的指令返回新的 clips（服务端直接落盘）；纯走带/导出类指令
返回 actions 给前端执行。两个都不动时 reply 就是全部。

    python3 ui/media_nl.py --selftest      # 34 条断言，CI/门禁直接跑
"""
from __future__ import annotations

import json
import re
import unicodedata
import urllib.request

# --------------------------------------------------------------- 数字与量词

_CN = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
       "六": 6, "七": 7, "八": 8, "九": 9}

# 非捕获：捕获一律由使用处自己加 ( )，否则组号会错位（真实踩过：'跳到第2段的第3秒'
# 里 group(2) 取到的是 NUM 内部的捕获，跳到了错误位置）。
NUM = r"(?:[0-9]+(?:\.[0-9]+)?|[零一二两三四五六七八九十]+)"
REF = (rf"(第\s*(?:{NUM})\s*[段个条]"
       r"|[零一二两三四五六七八九十]+\s*段"
       r"|最后一段|末段|选中(?:的)?(?:那)?段|当前(?:的)?(?:那)?段|这一段|这个段"
       r"|(?:「[^」]+」|[\w\u4e00-\u9fa5.-]+\.(?:mp4|mov|mkv|webm|avi|ts|flv|wmv))(?:那)?段)")


def _num(s):
    """'3' '3.5' '三' '十二' → float；认不出返回 None。"""
    s = str(s or "").strip()
    if not s:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return float(s)
    if re.fullmatch(r"[零一二两三四五六七八九十]+", s):
        if "十" in s:
            head, _, tail = s.partition("十")
            tens = _CN.get(head, 1) if head else 1
            ones = _CN.get(tail, 0) if tail else 0
            return float(tens * 10 + ones)
        return float(_CN.get(s, 0))
    return None


def _norm(text):
    """全角→半角、去空白：『第 ２ 段』『跳到１０秒』也能命中。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")))


def _parse_clock(t):
    """'1分30秒' '90秒' '三秒' → 秒。"""
    t = _norm(t)
    total, got = 0.0, False
    for m in re.finditer(rf"({NUM})(分(?:钟)?|秒(?:钟)?|s|sec)?", t):
        v = _num(m.group(1))
        if v is None:
            continue
        total += v * 60.0 if (m.group(2) or "").startswith("分") else v
        got = True
    return total if got else None


def _fmt(v):
    v = float(v)
    return str(int(v)) if abs(v - round(v)) < 1e-9 else f"{v:.2f}".rstrip("0").rstrip(".")


# --------------------------------------------------------------- 段引用

def _ref_idx(text, n, sel, clips=None, media=None):
    """段引用 → 0 基下标；'oor'=越界；'nomatch'=点名了但时间线上没有；None=没认出。"""
    mn = re.search(r"[「\"']?([\w\u4e00-\u9fa5-]+\.(?:mp4|mov|mkv|webm|avi|ts|flv|wmv))[」\"']?", text)
    if mn and clips is not None and media is not None:
        want = mn.group(1)
        def _nm(cid):
            for meta in media:
                if meta.get("id") == cid:
                    return meta.get("name") or ""
            return ""
        hits = [i for i, c in enumerate(clips) if want in _nm(c.get("media"))]
        if hits:
            return hits[0]
        return "nomatch"
    m = re.search(rf"第\s*({NUM})\s*[段个条]", text)
    if m:
        i = _num(m.group(1))
        if i is None:
            return None
        i = int(round(i))
        return i - 1 if 1 <= i <= n else "oor"
    m = re.search(rf"^([零一二两三四五六七八九十]+)\s*段", text) or re.search(rf"([\d]+)\s*段", text)
    if m and not re.search(r"每|所有|全部", text):
        i = _num(m.group(1))
        if i is not None:
            i = int(round(i))
            return i - 1 if 1 <= i <= n else "oor"
    if re.search(r"最后一段|末段|最后那个|最后这段", text):
        return n - 1 if n else None
    if re.search(r"第一段|首段|开头那段", text):
        return 0 if n else None
    if re.search(r"选中|当前|这个段|这一段", text) and 0 <= sel < n:
        return sel
    return None


def _resolve(text, n, sel, res, clips=None, media=None):
    """_ref_idx + 失败解释写进 res。"""
    idx = _ref_idx(text, n, sel, clips, media)
    if idx == "oor":
        res["reply"] = f"段落越界：时间线现在只有 {n} 段。"
        return None
    if idx == "nomatch":
        mn = re.search(r"[「\"']?([\w\u4e00-\u9fa5-]+\.(?:mp4|mov|mkv|webm|avi|ts|flv|wmv))", text)
        res["reply"] = (f"时间线上没有「{mn.group(1) if mn else text}」这个素材的段——"
                        "先「加到时间线末尾」，或用「第N段」来指代。")
        return None
    if idx is None:
        res["reply"] = "没说清是哪一段——可以说「第2段」「最后一段」，或先「选中第1段」。"
        return None
    return idx


def _wants_all(text):
    return bool(re.search(r"每一段|每段|每条|所有段|全部段|所有(视频|片段|镜头)|全部(视频|片段|镜头)|每个视频", text))


HELP = (
    "我能听懂这些说法（段从 1 数起）：\n"
    "· 导入：导入 ~/Desktop/a.mp4 ｜ 导入桌面上的 b.mp4 ｜ 导入桌面上所有视频\n"
    "· 上时间线：把 a.mp4 拼到时间线 ｜ 把所有视频拼起来\n"
    "· 剪：第2段剪掉前3秒 ｜ 剪掉最后一段的后2秒 ｜ 每段剪掉开头1秒\n"
    "· 留：第1段只保留前5秒 ｜ 第2段保留3到8秒\n"
    "· 切：在第1段的5秒处切开 ｜ 在播放头切一刀\n"
    "· 删：删掉第2段 ｜ 删掉最后一段 ｜ 清空时间线\n"
    "· 排：把第1段移到最后 ｜ 第2段和第3段对调 ｜ 倒序\n"
    "· 走：跳到10秒 ｜ 跳到第2段的第3秒 ｜ 播放 / 暂停 / 回到开头\n"
    "· 出片：导出 ｜ 导出成 demo.mp4\n"
    "· 更多：把第1段移到第2位 ｜ 复制第2段 ｜ 第2段静音 / 取消静音 ｜ 按停顿切开 ｜ "
    "去掉每段开头的静默 ｜ 导入下载里最新的视频 ｜ 跳到第2段 ｜ 第2段按停顿切开（停顿超过1秒）\n"
    "· 其他：撤销 / 重做 ｜ 选中第2段"
)

VIDS = r"(?:[\w\u4e00-\u9fa5.%+-]+)\.(?:mp4|mov|mkv|webm|avi|m4v|mpg|mpeg|ts|flv|wmv)"
DIRS = {"桌面": "Desktop", "下载": "Downloads", "文稿": "Documents", "文档": "Documents",
        "影片": "Movies", "视频文件夹": "Movies"}


def _extract_paths(text, media):
    """导入句 → {"paths":[展开候选], "scan_dirs":[整目录], "known":[已在池中的 id]}"""
    t = _norm(text)
    paths, scan, known = [], [], []

    for m in re.finditer(r"(?:~/|/Users/[\w.-]+/|/)[^\s，,。；和、：:（）()]+", t):
        paths.append(m.group(0))

    for cn, en in DIRS.items():
        for m in re.finditer(rf"{cn}(?:上|里|文件夹)?的?\s*({VIDS})", t):
            paths.append(f"~/{en}/{m.group(1)}")

    # 3) 裸文件名：先对素材池模糊匹配（可能是要上时间线而不是导入）。
    #    目录词（桌面/下载…）参与文件名字符类，会把「导入桌面上的demo.mp4」
    #    整个吞成文件名——带目录词的一律跳过，交给上面的目录分支处理。
    rest = re.sub(r"(?:~/|/Users/[\w.-]+/|/)[^\s，,。；和、：:（）()]+", "", t)
    for m in re.finditer(rf"({VIDS})", rest):
        fname = m.group(1).lower()
        if any(w in fname for w in DIRS):
            continue
        hit = next((x for x in media
                    if str(x.get("name") or "").lower() == fname), None)
        if hit:
            known.append(hit["id"])
        else:
            paths.append(f"~/Desktop/{m.group(1)}")  # 桌面优先猜；找不到服务端会如实报

    dm = re.search(r"(桌面|下载|文稿|文档|影片|视频文件夹)(?:上|里|文件夹)?(?:的)?(所有|全部|每一个)", t)
    if dm:
        scan.append(f"~/{DIRS.get(dm.group(1), 'Desktop')}")

    return {"paths": list(dict.fromkeys(paths)),
            "scan_dirs": list(dict.fromkeys(scan)), "known": known}


def _media_by_name(text, media):
    """按文件名匹配素材池。stem 用边界匹配，避免单字符名（a.mp4）到处误中。"""
    t = text.lower()
    hits, seen = [], set()
    for m in media:
        name = str(m.get("name") or "")
        stem = re.sub(r"\.\w+$", "", name).lower()
        full = name.lower()
        hit = (full and full in t) or (
            stem and re.search(rf"(?<![a-z0-9]){re.escape(stem)}(?![a-z0-9])", t))
        if hit and m["id"] not in seen:
            hits.append(m)
            seen.add(m["id"])
    return hits


def _clip_at(clips, t):
    acc = 0.0
    for i, c in enumerate(clips):
        d = c["out"] - c["in"]
        if acc <= t < acc + d - 1e-6:
            return i, c
        acc += d
    return (len(clips) - 1, clips[-1]) if clips and t >= acc else None


def _start_of(clips, i):
    return sum(c["out"] - c["in"] for c in clips[:i])


def _new_id(clips):
    ids = {c["id"] for c in clips}
    k = 1
    while f"c{k}" in ids:
        k += 1
    return f"c{k}"


# --------------------------------------------------------------- 解析入口

def parse(text, ctx):
    """入口。永远返回 dict，不抛异常。"""
    t = _norm(text)
    ctx = ctx or {}
    clips = [dict(c) for c in (ctx.get("clips") or [])]
    media = list(ctx.get("media") or [])
    n = len(clips)
    sel = int(ctx.get("sel") or 0)
    playhead = float(ctx.get("playhead") or 0.0)
    total = float(ctx.get("total") or 0.0)
    res = {"ok": False, "reply": "", "clips": None, "actions": []}

    def empty_line():
        res["reply"] = "时间线还是空的——先说「导入桌面上的 xx.mp4」，或把文件拖进左边素材池。"
        return res

    # ---- 不碰时间线的指令 -------------------------------------------------
    if re.search(r"帮助|^你能做什么|怎么用|你会什么|支持什么|能干什么", t):
        res.update(ok=True, reply=HELP)
        return res
    if re.search(r"撤销|撤回|undo", t):
        return dict(res, ok=True, reply="好，撤销上一步。", actions=["undo"])
    if re.search(r"重做|恢复刚才|redo", t):
        return dict(res, ok=True, reply="好，重做。", actions=["redo"])
    if re.search(r"暂停|停止播放|先停", t):
        return dict(res, ok=True, reply="已暂停。", actions=["pause"])
    if re.search(r"播放(?!头)|继续放|开始放", t):  # 负向断言：「播放头」不是播放
        return dict(res, ok=True, reply="开始播放。", actions=["play"])

    # 导出（在跳转之前：『导出』不该被当成别的）
    if re.search(r"导出|渲染成片|生成成片|输出成片|出片", t):
        nm = re.search(r"(?:导出|渲染|生成|输出)(?:成|为|叫|命名为)([\w\u4e00-\u9fa5-]+?)(?:\.mp4)?$", t)
        name = nm.group(1) if nm and nm.group(1) not in ("成片", "视频") else ""
        res.update(ok=True,
                   reply=f"好，开始导出{('「%s.mp4」' % name) if name else '成片'}——进度看导出弹层。",
                   actions=[{"action": "export", "name": name}])
        return res

    # 跳转
    if re.search(r"回到开头|跳到开头|回到开始", t):
        return dict(res, ok=True, reply="已回到开头。", actions=[{"action": "goto", "t": 0.0}])
    if re.search(r"(跳到|去|到)结尾|跳到最后", t) and not re.search(r"段", t):
        return dict(res, ok=True, reply="已跳到结尾。", actions=[{"action": "goto", "t": max(total, 0.0)}])
    m = re.search(rf"(?:跳到|跳转|快进到|定位到|切到)第?({NUM})秒", t)
    if m:
        v = _num(m.group(1))
        return dict(res, ok=True, reply=f"已跳到第{_fmt(v)}秒。",
                    actions=[{"action": "goto", "t": float(v)}])
    m = re.search(rf"(?:跳到|定位到)第({NUM})段的第?({NUM})秒", t)
    if m:
        idx = _ref_idx(f"第{m.group(1)}段", n, sel)
        off = _num(m.group(2))
        if isinstance(idx, int) and off is not None:
            return dict(res, ok=True, reply=f"已跳到第{idx+1}段的第{_fmt(off)}秒。",
                        actions=[{"action": "goto", "t": _start_of(clips, idx) + off}])
        if idx == "oor":
            res["reply"] = f"段落越界：时间线现在只有 {n} 段。"
            return res

    m = re.search(rf"(?:跳到|定位到|切到)第({NUM})段(?:的)?(?:开头)?$", t)
    if m:
        if not n:
            res["reply"] = "时间线还是空的，没有段可跳。"
            return res
        idx = _ref_idx(f"第{m.group(1)}段", n, sel)
        if isinstance(idx, int):
            return dict(res, ok=True, reply=f"已跳到第{idx + 1}段开头。",
                        actions=[{"action": "goto", "t": _start_of(clips, idx)}])
        if idx == "oor":
            res["reply"] = f"段落越界：时间线现在只有 {n} 段。"
            return res

    # 导入 / 上传
    if re.search(r"导入|上传|加进素材池", t):
        lm = re.search(r"(桌面|下载|文稿|文档|影片|视频文件夹)(?:上|里|文件夹)?(?:的)?(最新|刚下|最近|最后一个)", t)
        if lm:
            d = f"~/{DIRS.get(lm.group(1), 'Desktop')}"
            res.update(ok=True, reply=f"在{lm.group(1)}找最新落下的一个——马上进素材池。",
                       ops=[{"op": "import", "paths": [], "scan_dirs": [d], "latest": 1}])
            return res
        got = _extract_paths(t, media)
        if got["scan_dirs"] or got["paths"] or got["known"]:
            op = {"op": "import", "paths": got["paths"], "scan_dirs": got["scan_dirs"]}
            if got["known"]:
                op["append"] = got["known"]
            res.update(ok=True, reply="在导入了——素材池里会逐个出现。")
            res["ops"] = [op]
            return res
        res["reply"] = "没听出要导入哪个文件。可以说：导入桌面上的 a.mp4，或给完整路径。"
        return res

    # ---- 碰时间线的指令 ---------------------------------------------------
    if not re.search(r"剪掉|去掉|删掉|掐掉|切掉|保留|^留|只留|切开|切一刀|分割|剪断|删除|移除|清空|移到|放到|挪到|拖到|对调|交换|互换|倒序|反序|反过来|倒过来|拼|加到|追加|接上|选中|选择|导入|上传|静音|静默|无声|复制|停顿|首位|个位置", t):
        res["reply"] = "这句没听懂。输入「帮助」看能听懂的全部句式；复杂的描述先拆成短句。"
        return res

    # 掐头去尾：ref 在动词前（把第2段剪掉前3秒）或后（剪掉最后一段的后2秒）都行；
    # 都没有时落到当前选中段。
    m = re.search(rf"(?:把)?{REF}?(剪掉|去掉|删掉|掐掉|切掉)(?:把)?{REF}?的?"
                  rf"(开头|头部|前面|前|结尾|末尾|后面|后)({NUM})(?:秒)?", t)
    if m:
        if not n:
            return empty_line()
        dur = _num(m.group(5))
        ref = m.group(1) or m.group(3) or ""
        if _wants_all(t):
            idxs = list(range(n))
        elif ref:
            i = _resolve(ref, n, sel, res, clips, media)
            if i is None:
                return res
            idxs = [i]
        elif 0 <= sel < n:
            idxs = [sel]
        else:
            res["reply"] = "没说清是哪一段——可以说「第2段」「最后一段」，或先「选中第1段」。"
            return res
        head = m.group(4) in ("开头", "头部", "前面", "前")
        for i in idxs:
            c = clips[i]
            if head:
                c["in"] = round(min(c["in"] + dur, c["out"] - 0.2), 3)
            else:
                c["out"] = round(max(c["out"] - dur, c["in"] + 0.2), 3)
        who = "每段" if _wants_all(t) else (f"第{idxs[0] + 1}段" if ref else f"选中段（第{sel + 1}段）")
        res.update(ok=True, clips=clips,
                   reply=f"{who}已{'掐头' if head else '去尾'}{_fmt(dur)}秒。")
        return res

    # 只保留 X到Y秒
    m = re.search(rf"(?:把)?{REF}?(?:只|就)?(?:保留|留|要)(?:从)?({NUM})(?:秒)?(?:到|至|~|-|—)({NUM})(?:秒)?", t)
    if m:
        if not n:
            return empty_line()
        i = _resolve(m.group(1) or "", n, sel, res, clips, media)
        if i is None:
            return res
        a, b = _num(m.group(2)) or 0.0, _num(m.group(3))
        c = clips[i]
        dur = c["out"] - c["in"]
        a = max(0.0, min(a, dur - 0.2))
        b = min(max(b, a + 0.2), dur)
        c["in"], c["out"] = round(c["in"] + a, 3), round(c["in"] + b, 3)
        res.update(ok=True, clips=clips, reply=f"第{i+1}段只保留 {_fmt(a)}～{_fmt(b)} 秒。")
        return res

    # 只保留 前/后 N 秒
    m = re.search(rf"(?:把)?{REF}?(?:只|就)?(?:保留|留|要)(开头|头部|前面|前|结尾|末尾|后面|后)({NUM})(?:秒)?", t)
    if m:
        if not n:
            return empty_line()
        keep = _num(m.group(3))
        if _wants_all(t):
            idxs = list(range(n))
        else:
            i = _resolve(m.group(1) or "", n, sel, res, clips, media)
            if i is None:
                return res
            idxs = [i]
        head = m.group(2) in ("开头", "头部", "前面", "前")
        for i in idxs:
            c = clips[i]
            keep_i = min(keep, c["out"] - c["in"])
            if head:
                c["out"] = round(c["in"] + max(keep_i, 0.2), 3)
            else:
                c["in"] = round(c["out"] - max(keep_i, 0.2), 3)
        res.update(ok=True, clips=clips,
                   reply=f"{'每段' if _wants_all(t) else '第' + str(idxs[0] + 1) + '段'}"
                         f"只保留{'前' if head else '后'}{_fmt(keep)}秒。")
        return res

    # 按停顿切开：具体静音检测由服务端跑 ffmpeg silencedetect，
    # 这里只负责认句式和目标段，op 里带 targets / min_sil。
    m = re.search(rf"(?:把)?({REF})?(?:每一段|每段|所有段|所有|全部段|全部)?按(?:说话)?停顿(?:处|的地方|的位置)?(?:切开|切一刀|分割|剪断|拆开)|在(?:所有的?)?静音(?:处|的地方)?(?:切一刀|切开|分割)", t)
    if m:
        if not n:
            return empty_line()
        min_sil = 0.5
        ms = re.search(rf"停顿超过?({NUM})(?:秒)?", t)
        if ms and _num(ms.group(1)) is not None:
            min_sil = _num(ms.group(1))
        targets = list(range(n))
        if not _wants_all(t) and m.group(1):
            i = _resolve(m.group(1), n, sel, res, clips, media)
            if i is None:
                return res
            targets = [i]
        res.update(ok=True, reply="在听停顿——把每段的静音找出来，稍等。",
                   ops=[{"op": "split_silence", "targets": targets, "min_sil": min_sil}])
        return res

    # 指定位置切开
    m = re.search(rf"(?:在|从)?(?:把)?(?:第?({NUM})段)?(?:的)?第?({NUM})秒(?:处|的地方)?(?:切开|切一刀|分割|剪断|一分为二|拆成两段)", t)
    if m:
        if not n:
            return empty_line()
        if m.group(1):
            i = _ref_idx(f"第{m.group(1)}段", n, sel)
            if i == "oor" or i is None:
                res["reply"] = f"段落越界：时间线现在只有 {n} 段。" if i == "oor" else "没认出要切哪一段。"
                return res
        else:
            i = sel if 0 <= sel < n else 0
        at = _num(m.group(2))
        c = clips[i]
        if not (c["in"] + 0.2 < at < c["out"] - 0.2):
            res["reply"] = (f"切不开：第{i+1}段是 {_fmt(c['in'])}～{_fmt(c['out'])} 秒，"
                            f"{_fmt(at)} 秒不在中间（也要留出 0.2 秒的最短段）。")
            return res
        right = {"id": _new_id(clips), "media": c["media"], "in": round(at, 3), "out": c["out"]}
        c["out"] = round(at, 3)
        clips.insert(i + 1, right)
        res.update(ok=True, clips=clips, reply=f"已在第{i+1}段 {_fmt(at)}s 处切成两段。")
        return res

    # 播放头切开
    if re.search(r"(播放头|这里|当前位置|现在)(处)?(切一刀|切开|分割|剪断)", t) or re.search(r"(切一刀|切开|分割|剪断)", t):
        if not n:
            return empty_line()
        hit = _clip_at(clips, playhead)
        if hit is None:
            res["reply"] = f"播放头（{_fmt(playhead)}s）落在空档上，没有可切的段。"
            return res
        i, c = hit
        local = playhead - _start_of(clips, i) + c["in"]
        if not (c["in"] + 0.2 < local < c["out"] - 0.2):
            res["reply"] = f"离段边界太近（{_fmt(local)}s 处），切出来会有一段短于 0.2 秒。"
            return res
        right = {"id": _new_id(clips), "media": c["media"], "in": round(local, 3), "out": c["out"]}
        c["out"] = round(local, 3)
        clips.insert(i + 1, right)
        res.update(ok=True, clips=clips, reply=f"已在播放头 {_fmt(playhead)}s 处把第{i+1}段切成两段。")
        return res

    # 清空 / 删除
    if re.search(r"清空|全删|都删掉|全部删除|删掉所有段|删除所有段", t):
        if not n:
            return empty_line()
        res.update(ok=True, clips=[], reply=f"已清空时间线（原来 {n} 段）。")
        return res
    # ref 在动词前（把第2段删掉）或后（删掉第2段）都行；先试「ref+动词」，
    # 否则可选 REF 会在「删掉第2段」上空匹配、把动词当成引用。
    m = re.search(rf"(?:把)?{REF}(删掉|删除|移除)", t) or re.search(rf"(删掉|删除|移除){REF}", t)
    if m:
        if not n:
            return empty_line()
        ref = m.group(2) if m.group(1) in ("删掉", "删除", "移除") else m.group(1)
        i = _resolve(ref, n, sel, res, clips, media)
        if i is None:
            return res
        clips.pop(i)
        res.update(ok=True, clips=clips, reply=f"已删掉第{i+1}段（剩 {len(clips)} 段）。")
        return res

    # 去掉静默：具体边界由服务端听 ffmpeg 的，这里只认句式
    m = re.search(rf"(?:把)?{REF}?(?:去掉|剪掉|删掉|掐掉)(?:每一段|每段|所有段|所有|全部段|全部|每一个)?{REF}?(?:的)?(开头|头部|前面|前|结尾|末尾|后面|后)?的?(?:静默|静音|空白|无声|停顿)(?:部分|段)?", t)
    if m:
        if not n:
            return empty_line()
        ref = m.group(1) or m.group(2) or ""
        side = m.group(3) or ""
    if m:
        if not n:
            return empty_line()
        ref = m.group(1) or m.group(2) or ""
        side = m.group(3) or ""
        head = bool(side) and side in ("开头", "头部", "前面", "前")
        tail = bool(side) and side in ("结尾", "末尾", "后面", "后")
        if not side:
            head = tail = True  # 没说头尾就两头都去
        if _wants_all(t):
            targets = list(range(n))
        elif ref:
            i = _resolve(ref, n, sel, res, clips, media)
            if i is None:
                return res
            targets = [i]
        elif 0 <= sel < n:
            targets = [sel]
        else:
            targets = list(range(n))
        res.update(ok=True, reply="在找静音边界——稍等。",
                   ops=[{"op": "trim_silence", "targets": targets,
                         "head": head, "tail": tail}])
        return res

    # 静音 / 取消静音：改 clip 的 mute 标记，预览和导出都认它
    if re.search(r"静音", t) and not re.search(r"去掉|剪掉|删掉|掐掉", t):
        if not n:
            return empty_line()
        off = bool(re.search(r"取消|解除|恢复|不静音", t))
        if _wants_all(t):
            targets = list(range(n))
        else:
            rm = re.search(REF, t)
            if rm:
                i = _resolve(rm.group(0), n, sel, res, clips, media)
                if i is None:
                    return res
                targets = [i]
            elif 0 <= sel < n:
                targets = [sel]
            else:
                targets = []
        for i in targets:
            if off:
                clips[i].pop("mute", None)
            else:
                clips[i]["mute"] = True
        who = "全部段" if _wants_all(t) else (f"第{targets[0] + 1}段" if targets else "")
        res.update(ok=True, clips=clips,
                   reply=(f"{who or '选中段'}已{'取消静音' if off else '静音'}——导出时这一段没有声音。"))
        return res

    # 复制一段
    m = re.search(rf"(?:把)?(?:复制|再复制)(?:一份|一遍)?({REF})?", t)
    if m:
        if not n:
            return empty_line()
        if m.group(1):
            i = _resolve(m.group(1), n, sel, res, clips, media)
            if i is None:
                return res
        elif 0 <= sel < n:
            i = sel
        else:
            i = 0
        c = clips[i]
        right = {"id": _new_id(clips), "media": c["media"], "in": c["in"], "out": c["out"]}
        if c.get("mute"):
            right["mute"] = True
        clips.insert(i + 1, right)
        res.update(ok=True, clips=clips, reply=f"已复制第{i + 1}段，插在它后面（共 {len(clips)} 段）。")
        return res

    # 排序：移到开头/最后
    m = re.search(rf"(?:把)?{REF}(?:移到|放到|挪到|拖到|调到)(最后|末尾|结尾|开头|最前|最前面|最开头)", t)
    if m:
        if not n:
            return empty_line()
        i = _resolve(m.group(1), n, sel, res, clips, media)
        if i is None:
            return res
        c = clips.pop(i)
        head = m.group(2) in ("开头", "最前", "最前面", "最开头")
        clips.insert(0 if head else len(clips), c)
        res.update(ok=True, clips=clips,
                   reply=f"已把第{i+1}段移到{'开头' if head else '最后'}。")
        return res

    m = re.search(rf"(?:把)?{REF}(?:移到|放到|挪到|拖到|调到|插到)第({NUM})(?:位|个位置|段(?:前|之前))", t)
    if m:
        if not n:
            return empty_line()
        i = _resolve(m.group(1), n, sel, res, clips, media)
        if i is None:
            return res
        pos = _num(m.group(2))
        pos = int(round(pos)) if pos is not None else 0
        if not (1 <= pos <= n):
            res["reply"] = f"位置要在 1–{n} 之间。"
            return res
        c = clips.pop(i)
        # 摘除后直接插到第 pos 位：向前移、向后移、原地都成立
        clips.insert(pos - 1, c)
        res.update(ok=True, clips=clips, reply=f"已把第{i+1}段移到第{pos}位。")
        return res

    # 对调
    m = re.search(rf"{REF}(?:和|跟|与){REF}(?:对调|交换|互换|调换|换一下位置|换个位置|换个顺序)", t)
    if m:
        if not n:
            return empty_line()
        a = _resolve(m.group(1), n, sel, res, clips, media)
        if a is None:
            return res
        b = _resolve(m.group(2), n, sel, res, clips, media)
        if b is None:
            return res
        clips[a], clips[b] = clips[b], clips[a]
        res.update(ok=True, clips=clips, reply=f"已对调第{a+1}段和第{b+1}段。")
        return res

    # 倒序
    if re.search(r"倒序|反序|反过来|倒过来|全部反转", t):
        if not n:
            return empty_line()
        clips.reverse()
        res.update(ok=True, clips=clips, reply=f"已把 {n} 段倒序。")
        return res

    # 选中
    m = re.search(rf"(?:选中|选择|选定){REF}", t)
    if m:
        if not n:
            return empty_line()
        i = _resolve(m.group(1), n, sel, res, clips, media)
        if i is None:
            return res
        res.update(ok=True, reply=f"已选中第{i+1}段。",
                   actions=[{"action": "select", "idx": i}])
        return res

    # 拼素材上时间线
    want_all_media = bool(re.search(r"所有视频|全部视频|所有素材|全部素材", t)) and bool(re.search(r"拼|加|放|接|合|连", t))
    names = _media_by_name(t, media)
    append_verbs = bool(re.search(r"拼|加到时间线|加到后面|放到时间线|追加|接上|接到后面|插入时间线|连起来|拼起来|合并", t))
    if want_all_media or append_verbs or (names and not re.search(r"删|剪|留|切|跳|导出", t)):
        pool = media if want_all_media else names
        if not pool:
            res["reply"] = ("素材池里没找到能拼的视频——先导入（导入桌面上的 xx.mp4）"
                            "或把文件拖进素材池。")
            return res
        for mm in pool:
            clips.append({"id": _new_id(clips), "media": mm["id"], "in": 0.0,
                          "out": round(float(mm.get("dur") or 0), 3)})
        if pool:
            res.update(ok=True, clips=clips,
                       reply=f"已把 {len(pool)} 段拼上时间线：{'、'.join(str(m.get('name')) for m in pool)}"
                             f"，现在共 {len(clips)} 段。")
            return res
        res["reply"] = "素材池里没找到能拼的视频——先导入，或把文件拖进素材池。"
        return res

    res["reply"] = "这句没听懂。输入「帮助」看能听懂的全部句式。"
    return res


# --------------------------------------------------------------- 自测


# =============================================================== op 执行器
# 规则解析直接算 clips；LLM 桥把自由句式翻成下面的 op 词汇表，再由
# apply_ops 执行。两条路落同一套语义，selftest2 对两边都有覆盖。

_KNOWN_OPS = {"trim", "keep", "cut", "cut_playhead", "delete", "clear",
              "move_end", "move_start", "move_pos", "swap", "reverse",
              "duplicate", "mute", "append", "append_all", "select",
              "goto", "goto_clip", "split_silence", "trim_silence",
              "import", "export", "play", "pause", "undo", "redo"}


class _OpErr(Exception):
    pass


def _targets(op, n, sel):
    """op 的 target → 下标列表；'all'/'每段' → 全部；越界/缺失报 _OpErr。"""
    v = op.get("target", op.get("idx", op.get("a")))
    if isinstance(v, str) and v.strip().lower() in ("all", "every", "每段", "全部"):
        return list(range(n))
    try:
        i = int(v)
    except (TypeError, ValueError):
        raise _OpErr(f"target 不合法：{v!r}（要 1 基段号或 \"all\"）")
    if not 1 <= i <= n:
        raise _OpErr(f"段落越界：第 {i} 段，但时间线只有 {n} 段")
    return [i - 1]


def _new_id_ex(clips):
    return _new_id(clips)


def _apply_one(kind, op, clips, media, sel, playhead):
    """单条 op。返回 (reply, actions, sel)。clips 就地改。"""
    n = len(clips)

    def need(n_min=1):
        if n < n_min:
            raise _OpErr("时间线还是空的，先导入或上传视频")

    if kind == "trim":
        need()
        dur = float(op.get("dur") or 0)
        if dur <= 0:
            raise _OpErr("剪的时长要是正数（秒）")
        head = bool(op.get("head", True))
        for i in _targets(op, n, sel):
            c = clips[i]
            if head:
                c["in"] = round(min(c["in"] + dur, c["out"] - 0.2), 3)
            else:
                c["out"] = round(max(c["out"] - dur, c["in"] + 0.2), 3)
        who = "每段" if op.get("target") in ("all", "全部") else f"第{_targets(op, n, sel)[0] + 1}段"
        return f"{who}已{'掐头' if head else '去尾'}{_fmt(dur)}秒。", [], sel

    if kind == "keep":
        need()
        a = float(op.get("from") or 0)
        b = op.get("to")
        b = float(b) if b is not None else None
        out = []
        for i in _targets(op, n, sel):
            c = clips[i]
            d = c["out"] - c["in"]
            a2 = max(0.0, min(a, d - 0.2))
            b2 = min(max(b if b is not None else d, a2 + 0.2), d)
            c["in"], c["out"] = round(c["in"] + a2, 3), round(c["in"] + b2, 3)
            out.append(f"第{i+1}段保留 {_fmt(a2)}～{_fmt(b2)} 秒")
        return "；".join(out) + "。", [], sel

    if kind == "cut":
        need()
        for i in _targets(op, n, sel):
            c = clips[i]
            at = float(op.get("at") or 0)
            if not (c["in"] + 0.2 < at < c["out"] - 0.2):
                raise _OpErr(f"切不开：第{i+1}段是 {_fmt(c['in'])}～{_fmt(c['out'])} 秒，{at} 不在中间")
            right = {"id": _new_id(clips), "media": c["media"], "in": round(at, 3), "out": c["out"]}
            if c.get("mute"):
                right["mute"] = True
            c["out"] = round(at, 3)
            clips.insert(i + 1, right)
            return f"已在第{i+1}段 {_fmt(at)}s 处切成两段。", [], sel
        return "切完了。", [], sel

    if kind == "cut_playhead":
        need()
        hit = _clip_at(clips, playhead)
        if hit is None:
            raise _OpErr(f"播放头（{_fmt(playhead)}s）落在空档上")
        i, c = hit
        local = playhead - _start_of(clips, i) + c["in"]
        if not (c["in"] + 0.2 < local < c["out"] - 0.2):
            raise _OpErr(f"离段边界太近（{_fmt(local)}s）")
        right = {"id": _new_id(clips), "media": c["media"], "in": round(local, 3), "out": c["out"]}
        if c.get("mute"):
            right["mute"] = True
        c["out"] = round(local, 3)
        clips.insert(i + 1, right)
        return f"已在播放头 {_fmt(playhead)}s 处把第{i+1}段切成两段。", [], sel

    if kind == "delete":
        need()
        i = _targets(op, n, sel)[0]
        clips.pop(i)
        sel = min(sel, len(clips) - 1)
        return f"已删掉第{i+1}段（剩 {len(clips)} 段）。", [], sel

    if kind == "clear":
        need()
        k = len(clips)
        clips[:] = []
        return f"已清空时间线（原来 {k} 段）。", [], -1

    if kind == "move_end":
        need()
        i = _targets(op, n, sel)[0]
        clips.append(clips.pop(i))
        return f"已把第{i+1}段移到最后。", [], sel

    if kind == "move_start":
        need()
        i = _targets(op, n, sel)[0]
        clips.insert(0, clips.pop(i))
        return f"已把第{i+1}段移到开头。", [], sel

    if kind == "move_pos":
        need()
        i = _targets(op, n, sel)[0]
        pos = int(op.get("pos") or 0)
        if not 1 <= pos <= n:
            raise _OpErr(f"位置要在 1–{n} 之间")
        c = clips.pop(i)
        # 摘除后直接插到第 pos 位：向前移、向后移、原地都成立
        clips.insert(pos - 1, c)
        return f"已把第{i+1}段移到第{pos}位。", [], sel

    if kind == "swap":
        need(2)
        a = _targets({"target": op.get("a")}, n, sel)[0]
        b = _targets({"target": op.get("b")}, n, sel)[0]
        clips[a], clips[b] = clips[b], clips[a]
        return f"已对调第{a+1}段和第{b+1}段。", [], sel

    if kind == "reverse":
        need()
        clips.reverse()
        return f"已把 {n} 段倒序。", [], sel

    if kind == "duplicate":
        need()
        i = _targets(op, n, sel)[0]
        c = clips[i]
        right = {"id": _new_id(clips), "media": c["media"], "in": c["in"], "out": c["out"]}
        if c.get("mute"):
            right["mute"] = True
        clips.insert(i + 1, right)
        return f"已复制第{i+1}段，插在它后面。", [], i + 1

    if kind == "mute":
        need()
        on = bool(op.get("on", True))
        for i in _targets(op, n, sel):
            if on:
                clips[i]["mute"] = True
            else:
                clips[i].pop("mute", None)
        return ("已静音" if on else "已取消静音") + "。", [], sel

    if kind == "append":
        names = [str(x).lower() for x in (op.get("names") or op.get("ids") or [])]
        if not names:
            raise _OpErr("没说要拼哪个素材")
        for nm in names:
            hit = next((m for m in media
                        if str(m.get("name") or "").lower() == nm
                        or str(m.get("name") or "").lower().startswith(nm)), None)
            if hit is None:
                raise _OpErr(f"素材池里没有「{nm}」")
            clips.append({"id": _new_id(clips), "media": hit["id"], "in": 0.0,
                          "out": round(float(hit.get("dur") or 0), 3)})
        return f"已把 {len(names)} 段拼上时间线（共 {len(clips)} 段）。", [], len(clips) - 1

    if kind == "append_all":
        if not media:
            raise _OpErr("素材池是空的，先导入")
        for m in media:
            clips.append({"id": _new_id(clips), "media": m["id"], "in": 0.0,
                          "out": round(float(m.get("dur") or 0), 3)})
        return f"已把素材池的 {len(media)} 个全拼上时间线。", [], len(clips) - 1

    if kind == "select":
        need()
        i = _targets(op, n, sel)[0]
        return f"已选中第{i+1}段。", [{"action": "select", "idx": i}], i

    if kind == "goto":
        return f"已跳到第{_fmt(float(op.get('t') or 0))}秒。", [{"action": "goto", "t": float(op.get("t") or 0)}], sel

    if kind == "goto_clip":
        need()
        i = _targets(op, n, sel)[0]
        return f"已跳到第{i+1}段开头。", [{"action": "goto", "t": _start_of(clips, i)}], sel

    if kind == "split_silence" or kind == "trim_silence":
        # 静音检测要跑 ffmpeg，由服务端在调 apply_ops 之前完成并改写成
        # 普通结构 op；到这里说明服务端没处理，如实拒绝。
        raise _OpErr("静音检测需要本机 ffmpeg 支持（服务端未处理此 op）")

    if kind == "import":
        # 由服务端处理（要碰磁盘）；到这里说明没被预处理
        raise _OpErr("导入要由服务端执行（未预处理）")

    if kind == "export":
        nm = str(op.get("name") or "")
        return f"好，开始导出{('「%s.mp4」' % nm) if nm else '成片'}。", [{"action": "export", "name": nm}], sel

    if kind == "play":
        return "开始播放。", ["play"], sel
    if kind == "pause":
        return "已暂停。", ["pause"], sel
    if kind == "undo":
        return "好，撤销上一步。", ["undo"], sel
    if kind == "redo":
        return "好，重做。", ["redo"], sel

    raise _OpErr(f"不认识的 op：{kind}")


def apply_ops(ops, clips, media, sel=0, playhead=0.0):
    """执行 op 数组。返回 parse() 同构的 dict。任何一条失败即整体失败并说明。"""
    clips = [dict(c) for c in (clips or [])]
    parts, actions, ok_any, err = [], [], False, None
    for op in (ops or [])[:6]:
        if not isinstance(op, dict):
            continue
        kind = str(op.get("op") or "")
        try:
            reply, acts, sel = _apply_one(kind, op, clips, media, sel, playhead)
            parts.append(reply)
            actions.extend(acts)
            ok_any = True
        except _OpErr as e:
            err = str(e)
            break
    res = {"ok": ok_any, "reply": "\n".join(parts), "clips": None, "actions": actions}
    if ok_any:
        res["clips"] = clips
        res["sel"] = sel
    if err:
        res["reply"] = (res["reply"] + "\n" if res["reply"] else "") + f"没执行：{err}"
        if not ok_any:
            res["reply"] = f"没执行：{err}"
    return res


# --------------------------------------------------------------- 静音助手
# 服务端先用 ffmpeg silencedetect 听出静音窗口（素材源时间轴），再调这里。

def apply_silence(clips, wins_by_idx, min_seg=0.6):
    """wins_by_idx: {下标: [(start,end), …]}（源时间）。在每个静音中点切开。"""
    added = 0
    for i in sorted(wins_by_idx, reverse=True):
        if not (0 <= i < len(clips)):
            continue
        c = clips[i]
        bounds = [c["in"]]
        for s, e in sorted(wins_by_idx[i]):
            mid = (max(s, c["in"]) + min(e, c["out"])) / 2
            if c["in"] + min_seg < mid < c["out"] - min_seg:
                bounds.append(round(mid, 3))
        bounds.append(c["out"])
        bounds = sorted(set(bounds))
        if len(bounds) < 3:
            continue
        pieces = []
        for a, b in zip(bounds, bounds[1:]):
            if b - a < 0.2:
                continue
            pieces.append({"id": _new_id(clips) + f"_{len(pieces)}", "media": c["media"],
                           "in": a, "out": b, **({"mute": True} if c.get("mute") else {})})
        if len(pieces) >= 2:
            clips[i:i + 1] = pieces
            added += len(pieces) - 1
    return added


def apply_trim_silence(clips, wins_by_idx, head=True, tail=True, lead=0.12):
    """把段头/段尾的静音收紧到第一个/最后一个声音处，留 lead 秒呼吸。"""
    notes = []
    for i, wins in sorted(wins_by_idx.items()):
        if not (0 <= i < len(clips)):
            continue
        c = clips[i]
        if head:
            starts = sorted(e for s, e in wins if s <= c["in"] + 0.05)
            if starts:
                ni = round(max(c["in"], starts[0] - lead), 3)
                if ni > c["in"] and c["out"] - ni >= 0.3:
                    c["in"] = ni
                    notes.append(f"第{i+1}段掐头到 {_fmt(ni)}s")
        if tail:
            ends = sorted(s for s, e in wins if e >= c["out"] - 0.05)
            if ends:
                no = round(min(c["out"], ends[-1] + lead), 3)
                if no < c["out"] and no - c["in"] >= 0.3:
                    c["out"] = no
                    notes.append(f"第{i+1}段去尾到 {_fmt(no)}s")
    if not notes:
        notes.append("这些段没有可去的静音边界。")
    return "；".join(notes) + "。"


# --------------------------------------------------------------- LLM 桥
# 约定（与 trend-radar 同款）：环境变量 SV_LLM_BASE_URL / SV_LLM_API_KEY /
# SV_LLM_MODEL（或通用 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL），或
# media/llm.json {"baseUrl","apiKey","model"}。没配置就是纯规则模式。

def _seg_summary(clips, media, sel, playhead):
    """给 LLM 的当前状态摘要：段列表 + 素材池 + 选中段 + 播放头。"""
    names = {m["id"]: m.get("name") for m in (media or [])}
    rows = []
    for i, c in enumerate(clips or []):
        rows.append(f"{i + 1}. {names.get(c.get('media'), c.get('media'))} "
                    f"{float(c.get('in') or 0):.2f}→{float(c.get('out') or 0):.2f}s"
                    + ("（静音）" if c.get("mute") else ""))
    pool = "、".join(str(m.get("name")) for m in (media or [])[:12]) or "（空）"
    return (f"时间线 {len(clips or [])} 段：\n" + "\n".join(rows) +
            f"\n素材池：{pool}\n选中段：第{(sel or 0) + 1} 段；播放头 {float(playhead or 0):.2f}s")


def _extract_json_array(s):
    """从模型输出里抠出第一个 JSON 数组；容忍 ```json 围栏和前后废话。"""
    s = str(s or "")
    m = re.search(r"\[", s)
    if m is None:
        raise ValueError("输出里没有 JSON 数组")
    start = m.start()
    depth = 0
    for k in range(start, len(s)):
        if s[k] == "[":
            depth += 1
        elif s[k] == "]":
            depth -= 1
            if depth == 0:
                arr = json.loads(s[start:k + 1])
                if not isinstance(arr, list):
                    raise ValueError("不是 JSON 数组")
                return arr
    raise ValueError("JSON 数组没闭合")


_LLM_OPS_DOC = """可用 op（target 是 1 基段号或 "all"；时间都是秒，数字）：
{"op":"trim","target":1,"head":true,"dur":3}          掐头(false=去尾)N秒
{"op":"keep","target":1,"from":0,"to":5}              段内保留区间
{"op":"cut","target":1,"at":5} {"op":"cut_playhead"}  指定处/播放头切开
{"op":"delete","target":2} {"op":"clear"}
{"op":"move_end","target":1} {"op":"move_start","target":1} {"op":"move_pos","target":1,"pos":1}
{"op":"swap","a":1,"b":2} {"op":"reverse"} {"op":"duplicate","target":1}
{"op":"mute","target":1,"on":true}
{"op":"append","names":["a.mp4"]} {"op":"append_all"} 拼素材上时间线
{"op":"select","target":1} {"op":"goto","t":10} {"op":"goto_clip","target":2}
{"op":"split_silence","target":"all"}                 按停顿切开
{"op":"trim_silence","target":1,"head":true,"tail":true}
{"op":"import","paths":["~/Desktop/a.mp4"],"scan_dirs":["~/Desktop"],"latest":false}
{"op":"export","name":"demo"} {"op":"play"} {"op":"pause"} {"op":"undo"} {"op":"redo"}"""


def llm_to_ops(text, state_desc, cfg):
    """把一句话交给 OpenAI 兼容接口翻译成 op 数组。失败抛异常（调用方兜底）。"""
    base = str((cfg or {}).get("base_url") or "").rstrip("/")
    if not base:
        raise RuntimeError("LLM 未配置")
    url = base + ("/chat/completions" if re.search(r"/v\d+[a-z]*$", base)
                  else "/v1/chat/completions")
    sys_prompt = (
        "你是本地视频工作台的意图解析器。把用户的中文指令翻译成 JSON 操作数组。"
        "只输出一个 JSON 数组（0 到 3 个 op），不要解释、不要 markdown。\n"
        + _LLM_OPS_DOC +
        "\n规则：段号越界或拿不准就输出 []；别发明上面没有的 op；"
        "同一个 target 的多个动作按用户顺序排列。")
    payload = {"model": str((cfg or {}).get("model") or "default"),
               "temperature": 0, "max_tokens": 400,
               "messages": [{"role": "system", "content": sys_prompt},
                            {"role": "user",
                             "content": f"当前状态：\n{state_desc}\n\n用户指令：{text}"}]}
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + str((cfg or {}).get("api_key") or "")})
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    ops = _extract_json_array(content)
    ops = [o for o in ops if isinstance(o, dict) and o.get("op") in _KNOWN_OPS][:3]
    return ops


def _selftest2():  # noqa: C901
    print("—— 第二套：op 执行器 / 静音助手 / LLM 抽取 ——")
    fails = []

    def ck(name, cond, detail=""):
        if not cond:
            fails.append(f"{name}{('  ' + detail) if detail else ''}")
        print(f"{'✅' if cond else '❌'} {name}{('  ' + detail) if detail else ''}")

    media = [{"id": "m1", "name": "a.mp4", "dur": 5.0},
             {"id": "m2", "name": "b.mov", "dur": 10.0},
             {"id": "m3", "name": "c.mp4", "dur": 4.0}]
    clips3 = [{"id": "c1", "media": "m1", "in": 0.0, "out": 5.0},
              {"id": "c2", "media": "m2", "in": 1.0, "out": 9.0},
              {"id": "c3", "media": "m3", "in": 0.0, "out": 4.0}]

    def run(ops, sel=0, ph=6.0):
        return apply_ops(ops, clips3, media, sel=sel, playhead=ph)

    r = run([{"op": "trim", "target": 2, "head": True, "dur": 3}])
    ck("执行器掐头", r["ok"] and r["clips"][1]["in"] == 4.0)
    r = run([{"op": "keep", "target": 2, "from": 2, "to": 6}])
    ck("执行器保留区间", r["clips"][1]["in"] == 3.0 and r["clips"][1]["out"] == 7.0)
    r = run([{"op": "cut", "target": 1, "at": 2}])
    ck("执行器定点切", len(r["clips"]) == 4 and r["clips"][0]["out"] == 2.0)
    r = run([{"op": "cut_playhead"}], ph=2.0)
    ck("执行器播放头切", len(r["clips"]) == 4 and r["clips"][0]["out"] == 2.0)
    r = run([{"op": "delete", "target": 2}])
    ck("执行器删段", len(r["clips"]) == 2 and r["clips"][1]["id"] == "c3")
    r = run([{"op": "move_pos", "target": 1, "pos": 2}])
    ck("执行器移到第2位", [c["id"] for c in r["clips"]] == ["c2", "c1", "c3"])
    r = run([{"op": "move_end", "target": 1}])
    ck("执行器移到最后", r["clips"][-1]["id"] == "c1")
    r = run([{"op": "swap", "a": 1, "b": 3}])
    ck("执行器对调", r["clips"][0]["id"] == "c3" and r["clips"][2]["id"] == "c1")
    r = run([{"op": "duplicate", "target": 1}])
    ck("执行器复制", len(r["clips"]) == 4 and r["clips"][1]["media"] == "m1" and r["sel"] == 1)
    r = run([{"op": "mute", "target": 2, "on": True}])
    ck("执行器静音", r["clips"][1].get("mute") is True)
    r = run([{"op": "mute", "target": 2, "on": False}])
    ck("执行器取消静音", "mute" not in r["clips"][1])
    r = run([{"op": "append", "names": ["c.mp4"]}])
    ck("执行器按名拼", len(r["clips"]) == 4 and r["clips"][3]["media"] == "m3")
    r = run([{"op": "append_all"}])
    ck("执行器全拼", len(r["clips"]) == 6)
    r = run([{"op": "append", "names": ["不存在.mp4"]}])
    ck("执行器找不到素材", not r["ok"] and "素材池" in r["reply"])
    r = run([{"op": "trim", "target": 9, "head": True, "dur": 1}])
    ck("执行器越界报错", not r["ok"] and "越界" in r["reply"])
    r = run([{"op": "trim", "target": 2, "head": True, "dur": 3},
             {"op": "delete", "target": 3}])
    ck("执行器多 op 顺序执行", r["ok"] and r["clips"][1]["in"] == 4.0 and len(r["clips"]) == 2)
    r = run([{"op": "trim", "target": 9, "dur": 1}, {"op": "clear"}])
    ck("执行器首条失败即整体失败", not r["ok"] and r["clips"] is None)
    r = run([{"op": "delete", "target": 2}, {"op": "trim", "target": 9, "dur": 1}])
    ck("执行器成功前缀生效并报未执行", r["ok"] and len(r["clips"]) == 2 and "没执行" in r["reply"])

    # 静音助手
    cs = [{"id": "c1", "media": "m1", "in": 0.0, "out": 10.0}]
    n = apply_silence(cs, {0: [(3.0, 4.2), (7.0, 7.9)]})
    ck("静音切开", n == 2 and len(cs) == 3 and cs[0]["out"] == 3.6 and cs[1]["in"] == 3.6)
    cs = [{"id": "c1", "media": "m1", "in": 0.0, "out": 6.0}]
    msg = apply_trim_silence(cs, {0: [(0.0, 1.4), (5.2, 6.0)]}, head=True, tail=True)
    ck("去头尾静默", cs[0]["in"] == 1.28 and cs[0]["out"] == 5.32 and "掐头" in msg)
    cs = [{"id": "c1", "media": "m1", "in": 2.0, "out": 4.0}]
    msg = apply_trim_silence(cs, {}, head=True, tail=True)
    ck("没有静音边界如实说", "没有可去" in msg)

    # LLM 输出抽取
    arr = _extract_json_array('好的，我理解了：```json\n[{"op":"trim","target":2,"head":true,"dur":3}]\n```')
    ck("LLM 抽取(带围栏)", isinstance(arr, list) and arr[0]["op"] == "trim")
    arr = _extract_json_array('前置废话 [{"op":"clear"}] 后置废话')
    ck("LLM 抽取(带废话)", arr[0]["op"] == "clear")
    try:
        _extract_json_array("我拒绝输出 JSON")
        ck("LLM 抽取失败路径", False)
    except ValueError:
        ck("LLM 抽取失败路径", True)

    # 新句式（规则路径）
    def ctx3(**kw):
        base = {"clips": [dict(c) for c in clips3], "sel": 0, "playhead": 6.0,
                "media": [dict(m) for m in media], "total": 17.0}
        base.update(kw)
        return base

    r = parse("把第1段移到第2位", ctx3())
    ck("移到第2位", [c["id"] for c in r["clips"]] == ["c2", "c1", "c3"])
    r = parse("复制第2段", ctx3())
    ck("复制段", len(r["clips"]) == 4 and r["clips"][2]["media"] == "m2")
    r = parse("把第2段静音", ctx3())
    ck("静音", r["clips"][1].get("mute") is True)
    r = parse("取消第2段的静音", ctx3(**{"clips": [dict(c) for c in clips3]}))
    r["clips"][1]["mute"] = True
    r2 = parse("取消第2段的静音", {"clips": r["clips"], "sel": 0, "playhead": 6, "media": media, "total": 17})
    ck("取消静音", "mute" not in r2["clips"][1])
    r = parse("在第2段按停顿切开", ctx3())
    ck("按停顿切开(指段)", r["ok"] and r["ops"][0]["targets"] == [1])
    r = parse("按停顿切开", ctx3())
    ck("按停顿切开(全部)", r["ops"][0]["targets"] == [0, 1, 2])
    r = parse("按停顿切开，停顿超过1秒", ctx3())
    ck("停顿阈值", r["ops"][0]["min_sil"] == 1.0)
    r = parse("去掉每段开头的静默", ctx3())
    ck("去头静默(全部)", r["ops"][0]["head"] is True and r["ops"][0]["tail"] is False and r["ops"][0]["targets"] == [0, 1, 2])
    r = parse("去掉第2段的静默", ctx3())
    ck("去两端静默(指段)", r["ops"][0]["head"] is True and r["ops"][0]["tail"] is True and r["ops"][0]["targets"] == [1])
    r = parse("导入下载里最新的视频", ctx3())
    ck("导入最新", r["ops"][0].get("latest") == 1 and r["ops"][0]["scan_dirs"] == ["~/Downloads"])
    r = parse("跳到第2段", ctx3())
    ck("跳到第N段", r["actions"][0]["t"] == 5.0)
    r = parse("把蓝色的那段放到红色片段前面", ctx3())
    ck("规则听不懂才轮到 LLM", not r["ok"])

    print(f"\n{'第二套全部通过' if not fails else '失败 ' + str(len(fails)) + ' 项'}")
    for f in fails:
        print("  -", f)
    return 1 if fails else 0



def _selftest():  # noqa: C901
    fails = []

    def ck(name, cond, detail=""):
        if not cond:
            fails.append(f"{name}{('  ' + detail) if detail else ''}")
        print(f"{'✅' if cond else '❌'} {name}{('  ' + detail) if detail else ''}")

    media = [{"id": "m1", "name": "a.mp4", "dur": 5.0},
             {"id": "m2", "name": "b.mov", "dur": 10.0},
             {"id": "m3", "name": "c.mp4", "dur": 4.0}]
    clips3 = [{"id": "c1", "media": "m1", "in": 0.0, "out": 5.0},
              {"id": "c2", "media": "m2", "in": 1.0, "out": 9.0},
              {"id": "c3", "media": "m3", "in": 0.0, "out": 4.0}]

    def ctx3(**kw):
        base = {"clips": [dict(c) for c in clips3], "sel": 0, "playhead": 6.0,
                "media": [dict(m) for m in media], "total": 17.0}
        base.update(kw)
        return base

    # 数字
    ck("cn数字", _num("十二") == 12 and _num("二十三") == 23 and _num("3.5") == 3.5 and _num("两") == 2)
    ck("时钟", _parse_clock("1分30秒") == 90 and _parse_clock("三秒") == 3 and _parse_clock("0.5秒") == 0.5)

    # 无时间线类
    r = parse("帮助", ctx3()); ck("帮助", r["ok"] and "保留" in r["reply"])
    r = parse("撤销", ctx3()); ck("撤销", r["ok"] and r["actions"] == ["undo"] and r["clips"] is None)
    r = parse("暂停", ctx3()); ck("暂停", r["ok"] and r["actions"] == ["pause"])
    r = parse("导出", ctx3()); ck("导出", r["ok"] and r["actions"][0]["action"] == "export" and r["actions"][0]["name"] == "")
    r = parse("导出成demo.mp4", ctx3()); ck("导出命名", r["actions"][0]["name"] == "demo")
    r = parse("跳到10秒", ctx3()); ck("跳到", r["actions"][0]["t"] == 10.0)
    r = parse("跳到第2段的第3秒", ctx3()); ck("跳到段内", r["actions"][0]["t"] == 8.0)  # 5 + 3
    r = parse("回到开头", ctx3()); ck("回开头", r["actions"][0]["t"] == 0.0)
    r = parse("选中第2段", ctx3()); ck("选中", r["actions"][0] == {"action": "select", "idx": 1})
    r = parse("选中最后一段", ctx3()); ck("选中末段", r["actions"][0]["idx"] == 2)

    # 导入
    r = parse("导入桌面上的 demo.mp4", ctx3())
    ck("导入桌面", r["ok"] and r["ops"][0]["paths"] == ["~/Desktop/demo.mp4"])
    r = parse("导入 ~/Movies/x.mov", ctx3())
    ck("导入路径", r["ops"][0]["paths"] == ["~/Movies/x.mov"])
    r = parse("导入桌面上所有视频", ctx3())
    ck("导入整目录", r["ops"][0]["scan_dirs"] == ["~/Desktop"])
    r = parse("导入", ctx3())
    ck("导入空", not r["ok"] and "没听出" in r["reply"])

    # 剪
    r = parse("把第2段剪掉前3秒", ctx3())
    ck("剪前", r["ok"] and r["clips"][1]["in"] == 4.0 and r["clips"][1]["out"] == 9.0)
    r = parse("剪掉最后一段的后2秒", ctx3())
    ck("剪尾", r["clips"][2]["out"] == 2.0)
    r = parse("每段剪掉开头1秒", ctx3())
    ck("每段掐头", [c["in"] for c in r["clips"]] == [1.0, 2.0, 1.0])
    r = parse("第9段剪掉前1秒", ctx3())
    ck("越界", not r["ok"] and "越界" in r["reply"])
    r = parse("第2段剪掉前99秒", ctx3())
    ck("剪过头保护", r["ok"] and round(r["clips"][1]["out"] - r["clips"][1]["in"], 3) >= 0.2)

    # 留
    r = parse("第1段只保留前2秒", ctx3())
    ck("留前", r["clips"][0]["in"] == 0.0 and r["clips"][0]["out"] == 2.0)
    r = parse("第2段保留3到8秒", ctx3())
    ck("保留区间", r["clips"][1]["in"] == 4.0 and r["clips"][1]["out"] == 9.0)  # 段1~9，+3/+8
    r = parse("每段只留后1秒", ctx3())
    ck("每段留尾", [round(c["out"] - c["in"], 3) for c in r["clips"]] == [1.0, 1.0, 1.0])

    # 切
    r = parse("在第1段的3秒处切开", ctx3())
    ck("定点切", len(r["clips"]) == 4 and r["clips"][0]["out"] == 3.0 and r["clips"][1]["in"] == 3.0)
    r = parse("在第1段的99秒处切开", ctx3())
    ck("切不开", not r["ok"] and "切不开" in r["reply"])
    r = parse("在播放头切一刀", ctx3(playhead=2.0))
    ck("播放头切", len(r["clips"]) == 4 and r["clips"][0]["out"] == 2.0)

    # 删
    r = parse("删掉第2段", ctx3())
    ck("删段", len(r["clips"]) == 2 and r["clips"][1]["id"] == "c3")
    r = parse("删除最后一段", ctx3())
    ck("删末段", len(r["clips"]) == 2)
    r = parse("清空时间线", ctx3())
    ck("清空", r["clips"] == [])
    r = parse("删掉第2段", {"clips": [], "media": media, "sel": 0, "playhead": 0, "total": 0})
    ck("空线提示", not r["ok"] and "空" in r["reply"])

    # 排
    r = parse("把第1段移到最后", ctx3())
    ck("移到最后", r["clips"][-1]["id"] == "c1")
    r = parse("把最后一段移到开头", ctx3())
    ck("移到开头", r["clips"][0]["id"] == "c3")
    r = parse("第1段和第3段对调", ctx3())
    ck("对调", r["clips"][0]["id"] == "c3" and r["clips"][2]["id"] == "c1")
    r = parse("倒序", ctx3())
    ck("倒序", [c["id"] for c in r["clips"]] == ["c3", "c2", "c1"])

    # 拼
    r = parse("把 a.mp4 拼到时间线", {"clips": [], "media": media, "sel": 0, "playhead": 0, "total": 0})
    ck("按名拼", r["ok"] and len(r["clips"]) == 1 and r["clips"][0]["media"] == "m1" and r["clips"][0]["out"] == 5.0)
    r = parse("把所有视频拼起来", {"clips": [], "media": media, "sel": 0, "playhead": 0, "total": 0})
    ck("全拼", len(r["clips"]) == 3)
    r = parse("拼到时间线", {"clips": [], "media": [], "sel": 0, "playhead": 0, "total": 0})
    ck("池空提示", not r["ok"] and "素材池" in r["reply"])

    # 兜底
    r = parse("帮我加一个特斯拉镜头", ctx3())
    ck("没听懂", not r["ok"] and "帮助" in r["reply"])
    r = parse("", ctx3())
    ck("空输入", not r["ok"])

    print(f"\n{'全部通过' if not fails else '失败 ' + str(len(fails)) + ' 项'}")
    for f in fails:
        print("  -", f)
    return 1 if fails else 0


if __name__ == "__main__":
    rc1 = _selftest()
    rc2 = _selftest2()
    raise SystemExit(rc1 or rc2)
