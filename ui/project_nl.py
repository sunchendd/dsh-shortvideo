#!/usr/bin/env python3
"""剪辑台 · 中文自然语言改片（规则式，零外部模型；LLM 桥可选）。

与 media_nl.py 同一套哲学：只认写得出来的句式，认不出如实回；
LLM（SV_LLM_* 配置）只做"翻译成固定 op"，执行仍走同一套校验。

用法：
    from project_nl import apply
    r = apply("第2镜时长改成3秒", cfg)
    # r = {"ok": True, "reply": "...", "cfg": cfg, "actions": []}

    python3 ui/project_nl.py --selftest
"""
from __future__ import annotations

import json
import re
import unicodedata
import urllib.request

_CN = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
       "六": 6, "七": 7, "八": 8, "九": 9}
NUM = r"(?:[0-9]+(?:\.[0-9]+)?|[零一二两三四五六七八九十]+)"
REF = rf"(第\s*(?:{NUM})\s*[镜个段]|[零一二两三四五六七八九十]+\s*[镜段]|最后一段?|末镜|选中(?:的)?(?:那)?镜|当前(?:的)?(?:那)?镜|这一镜)"

TRANS = {"淡入淡出": "fade", "淡化": "fade", "滑动": "slide", "横滑": "slide",
         "横向滑动": "slide", "上滑": "slide_up", "向上滑动": "slide_up",
         "擦除": "wipe", "不用": "", "无": "", "关闭": ""}
VOICE_ALIAS = {
    "晓晓": "xiaoxiao", "女声": "xiaoxiao", "清晰女声": "xiaoxiao",
    "云希": "yunxi", "男声": "yunxi", "邻家男声": "yunxi",
    "云健": "yunjian", "浑厚": "yunjian", "浑厚男声": "yunjian",
    "猴哥": "houge", "猴": "houge", "西游": "houge", "卡通": "houge", "卡通少年": "houge",
    "东北老铁": "dongbei", "东北": "dongbei", "老铁": "dongbei", "东北话": "dongbei",
    "陕妮": "shanxi", "陕西": "shanxi", "陕西话": "shanxi",
    "港片男声": "gangpai", "港片": "gangpai", "粤语": "gangpai",
    "新闻主播": "yangsheng", "主播": "yangsheng", "新闻腔": "yangsheng", "播音": "yangsheng",
}
THEMES = {"瓷白": "porcelain", "宣纸": "rice-paper", "极地": "arctic", "午夜": "midnight",
          "石墨": "graphite", "青玉": "jade", "黑金": "noir-gold", "茄紫": "aubergine"}

HELP = (
    "剪辑台指令（镜从 1 数起）：\n"
    "· 时长：第2镜时长改成3秒 ｜ 时长改成4秒（当前镜）\n"
    "· 旁白：第2镜旁白换成<新文案>\n"
    "· 结构：删掉第2镜 ｜ 复制第3镜 ｜ 在最后加一镜，旁白：……\n"
    "· 顺序：把第1镜移到最后 ｜ 第1镜和第3镜对调\n"
    "· 转场：转场设为淡入淡出／滑动／上滑／擦除／不用（可加 时长0.5秒）\n"
    "· 音色：音色换成 猴哥／东北老铁／陕妮／港片男声／主播／晓晓／云希／云健\n"
    "· 走带：播放 ／ 暂停 ／ 跳到10秒 ／ 回到开头\n"
    "· 出片：导出 ／ 导出成 demo\n"
    "· 主题：主题换成 瓷白／宣纸／极地／午夜／石墨／青玉／黑金／茄紫"
)


def _norm(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")))


def _num(s):
    s = str(s or "").strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s)
    if re.fullmatch(r"[零一二两三四五六七八九十]+", s):
        if "十" in s:
            h, _, t = s.partition("十")
            return float((_CN.get(h, 1) if h else 1) * 10 + (_CN.get(t, 0) if t else 0))
        return float(_CN.get(s, 0))
    return None


def _ref_idx(text, n, sel=0):
    m = re.search(rf"第\s*({NUM})\s*[镜个段]", text)
    if m:
        i = _num(m.group(1))
        if i is None:
            return None
        i = int(round(i))
        return i - 1 if 1 <= i <= n else "oor"
    if re.search(r"最后一段?|末镜", text):
        return n - 1 if n else None
    if re.search(r"第一[镜段]|首镜", text):
        return 0 if n else None
    if re.search(r"选中|当前|这一镜", text) and 0 <= sel < n:
        return sel
    return None


def _resolve(text, n, sel=0):
    i = _ref_idx(text, n, sel)
    if i == "oor":
        return None, f"段落越界：一共只有 {n} 镜。"
    if i is None:
        return None, "没说清是哪一镜——可以说「第2镜」「最后一段」。"
    return i, None


def apply(text, cfg, sel=0, playhead=0.0):
    """规则解析 → 应用到 cfg。返回 {ok, reply, actions, changed, cfg?}。"""
    t = _norm(text)
    shots = cfg.setdefault("shots", [])
    n = len(shots)
    res = {"ok": False, "reply": "", "actions": [], "changed": False}

    # ---- 走带/导出/帮助（不碰内容） ------------------------------------
    if re.search(r"帮助|^你能做什么|怎么用|你会什么|支持什么", t):
        return dict(res, ok=True, reply=HELP)
    if re.search(r"暂停|停止播放", t):
        return dict(res, ok=True, reply="已暂停。", actions=["pause"])
    if re.search(r"播放(?!头)|继续放|开始放", t):
        return dict(res, ok=True, reply="开始播放。", actions=["play"])
    m = re.search(rf"(?:跳到|快进到|定位到)第?({NUM})秒", t)
    if m:
        v = _num(m.group(1))
        return dict(res, ok=True, reply=f"已跳到第{v:g}秒。",
                    actions=[{"action": "goto", "t": float(v)}])
    if re.search(r"回到开头|跳到开头", t):
        return dict(res, ok=True, reply="已回到开头。", actions=[{"action": "goto", "t": 0.0}])
    if re.search(r"导出|渲染成片|生成成片", t):
        return dict(res, ok=True, reply="好，开始导出——进度看导出弹层。",
                    actions=[{"action": "export"}])
    if re.search(r"质检", t):
        res["reply"] = "质检已按需移除；本地体检仍在「检查」面板里实时跑。"
        return res

    # ---- 时长 -----------------------------------------------------------
    m = re.search(rf"(?:第\s*({NUM})\s*[镜个段])?(?:的)?时长(?:改成|改为|设为|调到|到)?({NUM})(?:秒)?", t)
    if m and _num(m.group(2)) is not None and not re.search(r"转场|淡入淡出|擦除|滑动|上滑", t):
        if not n:
            res["reply"] = "时间线是空的，先有镜再调时长。"
            return res
        i = (_resolve(f"第{m.group(1)}镜", n, sel)[0]
             if m.group(1) else (sel if 0 <= sel < n else None)) if m.group(1) is not None or True else None
        if i is None:
            res["reply"] = res.get("reply") or "没找到可调的镜。"
            return res
        dur = _num(m.group(2))
        if not 2 <= dur <= 30:
            res["reply"] = "时长要在 2–30 秒之间。"
            return res
        old = shots[i].get("min_dur")
        shots[i]["min_dur"] = round(dur, 2)
        res.update(ok=True, changed=True, cfg=cfg, sel=i,
                   reply=f"第{i+1}镜时长 {old} → {dur:g} 秒。")
        return res

    # ---- 旁白替换 --------------------------------------------------------
    m = re.search(rf"(?:第\s*({NUM})\s*[镜个段])?(?:的)?(?:旁白|口播|文案)(?:换成|改为|改成|换成是)(.+)", t)
    if m:
        if not n:
            res["reply"] = "时间线是空的。"
            return res
        i = (_resolve(f"第{m.group(1)}镜", n, sel)[0]
             if m.group(1) else (sel if 0 <= sel < n else None)) if m.group(1) is not None or True else None
        if i is None:
            res["reply"] = res.get("reply") or "没找到要改的镜。"
            return res
        text_new = re.sub(r"^[：:，,。]", "", m.group(2)).strip()
        if not text_new:
            res["reply"] = "新旁白是空的——「第2镜旁白换成：新词儿」。"
            return res
        old = shots[i].get("narration") or ""
        shots[i]["narration"] = text_new
        res.update(ok=True, changed=True, cfg=cfg, sel=i,
                   reply=f"第{i+1}镜旁白已换（{len(old)} 字 → {len(text_new)} 字，画面重渲中）。")
        return res

    # ---- 结构 ------------------------------------------------------------
    if re.search(r"清空|全删", t) and re.search(r"镜|时间线", t):
        shots[:] = []
        return dict(res, ok=True, changed=True, cfg=cfg, reply="已清空全部镜头。")
    m = re.search(rf"(?:把)?({REF})(?:删掉|删除|移除)|(?:删掉|删除|移除)({REF})", t)
    if m:
        if not n:
            res["reply"] = "时间线是空的。"
            return res
        # 组号：第一模式 g1=REF g2=动词；第二模式 g3=动词 g4=REF
        ref = m.group(1) or m.group(4)
        if ref is None:
            res["reply"] = "没说清删哪一镜。"
            return res
        i, msg = _resolve(ref, n, sel)
        if i is None:
            res["reply"] = msg or "没找到要删的镜。"
            return res
        shots.pop(i)
        return dict(res, ok=True, changed=True, cfg=cfg,
                    reply=f"已删掉第{i+1}镜（剩 {len(shots)} 镜）。")
    m = re.search(rf"(?:把)?(?:复制|再复制)(?:一份)?(?:第\s*({NUM})\s*[镜个段])?", t)
    if m:
        if not n:
            res["reply"] = "时间线是空的。"
            return res
        i = _resolve(f"第{m.group(1)}镜", n, sel)[0] if m.group(1) else (sel if 0 <= sel < n else 0)
        import copy as _copy
        cp = _copy.deepcopy(shots[i])
        cp["id"] = f"{shots[i].get('id', 'shot')}-c{len(shots)}"
        shots.insert(i + 1, cp)
        return dict(res, ok=True, changed=True, cfg=cfg,
                    reply=f"已复制第{i+1}镜，插在它后面（共 {len(shots)} 镜）。")
    m = re.search(rf"在(最后|末尾|(?:第\s*({NUM})\s*[镜个段])的?后面|结尾)(?:，|,)?(?:加|新增|插)一?镜(?:[，,]?旁白[：:]?(.+))?", t)
    if m:
        narration = (m.group(3) or "").strip()
        if m.group(2):
            i = _resolve(f"第{m.group(2)}镜", n, sel)[0]
            if i is None:
                return res
            pos = i + 1
        else:
            pos = n
        shots.insert(pos, {"id": f"shot-new-{len(shots)+1}",
                           "narration": narration or "（这里写这句的旁白）",
                           "min_dur": 4.0, "kind": "big"})
        return dict(res, ok=True, changed=True, cfg=cfg,
                    reply=f"已插入新镜（4 秒）在位置 {pos + 1}，旁白记得改。")
    m = re.search(rf"(?:把)?(?:第\s*({NUM})\s*[镜段])?(?:移到|挪到|放到)(最前|最前面|开头|最后|末尾|结尾)", t)
    if m:
        if not n:
            res["reply"] = "时间线是空的。"
            return res
        i = (_resolve(f"第{m.group(1)}镜", n, sel)[0]
             if m.group(1) else (sel if 0 <= sel < n else None)) if m.group(1) is not None or True else None
        if i is None:
            res["reply"] = res.get("reply") or "没说清是哪一镜。"
            return res
        c = shots.pop(i)
        head = m.group(2) in ("最前", "最前面", "开头")
        shots.insert(0 if head else len(shots), c)
        return dict(res, ok=True, changed=True, cfg=cfg,
                    reply=f"已把第{i+1}镜移到{'开头' if head else '最后'}。")
    m = re.search(rf"第\s*({NUM})\s*[镜段]和第\s*({NUM})\s*[镜段](?:对调|交换|互换)", t)
    if m:
        if not n:
            res["reply"] = "时间线是空的。"
            return res
        a = _resolve(f"第{m.group(1)}镜", n, sel)[0]
        b = _resolve(f"第{m.group(2)}镜", n, sel)[0]
        if a is None or b is None:
            res["reply"] = "镜号越界或没认出来。"
            return res
        shots[a], shots[b] = shots[b], shots[a]
        return dict(res, ok=True, changed=True, cfg=cfg, reply=f"已对调第{a+1}镜和第{b+1}镜。")

    # ---- 转场 / 音色 / 主题 ------------------------------------------------
    m = re.search(r"转场(?:设为|改成|换成|调到)?(淡入淡出|淡化|滑动|横滑|横向滑动|上滑|向上滑动|擦除|不用|无|关闭)", t)
    if m:
        cfg.setdefault("transition", {})["type"] = TRANS[m.group(1)]
        d = re.search(rf"时长({NUM})(?:秒)?", t)
        if d and _num(d.group(1)) is not None:
            cfg["transition"]["dur"] = round(_num(d.group(1)), 2)
        return dict(res, ok=True, changed=True, cfg=cfg, reply=f"转场 → {m.group(1) or '不用'}。")
    m = re.search(r"(?:音色|配音)(?:换成|改为|改成)?(晓晓|云希|云健|猴哥|东北老铁|东北|老铁|陕妮|陕西|港片男声|港片|粤语|主播|新闻主播|播音)", t)
    if m:
        key = VOICE_ALIAS[m.group(1)]
        cfg.setdefault("voice", {})["preset"] = key
        return dict(res, ok=True, changed=True, cfg=cfg,
                    reply=f"音色 → {key}（导出时生效，已配好的镜头会重配）。")
    m = re.search(r"主题(?:换成|改为|改成)?(瓷白|宣纸|极地|午夜|石墨|青玉|黑金|茄紫)", t)
    if m:
        cfg["theme"] = THEMES[m.group(1)]
        return dict(res, ok=True, changed=True, cfg=cfg, reply=f"主题 → {m.group(1)}。")

    # ---- LLM 桥（可选；未配置就是纯规则模式） ------------------------------
    ops = _llm_ops(text, _summary(cfg))
    if ops:
        r2 = _apply_ops(ops, cfg)
        if r2.get("ok"):
            r2["reply"] += "\n（这句由 LLM 桥翻译成标准操作后执行。）"
        return r2

    res["reply"] = "这句没听懂。输入「帮助」看能听懂的全部句式；复杂改动拆成短句。"
    return res


_OPS_DOC = """可用 op（镜号 1 基）：
{"op":"set_duration","target":1,"dur":3}
{"op":"set_narration","target":1,"text":"……"}
{"op":"delete","target":2} {"op":"duplicate","target":1}
{"op":"add","pos":"end","narration":"……"}
{"op":"move_end","target":1} {"op":"move_start","target":1}
{"op":"swap","a":1,"b":2}
{"op":"transition","kind":"fade|slide|slide_up|wipe|none","dur":0.4}
{"op":"voice","name":"houge|xiaoxiao|yunxi|yunjian|dongbei|shanxi|gangpai|yangsheng"}
{"op":"theme","name":"midnight|porcelain|rice-paper|arctic|graphite|jade|noir-gold|aubergine"}
{"op":"export"} {"op":"play"} {"op":"pause"}
只输出 JSON 数组（0-3 个 op），不要解释。拿不准输出 []。"""


def _llm_cfg():
    import os
    for pfx in ("SV_LLM", "LLM"):
        b = os.environ.get(f"{pfx}_BASE_URL")
        if b:
            return {"base_url": b, "api_key": os.environ.get(f"{pfx}_API_KEY") or "",
                    "model": os.environ.get(f"{pfx}_MODEL") or ""}
    return None


def _summary(cfg):
    rows = []
    for i, s in enumerate(cfg.get("shots") or []):
        rows.append(f"{i+1}. [{s.get('id')}] {s.get('min_dur')}s 旁白:{(s.get('narration') or '')[:18]}")
    return ("时间线 %d 镜：\n" % len(cfg.get("shots") or [])) + "\n".join(rows)


def _llm_ops(text, state_desc):
    cfg_llm = _llm_cfg()
    if not cfg_llm:
        return []
    base = cfg_llm["base_url"].rstrip("/")
    url = base + ("/chat/completions" if re.search(r"/v\d+[a-z]*$", base) else "/v1/chat/completions")
    payload = {"model": cfg_llm.get("model") or "default", "temperature": 0, "max_tokens": 300,
               "messages": [{"role": "system", "content": _OPS_DOC + "\n\n当前状态：\n" + state_desc},
                            {"role": "user", "content": text}]}
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + cfg_llm.get("api_key", "")})
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode())
    content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    m = re.search(r"\[", content)
    if not m:
        return []
    depth, start = 0, m.start()
    for k in range(start, len(content)):
        if content[k] == "[":
            depth += 1
        elif content[k] == "]":
            depth -= 1
            if depth == 0:
                ops = json.loads(content[start:k + 1])
                return [o for o in ops if isinstance(o, dict)][:3]
    return []


def _apply_ops(ops, cfg):
    import copy as _copy
    shots = cfg.setdefault("shots", [])
    n = len(shots)
    parts = []
    for op in ops:
        k = op.get("op")
        try:
            i = int(op.get("target", 0)) - 1
        except (TypeError, ValueError):
            i = -1
        if k in ("set_duration", "set_narration", "delete", "duplicate") and not (0 <= i < n):
            return {"ok": False, "reply": f"镜号越界：{op.get('target')}"}
        if k == "set_duration":
            d = float(op.get("dur") or 0)
            if not 2 <= d <= 30:
                return {"ok": False, "reply": "时长要在 2–30 秒。"}
            shots[i]["min_dur"] = round(d, 2)
            parts.append(f"第{i+1}镜时长 → {d:g}s")
        elif k == "set_narration":
            txt = str(op.get("text") or "").strip()
            if not txt:
                return {"ok": False, "reply": "旁白是空的。"}
            shots[i]["narration"] = txt
            parts.append(f"第{i+1}镜旁白已换")
        elif k == "delete":
            shots.pop(i)
            parts.append(f"已删第{i+1}镜")
        elif k == "duplicate":
            cp = _copy.deepcopy(shots[i])
            shots.insert(i + 1, cp)
            parts.append(f"已复制第{i+1}镜")
        elif k == "add":
            pos = n if str(op.get("pos", "end")) == "end" else int(op.get("pos", n)) - 1
            shots.insert(max(0, min(pos, len(shots))),
                         {"id": f"shot-new-{len(shots)+1}", "min_dur": 4.0, "kind": "big",
                          "narration": str(op.get("narration") or "（新镜旁白）")})
            parts.append("已加新镜")
        elif k in ("move_end", "move_start"):
            c = shots.pop(i)
            shots.insert(0 if k == "move_start" else len(shots), c)
            parts.append(f"已把第{i+1}镜移到{'开头' if k == 'move_start' else '最后'}")
        elif k == "swap":
            a, b = int(op.get("a", 0)) - 1, int(op.get("b", 0)) - 1
            if not (0 <= a < n and 0 <= b < n):
                return {"ok": False, "reply": "swap 镜号越界。"}
            shots[a], shots[b] = shots[b], shots[a]
            parts.append(f"已对调第{a+1}、{b+1}镜")
        elif k == "transition":
            kind = str(op.get("kind") or "")
            cfg.setdefault("transition", {})
            cfg["transition"]["type"] = {"none": ""}.get(kind, kind)
            if op.get("dur"):
                cfg["transition"]["dur"] = float(op["dur"])
            parts.append("转场已设")
        elif k == "voice":
            cfg.setdefault("voice", {})["preset"] = str(op.get("name"))
            parts.append("音色已换（导出生效）")
        elif k == "theme":
            cfg["theme"] = str(op.get("name"))
            parts.append("主题已换")
        elif k == "export":
            return {"ok": True, "reply": "；".join(parts) or "开始导出。",
                    "actions": [{"action": "export"}], "changed": False}
        elif k in ("play", "pause"):
            return {"ok": True, "reply": "播放" if k == "play" else "暂停",
                    "changed": False, "actions": [k]}
        else:
            return {"ok": False, "reply": f"不认识的 op：{k}"}
    if not parts:
        return {"ok": False, "reply": "LLM 给的操作没有一条可执行。"}
    return {"ok": True, "reply": "；".join(parts) + "。", "changed": True}


# --------------------------------------------------------------- 自测

def _selftest():
    import copy as _copy
    base = {"shots": [
        {"id": "a", "narration": "第一句", "min_dur": 5.0},
        {"id": "b", "narration": "第二句", "min_dur": 6.0},
        {"id": "c", "narration": "第三句", "min_dur": 4.0},
    ], "theme": "midnight", "voice": {"preset": "yunxi"}}
    fails = []

    def ck(name, cond, detail=""):
        if not cond:
            fails.append(name)
        print(f"{'✅' if cond else '❌'} {name}{('  ' + detail) if detail else ''}")

    def run(text, cfg=None, sel=0):
        return apply(text, _copy.deepcopy(cfg or base), sel)

    r = run("第2镜时长改成3秒")
    ck("时长", r["ok"] and r["cfg"]["shots"][1]["min_dur"] == 3.0)
    r = run("时长改成4秒", {"shots": base["shots"][:1]})
    ck("当前镜时长", r["ok"] and r["cfg"]["shots"][0]["min_dur"] == 4.0)
    r = run("第1镜旁白换成：全新的一句话")
    ck("旁白替换", r["cfg"]["shots"][0]["narration"] == "全新的一句话")
    r = run("删掉第2镜")
    ck("删镜", len(r["cfg"]["shots"]) == 2)
    r = run("复制第1镜")
    ck("复制", len(r["cfg"]["shots"]) == 4)
    r = run("在最后加一镜，旁白：收尾那句")
    ck("加镜带旁白", r["cfg"]["shots"][-1]["narration"] == "收尾那句")
    r = run("把第1镜移到最后")
    ck("移到最后", r["cfg"]["shots"][-1]["narration"] == "第一句")
    r = run("第1镜和第3镜对调")
    ck("对调", r["cfg"]["shots"][0]["narration"] == "第三句")
    r = run("转场设为淡入淡出 时长0.5秒")
    ck("转场", r["cfg"]["transition"]["type"] == "fade" and r["cfg"]["transition"]["dur"] == 0.5)
    r = run("音色换成猴哥")
    ck("音色-猴哥", r["cfg"]["voice"]["preset"] == "houge")
    r = run("配音换成东北老铁")
    ck("音色-东北", r["cfg"]["voice"]["preset"] == "dongbei")
    r = run("主题换成宣纸")
    ck("主题", r["cfg"]["theme"] == "rice-paper")
    r = run("跳到10秒")
    ck("跳转", r["actions"][0]["t"] == 10.0)
    r = run("导出")
    ck("导出动作", r["actions"] == [{"action": "export"}])
    r = run("质检跑一下")
    ck("质检已移除", not r["ok"] and "移除" in r["reply"])
    r = run("帮我加一个特斯拉镜头")
    ck("没听懂如实回", not r["ok"] and "帮助" in r["reply"])
    r = run("", {"shots": []})
    ck("空输入", not r["ok"])
    r = run("第9镜删掉")
    ck("越界", not r["ok"] and "越界" in r["reply"])

    print(f"\n{'全部通过' if not fails else '失败 ' + str(len(fails)) + ' 项'}")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(_selftest())
