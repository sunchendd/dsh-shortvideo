#!/usr/bin/env python3
"""片库预览台（本地 Web UI）—— 纯标准库，无第三方依赖。

## 为什么不是"生成一堆静态 HTML"

原来有个 `examples/studio-index.html`，是渲染完吐出来的静态台账：
换主题、改文案之后它不会更新，而且只能看封面，看不了成片、改不了配色。
这个服务直接读 `examples/*.content.json` + `examples/out/`，永远是当前状态。

## 能力

- 浏览 32 条片子的封面 / 成片 / 一张图 / 脚本
- 按主题、长短版、学科筛选，关键词搜索
- **换主题**：改 content.json 并即时重渲封面 + 一张图（约 2 秒）
- **重渲成片**：后台任务 + 进度轮询（约 30~40 秒/条，命中 TTS 缓存则几秒）
- 一键看门禁结果（跑 verify.sh 单条）

## 跑法

    python ui/studio.py --port 8099

只监听 127.0.0.1，不对外。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import hashlib
import urllib.parse
import urllib.request  # 显式导入：LLM 桥/链接抓取直接用 urllib.request，
                       # 不能赌别的模块恰好替我们注册过它（实测在纯进程里会 AttributeError）

import preview_render as PV
import t2v  # AI 文生视频（RunComfy CLI 桥）：路由分发见 do_GET/do_POST 的 /api/t2v/*
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

def _find_root(start):
    """向上找带 examples/ 的目录当仓库根。

    装成插件后 ui/ 会被拷到 <skill>/ui，仓库根在上一层；
    开发时 ui/ 在仓库根下，根也在上一层。用"有没有 examples/"判定，两种布局都能跑。
    """
    cur = os.path.abspath(start)
    for _ in range(6):
        if os.path.isdir(os.path.join(cur, "examples")):
            return cur
        nxt = os.path.dirname(cur)
        if nxt == cur:
            break
        cur = nxt
    return os.path.dirname(os.path.abspath(start))


REPO = os.environ.get("SV_ROOT") or _find_root(__file__)
EX = os.path.join(REPO, "examples")
OUT = os.path.join(EX, "out")
PY = sys.executable
def _tools_dir(root):
    """工具目录：开发布局在 skills/shortvideo/tools，装成插件后在 <skill>/tools。"""
    for cand in (os.path.join(root, "skills", "shortvideo", "tools"),
                 os.path.join(root, "tools")):
        if os.path.isdir(cand):
            return cand
    return os.path.join(root, "skills", "shortvideo", "tools")

TOOLS = _tools_dir(REPO)

sys.path.insert(0, TOOLS)

_JOBS = {}          # id -> {status, log, started, slug}
_JOBS_LOCK = threading.Lock()
_JOB_SEQ = [0]


def _slug_list():
    out = []
    for f in sorted(os.listdir(EX)):
        if f.endswith(".content.json"):
            out.append(f[: -len(".content.json")])
    return out


def _load(slug):
    p = os.path.join(EX, f"{slug}.content.json")
    if not os.path.exists(p):
        return None
    return json.load(open(p, encoding="utf-8"))


def _subject(slug, cfg):
    try:
        from plan import subject_of
        return subject_of(slug, cfg)
    except Exception:  # noqa: BLE001
        return "其他"


def _duration(cfg):
    return round(sum(float(s.get("min_dur") or 0) for s in cfg.get("shots") or []))


def _exists(*parts):
    return all(os.path.exists(os.path.join(OUT, *p)) for p in parts)


def _card(slug):
    cfg = _load(slug)
    if cfg is None:
        return None
    d = os.path.join(OUT, slug)
    files = {}
    for name in ("cover_short.png", "cover_editorial.png", "cover_blueprint.png",
                 "cover_cinematic.png", "cover_9x16.png", "summary.png", f"{slug}.mp4"):
        if os.path.exists(os.path.join(d, name)):
            files[name] = f"/files/{slug}/{name}"
    return {
        "slug": slug,
        # 短版的 content.json 里没有 title，标题在 publish_title（成片标题）里；
        # 直接取 title 会让短版在片库里显示成 slug，实测 9 条全中。
        "title": (cfg.get("title") or cfg.get("publish_title") or cfg.get("topic")
                  or " / ".join((cfg.get("cover") or {}).get("headline") or []) or slug),
        "theme": cfg.get("theme") or "midnight",
        "cover_direction": cfg.get("cover_direction") or "",
        "format": "short" if str(cfg.get("format") or "").lower() == "short" else "long",
        "seconds": _duration(cfg),
        "subject": _subject(slug, cfg),
        "voice": (cfg.get("voice") or {}).get("preset") or "yunxi",
        "kicker": (cfg.get("cover") or {}).get("kicker") or "",
        "files": files,
        "hooks": (cfg.get("shots") or [{}])[0].get("narration") or "",
    }


def _detail(slug):
    cfg = _load(slug)
    if cfg is None:
        return None
    base = _card(slug)
    base["shots"] = [{"id": s.get("id"), "narration": s.get("narration"),
                      "dur": s.get("min_dur"), "note": s.get("note")}
                     for s in cfg.get("shots") or []]
    base["kernel"] = cfg.get("kernel")
    base["refs"] = cfg.get("refs")
    base["cover"] = cfg.get("cover")
    return base


def _rev(slug):
    """渲染版本号：内容或渲染器一改就变，给图片缓存做 cache-busting 用。"""
    try:
        return int(max(
            os.path.getmtime(os.path.join(EX, f"{slug}.content.json")),
            os.path.getmtime(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                          "preview_render.py")),
        ))
    except OSError:
        return 0


def _themes():
    try:
        from shortvideo import runtime as R
        from shortvideo.themes import THEMES
        return [{"key": k, "name": v.get("name"), "light": bool(v.get("light")),
                 "note": v.get("note")} for k, v in THEMES.items()]
    except Exception:  # noqa: BLE001
        return []


def _rerender_covers(slug, theme=None):
    """改主题 + 重渲封面与一张图（快，2 秒级）。返回日志。"""
    p = os.path.join(EX, f"{slug}.content.json")
    cfg = json.load(open(p, encoding="utf-8"))
    if theme:
        cfg["theme"] = theme
        json.dump(cfg, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    log = []

    def _run(args):
        r = subprocess.run(args, cwd=REPO, capture_output=True, text=True, timeout=600)
        log.append(" ".join(os.path.basename(a) for a in args[:2]) +
                   f" → rc={r.returncode}")
        if r.returncode:
            log.append((r.stderr or r.stdout or "")[-500:])
        return r.returncode == 0

    ok = _run([PY, "-c", (
        "import sys,json;sys.path.insert(0,%r);"
        "import cover;"
        "cfg=json.load(open(%r,encoding='utf-8'));"
        "cover.build_covers(cfg,%r,None)"
    ) % (TOOLS, p, os.path.join(OUT, slug))])
    spec = os.path.join(EX, f"oneimage-{slug}.json")
    if ok and os.path.exists(spec):
        try:
            scfg = json.load(open(spec, encoding="utf-8"))
            scfg["theme"] = cfg.get("theme")
            json.dump(scfg, open(spec, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        except Exception:  # noqa: BLE001
            pass
        _run([PY, os.path.join(TOOLS, "summary2.py"), "--spec", spec,
              "--out", os.path.join(OUT, slug, "summary.png")])
    return ok, "\n".join(log)


def _next_slug(title, want=None):
    """新条目命名：沿用 NN- 前缀，标题里的 ASCII 部分做后缀（中文留空则用 draft）。"""
    if want:
        return re.sub(r"[^A-Za-z0-9_.-]+", "-", str(want)).strip("-")[:40]
    nums = []
    for s in _slug_list():
        m = re.match(r"(\d+)-", s)
        if m:
            nums.append(int(m.group(1)))
    idx = (max(nums) + 1) if nums else 1
    ascii_part = re.sub(r"[^a-z0-9]+", "-", str(title or "").lower()).strip("-")
    # 中文标题没有 ASCII 可转写：原来一律退化成 "NN-draft"，33 个项目全叫 draft 分不清。
    # 用标题的短哈希做后缀，既能区分又稳定（同一标题重复建项目会撞名，正好可以被 want 覆盖）。
    if not ascii_part:
        ascii_part = hashlib.sha1(str(title or "").encode("utf-8")).hexdigest()[:6]
    return f"{idx:02d}-{ascii_part[:24]}"


def _create(slug, req):
    """新建一条：draft → 渲染 → tighten → 再渲染 → 封面 → 一张图。"""
    log = []
    content = os.path.join(EX, f"{slug}.content.json")
    req_path = os.path.join("/tmp", f"req-{slug}.json")
    json.dump(req, open(req_path, "w", encoding="utf-8"), ensure_ascii=False)

    def run(args, tag, timeout=1800):
        r = subprocess.run(args, cwd=REPO, capture_output=True, text=True, timeout=timeout)
        out = (r.stdout or "") + (r.stderr or "")
        log.append(f"[{tag}] rc={r.returncode}\n" + "\n".join(out.strip().splitlines()[-14:]))
        return r.returncode == 0

    if not run([PY, os.path.join(TOOLS, "draft.py"), "--from-json", req_path, "--out", content], "draft"):
        return False, "\n".join(log)
    mp4 = os.path.join(OUT, slug, f"{slug}.mp4")
    os.makedirs(os.path.dirname(mp4), exist_ok=True)
    if not run([PY, os.path.join(TOOLS, "make.py"), "--content", content, "--topic", "deck",
                "--out", mp4, "--jobs", "2"], "render#1"):
        return False, "\n".join(log)
    run([PY, os.path.join(TOOLS, "tighten.py"), "--dir", EX, "--only", slug.split("-")[0] + "-"], "tighten")
    run([PY, os.path.join(TOOLS, "make.py"), "--content", content, "--topic", "deck",
         "--out", mp4, "--jobs", "2"], "render#2")
    run([PY, "-c", ("import sys,json;sys.path.insert(0,%r);import cover;"
                    "cfg=json.load(open(%r,encoding='utf-8'));cover.build_covers(cfg,%r,None)")
         % (TOOLS, content, os.path.join(OUT, slug))], "covers")
    spec = os.path.join(EX, f"oneimage-{slug}.json")
    if os.path.exists(spec):
        run([PY, os.path.join(TOOLS, "summary2.py"), "--spec", spec,
             "--out", os.path.join(OUT, slug, "summary.png")], "oneimage")
    return True, "\n".join(log)


# ---------------------------------------------------------------- 制作工作台（工序）
#
# suncut 那种"制作工作台"的核心不是好看的页面，而是**一条可单独重跑的分步流水线**：
# 每一步都能看到状态、能重跑、能看日志，出错停在那一步而不是全废。
# 这里把出片拆成 5 道工序，每道对应仓库里真实存在的命令，状态由产物推导而不是记在内存里
# （服务重启后状态还在，这点很重要）。
STAGES = (
    ("script", "创意脚本", "五句话 → content.json（含五段式 deck 与一张图 spec）"),
    ("render", "配音成片", "edge-tts 配音 + Pillow 逐帧 + x264 编码"),
    ("assets", "封面物料", "三流派封面 + 9:16 + 一张图"),
    ("qa", "质检", "verify.sh 全部快门禁"),
    ("deliver", "发布包", "publishcheck 清单 + 发布标题/话题"),
)


def _brief_from_content(slug):
    """没有 brief.json 的老项目：从 content.json 反推一份可编辑的需求单。"""
    try:
        cfg = json.load(open(os.path.join(EX, f"{slug}.content.json"), encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"title": slug, "lines": [], "kicker": "", "theme": "", "voice": "",
                "short": slug.startswith("short-"), "derived": True}
    shots = cfg.get("shots") or []
    lines = [str(s.get("narration") or "").strip() for s in shots if s.get("narration")]
    return {"title": cfg.get("title") or "", "lines": lines,
            "kicker": (cfg.get("cover") or {}).get("kicker") or "",
            "theme": cfg.get("theme") or "",
            "voice": (cfg.get("voice") or {}).get("preset") or "",
            "short": slug.startswith("short-"), "derived": True}




# ---------------------------------------------------------------- 编辑器：项目读写
def _project_json(slug):
    """给编辑器用的完整项目 JSON。

    和 /api/item 的区别：这里返回**可编辑**的结构（shots 的口播/时长/deck 参数），
    编辑器改完 PATCH 回来；同时给出时间线（start/dur）供时间线组件直接用。
    """
    path = os.path.join(EX, f"{slug}.content.json")
    if not os.path.exists(path):
        return None
    cfg = json.load(open(path, encoding="utf-8"))
    shots, cursor = [], 0.0
    for sh in cfg.get("shots") or []:
        dur = float(sh.get("min_dur") or 4.0)
        deck = (cfg.get("deck") or {}).get(sh["id"]) or {}
        shots.append({
            "id": sh["id"],
            "narration": sh.get("narration") or "",
            "mood": sh.get("mood") or "",
            "duration": round(dur, 2),
            "start": round(cursor, 2),
            "kind": deck.get("kind") or "big",
            "headline": " / ".join(deck.get("lines") or []) or deck.get("text") or "",
            # deck 原样给编辑器：画面上的每一行字都要能改，不能只让改口播
            "deck": deck,
            "emphasis": sh.get("emphasis") or [],
        })
        cursor += dur
    return {
        "slug": slug,
        "title": cfg.get("title") or slug,
        "publish_title": cfg.get("publish_title") or "",
        "theme": cfg.get("theme") or "",
        "voice": (cfg.get("voice") or {}).get("preset") or "yunxi",
        "fps": int(cfg.get("fps") or 30),
        "size": cfg.get("size") or [1080, 1920],
        "total": round(cursor, 2),
        "shots": shots,
        # 转场是项目级设置，编辑器必须读到原值：否则打开项目再随便改点别的，
        # 保存时就用默认值把它冲掉了（"顺带丢配置"这类最难发现）。
        "transition": cfg.get("transition") or {"type": "", "dur": 0.24},
        "kicker": (cfg.get("cover") or {}).get("kicker") or "",
        "raw_shot_count": len(cfg.get("shots") or []),
    }


def _save_project(slug, body):
    """把编辑器改动写回 content.json，并留一份历史快照。

    历史快照放在 out/<slug>/history/ 下（最多保留 40 份），
    编辑器只做了客户端撤销；服务端留档才能防止"手滑改坏 + 关页面"。
    """
    path = os.path.join(EX, f"{slug}.content.json")
    if not os.path.exists(path):
        return False, "没有这个项目"
    cfg = json.load(open(path, encoding="utf-8"))
    hist = os.path.join(OUT, slug, "history")
    os.makedirs(hist, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    shutil.copyfile(path, os.path.join(hist, f"content-{stamp}.json"))
    olds = sorted(os.listdir(hist))
    for old in olds[:-40]:
        os.remove(os.path.join(hist, old))

    if "title" in body and body["title"]:
        cfg["title"] = str(body["title"])
    if "theme" in body and body["theme"]:
        cfg["theme"] = str(body["theme"])
    if "voice" in body and body["voice"]:
        cfg.setdefault("voice", {})["preset"] = str(body["voice"])
    if isinstance(body.get("transition"), dict):
        tr = body["transition"]
        typ = str(tr.get("type") or "").strip()
        try:
            dur = max(0.05, min(1.0, float(tr.get("dur") or 0.24)))
        except (TypeError, ValueError):
            dur = 0.24
        cfg["transition"] = {"type": typ, "dur": dur} if typ else {"type": "", "dur": dur}
    deck = cfg.setdefault("deck", {})
    shots = cfg.get("shots") or []
    by_id = {s["id"]: s for s in shots}

    # 结构编辑：order 给了就按它重排/新增/删除。
    # 只靠"逐镜头更新"改不了镜头数量，用户想加一个镜头、删一个废镜头就必须走这条路。
    if isinstance(body.get("order"), list) and body["order"]:
        keep = [str(x.get("id")) for x in body["order"] if isinstance(x, dict) and x.get("id")]
        for sid in list(by_id):
            if sid not in keep:
                deck.pop(sid, None)          # 删镜头连带删它的画面
        rebuilt = []
        for sid in keep:
            shot = by_id.get(sid)
            if shot is None:                 # 新增：前端只给 id 和最小字段
                src = next((x for x in body["order"] if x.get("id") == sid), {})
                shot = {"id": sid, "narration": str(src.get("narration") or ""),
                        "min_dur": float(src.get("duration") or 4.0),
                        "mood": str(src.get("mood") or "explain"),
                        "emphasis": []}
            rebuilt.append(shot)
        cfg["shots"] = rebuilt
        by_id = {s["id"]: s for s in rebuilt}
        for upd in body.get("order"):
            d = deck.setdefault(str(upd.get("id")), {})
            if isinstance(upd.get("deck"), dict):
                d.update(upd["deck"])
    for upd in body.get("shots") or []:
        sid = upd.get("id")
        shot = by_id.get(sid)
        if not shot:
            continue
        if "narration" in upd:
            shot["narration"] = str(upd["narration"])
        if "duration" in upd:
            try:
                shot["min_dur"] = max(2.0, min(30.0, float(upd["duration"])))
            except (TypeError, ValueError):
                pass
        if "kind" in upd:
            d = deck.setdefault(sid, {})
            d["kind"] = str(upd["kind"])
        if isinstance(upd.get("deck"), dict):
            # 深合并：编辑器只回传改过的字段，其余原样保留
            d = deck.setdefault(sid, {})
            for k, v in upd["deck"].items():
                if isinstance(v, dict) and isinstance(d.get(k), dict):
                    d[k] = {**d[k], **v}
                elif isinstance(v, list) and v and isinstance(v[0], dict) \
                        and isinstance(d.get(k), list) and d[k] and isinstance(d[k][0], dict):
                    d[k] = [{**old, **new} for old, new in zip(d[k], v)]
                else:
                    d[k] = v
    json.dump(cfg, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    PV.invalidate(slug)
    return True, "saved"




# ---------------------------------------------------------------- 质检结果（结构化给编辑器）
_QA_NAMES = ("清单+总分", "图形事实链", "文档完整度", "发布可行性", "长短版一致",
             "响度一致", "配音情绪", "封面可读性", "前3秒留人", "画面体检", "总检(checklist)")


def _qa_items(slug):
    """把 .qa.json 里的文本尾巴解析成结构化条目。

    verify.sh 的输出是给人看的（对齐的 ✅/❌ 表格），编辑器要的是数组；
    这里只做一层薄解析，解析不出来就返回空，前端会显示"未跑"。
    """
    path = os.path.join(OUT, slug, ".qa.json")
    if not os.path.exists(path):
        return None
    try:
        data = json.load(open(path, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    tail = data.get("tail") or ""
    items, cur = [], None
    for line in tail.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        hit = next((n for n in _QA_NAMES if stripped.startswith(n)), None)
        if hit:
            ok = "✅" in stripped
            bad = "❌" in stripped
            cur = {"name": hit, "ok": ok and not bad, "detail": stripped[len(hit):].strip(" ✅❌")}
            items.append(cur)
        elif cur is not None and not items[-1]["ok"]:
            items[-1]["detail"] = (items[-1]["detail"] + " " + stripped).strip()[:220]
    return {"slug": slug, "at": data.get("at"), "ok": bool(data.get("ok")), "items": items}








# ---------------------------------------------------------------- 配音试听
VOICE_SAMPLE_TEXT = "五十倍防晒，只多挡 1.3%。真正决定晒黑的，是你涂了多少。"
_SAMPLE_CACHE = os.path.join(OUT, ".voice-samples")


def _voice_sample(voice_key):
    """合成（并缓存）一句试听音频。

    选音色这件事，看文字描述没用——必须能听。所以给每个音色预生成同一句话，
    落在 out/.voice-samples/ 下，之后秒开。网络不可用时返回 503，前端提示，
    不假装成功（edge-tts 是云端服务，离线时确实合成不了）。
    """
    os.makedirs(_SAMPLE_CACHE, exist_ok=True)
    key = "".join(c for c in str(voice_key or "yunxi") if c.isalnum() or c in "-_")[:32] or "yunxi"
    path = os.path.join(_SAMPLE_CACHE, f"{key}.mp3")
    if os.path.exists(path) and os.path.getsize(path) > 2000:
        return path
    code = (
        "import asyncio, sys;"
        "sys.path.insert(0, %r);"
        "import edge_tts;"
        "va = edge_tts.VoiceProfileMap if False else None;"
        "async def go():\n"
        "    c = edge_tts.Communicate(%r, %r)\n"
        "    await c.save(%r)\n"
        "asyncio.run(go())"
    )
    name = {"yunxi": "zh-CN-YunxiNeural",
            "xiaoxiao": "zh-CN-XiaoxiaoNeural",
            "yunjian": "zh-CN-YunjianNeural"}.get(key, "zh-CN-YunxiNeural")
    script = f"""
import asyncio, sys
sys.path.insert(0, {TOOLS!r})
import edge_tts
async def go():
    c = edge_tts.Communicate({VOICE_SAMPLE_TEXT!r}, {name!r}, rate="+2%")
    await c.save({path!r})
asyncio.run(go())
"""
    r = subprocess.run([PY, "-c", script], cwd=REPO, capture_output=True,
                       text=True, timeout=180)
    if r.returncode == 0 and os.path.exists(path) and os.path.getsize(path) >= 2000:
        return path
    # 云端 TTS 不通（离线/被墙）时，退到"从成片里剪一段"：
    # 那本来就是同一个音色、同一套韵律参数读出来的，比放不出声诚实。
    fallback = _sample_from_video(key, path)
    if fallback:
        return fallback
    raise RuntimeError(((r.stdout or "") + (r.stderr or ""))[-300:] or "合成失败且没有可用成片")


def _ffmpeg_exe():
    """两级回退：imageio_ffmpeg → 系统 ffmpeg；都没有就明确报错（macOS/Linux 通用）。"""
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        pass
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise RuntimeError(
        "[x] 找不到 ffmpeg（试听/抽帧必需）。请任选其一：\n"
        "    pip install imageio-ffmpeg   # 自带静态 ffmpeg\n"
        "    brew install ffmpeg          # 或使用系统 ffmpeg")


def _sample_from_video(voice_key, out_path):
    """截取一条使用该音色的成片的 1.2s~4.6s，作为试听。"""
    ff = _ffmpeg_exe()
    for slug in _slug_list():
        try:
            cfg = json.load(open(os.path.join(EX, f"{slug}.content.json"), encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        preset = (cfg.get("voice") or {}).get("preset") or ""
        if preset != voice_key:
            continue
        mp4 = os.path.join(OUT, slug, f"{slug}.mp4")
        if not os.path.exists(mp4):
            continue
        r = subprocess.run([ff, "-y", "-v", "error", "-ss", "1.2", "-t", "3.4",
                            "-i", mp4, "-vn", "-c:a", "libmp3lame", "-b:a", "96k",
                            out_path], capture_output=True, text=True, timeout=120)
        if r.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 2000:
            return out_path
    return None


def _publish_meta(slug):
    """发布元数据（选中的封面、改过的发布标题）存在 out/<slug>/publish.json。"""
    path = os.path.join(OUT, slug, "publish.json")
    if not os.path.exists(path):
        return {}
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save_publish(slug, patch):
    d = os.path.join(OUT, slug)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "publish.json")
    cur = _publish_meta(slug)
    cur.update({k: v for k, v in (patch or {}).items() if v is not None})
    cur["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    json.dump(cur, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    return cur


def _deliver_info(slug):
    """导出完成后"交付"界面要的全部东西。

    用户拿到的不该只是一个 mp4：小红书发布要的是视频 + 封面 + 标题 + 话题。
    这里一次性把四样凑齐，缺什么就如实标出来。
    """
    d = os.path.join(OUT, slug)
    content = os.path.join(EX, f"{slug}.content.json")
    info = {"slug": slug, "video": None, "covers": [], "summary": None,
            "picked_cover": _publish_meta(slug).get("cover") or "",
            "publish_title": "", "topics": [], "tags": [], "duration": 0.0,
            "size_mb": 0.0, "qa": _qa_items(slug)}
    cfg = {}
    try:
        cfg = json.load(open(content, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    info["publish_title"] = cfg.get("publish_title") or cfg.get("title") or slug
    info["topics"] = cfg.get("topics") or []
    info["tags"] = (cfg.get("cover") or {}).get("tags") or []
    info["duration"] = round(sum(float(x.get("min_dur") or 0) for x in cfg.get("shots") or []), 1)
    info["size"] = "x".join(str(v) for v in (cfg.get("size") or [1080, 1920]))
    info["fps"] = int(cfg.get("fps") or 30)
    rj = os.path.join(d, ".render.json")
    if os.path.exists(rj):
        try:
            meta = json.load(open(rj, encoding="utf-8"))
            info["size"] = meta.get("size") or info["size"]
            info["fps"] = meta.get("fps") or info["fps"]
            info["preset"] = meta.get("preset")
            info["rendered_at"] = meta.get("at")
        except Exception:  # noqa: BLE001
            pass

    mp4 = os.path.join(d, f"{slug}.mp4")
    if os.path.exists(mp4):
        info["video"] = f"/files/{slug}/{slug}.mp4"
        info["size_mb"] = round(os.path.getsize(mp4) / 1048576, 1)
    for name, label in (("cover_short.png", "主封面 3:4"),
                        ("cover_cinematic.png", "电影感"),
                        ("cover_editorial.png", "编辑风"),
                        ("cover_blueprint.png", "蓝图"),
                        ("cover_9x16.png", "竖版 9:16")):
        fp = os.path.join(d, name)
        if os.path.exists(fp):
            info["covers"].append({"name": name, "label": label, "url": f"/files/{slug}/{name}"})
    if os.path.exists(os.path.join(d, "summary.png")):
        info["summary"] = f"/files/{slug}/summary.png"
    dlv = os.path.join(d, ".deliver.json")
    if os.path.exists(dlv):
        try:
            info["deliver"] = json.load(open(dlv, encoding="utf-8"))
        except Exception:  # noqa: BLE001
            pass
    return info




# ---------------------------------------------------------------- 结构模板
_TEMPLATES = None


def _templates():
    """读结构模板（决定"怎么讲"，不是"长什么样"）。"""
    global _TEMPLATES
    if _TEMPLATES is None:
        path = os.path.join(TOOLS, "templates.json")
        try:
            _TEMPLATES = json.load(open(path, encoding="utf-8")).get("templates") or []
        except Exception:  # noqa: BLE001
            _TEMPLATES = []
    return _TEMPLATES


def _apply_template(slug, tid):
    """把模板的镜头类型序列写进 content.json（新建项目的第二步）。"""
    tpl = next((t for t in _templates() if t["id"] == tid), None)
    if not tpl:
        return False
    path = os.path.join(EX, f"{slug}.content.json")
    if not os.path.exists(path):
        return False
    cfg = json.load(open(path, encoding="utf-8"))
    deck = cfg.setdefault("deck", {})
    for i, kind in enumerate(tpl.get("kinds") or []):
        shots = cfg.get("shots") or []
        if i >= len(shots):
            break
        deck.setdefault(shots[i]["id"], {})["kind"] = kind
    json.dump(cfg, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    PV.invalidate(slug)
    return True


def _project_meta(slug):
    """片库卡片要的最少信息：时长、镜数、主题、音色、有没有成片。

    这些都能从 content.json 直接读，不额外算 —— 片库 33 张卡片要瞬时出。
    """
    path = os.path.join(EX, f"{slug}.content.json")
    meta = {"duration": 0.0, "shots": 0, "theme": "", "kind": "long", "has_video": False,
            "publish_title": ""}
    try:
        cfg = json.load(open(path, encoding="utf-8"))
        shots = cfg.get("shots") or []
        meta.update({
            "duration": round(sum(float(s.get("min_dur") or 0) for s in shots), 1),
            "shots": len(shots),
            "theme": cfg.get("theme") or "",
            "kind": "short" if slug.startswith("short-") else "long",
            "publish_title": cfg.get("publish_title") or "",
        })
    except Exception:  # noqa: BLE001
        pass
    mp4 = os.path.join(OUT, slug, f"{slug}.mp4")
    meta["has_video"] = os.path.exists(mp4)
    if meta["has_video"]:
        meta["size_mb"] = round(os.path.getsize(mp4) / 1048576, 1)
    return meta


def _title_of(slug):
    try:
        cfg = json.load(open(os.path.join(EX, f"{slug}.content.json"), encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return slug
    return (cfg.get("title") or cfg.get("publish_title") or cfg.get("topic")
            or slug)


def _stage_status(slug):
    d = os.path.join(OUT, slug)
    content = os.path.join(EX, f"{slug}.content.json")
    have_content = os.path.exists(content)
    mp4 = os.path.join(d, f"{slug}.mp4")
    covers = all(os.path.exists(os.path.join(d, n)) for n in
                 ("cover_short.png", "cover_9x16.png", "summary.png"))
    qa_mark = os.path.join(d, ".qa.json")
    deliver_mark = os.path.join(d, ".deliver.json")
    st = {
        "script": bool(have_content),
        "render": os.path.exists(mp4),
        "assets": covers,
        "qa": os.path.exists(qa_mark),
        "deliver": os.path.exists(deliver_mark),
    }
    detail = {}
    if os.path.exists(qa_mark):
        try:
            detail["qa"] = json.load(open(qa_mark, encoding="utf-8"))
        except Exception:  # noqa: BLE001
            detail["qa"] = {}
    if os.path.exists(deliver_mark):
        try:
            detail["deliver"] = json.load(open(deliver_mark, encoding="utf-8"))
        except Exception:  # noqa: BLE001
            detail["deliver"] = {}
    return st, detail


def _run_stage(slug, stage, opts=None, jid=None):
    """跑一道工序，返回 (ok, 日志尾巴)。每道工序都是幂等的，可以反复重跑。

    jid 给了就把子进程输出**实时**推进 job log（导出进度条要动就得靠这个）。
    """
    def run(cmd, timeout=3600):
        if jid:
            return _stream_subprocess(cmd, REPO, jid, timeout=timeout)
        r = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0, ((r.stdout or "") + (r.stderr or ""))[-1500:]
    d = os.path.join(OUT, slug)
    content = os.path.join(EX, f"{slug}.content.json")
    mp4 = os.path.join(d, f"{slug}.mp4")
    if stage == "script":
        brief = os.path.join(d, "brief.json")
        if not os.path.exists(brief):
            return False, f"没有 {brief}：脚本工序需要先有 brief（新建项目时写入）"
        return run([PY, os.path.join(TOOLS, "draft.py"), "--from-json", brief,
                    "--out", content], timeout=600)
    if stage == "render":
        preset = (opts or {}).get("preset") or "xhs"
        cmd = [PY, os.path.join(TOOLS, "make.py"), "--content", content,
               "--topic", "deck", "--out", mp4, "--jobs", "2"]
        # 项目的原生尺寸：preset 不覆盖时（xhs）以 content.json 的 size 为准
        # ——横屏项目走 xhs 预设就该出 1920×1080，不能再写死竖屏。
        try:
            cfg_size = (json.load(open(content, encoding="utf-8")).get("size")
                        or [1080, 1920])
            native = f"{int(cfg_size[0])}x{int(cfg_size[1])}"
            native_fps = int(json.load(open(content, encoding="utf-8")).get("fps") or 30)
        except Exception:  # noqa: BLE001
            native, native_fps = "1080x1920", 30
        if preset == "draft":
            # 快速预览：720x1280 / 24fps / veryfast，约 1/3 耗时。
            # 注意 make.py 原来没有 --size，第一次接的时候直接 argparse 报错，
            # 而前端把"失败"当成了"完成"——两个都修了。
            cmd += ["--size", "720x1280", "--fps", "24", "--preset", "veryfast", "--crf", "26"]
            size_note, fps_note = "720x1280", 24
        elif preset == "draft-wide":
            # 横屏项目的快速预览：按原生宽高比缩到 1280×720，不把横版塞进竖屏
            cmd += ["--size", "1280x720", "--fps", "24", "--preset", "veryfast", "--crf", "26"]
            size_note, fps_note = "1280x720", 24
        elif preset in ("2k", "4k"):
            # 高清档：按项目画幅方向升到 2K/4K（竖屏 1440×2560/2160×3840，
            # 横屏 2560×1440/3840×2160），帧率/编码质量沿用项目设置。
            # fx 帧缓存存的是物理分辨率帧（1080p 设计 × dpr2 = 3840×2160），
            # 4K 导出正好 1:1 取用，2K 是高质量缩小——都不用重截。
            w0, h0 = int(cfg_size[0]), int(cfg_size[1])
            landscape = w0 > h0
            k = 2 if (preset == "2k") else 4
            tw, th = (2560, 1440) if landscape else (1440, 2560)
            if k == 4:
                tw, th = (3840, 2160) if landscape else (2160, 3840)
            cmd += ["--size", f"{tw}x{th}", "--crf", "18"]
            size_note, fps_note = f"{tw}x{th}", native_fps
        else:
            size_note, fps_note = native, native_fps
        ok_run, tail_run = run(cmd)
        if ok_run and os.path.exists(mp4):
            # 快速预览是 720p，交付界面不能还写着原生尺寸 —— 以实际出片为准
            try:
                json.dump({"preset": preset, "size": size_note,
                           "fps": fps_note,
                           "at": time.strftime("%Y-%m-%d %H:%M:%S")},
                          open(os.path.join(d, ".render.json"), "w", encoding="utf-8"))
            except OSError:
                pass
        return ok_run, tail_run
    if stage == "assets":
        code = ("import sys,json;sys.path.insert(0,%r);import cover;"
                "cfg=json.load(open(%r,encoding='utf-8'));cover.build_covers(cfg,%r,None)")
        r1 = subprocess.run([PY, "-c", code % (TOOLS, content, d)], cwd=REPO,
                            capture_output=True, text=True, timeout=900)
        spec = os.path.join(EX, f"oneimage-{slug}.json")
        r2 = subprocess.run([PY, os.path.join(TOOLS, "summary2.py"), "--spec", spec,
                             "--out", os.path.join(d, "summary.png")], cwd=REPO,
                            capture_output=True, text=True, timeout=600) if os.path.exists(spec) else r1
        ok = r1.returncode == 0 and r2.returncode == 0
        return ok, ((r1.stdout or "") + (r1.stderr or "") + (r2.stderr or ""))[-1500:]
    if stage == "qa":
        # 单条口径判定（findings #5）：verify.sh 的横比门（响度/封面可读性/发布可行性）
        # 永远扫全库，别的项目的存量红会把这条无辜卡死。单条 GO = 总检 checklist --only
        # + publishcheck --content + hookaudit 前三秒；横比结果只附在日志尾部供人参考。
        checks = [
            ("总检", [PY, os.path.join(TOOLS, "checklist.py"), "--dir", EX, "--only", slug]),
            ("发布可行性", [PY, os.path.join(TOOLS, "publishcheck.py"), "--content", content]),
        ]
        if os.path.exists(mp4):
            checks.append(("前3秒留人", [PY, os.path.join(TOOLS, "hookaudit.py"), "--video", mp4]))
        ok_all, out = True, []
        for name, cmd in checks:
            r = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, timeout=1800)
            out.append(f"—— {name} {'✅' if r.returncode == 0 else '❌'} ——")
            out.append(((r.stdout or "") + (r.stderr or "")).strip()[-800:])
            ok_all = ok_all and r.returncode == 0
        # 全库横比只看不判（人工参考）：
        r2 = subprocess.run([PY, os.path.join(TOOLS, "loudaudit.py"), "--dir", EX],
                            cwd=REPO, capture_output=True, text=True, timeout=1200)
        out.append("—— 全库横比（参考，不计入本条判定）——")
        out.append(((r2.stdout or "") + (r2.stderr or "")).strip()[-400:])
        tail = "\n".join(out)[-1500:]
        json.dump({"ok": ok_all, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "tail": tail[-1200:]}, open(os.path.join(d, ".qa.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=2)
        return ok_all, tail
    if stage == "deliver":
        # publishcheck 的 --dir 是"父目录"口径，传单条目录会得到 0 条；
        # 用 --content 才是单条检查（实测 --dir 单条目录输出「0/0 条可直接发」）。
        r = subprocess.run([PY, os.path.join(TOOLS, "publishcheck.py"), "--content", content],
                           cwd=REPO, capture_output=True, text=True, timeout=600)
        out = (r.stdout or "") + (r.stderr or "")
        try:
            cfg = json.load(open(content, encoding="utf-8"))
        except Exception:  # noqa: BLE001
            cfg = {}
        json.dump({"ok": r.returncode == 0, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "publish_title": cfg.get("publish_title") or cfg.get("title"),
                   "topics": cfg.get("topics") or [], "tail": out[-1200:]},
                  open(os.path.join(d, ".deliver.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=2)
        return r.returncode == 0, out[-1500:]
    return False, f"未知工序 {stage}"


def _stream_subprocess(cmd, cwd, jid, timeout=1800):
    """跑子进程并把输出**实时**写进 job log。

    原来用 subprocess.run(capture_output=True)：日志和进度要等进程结束才一次性出现，
    界面上的进度条等于摆设（看起来"卡在启动渲染…"十几秒然后突然 100%）。
    make.py 的进度是用 \r 刷同一行的，所以要按 \r 也切行，否则一行都读不到。
    """
    t0 = time.time()
    try:
        # PYTHONUNBUFFERED：子进程 stdout 接的是管道，默认块缓冲 8KB，
        # 不写这个的话进度行要攒满一块才出来（表现为"日志卡着不动，最后一次性刷完"）
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, bufsize=1,
                             errors="replace", env=env)
    except Exception as e:  # noqa: BLE001
        return False, f"启动失败：{e}"
    tail = []
    for chunk in iter(lambda: p.stdout.readline(), ""):
        for line in chunk.replace("\r", "\n").split("\n"):
            line = line.strip()
            if not line:
                continue
            tail.append(line)
            tail = tail[-40:]
            with _JOBS_LOCK:
                if jid in _JOBS:
                    _JOBS[jid]["log"].append(line)
                    if len(_JOBS[jid]["log"]) > 400:
                        del _JOBS[jid]["log"][:-400]
        if time.time() - t0 > timeout:
            p.kill()
            return False, "超时"
    rc = p.wait()
    return rc == 0, "\n".join(tail)[-1500:]


def _start_job(kind, slug, extra=None):
    with _JOBS_LOCK:
        _JOB_SEQ[0] += 1
        jid = f"job{_JOB_SEQ[0]}"
        _JOBS[jid] = {"status": "running", "log": [], "slug": slug, "kind": kind,
                      "started": time.time()}

    def worker():
        try:
            if kind == "render":
                p = os.path.join(EX, f"{slug}.content.json")
                preset = ((extra or {}).get("opts") or {}).get("preset") or "xhs"
                args = [PY, os.path.join(TOOLS, "make.py"), "--content", p,
                        "--topic", "deck", "--out", os.path.join(OUT, slug, f"{slug}.mp4"),
                        "--jobs", "2"]
                if preset == "draft":
                    args += ["--size", "720x1280", "--fps", "24",
                             "--preset", "veryfast", "--crf", "26"]
                ok, tail = _stream_subprocess(args, REPO, jid)
            elif kind == "new":
                ok, tail = _create(slug, (extra or {}).get("req") or {})
            elif kind == "stage":
                ok, tail = _run_stage(slug, (extra or {}).get("stage") or "script",
                                      (extra or {}).get("opts") or {}, jid=jid)
                tpl = (extra or {}).get("template")
                if ok and tpl:
                    _apply_template(slug, tpl)
            elif kind == "verify":
                r = subprocess.run(["./verify.sh", slug], cwd=REPO,
                                   capture_output=True, text=True, timeout=1800)
                tail = (r.stdout or "")[-1200:]
                ok = r.returncode == 0
            elif kind == "generate":
                ex = extra or {}
                ok, tail = _generate_job(jid, slug, ex.get("req") or "")
            elif kind == "media_export":
                ex = extra or {}
                ok, tail = _media_export(jid, ex.get("clips"), ex.get("name"),
                                         ex.get("preset") or "xhs")
            elif kind == "wizard_render":
                ok, tail = _wizard_render_job(jid, extra or {})
            elif kind == "wizard_auto":
                ok, tail = _wizard_auto_job(jid, extra or {})
            else:
                ok, tail = _rerender_covers(slug, (extra or {}).get("theme"))
            with _JOBS_LOCK:
                # 结束时不覆盖日志：流式阶段攒下的进度行要留着，只把尾巴接上去
                cur = _JOBS[jid].get("log") or []
                extra_lines = [l for l in (tail or "").split("\n") if l.strip()]
                _JOBS[jid].update(status="done" if ok else "fail",
                                  log=(cur + extra_lines)[-400:],
                                  elapsed=round(time.time() - _JOBS[jid]["started"], 1))
        except SystemExit as e:  # 渲染器/工序的失败习惯用 SystemExit 报人话；
            # 它不是 Exception——不接住就勒死任务线程，任务永远停在 running
            with _JOBS_LOCK:
                _JOBS[jid].update(status="fail", log=[str(e) or "任务失败"])
        except Exception as e:  # noqa: BLE001
            with _JOBS_LOCK:
                _JOBS[jid].update(status="fail", log=[f"{type(e).__name__}: {e}"])

    threading.Thread(target=worker, daemon=True).start()
    return jid


def _job(jid):
    with _JOBS_LOCK:
        return _JOBS.get(jid)


# ============================================================ 视频工作台（上传视频）
# 用户上传的成片素材走这一套：素材池（media/files）+ 时间线（timeline.json）
# + ffmpeg 导出（media/exports）。和程序化渲染的项目（examples/*.content.json）
# 是两条线，互不干扰。

MEDIA = os.path.join(REPO, "media")
MEDIA_FILES = os.path.join(MEDIA, "files")
MEDIA_THUMBS = os.path.join(MEDIA, "thumbs")
MEDIA_EXPORTS = os.path.join(MEDIA, "exports")
MEDIA_PROJECTS = os.path.join(MEDIA, "projects")
MEDIA_HISTORY = os.path.join(MEDIA, "history")
MEDIA_TL = os.path.join(MEDIA, "timeline.json")
MEDIA_FOLDERS = os.path.join(MEDIA, "folders.json")  # 文件夹路径清单（嵌套用 "/" 表层级）
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v",
              ".mpg", ".mpeg", ".ts", ".flv", ".wmv"}
_TL_LOCK = threading.RLock()  # 可重入：_tl_undo 持锁调 _tl_save
_MEDIA_LOCK = threading.Lock()
_MEDIA_SEQ = [0]

for _d in (MEDIA_FILES, MEDIA_THUMBS, MEDIA_EXPORTS, MEDIA_PROJECTS, MEDIA_HISTORY):
    os.makedirs(_d, exist_ok=True)


def _media_seq_init():
    """重启后编号接着历史走：m1、m2 已存在就从 m3 起。"""
    mx = 0
    for f in os.listdir(MEDIA_FILES):
        m = re.fullmatch(r"m(\d+)", os.path.splitext(f)[0])
        if m:
            mx = max(mx, int(m.group(1)))
    _MEDIA_SEQ[0] = mx


_media_seq_init()


def _probe_video(path):
    """ffprobe 出时长/分辨率/帧率/有没有音轨。探测不了就如实报错，不编默认值。"""
    ff = shutil.which("ffprobe")
    if not ff:
        raise RuntimeError("找不到 ffprobe（随 ffmpeg 一起装）：brew install ffmpeg")
    r = subprocess.run([ff, "-v", "error", "-print_format", "json",
                        "-show_format", "-show_streams", path],
                       capture_output=True, text=True, timeout=60)
    data = json.loads(r.stdout or "{}")
    dur = float((data.get("format") or {}).get("duration") or 0)
    w = h = fps = 0
    has_audio = False
    codec = ""
    for st in data.get("streams") or []:
        if st.get("codec_type") == "video" and not w:
            w, h = int(st.get("width") or 0), int(st.get("height") or 0)
            rate = st.get("avg_frame_rate") or st.get("r_frame_rate") or "0/1"
            try:
                num, _, den = rate.partition("/")
                fps = round(float(num) / float(den or 1), 2)
            except Exception:  # noqa: BLE001
                fps = 0
            codec = st.get("codec_name") or ""
        if st.get("codec_type") == "audio":
            has_audio = True
    return {"dur": round(dur, 3), "w": w, "h": h, "fps": fps,
            "has_audio": has_audio, "codec": codec}


def _safe_name(name):
    base = os.path.basename(str(name or "")).strip() or "video.mp4"
    return re.sub(r'[\\/:*?"<>|\r\n]', "_", base)


def _media_register(src, orig_name):
    """把一个本地视频收进素材池，返回它的 meta。复制（不动原文件）。"""
    ext = os.path.splitext(orig_name)[1].lower() or ".mp4"
    if ext not in VIDEO_EXTS:
        raise RuntimeError(f"不支持的格式 {ext}（要 {', '.join(sorted(VIDEO_EXTS))}）")
    with _MEDIA_LOCK:
        _MEDIA_SEQ[0] += 1
        mid = f"m{_MEDIA_SEQ[0]}"
    dst = os.path.join(MEDIA_FILES, mid + ext)
    shutil.copy2(src, dst)
    meta = {"id": mid, "name": _safe_name(orig_name), "ext": ext,
            "size": os.path.getsize(dst), "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        meta.update(_probe_video(dst))
    except Exception as e:  # noqa: BLE001
        meta["probe_error"] = str(e)[:200]
    json.dump(meta, open(os.path.join(MEDIA_FILES, mid + ".json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    return meta


def _media_all():
    out = []
    for f in sorted(os.listdir(MEDIA_FILES)):
        if f.endswith(".json"):
            try:
                out.append(json.load(open(os.path.join(MEDIA_FILES, f), encoding="utf-8")))
            except Exception:  # noqa: BLE001
                pass
    out.sort(key=lambda m: int(m["id"][1:]) if str(m.get("id", "m0"))[1:].isdigit() else 0)
    # 绝对路径给前端「复制文件路径 / 在 Finder 中显示」用；文件本体都在 MEDIA_FILES。
    for m in out:
        m["path"] = os.path.join(MEDIA_FILES, f"{m.get('id')}{m.get('ext') or '.mp4'}")
        m.setdefault("folder", "")  # 旧素材没有该字段：补空 = 未分类
    return out


# AI 文生视频：注入素材池根路径与注册函数（完成后的成片自动进素材库），并启动任务轮询线程。
t2v.configure(MEDIA, _media_register)


# ---------------------------------------------------------------- 文件夹（嵌套）
# 设计：文件本体永远平铺在 media/files/，分类只是元数据里的 folder 字段
# （存完整路径如 "旅行/2024"，"" = 未分类）；层级清单存 folders.json。
# 移动/重命名/删除都是字符串运算，不碰文件 → 时间线引用永不断链。

def _folders_all():
    try:
        v = json.load(open(MEDIA_FOLDERS, encoding="utf-8"))
        return [str(x) for x in v] if isinstance(v, list) else []
    except Exception:  # noqa: BLE001
        return []


def _folders_save(paths):
    with _MEDIA_LOCK:
        json.dump(paths, open(MEDIA_FOLDERS, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)


def _safe_folder_path(path):
    """'旅行//2024/' → '旅行/2024'。每级清洗非法字符，空段丢弃，天然防路径穿越。"""
    segs = []
    for seg in str(path or "").split("/"):
        seg = re.sub(r'[\\:*?"<>|\r\n]', "_", seg).strip().strip(".")
        if seg:
            segs.append(seg)
    return "/".join(segs)


def _media_set_folder(mid, folder):
    fp = os.path.join(MEDIA_FILES, mid + ".json")
    try:
        meta = json.load(open(fp, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return
    meta["folder"] = folder
    json.dump(meta, open(fp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def _media_get(mid):
    for m in _media_all():
        if m.get("id") == mid:
            return m
    return None


def _media_path(mid):
    meta = _media_get(mid)
    if not meta:
        return None
    # 只认视频扩展名——目录里还有同名的 m1.json 元数据，不能拿来当输入
    for f in sorted(os.listdir(MEDIA_FILES)):
        stem, ext = os.path.splitext(f)
        if stem == mid and ext.lower() in VIDEO_EXTS:
            return os.path.join(MEDIA_FILES, f)
    return None


def _tl_load():
    try:
        return json.load(open(MEDIA_TL, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"name": "工作台", "clips": [], "rev": 0}


def _proj_name(tl=None):
    nm = _safe_name((tl or _tl_load()).get("name") or "工作台").rstrip(".") or "工作台"
    return nm


def _proj_path(name):
    return os.path.join(MEDIA_PROJECTS, _safe_name(name).rstrip(".") + ".json")


def _proj_list():
    out = []
    for f in sorted(os.listdir(MEDIA_PROJECTS)):
        if f.endswith(".json"):
            out.append(f[:-len(".json")])
    return out


def _tl_save(clips, name=None):
    """落盘活动时间线。每次保存都镜像一份工程副本并写历史快照——
    服务端撤销就靠这串快照（保留 40 份，和剪辑台的 history 同思路）。"""
    with _TL_LOCK:
        cur = _tl_load()
        nm = _safe_name(name or cur.get("name") or "工作台").rstrip(".") or "工作台"
        data = {"name": nm, "clips": clips, "rev": int(cur.get("rev") or 0) + 1,
                "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        json.dump(data, open(MEDIA_TL, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        try:
            json.dump(data, open(_proj_path(nm), "w", encoding="utf-8"),
                      ensure_ascii=False, indent=1)
            hdir = os.path.join(MEDIA_HISTORY, nm)
            os.makedirs(hdir, exist_ok=True)
            hp = os.path.join(hdir, f"r{data['rev']:06d}.json")
            json.dump({"clips": clips, "rev": data["rev"], "at": data["at"]},
                      open(hp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            olds = sorted(f for f in os.listdir(hdir) if f.startswith("r"))
            for f in olds[:-40]:
                try:
                    os.unlink(os.path.join(hdir, f))
                except OSError:
                    pass
        except OSError:
            pass  # 历史写失败不影响主流程
        return data


def _tl_switch(name):
    nm = _safe_name(str(name or "")).rstrip(".")
    src = _proj_path(nm)
    if not nm or not os.path.isfile(src):
        return None
    with _TL_LOCK:
        data = json.load(open(src, encoding="utf-8"))
        data["rev"] = int(_tl_load().get("rev") or 0) + 1
        data["name"] = nm
        json.dump(data, open(MEDIA_TL, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        return data


def _tl_undo():
    """回到上一个历史快照（服务端撤销；重做仍只在前端）。"""
    with _TL_LOCK:
        cur = _tl_load()
        rev = int(cur.get("rev") or 0)
        hdir = os.path.join(MEDIA_HISTORY, _proj_name(cur))
        if not os.path.isdir(hdir):
            return None
        prevs = []
        for f in os.listdir(hdir):
            m = re.fullmatch(r"r(\d{6})\.json", f)
            if m and int(m.group(1)) < rev:
                prevs.append((int(m.group(1)), f))
        if not prevs:
            return None
        prevs.sort(reverse=True)
        data = json.load(open(os.path.join(hdir, prevs[0][1]), encoding="utf-8"))
        return _tl_save(data.get("clips") or [], cur.get("name"))


def _import_paths(paths, scan_dirs):
    """按路径导入 + 扫目录。找不到的如实列出来，不静默吞掉。"""
    added, missing = [], []
    for p in paths or []:
        p = os.path.expanduser(str(p))
        name = os.path.basename(p)
        if os.path.isfile(p) and os.path.splitext(p)[1].lower() in VIDEO_EXTS:
            try:
                added.append(_media_register(p, name))
            except Exception as e:  # noqa: BLE001
                missing.append(f"{name}（{e}）")
        else:
            missing.append(name)
    for d in scan_dirs or []:
        d = os.path.expanduser(str(d))
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            fp = os.path.join(d, f)
            if os.path.isfile(fp) and os.path.splitext(f)[1].lower() in VIDEO_EXTS:
                try:
                    added.append(_media_register(fp, f))
                except Exception:  # noqa: BLE001
                    pass
    return added, missing


def _media_thumb(mid, t, w):
    """单帧缩略图，按 (id, 0.5s 档位, 宽度) 缓存成 jpg。"""
    src = _media_path(mid)
    if not src:
        return None
    meta = _media_get(mid) or {}
    dur = float(meta.get("dur") or 0)
    if dur:
        t = max(0.0, min(t, max(dur - 0.1, 0)))
    tq = round(float(t) * 2) / 2
    w = max(80, min(int(w or 160), 640))
    cache = os.path.join(MEDIA_THUMBS, f"{mid}_{int(tq * 1000)}_{w}.jpg")
    if os.path.exists(cache) and os.path.getsize(cache) > 0:
        return cache
    ff = _ffmpeg_exe()
    r = subprocess.run([ff, "-y", "-v", "error", "-ss", str(tq), "-i", src,
                        "-frames:v", "1", "-vf", f"scale={w}:-2", "-q:v", "6", cache],
                       capture_output=True, text=True, timeout=60)
    if r.returncode == 0 and os.path.exists(cache):
        return cache
    return None


def _media_exports():
    out = []
    for f in sorted(os.listdir(MEDIA_EXPORTS), reverse=True):
        if f.endswith(".mp4"):
            fp = os.path.join(MEDIA_EXPORTS, f)
            out.append({"name": f, "size": os.path.getsize(fp),
                        "at": time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(fp)))})
    return out


def _fmt_sec(v):
    v = float(v)
    return f"{v:.2f}".rstrip("0").rstrip(".") if v else "0"


def _media_export(jid, clips, name, preset):
    """导出任务体：逐段重编码（掐 in/out、统一规格）→ concat 拼接。"""
    import media_nl  # noqa: F401  复用同一目录下的解析器模块（触发无副作用）

    def log(msg):
        with _JOBS_LOCK:
            if jid in _JOBS:
                _JOBS[jid]["log"].append(str(msg))

    ff = _ffmpeg_exe()
    clips = [c for c in (clips or []) if _media_path(c.get("media"))]
    if not clips:
        return False, "时间线上没有可用素材"
    name = _safe_name(name or "export").rstrip(".") or "export"
    if not name.endswith(".mp4"):
        name += ".mp4"

    first = _media_get(clips[0]["media"]) or {}
    if preset == "source" and first.get("w"):
        W, H, FPS = (int(first["w"]) // 2) * 2, (int(first["h"]) // 2) * 2, 30
    else:
        W, H, FPS = 1080, 1920, 30
    vf = (f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
          f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,fps={FPS}")

    tmp = os.path.join(MEDIA_EXPORTS, f".tmp-{jid}")
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp, exist_ok=True)
    try:
        n = len(clips)
        parts = []
        for i, c in enumerate(clips):
            meta = _media_get(c["media"]) or {}
            dur = max(float(c.get("out") or 0) - float(c.get("in") or 0), 0.2)
            log(f"[{i + 1}/{n}] 处理 {meta.get('name')}（{_fmt_sec(dur)}s）")
            part = os.path.join(tmp, f"clip_{i:03d}.mp4")
            cmd = [ff, "-y", "-v", "error", "-ss", f"{float(c.get('in') or 0):.3f}",
                   "-t", f"{dur:.3f}", "-i", _media_path(c["media"])]
            if meta.get("has_audio"):
                af = ["-af", "volume=0"] if c.get("mute") else []
                cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                        "-pix_fmt", "yuv420p", "-vf", vf] + af + [
                        "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2"]
            else:
                # 没有音轨的段补静音，否则 concat 时长会错位
                cmd += ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=r=48000:cl=stereo",
                        "-map", "0:v:0", "-map", "1:a:0", "-shortest",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                        "-pix_fmt", "yuv420p", "-vf", vf,
                        "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2"]
            r = subprocess.run(cmd + [part], capture_output=True, text=True, timeout=1800)
            if r.returncode != 0:
                return False, ((r.stderr or "")[-800:] or f"第{i + 1}段编码失败")
            parts.append(part)
        log(f"[{n}/{n}] 拼接…")
        lst = os.path.join(tmp, "list.txt")
        with open(lst, "w", encoding="utf-8") as f:
            for p in parts:
                f.write("file '" + p.replace("'", "'\\''") + "'\n")
        final = os.path.join(MEDIA_EXPORTS, name)
        r = subprocess.run([ff, "-y", "-v", "error", "-f", "concat", "-safe", "0",
                            "-i", lst, "-c", "copy", "-movflags", "+faststart", final],
                           capture_output=True, text=True, timeout=1800)
        if r.returncode != 0:
            return False, ((r.stderr or "")[-800:] or "拼接失败")
        try:
            meta = _probe_video(final)
            log(f"完成：{name}（{_fmt_sec(meta.get('dur') or 0)}s，"
                f"{meta.get('w')}×{meta.get('h')}，{os.path.getsize(final) // 1024} KB）")
        except Exception:  # noqa: BLE001
            log(f"完成：{name}")
        return True, f"导出完成 → {name}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _llm_draft_lines(req):
    """需求只有一两句时，让 LLM 按五段式扩成 5 句口播；没配置/失败返回 None。"""
    cfg = _llm_cfg()
    if not cfg:
        return None
    base = cfg["base_url"].rstrip("/")
    url = base + ("/chat/completions" if re.search(r"/v\d+[a-z]*$", base) else "/v1/chat/completions")
    payload = {"model": cfg.get("model") or "default", "temperature": 0.4, "max_tokens": 400,
               "messages": [
                   {"role": "system", "content":
                    "你是竖屏科普短视频编剧。把用户的需求写成 5 句口播台词（钩子/规则/原理/高潮/实战收尾）。"
                    "只输出 JSON 数组：5 个字符串，每句 ≤24 字，口语化，第 1 句必须是钩子，最后 1 句引导评论区。"},
                   {"role": "user", "content": req}]}
    req_ = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                  headers={"Content-Type": "application/json",
                                           "Authorization": "Bearer " + cfg.get("api_key", "")})
    with urllib.request.urlopen(req_, timeout=30) as resp:
        data = json.loads(resp.read().decode())
    content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    m = re.search(r"\[", content)
    if not m:
        return None
    depth, start = 0, m.start()
    for k in range(start, len(content)):
        if content[k] == "[":
            depth += 1
        elif content[k] == "]":
            depth -= 1
            if depth == 0:
                arr = json.loads(content[start:k + 1])
                lines = [str(x).strip() for x in arr if str(x).strip()][:6]
                return lines if len(lines) >= 3 else None
    return None


def _llm_cfg():
    """LLM 桥配置：SV_LLM_* > LLM_* > media/llm.json；都没有就是纯规则模式。"""
    for pfx in ("SV_LLM", "LLM"):
        b = os.environ.get(f"{pfx}_BASE_URL")
        if b:
            return {"base_url": b, "api_key": os.environ.get(f"{pfx}_API_KEY") or "",
                    "model": os.environ.get(f"{pfx}_MODEL") or ""}
    f = os.path.join(MEDIA, "llm.json")
    if os.path.isfile(f):
        try:
            d = json.load(open(f, encoding="utf-8"))
            if d.get("baseUrl"):
                return {"base_url": str(d["baseUrl"]), "api_key": str(d.get("apiKey") or ""),
                        "model": str(d.get("model") or "")}
        except Exception:  # noqa: BLE001
            pass
    return None


# ---------------------------------------------------------------- htmlfx：AI 生成 HTML 动效
# 契约与渲染器见 skills/shortvideo/tools/shortvideo/htmlfx.py + docs/design/htmlfx.md

_FX_SYS_PROMPT = """你是短视频 HTML 动效生成器。输出**一个完整的单文件 HTML**（内联 CSS/JS，无外部资源），
它会被 headless Chrome 按 seek(t) 契约逐帧截屏，拼成横屏 1920×1080 的短视频镜头。

硬性契约（违反就废）：
1. 页面必须有 window.__fx = { duration: 秒数, seek(tSeconds) {...} }
2. seek(t) 必须是确定性的：第 t 秒的画面只由 t 决定。禁止 requestAnimationFrame、
   Date.now()、performance.now()、setTimeout 驱动状态、CSS animation/transition 自动播放。
   动效全部在 seek(t) 里用公式直接设置 style（缓动自己写 easeOut 之类的函数）。
3. 画布：html,body{margin:0;overflow:hidden}，#stage 占满 100vw×100vh，横屏构图，
   所有元素用 vh/vw 单位（截图是 1920×1080，但预览会缩小）。
4. 字体栈："Helvetica Neue",Helvetica,Arial,-apple-system,"PingFang SC","Noto Sans SC",sans-serif
5. 中文文案保持简洁（每屏 ≤3 行主文案），文字层级：巨型标题 > 蓝色副标 > 小标签。
6. 结尾停在完整构图上（seek(duration) 是最有信息量的帧），不要循环闪烁。

设计语言（vLLM 官方横屏风）：白底 #F7F8FA、墨字 #15171C、品牌蓝 #30A2FF（结构/强调）、
琥珀 #FDB515（每屏最多一处高亮）、浅灰 #E4E9F0（未点亮的格子/分隔）。
允许的动效词汇：网格逐格组装/消散、巨型字裁切显形（clip-path）、数字滚动（tabular-nums）、
细线展开、要素逐条滑入、进度刻度逐根立起。

只输出 HTML 代码（可以包在 ```html 围栏里），不要解释。"""


def _fx_extract_html(text):
    """从模型输出里抠出 HTML：剥 ```html 围栏；校验契约标记。"""
    s = str(text or "")
    m = re.search(r"```(?:html)?\s*(<!doctype.*?</html>)\s*```", s,
                  re.IGNORECASE | re.DOTALL)
    if m:
        s = m.group(1)
    s = s.strip()
    if "<html" not in s.lower():
        raise ValueError("输出里没有 <html>（模型没给 HTML）")
    if "window.__fx" not in s or ".seek" not in s.replace("seek(t)", ".seek"):
        if "window.__fx" not in s:
            raise ValueError("输出缺 window.__fx 契约（缺 seek(t) 入口）")
    return s


def _llm_complete(sys_prompt, user_prompt, timeout=90, max_tokens=6000, model=None):
    """通用 LLM 调用（复用 _llm_cfg 的配置链），返回文本；未配置/失败抛异常。
    model 可临时换模型（如剧本修复第二轮从 flash 升级到 glm-5.3）。"""
    cfg = _llm_cfg()
    if not cfg:
        raise RuntimeError("LLM 未配置：设 SV_LLM_BASE_URL/SV_LLM_API_KEY/SV_LLM_MODEL，"
                           "或写 media/llm.json；也可以直接用模板生成")
    base = cfg["base_url"].rstrip("/")
    url = base + ("/chat/completions" if re.search(r"/v\d+[a-z]*$", base)
                  else "/v1/chat/completions")
    payload = {"model": model or cfg.get("model") or "default", "temperature": 0.4,
               "max_tokens": max_tokens,
               "messages": [{"role": "system", "content": sys_prompt},
                            {"role": "user", "content": user_prompt}]}
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + str(cfg.get("api_key") or "")})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""


def _fx_deck_set(slug, shot, kind="fx"):
    """把某镜头的 deck kind 设为 fx（保留其他 deck 字段），失效预览缓存。"""
    path = os.path.join(EX, f"{slug}.content.json")
    if not os.path.exists(path):
        raise FileNotFoundError(f"没有项目 {slug}")
    cfg = json.load(open(path, encoding="utf-8"))
    ids = {str(s.get("id")) for s in (cfg.get("shots") or [])}
    if shot not in ids:
        raise ValueError(f"项目 {slug} 没有镜头 {shot}")
    deck = cfg.setdefault("deck", {})
    cur = deck.get(shot) or {}
    cur["kind"] = kind
    deck[shot] = cur
    json.dump(cfg, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    PV.invalidate(slug)
    return cur


def _fx_build(slug, shot, template, params):
    """按模板+参数生成 examples/fx/<slug>/<shot>.html 并接进时间线。"""
    from shortvideo import htmlfx
    out = htmlfx.fx_file(f"{slug}.content.json", shot)
    htmlfx.gen_html(str(template), params or {}, out)
    _fx_deck_set(slug, shot, "fx")
    return {"ok": True, "file": out, "template": template}


def _fx_ai(slug, shot, brief, dur=None):
    """LLM 生成 fx.html（契约 prompt），生成后立即截一帧冒烟，失败如实报错。"""
    from shortvideo import htmlfx
    path = os.path.join(EX, f"{slug}.content.json")
    cfg = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    narr = ""
    for s in (cfg.get("shots") or []):
        if str(s.get("id")) == str(shot):
            narr = str(s.get("narration") or "")
            break
    user = (f"动效需求：{brief}\n"
            f"镜头口播（文案可提取关键词上画面）：{narr or '（无）'}\n"
            f"镜头时长约 {float(dur or 6.0):.1f} 秒，页面 duration 请设成它的 1.1 倍左右。")
    text = _llm_complete(_FX_SYS_PROMPT, user)
    html = _fx_extract_html(text)
    out = os.path.join(EX, "fx", slug, f"{shot}.html")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    open(out, "w", encoding="utf-8").write(html)
    # 冒烟：截 t=0.2 一帧。契约坏了在这里就报，别等导出才发现。
    if not htmlfx.chrome_available():
        raise RuntimeError("找不到 Chrome/Chromium，无法截帧（可设 SV_CHROME）")
    cache = htmlfx.cache_dir(f"{slug}.content.json", shot)
    os.makedirs(cache, exist_ok=True)
    htmlfx.render_single(out, cache, 0.2,
                         *(cfg.get("size") or [1920, 1080]))
    _fx_deck_set(slug, shot, "fx")
    return {"ok": True, "file": out, "via": "llm"}


def _fx_preview_png(slug, shot, t):
    """fx 镜头单帧预览（磁盘缓存：html mtime + 量化 t 做键）。"""
    from shortvideo import htmlfx
    html_path = htmlfx.fx_file(f"{slug}.content.json", shot)
    if not os.path.exists(html_path):
        raise FileNotFoundError(f"{shot} 还没有 fx 页面：先在动效面板生成")
    cfg_path = os.path.join(EX, f"{slug}.content.json")
    size = [1920, 1080]
    if os.path.exists(cfg_path):
        size = (json.load(open(cfg_path, encoding="utf-8")).get("size")
                or [1920, 1080])[:2]
    tq = round(float(t) * 10) / 10.0
    cache = htmlfx.cache_dir(f"{slug}.content.json", shot)
    os.makedirs(cache, exist_ok=True)
    key = "".join(c for c in f"prev_{shot}_{tq:.1f}" if c.isalnum() or c in "-_.")[:64]
    out = os.path.join(cache, key + ".png")
    if not (os.path.exists(out) and os.path.getmtime(out) >= os.path.getmtime(html_path)):
        tmp = htmlfx.render_single(html_path, cache, tq, int(size[0]), int(size[1]))
        shutil.move(tmp, out)
    return open(out, "rb").read()



# ---------------------------------------------------------------- 素材工坊（视频工作站）
# 前期站的身份是「产素材」：htmlfx（HTML/CSS 动效）在这里生成独立的视频素材片段，
# 渲染成 mp4 后直接注册进素材池，供视频工作台「剪辑」页串排引用。

def _material_dir():
    d = os.path.join(EX, "fx", "_library")
    os.makedirs(d, exist_ok=True)
    return d


def _material_safe_name(name, fallback="material"):
    base = re.sub(r'[\\/:*?"<>|\s]+', "-", str(name or "").strip()).strip("-")
    return (base or fallback)[:40]


def _material_make(body):
    """生成一条素材的 fx.html。mode=template（模板+参数）或 ai（一句话 brief）。"""
    from shortvideo import htmlfx
    portrait = body.get("orientation") == "portrait"
    w, h = ((1080, 1920) if portrait else (1920, 1080))
    stamp = time.strftime("%H%M%S")
    stem = f"{_material_safe_name(body.get('name'), 'material')}-{stamp}"
    html_path = os.path.join(_material_dir(), stem + ".html")
    if body.get("mode") == "ai":
        brief = str(body.get("brief") or "").strip()
        if not brief:
            raise ValueError("AI 模式要一句话描述画面")
        orient = "竖屏 1080×1920" if portrait else "横屏 1920×1080"
        user = (f"动效需求：{brief}\n画幅：{orient}。"
                f"页面 duration 设 {float(body.get('dur') or 6):.1f} 秒左右。")
        html = _fx_extract_html(_llm_complete(_FX_SYS_PROMPT, user))
        open(html_path, "w", encoding="utf-8").write(html)
    else:
        htmlfx.gen_html(str(body.get("template") or ""), body.get("params") or {}, html_path)
    return {"html": html_path, "name": stem, "w": w, "h": h}


def _material_guard(html_path):
    """素材页必须在素材库里（防任意文件读）。"""
    p = os.path.abspath(str(html_path or ""))
    if not p.startswith(os.path.abspath(_material_dir()) + os.sep):
        raise ValueError("html 不在素材库内")
    if not os.path.exists(p):
        raise FileNotFoundError("素材页不存在（可能被清理）")
    return p



def _material_frame(html_path, t, w, fh):
    """素材单帧预览（dpr1 jpeg，按 html mtime 落盘缓存到素材库 .frames/——
    向导里每张镜卡都是一次帧请求，没缓存就是每次刷新 N 次 Chrome 截屏）。"""
    from shortvideo import htmlfx
    p = _material_guard(html_path)
    cache = os.path.join(_material_dir(), ".frames")
    os.makedirs(cache, exist_ok=True)
    tq = round(float(t) * 10) / 10.0
    key = hashlib.md5(f"{p}|{tq:.1f}|{int(w)}x{int(fh)}".encode()).hexdigest()[:32]
    out = os.path.join(cache, key + ".jpg")
    if not (os.path.exists(out) and os.path.getmtime(out) >= os.path.getmtime(p)):
        tmp = htmlfx.render_single(p, cache, tq, int(w), int(fh), jpeg=True)
        shutil.move(tmp, out)
    return out


def _material_render(body):
    """把素材页渲染成独立 mp4（静音），注册进素材池。"""
    from shortvideo import htmlfx
    html_path = _material_guard(body.get("html"))
    portrait = body.get("orientation") == "portrait"
    w, h = ((1080, 1920) if portrait else (1920, 1080))
    dur = max(2.0, min(float(body.get("dur") or 6.0), 20.0))
    fps = 30
    name = _material_safe_name(body.get("name") or
                               os.path.splitext(os.path.basename(html_path))[0],
                               "material")
    frames = os.path.join(_material_dir(), ".render-tmp")
    shutil.rmtree(frames, ignore_errors=True)
    os.makedirs(frames, exist_ok=True)
    info = htmlfx.render_frames(html_path, frames, w, h, fps,
                                t1=min(htmlfx.read_duration(html_path), dur),
                                dpr=2 if max(w, h) <= 1920 else 1, log=lambda s: None)
    ff = _ffmpeg_exe()
    tmp = os.path.join(frames, "out.mp4")
    # dpr=2 超采样帧是物理 2× 分辨率：编码时缩回目标尺寸（否则成片 2160×3840）
    subprocess.run([ff, "-y", "-loglevel", "error",
                    "-framerate", str(fps),
                    "-i", os.path.join(frames, "f_%04d.png"),
                    "-vf", f"scale={w}:{h}",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "18",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", tmp],
                   check=True, timeout=900)
    meta = _media_register(tmp, f"{name}.mp4")
    meta["made_by"] = "htmlfx"
    json.dump(meta, open(os.path.join(MEDIA_FILES, meta["id"] + ".json"),
                         "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    shutil.rmtree(frames, ignore_errors=True)
    return {"media": meta, "frames": info["frames"], "w": w, "h": h}


# ---------------------------------------------------------------- 素材向导（分阶段生成）
# 目标（一句话/链接/模板）→ 剧本（自动通过，可回改）→ 逐镜 HTML → 后台渲染成片。
# 每一步的产物都落在草稿目录（examples/fx/_library/.drafts/），关页回来接着做。
# 分时复用：前端主区域同一时刻只显示一个阶段，这里只管状态机。

_WIZ_SYS = """你是短视频分镜编剧。根据用户目标写一条科普素材的分镜脚本。
输出 JSON 数组，3~6 个元素，每个元素二选一：

A. 选模板（优先！）：
  {"template": "land-hook", "text": "画面主文案，中文，不超过18字", "dur": 5,
   "params": {<该模板的参数，值必须是真实内容，不要占位符；数值参数给纯数字，不要带 % / × / 单位>}}
B. 自由动效（模板确实不适合时才用）：
  {"text": "画面主文案，中文，不超过18字", "note": "画面怎么动，一句话", "dur": 5}

可用模板目录（params 键名必须一字不差；数组参数给同长度数组）：
{{LAND_CATALOG}}

要求：
- 第 1 镜钩子优先 land-hook；中间讲数据/对比用 land-chart / land-kpi / land-table /
  land-donut / land-split；收尾用 land-iconcallout 或 land-kpi
- 第 1 镜是钩子（问句 / 反常识 / 大数字），最后一镜落结论或行动点
- 每镜 dur 取 2~8 秒，全部加起来目标 20~30 秒——把内容讲透，不要偷工减料；
  模板镜头 text 也要给（用作镜本与字幕）
- 只输出 JSON 数组，不要解释，不要把数组包进对象"""


def _land_catalog_text():
    """land-* 模板目录（给 LLM 的参数表）：id / note / params 键与示例值。"""
    try:
        from shortvideo.htmlfx import list_templates
        tpls = [t for t in list_templates() if str(t.get("id") or "").startswith("land-")]
    except Exception:
        return "（模板目录加载失败，请全部使用 B 形式）"
    if not tpls:
        return "（暂无模板，请全部使用 B 形式）"
    out = []
    for t in tpls:
        keys = sorted((t.get("defaults") or {}).keys())
        out.append(f"- {t['id']}：{(t.get('note') or '')[:80]}｜params 键：{', '.join(keys)}")
    return "\n".join(out)


# 向导画幅 × 分辨率：竖屏/横屏各三档，渲染管线按 res 出帧与编码
_WIZ_RES = {
    "portrait": [("1080x1920", "1080×1920"), ("1440x2560", "1440×2560 · 2K"),
                 ("2160x3840", "2160×3840 · 4K")],
    "landscape": [("1920x1080", "1920×1080"), ("2560x1440", "2560×1440 · 2K"),
                  ("3840x2160", "3840×2160 · 4K")],
}


def _wizard_dims(d):
    """草稿的渲染尺寸：优先 res 字段；旧草稿没有就按 orientation 给默认。"""
    r = d.get("res") or {}
    try:
        w, h = int(r.get("w")), int(r.get("h"))
        if w > 0 and h > 0:
            return w, h
    except (TypeError, ValueError):
        pass
    return (1080, 1920) if d.get("orientation") == "portrait" else (1920, 1080)


def _wizard_dir():
    d = os.path.join(_material_dir(), ".drafts")
    os.makedirs(d, exist_ok=True)
    return d


def _wizard_prune(keep=30):
    """草稿超过 keep 份时删最旧的（含产物目录）。"""
    items = []
    for f in os.listdir(_wizard_dir()):
        if f.endswith(".json"):
            p = os.path.join(_wizard_dir(), f)
            items.append((os.path.getmtime(p), f[:-5]))
    items.sort()
    for _, did in items[:-keep] if len(items) > keep else []:
        shutil.rmtree(os.path.join(_wizard_dir(), did), ignore_errors=True)
        try:
            os.unlink(os.path.join(_wizard_dir(), did + ".json"))
        except OSError:
            pass


def _wizard_new_id():
    d = _wizard_dir()
    for i in range(26):
        did = "w" + time.strftime("%H%M%S") + ("" if i == 0 else chr(96 + i))
        if not os.path.exists(os.path.join(d, did + ".json")):
            return did
    return "w" + time.strftime("%H%M%S") + str(int(time.time()) % 10000)


def _wizard_path(did):
    did = re.sub(r"[^w0-9a-z]", "", str(did or ""))[:24]
    if not did:
        raise ValueError("缺草稿 id")
    return os.path.join(_wizard_dir(), did + ".json")


def _wizard_load(did):
    p = _wizard_path(did)
    if not os.path.isfile(p):
        raise FileNotFoundError("草稿不存在（可能已被清理），点「重新开始」再来一条")
    return json.load(open(p, encoding="utf-8"))


def _wizard_save(d):
    d["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    json.dump(d, open(_wizard_path(d["id"]), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


def _wizard_view(d):
    """给前端的草稿视图：字段收敛；html 给绝对路径（帧端点按它鉴权回传）。"""
    dd = os.path.join(_wizard_dir(), d["id"])
    return {
        "id": d["id"], "mode": d.get("mode"), "goal": d.get("goal"),
        "url": d.get("url"), "link_title": d.get("link_title"),
        "orientation": d.get("orientation"), "name": d.get("name"),
        "shots": [{"i": s["i"], "text": s.get("text"), "dur": s.get("dur"),
                   "note": s.get("note"),
                   "html": os.path.join(dd, s["html"]) if s.get("html") else None,
                   "state": s.get("state")} for s in (d.get("shots") or [])],
        "media": d.get("media"),
        "style": d.get("style"),
        "res": d.get("res"),
        "refimg": os.path.join(dd, "ref.png") if os.path.isfile(os.path.join(dd, "ref.png")) else None,
    }


def _fetch_page_text(url, cap=6000):
    """抓网页正文：去 script/style/标签，收标题和正文文本（截前 cap 字）。"""
    u = urllib.parse.urlparse(str(url or ""))
    if u.scheme not in ("http", "https") or not u.netloc:
        raise ValueError("要一个 http(s) 链接")
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                      "AppleWebKit/537.36 dsh-shortvideo-wizard",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5"})
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read(400_000)
        ctype = (r.headers.get("Content-Type") or "").lower()
    m = re.search(r"charset=([\w-]+)", ctype)
    enc = m.group(1) if m else "utf-8"
    try:
        html = raw.decode(enc, "replace")
    except LookupError:
        html = raw.decode("utf-8", "replace")
    tm = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", tm.group(1))).strip()[:80] if tm else ""
    html = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", html)
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"&[a-z#0-9]+;", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return title, text[:cap]


def _wizard_script_shots(d, log=None):
    """LLM 依目标（+链接正文）出分镜；未配置/解析失败都抛异常，前端如实显示。
    预算策略（2026-12-01，用户拍板 glm-5.3-flash 额度充足）：token 拉满 16384、
    超时放宽 240s；JSON 毛刺最多修两轮，第二轮升级 glm-5.3 强模型。"""
    def say(msg):
        try:
            (log or (lambda _m: None))(msg)
        except Exception:  # noqa: BLE001
            pass

    src = d.get("goal") or ""
    if d.get("link_title"):
        src = f"标题：{d['link_title']}\n内容摘录：{(d.get('link_text') or '')[:2500]}"
    rw, rh = _wizard_dims(d)
    orient = "竖屏" if d.get("orientation") == "portrait" else "横屏"
    user = f"目标：{src}\n画幅：{orient} {rw}×{rh}。\n模板目录：\n{_land_catalog_text()}"
    style = d.get("style") or {}
    if style.get("prompt"):
        user += f"\n风格基调（分镜的画面描述要遵守）：{style['prompt']}"

    def _parse_array(text):
        m = re.search(r"\[.*\]", text, re.S)
        return json.loads(m.group(0)) if m else json.loads(text)

    raw = _llm_complete(_WIZ_SYS, user, timeout=240, max_tokens=16384)
    try:
        arr = _parse_array(raw)
    except json.JSONDecodeError as e:
        # 推理系模型（glm-5.x flash）偶发长 JSON 语法毛刺：最多修两轮，绝不硬渲。
        arr = None
        for attempt, fix_model in enumerate(("glm-5.3-flash", "glm-5.3"), 1):
            say(f"剧本 JSON 有毛刺（{e.msg}），第 {attempt} 次修复"
                + ("（升级 glm-5.3）…" if fix_model != "glm-5.3-flash" else "…"))
            try:
                repair = _llm_complete(
                    "你只输出 JSON。把用户给的 JSON 修复成合法 JSON 数组后原样输出，"
                    "不要任何解释、注释或代码围栏。",
                    f"修复这段 JSON 数组（语法错误：{e.msg}，行 {e.lineno} 列 {e.colno}）：\n{raw[:8000]}",
                    timeout=240, max_tokens=16384, model=fix_model)
                arr = _parse_array(repair)
                break
            except json.JSONDecodeError as e2:
                e = e2  # 下一轮拿最新错误位置继续修
        if arr is None:
            raise ValueError(f"剧本 JSON 修了两轮还是不合法（{e.msg}），换一句话或稍后再试")
    if not isinstance(arr, list):
        raise ValueError("模型输出不是分镜数组（点「换剧本」再来一版）")
    shots, total = [], 0.0
    try:
        from shortvideo.htmlfx import list_templates as _lt
        tpls = {str(t.get("id")): (t.get("defaults") or {}) for t in _lt()}
    except Exception:
        tpls = {}
    for it in arr[:6]:
        if not isinstance(it, dict):
            continue
        text = str(it.get("text") or "").strip()[:40]
        if not text:
            continue
        dur = max(2.0, min(float(it.get("dur") or 5), 8.0))
        if total + dur > 30:
            remaining = 30 - total
            if remaining < 2:   # 30 秒预算用尽：后面的镜不收
                break
            dur = remaining
        tpl = str(it.get("template") or "").strip()
        params = {}
        if tpl:
            if tpl not in tpls:
                continue            # 不认识的模板宁可不收，也不渲染成空白
            defaults = tpls[tpl]
            raw = it.get("params")
            params = {k: v for k, v in (raw or {}).items() if k in defaults}
            # 缺省参数用模板默认值补齐（gen_html 本来就会补，这里显式化便于排查）
            for k, v in defaults.items():
                params.setdefault(k, v)
            params["DURATION"] = round(dur, 1)
        total += dur
        shot = {"i": len(shots), "text": text,
                "note": str(it.get("note") or "").strip()[:120],
                "dur": round(dur, 1), "html": None, "state": "none"}
        if tpl:
            shot["template"] = tpl          # 模板镜头：gen 时走 gen_html，不走 LLM
            shot["params"] = params
            shot["note"] = f"模板 {tpl} · " + shot["note"]
        shots.append(shot)
        if total >= 16:
            break
    if not shots:
        raise ValueError("模型没给有效分镜（点「换剧本」再来一版）")
    return shots


def _wizard_shot_html(d, s):
    """单镜 HTML（复用 fx 契约 prompt），写进草稿目录并按 seek(t) 契约截帧冒烟。"""
    from shortvideo import htmlfx
    rw, rh = _wizard_dims(d)
    portrait = d.get("orientation") == "portrait"
    orient = (f"竖屏 {rw}×{rh}，竖屏构图（上下留呼吸感，主文案居中偏上）"
              if portrait else f"横屏 {rw}×{rh}，横屏构图")
    user = (f"动效需求：{(s.get('note') or s.get('text'))}\n"
            f"画面主文案（可提取关键词上画面）：{s.get('text')}\n"
            f"整条素材的目标：{(d.get('goal') or d.get('link_title') or '')[:200]}\n"
            f"画幅：{orient}。页面 duration 设 {float(s.get('dur') or 4):.1f} 秒左右。")
    style = d.get("style") or {}
    if style.get("prompt"):
        user += f"\n视觉风格（必须遵守）：{style['prompt']}"
    html = _fx_extract_html(_llm_complete(_FX_SYS_PROMPT, user))
    dd = os.path.join(_wizard_dir(), d["id"])
    os.makedirs(dd, exist_ok=True)
    fn = f"shot-{int(s['i'])}.html"
    open(os.path.join(dd, fn), "w", encoding="utf-8").write(html)
    if not htmlfx.chrome_available():
        raise RuntimeError("找不到 Chrome/Chromium，无法截帧冒烟（可设 SV_CHROME）")
    cache = os.path.join(dd, ".frames")
    os.makedirs(cache, exist_ok=True)
    w, h = _wizard_dims(d)
    htmlfx.render_single(os.path.join(dd, fn), cache, 0.2, w, h)
    return fn


def _wizard_start(body):
    """阶段①→②：建草稿。模板模式当场出第一镜；句子/链接/图片模式只存目标，剧本下一步生成。"""
    import media_style
    from shortvideo import htmlfx
    mode = str(body.get("mode") or "sentence")
    if mode not in ("sentence", "link", "template", "image"):
        raise ValueError("mode 要是 sentence / link / template / image")
    ori = body.get("orientation")
    orient = "landscape" if ori == "landscape" else "portrait"
    res = str(body.get("res") or "").strip().lower()
    allowed = [v for v, _ in _WIZ_RES[orient]]
    if res and res not in allowed:
        raise ValueError(f"该画幅下支持的分辨率：{'、'.join(allowed)}")
    if not res:
        res = allowed[0]
    try:
        rw, rh = (int(x) for x in res.split("x"))
    except ValueError:
        raise ValueError("分辨率格式要形如 2160x3840")
    d = {"id": _wizard_new_id(), "mode": mode,
         "orientation": orient,
         "res": {"w": rw, "h": rh},
         "name": _material_safe_name(body.get("name"), "")[:40],
         "shots": [], "created": time.strftime("%Y-%m-%d %H:%M:%S")}
    if mode == "template":
        tpl = str(body.get("template") or "").strip()
        if not tpl:
            raise ValueError("先选一个模板")
        params = body.get("params") or {}
        d["goal"] = str(body.get("goal") or params.get("TITLE") or tpl).strip()[:200]
        d["template"] = tpl          # 存下模板与参数：镜本改动后 ↻ 直接按参数重建，不依赖 LLM
        d["params"] = params
        dd = os.path.join(_wizard_dir(), d["id"])
        os.makedirs(dd, exist_ok=True)
        fn = "shot-0.html"
        htmlfx.gen_html(tpl, params, os.path.join(dd, fn))
        try:
            dur = float(params.get("DURATION") or 5)
        except (TypeError, ValueError):
            dur = 5.0
        d["shots"] = [{"i": 0, "text": str(params.get("TITLE") or tpl)[:40],
                       "note": f"模板 {tpl}",
                       "dur": round(max(2.0, min(dur, 15.0)), 1),
                       "html": fn, "state": "ready"}]
    elif mode == "sentence":
        goal = str(body.get("goal") or "").strip()
        if not goal:
            raise ValueError("写一句目标：这条素材要讲什么")
        d["goal"] = goal[:300]
    elif mode == "image":
        # 图片参考：图存进草稿目录（ref.png），目标句可留空（按图风格出片）
        raw = media_style.decode_image_b64(body.get("image"))
        if len(raw) > 8_000_000:
            raise ValueError("图片太大（>8MB），换一张小一点的")
        goal = str(body.get("goal") or "").strip()
        d["goal"] = goal[:300] or "按参考图的配色与气质，做一条同风格的短素材"
        dd = os.path.join(_wizard_dir(), d["id"])
        os.makedirs(dd, exist_ok=True)
        try:
            from PIL import Image
            import io as _io
            im = Image.open(_io.BytesIO(raw)).convert("RGB")
            im.thumbnail((1280, 1280))
            im.save(os.path.join(dd, "ref.png"), "PNG")
        except ValueError:
            raise
        except Exception as e:  # noqa: BLE001
            raise ValueError(f"参考图处理失败：{e}")
    else:  # link
        url = str(body.get("url") or "").strip()
        if not url:
            raise ValueError("贴一个链接")
        title, text = _fetch_page_text(url)
        if not text:
            raise ValueError("这个页面抓不到正文——换一个链接，或用「一句话」模式")
        d["url"] = url
        d["link_title"] = title or url
        d["goal"] = d["link_title"]
        d["link_text"] = text
    # 输入风格画像（前端已解析、可能被用户改过主题）：存进草稿，
    # 分镜与单镜画面生成都会遵守。后端按主题+色板重建风格指令，不信前端的话术。
    st_in = body.get("style")
    if isinstance(st_in, dict) and st_in.get("theme"):
        theme = str(st_in["theme"])
        if theme in media_style.theme_keys():
            palette = [str(c) for c in (st_in.get("palette") or [])[:6]
                       if re.match(r"^#[0-9a-fA-F]{6}$", str(c))]
            d["style"] = {"theme": theme,
                          "palette": palette,
                          "mood": str(st_in.get("mood") or "")[:60],
                          "prompt": media_style.build_prompt(theme, palette,
                                                             str(st_in.get("mood") or ""))}
    _wizard_save(d)
    _wizard_prune()
    return d


def _wizard_script(did, log=None):
    d = _wizard_load(did)
    if d.get("mode") == "template":
        raise ValueError("模板模式没有剧本——想换内容就改参数重新开始一条")
    shots = _wizard_script_shots(d, log=log)
    dd = os.path.join(_wizard_dir(), d["id"])
    for s in (d.get("shots") or []):  # 换剧本 = 旧镜头画面作废
        if s.get("html"):
            try:
                os.unlink(os.path.join(dd, s["html"]))
            except OSError:
                pass
    d["shots"] = shots
    d["media"] = None
    _wizard_save(d)
    return d


def _wizard_shot(did, body):
    d = _wizard_load(did)
    shots = d.get("shots") or []
    try:
        i = int(body.get("i"))
    except (TypeError, ValueError):
        raise ValueError("镜号 i 要是数字")
    if not (0 <= i < len(shots)):
        raise ValueError(f"没有第 {i + 1} 镜")
    s = shots[i]
    text = str(body.get("text") or "").strip()
    if text and text != s.get("text"):
        s["text"] = text[:40]
        if d.get("mode") == "template":
            # 模板模式：镜本即模板 TITLE，改字＝改参数（↻ 重建时不走 LLM）
            d.setdefault("params", {})["TITLE"] = s["text"]
        if s.get("html"):  # 改了镜本 → 画面过期，但不自动覆盖已确认的东西
            s["state"] = "stale"
    if body.get("gen"):
        s["state"] = "gen"
        _wizard_save(d)
        try:
            if d.get("mode") == "template":
                from shortvideo import htmlfx
                dd = os.path.join(_wizard_dir(), d["id"])
                fn = f"shot-{int(s['i'])}.html"
                htmlfx.gen_html(d.get("template") or "", d.get("params") or {},
                                os.path.join(dd, fn))
                s["html"] = fn
            elif s.get("template"):
                # 一句话模式的模板镜头：LLM 只填参数，页面由 land-* 模板生成
                from shortvideo import htmlfx
                dd = os.path.join(_wizard_dir(), d["id"])
                fn = f"shot-{int(s['i'])}.html"
                params = dict(s.get("params") or {})
                params["DURATION"] = round(min(float(s.get("dur") or 5), 6.0), 1)
                htmlfx.gen_html(s["template"], params, os.path.join(dd, fn))
                s["html"] = fn
            else:
                s["html"] = _wizard_shot_html(d, s)
            s["state"] = "ready"
        except Exception:
            s["state"] = "error"
            _wizard_save(d)
            raise
    _wizard_save(d)
    return d


def _wizard_render(did, body):
    d = _wizard_load(did)
    ready = [s for s in (d.get("shots") or [])
             if s.get("state") == "ready" and s.get("html")]
    if not ready:
        raise ValueError("还没有就绪的镜头——先把画面生成出来")
    if str(body.get("name") or "").strip():
        d["name"] = _material_safe_name(body.get("name"), "")[:40]
        _wizard_save(d)
    return {"job": _start_job("wizard_render", d["id"],
                              {"id": d["id"], "name": d.get("name")}),
            "shots": len(ready)}


def _wizard_render_job(jid, ex):
    """后台渲染：逐镜出帧编码成段（同参数），concat 成一条 mp4，注册进素材池。"""
    def log(msg):
        with _JOBS_LOCK:
            if jid in _JOBS:
                _JOBS[jid]["log"].append(str(msg))

    from shortvideo import htmlfx
    d = _wizard_load(ex.get("id"))
    shots = [s for s in (d.get("shots") or [])
             if s.get("state") == "ready" and s.get("html")]
    if not shots:
        return False, "没有就绪的镜头——回「画面」把每一镜生成出来"
    portrait = d.get("orientation") == "portrait"
    w, h = _wizard_dims(d)
    fps = 30
    name = _material_safe_name(ex.get("name") or d.get("name") or
                               d.get("goal") or d.get("link_title") or "material")
    dd = os.path.join(_wizard_dir(), d["id"])
    work = os.path.join(dd, "render")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work, exist_ok=True)
    ff = _ffmpeg_exe()
    segs, total = [], len(shots)
    try:
        for k, s in enumerate(shots, 1):
            log(f"[{k}/{total}] 渲染第 {k} 镜（约 {s.get('dur')}s）…")
            fdir = os.path.join(work, f"s{k}")
            os.makedirs(fdir, exist_ok=True)
            hp = os.path.join(dd, s["html"])
            try:
                htmlfx.render_frames(hp, fdir, w, h, fps,
                                     t1=min(htmlfx.read_duration(hp),
                                            float(s.get("dur") or 5)),
                                     dpr=2 if max(w, h) <= 1920 else 1, log=lambda _s: None)
            except SystemExit as e:
                # DOM 审计不通过时渲染器刻意不出帧（坏页直接停）。免费出片口径
                # （relax_audit）：关掉该镜审计重渲一次——快素材优先"有画面"，
                # 碰撞细节留给 sv 正式产线的 verify/qa 门禁；非审计类失败照旧上抛。
                msg = str(e)
                if ex.get("relax_audit") and "审计不通过" in msg:
                    log(f"  第 {k} 镜审计有意见（{msg[msg.find('：') + 1:][:80]}…），关审计重渲")
                    htmlfx.render_frames(hp, fdir, w, h, fps,
                                         t1=min(htmlfx.read_duration(hp),
                                                float(s.get("dur") or 5)),
                                         dpr=2 if max(w, h) <= 1920 else 1,
                                         log=lambda _s: None, audit=False)
                else:
                    raise
            seg = os.path.join(fdir, "seg.mp4")
            # dpr=2 超采样帧是物理 2× 分辨率：编码时缩回目标尺寸（否则成片 2160×3840）
            subprocess.run([ff, "-y", "-loglevel", "error",
                            "-framerate", str(fps),
                            "-i", os.path.join(fdir, "f_%04d.png"),
                            "-vf", f"scale={w}:{h}",
                            "-c:v", "libx264", "-preset", "medium", "-crf", "18",
                            "-pix_fmt", "yuv420p", seg],
                           check=True, timeout=900)
            segs.append(seg)
        log(f"[{total}/{total}] 拼接成片…")
        lst = os.path.join(work, "list.txt")
        with open(lst, "w", encoding="utf-8") as f:
            f.write("".join(f"file '{seg}'\n" for seg in segs))
        final = os.path.join(work, "final.mp4")
        subprocess.run([ff, "-y", "-loglevel", "error", "-f", "concat",
                        "-safe", "0", "-i", lst, "-c", "copy", final],
                       check=True, timeout=300)
        meta = _media_register(final, f"{name}.mp4")
        meta["made_by"] = "wizard"
        meta["goal"] = (d.get("goal") or d.get("link_title") or "")[:200]
        meta["draft"] = d["id"]
        json.dump(meta, open(os.path.join(MEDIA_FILES, meta["id"] + ".json"),
                             "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        d["media"] = meta
        _wizard_save(d)
        return True, (f"成片完成 → {meta['name']}（{len(shots)} 镜 · {w}×{h}）"
                      f"已进素材库，可下载或拖去粗剪台")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _wizard_auto_job(jid, ex):
    """免费出片一条龙（2026-11-30 极简工作台）：一句话 → LLM 分镜 → 逐镜画面
    → 渲染成片，自动进素材池。全程本地渲染 + 既有 LLM 桥（智谱 coding plan /
    任意 OpenAI 兼容端点），不经过任何按量付费的文生视频 API。
    进度逐行写进 jid 的 log，前端 GET /api/job?id= 轮询。"""
    def log(msg):
        with _JOBS_LOCK:
            if jid in _JOBS:
                _JOBS[jid]["log"].append(str(msg))
                if len(_JOBS[jid]["log"]) > 400:
                    del _JOBS[jid]["log"][:-400]

    goal = str(ex.get("goal") or "").strip()
    if not goal:
        return False, "goal 不能为空：一句话说清这条片子讲什么"
    orientation = "landscape" if ex.get("orientation") == "landscape" else "portrait"
    try:
        log("① 写剧本（LLM）…")
        d = _wizard_start({"mode": "sentence", "goal": goal,
                           "orientation": orientation,
                           "name": str(ex.get("name") or "")})
        d = _wizard_script(d["id"], log=log)
        shots = d.get("shots") or []
        if not shots:
            return False, "LLM 没有产出镜头——换一句话或换模型再试"
        log(f"② 逐镜出画面（{len(shots)} 镜）…")
        for i in range(len(shots)):
            log(f"  画面 {i + 1}/{len(shots)}…")
            _wizard_shot(d["id"], {"i": i, "gen": True})
        log("③ 渲染成片…")
        ok, tail = _wizard_render_job(jid, {"id": d["id"],
                                            "name": str(ex.get("name") or "") or None,
                                            "relax_audit": True})
        return ok, (f"免费出片完成：" + (tail or "")) if ok else f"渲染失败：{tail}"
    except RuntimeError as e:  # LLM 桥 / 校验类的人话错误
        return False, str(e)
    except SystemExit as e:  # htmlfx 审计/渲染失败走 SystemExit——str 即人话；
        # 它不是 Exception，不接住就会把任务线程无声勒死，任务永远"running"
        return False, str(e) or "渲染失败"
    except Exception as e:  # noqa: BLE001  渲染链的任何意外都收成任务失败，不让线程死
        return False, f"{type(e).__name__}: {e}"


def _detect_silences(path, t0, t1, min_sil=0.5):
    """ffmpeg silencedetect 听一段里的静音窗口（返回源时间轴的 (start,end)）。"""
    ff = _ffmpeg_exe()
    dur = max(t1 - t0, 0.2)
    # silencedetect 的结果走 INFO 日志：-v error 会把窗口全吞掉（实测踩过）
    r = subprocess.run([ff, "-v", "info", "-ss", f"{t0:.3f}", "-t", f"{dur:.3f}",
                        "-i", path, "-af", f"silencedetect=noise=-30dB:d={min_sil:.2f}",
                        "-f", "null", "-"], capture_output=True, text=True, timeout=300)
    wins, start = [], None
    for m in re.finditer(r"silence_(start|end):\s*([\d.]+)", r.stderr or ""):
        v = float(m.group(2))
        if m.group(1) == "start":
            start = v
        else:  # 段头就是静音时不会有 start 事件，按 0 补
            wins.append((round(t0 + (0.0 if start is None else start), 3), round(t0 + v, 3)))
            start = None
    if start is not None:  # 一直静到段尾
        wins.append((round(t0 + start, 3), round(t1, 3)))
    return wins


def _run_silence_op(op, clips):
    """对 op.targets 里的段跑静音检测（每条命令最多听 6 段、只听 >1s 的段）。"""
    import media_nl
    targets = [int(i) for i in (op.get("targets") or [])]
    min_sil = float(op.get("min_sil") or 0.5)
    wins = {}
    calls = 0
    for i in targets:
        if calls >= 6 or not (0 <= i < len(clips)):
            continue
        c = clips[i]
        if c["out"] - c["in"] < 1.0:
            continue
        src = _media_path(c.get("media"))
        if not src:
            continue
        w = _detect_silences(src, c["in"], c["out"], min_sil=min_sil)
        calls += 1
        if w:
            wins[i] = w
    if op.get("op") == "split_silence":
        n = media_nl.apply_silence(clips, wins)
        if n:
            return True, f"听出 {len(wins)} 段里的停顿，切出了 {n} 刀（每段之间都留了声音）。", clips
        return False, ("这些段里没听到超过阈值的停顿——默认要静 0.5 秒以上，"
                       "可以说「按停顿切开，停顿超过1秒」放宽。"), clips
    reply = media_nl.apply_trim_silence(clips, wins, bool(op.get("head", True)),
                                        bool(op.get("tail", True)))
    return True, reply, clips


def _import_latest(dirs):
    """『导入下载里最新的视频』：扫目录按修改时间取最新的一个。"""
    best = None
    for d in dirs or []:
        d = os.path.expanduser(str(d))
        if not os.path.isdir(d):
            continue
        for f in os.listdir(d):
            fp = os.path.join(d, f)
            if os.path.isfile(fp) and os.path.splitext(f)[1].lower() in VIDEO_EXTS:
                mt = os.path.getmtime(fp)
                if best is None or mt > best[0]:
                    best = (mt, fp, f)
    if not best:
        return [], ["没有找到视频文件"]
    try:
        return [_media_register(best[1], best[2])], []
    except Exception as e:  # noqa: BLE001
        return [], [f"{best[2]}（{e}）"]


def _exec_import(op, r):
    """导入 op（含 latest 变体）。返回是否动了素材池。"""
    if op.get("latest"):
        added, missing = _import_latest(op.get("scan_dirs"))
    else:
        added, missing = _import_paths(op.get("paths"), op.get("scan_dirs"))
    parts = []
    if added:
        parts.append("已导入 " + "、".join(
            f"{m.get('name')}（{_fmt_sec(m.get('dur') or 0)}s）" for m in added))
        r["ok"] = True
        r["media_dirty"] = True
    if missing:
        parts.append("没找到：" + "、".join(missing))
    if parts:
        r["reply"] = "；".join(parts) + "。"
    elif not r["ok"]:
        r["reply"] = "导入失败：路径一个都没落下来。"
    if op.get("append") and added:
        cur = _tl_load().get("clips") or []
        for m in added:
            cur.append({"id": _next_clip_id(cur), "media": m["id"], "in": 0.0,
                        "out": round(float(m.get("dur") or 0), 3)})
        r["clips"] = cur
        r["reply"] += "顺手拼上了时间线。"
    return bool(added)


def _generate_job(jid, slug, req):
    """一句话需求 → brief → 脚本 → 渲染成片。LLM 没配置时按句切分（draft 会自动补齐结构）。"""
    def log(msg):
        with _JOBS_LOCK:
            if jid in _JOBS:
                _JOBS[jid]["log"].append(str(msg))

    lines = [x.strip() for x in re.split(r"[。！？；\n]", req) if x.strip()]
    if len(lines) < 3:
        log("台词不足三句，试着让 AI 扩写……")
        got = _llm_draft_lines(req)
        if got:
            lines = got
            log("AI 已把需求扩成 %d 句台词。" % len(lines))
    if len(lines) < 1:
        return False, "需求太空了——至少给一句话，或三句台词。"
    title = lines[0][:20]
    d = os.path.join(OUT, slug)
    os.makedirs(d, exist_ok=True)
    brief = {"title": title, "lines": lines, "kicker": "硬核科普",
             "theme": "midnight", "voice": {"preset": "yunxi"},
             "short": len(lines) <= 4, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    json.dump(brief, open(os.path.join(d, "brief.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    log("[1/2] 写脚本（五段式结构）……")
    content = os.path.join(EX, f"{slug}.content.json")
    ok, tail = _run_stage(slug, "script", jid=jid)
    if not ok:
        return False, "脚本工序失败：" + tail[-300:]
    log("[2/2] 渲染成片（TTS + 逐帧 + 编码）……")
    ok, tail = _run_stage(slug, "render", jid=jid)
    if not ok:
        return False, "渲染失败：" + tail[-300:]
    mp4 = os.path.join(d, f"{slug}.mp4")
    log(f"成片就绪：/files/{slug}/{slug}.mp4（{os.path.getsize(mp4) // 1024} KB）")
    return True, f"成片就绪 → {slug}"


def _media_nl_apply(text):
    """自然语言指令：规则解析优先；规则没接住再走 LLM 桥（配了才启用）。
    返回值永远带 reply，动了时间线带 clips，动了素材池带 media_dirty。"""
    import media_nl
    metas = [{"id": m["id"], "name": m.get("name"), "dur": m.get("dur") or 0}
             for m in _media_all()]
    tl = _tl_load()
    clips = list(tl.get("clips") or [])
    total = sum(float(c.get("out") or 0) - float(c.get("in") or 0) for c in clips)
    ctx = {"clips": clips, "media": metas, "sel": int(tl.get("sel") or 0),
           "playhead": float(tl.get("playhead") or 0), "total": total}

    r = media_nl.parse(text, ctx)
    via = "rule"

    for op in r.pop("ops", []) or []:
        kind = op.get("op")
        if kind == "import":
            _exec_import(op, r)
        elif kind in ("split_silence", "trim_silence"):
            ok2, reply2, clips2 = _run_silence_op(op, clips)
            r["ok"] = ok2
            r["reply"] = reply2
            if ok2:
                clips = clips2
                r["clips"] = clips

    # 规则没接住 → LLM 桥（LLM 只做一件事：把话翻成上面那套 op 词汇表，
    # 翻完仍走同一套执行器与校验；翻不出/出错就如实回退，绝不猜动作。）
    if not r.get("ok"):
        cfg = _llm_cfg()
        if cfg:
            try:
                desc = media_nl._seg_summary(clips, metas, ctx["sel"], ctx["playhead"])
                ops = media_nl.llm_to_ops(text, desc, cfg)
                if not ops:
                    r["reply"] += "\n（LLM 桥也没听懂这句话，返回了空操作。）"
                else:
                    sil = [o for o in ops if o.get("op") in ("split_silence", "trim_silence")]
                    rest = [o for o in ops if o.get("op") not in ("split_silence", "trim_silence")]
                    parts = []
                    ok_any = False
                    for op in sil:
                        ok2, reply2, clips = _run_silence_op(op, clips)
                        parts.append(reply2)
                        ok_any = ok_any or ok2
                    if rest:
                        r2 = media_nl.apply_ops(rest, clips, metas, ctx["sel"], ctx["playhead"])
                        ok_any = ok_any or r2.get("ok")
                        if r2.get("reply"):
                            parts.append(r2["reply"])
                        if isinstance(r2.get("clips"), list):
                            clips = r2["clips"]
                        for a in r2.get("actions") or []:
                            r.setdefault("actions", []).append(a)
                    r = {"ok": ok_any, "reply": "\n".join(parts),
                         "clips": clips if ok_any else None,
                         "actions": r.get("actions") or [], "via": "llm"}
                    if ok_any:
                        r["reply"] += "\n（这句由 LLM 桥翻译成标准操作后执行。）"
            except Exception as e:  # noqa: BLE001
                r["reply"] = (r["reply"] + "\n" if r["reply"] else "") + \
                    f"（LLM 桥不可用：{e}；当前仍是纯规则模式。）"

    if isinstance(r.get("clips"), list):
        _tl_save(r["clips"])
    return r


def _next_clip_id(clips):
    ids = {c.get("id") for c in clips}
    k = 1
    while f"c{k}" in ids:
        k += 1
    return f"c{k}"


def _parse_multipart(headers, body):
    """multipart/form-data → [(filename, bytes)]。cgi 在 3.13 被移除，用 email 模块顶上。"""
    import email.parser
    import email.policy
    ctype = headers.get("Content-Type", "")
    if "boundary=" not in ctype:
        return []
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(
        b"Content-Type: " + ctype.encode("utf-8", "replace") +
        b"\r\nMIME-Version: 1.0\r\n\r\n" + body)
    out = []
    for part in (msg.iter_parts() if hasattr(msg, "iter_parts") else []):
        fn = part.get_filename()
        if fn:
            out.append((fn, part.get_payload(decode=True) or b""))
    return out


def _serve_with_range(handler, path, ctype, download=None):
    """带 Range 的文件服务：<video> 拖进度条必需。
    download 给文件名时附 Content-Disposition: attachment（中文走 RFC 5987），
    浏览器就会落盘而不是内联播放——素材库「下载」走这条路。"""
    size = os.path.getsize(path)
    start, end, code = 0, size - 1, 200
    m = re.match(r"bytes=(\d*)-(\d*)", (handler.headers.get("Range") or "").strip())
    if m and (m.group(1) or m.group(2)):
        if m.group(1):
            start = int(m.group(1))
            end = int(m.group(2)) if m.group(2) else size - 1
        else:
            start = max(0, size - int(m.group(2)))
        end = min(end, size - 1)
        if start > end or start >= size:
            handler.send_response(416)
            handler.send_header("Content-Range", f"bytes */{size}")
            handler.end_headers()
            return
        code = 206
    n = end - start + 1
    handler.send_response(code)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(n))
    handler.send_header("Accept-Ranges", "bytes")
    if code == 206:
        handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    if download:
        # HTTP 头只能 latin-1：filename= 兜底名必须纯 ASCII（非 ASCII 丢成 _，
        # 真名走 filename*（RFC 5987），Chrome/Safari/Firefox 都认它。
        # 之前直接放中文文件名 → UnicodeEncodeError → 整个响应崩掉。
        safe = re.sub(r'[\\/:*?"<>|\r\n]', "_", str(download))
        safe = safe.encode("ascii", "ignore").decode() or "download"
        quoted = urllib.parse.quote(str(download))
        handler.send_header(
            "Content-Disposition",
            f'attachment; filename="{safe}"; filename*=UTF-8\'\'{quoted}')
    handler.end_headers()
    with open(path, "rb") as f:
        f.seek(start)
        left = n
        while left > 0:
            chunk = f.read(min(1 << 20, left))
            if not chunk:
                break
            try:
                handler.wfile.write(chunk)
            except (ConnectionAbortedError, BrokenPipeError):
                return
            left -= len(chunk)


class Handler(BaseHTTPRequestHandler):
    server_version = "shortvideo-preview/1.0"

    def log_message(self, fmt, *args):     # 静音访问日志
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path):
        if not os.path.isfile(path):
            return self._send(404, {"error": "not found"})
        ext = os.path.splitext(path)[1].lower()
        ctype = {".png": "image/png", ".mp4": "video/mp4", ".jpg": "image/jpeg",
                 ".webp": "image/webp", ".json": "application/json",
                 ".html": "text/html; charset=utf-8"}.get(ext, "application/octet-stream")
        size = os.path.getsize(path)
        start, end, code = 0, size - 1, 200
        rng = self.headers.get("Range") if ext in (".mp4", ".webm") else None
        m = re.match(r"bytes=(\d*)-(\d*)", (rng or "").strip())
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:                       # bytes=-N 后缀式
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            code = 206
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if getattr(self, "_head", False):
            return
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(1 << 20, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (ConnectionAbortedError, BrokenPipeError):
                    return
                left -= len(chunk)

    def do_HEAD(self):  # noqa: N802
        self._head = True
        try:
            self.do_GET()
        finally:
            self._head = False

    def do_GET(self):  # noqa: N802
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path
        if path in ("/", "/index.html"):
            # 分工路由：挂载头来自插件反代——/shortvideo（剪辑工作台）的根
            # 落到项目选择页；/videowork（视频工作台）的根和裸 8099 直连
            # （无挂载头）都进极简工作室。
            if self.headers.get("x-sv-prefix") == "/shortvideo":
                self.send_response(302)
                self.send_header("Location", "/app/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            # 入口即极简工作台（2026-11-30 改版）：agent 生产、人看片验收——
            # 一句话生成 + 素材墙 + 详情验收。完整工作台（向导/时间线/文件夹）
            # 退到手输 /app/media.html，代码与 API 原样保留给 agent。
            return self._file(os.path.join(os.path.dirname(os.path.abspath(__file__)), "app", "studio.html"))
        if path in ("/app/media", "/app/media/"):
            # README/文档里写的是 /app/media/，实际页面在 /app/media.html——
            # 旧链接打过来直接 404 会让人以为功能没了，统一 302 收编。
            self.send_response(302)
            self.send_header("Location", "/app/media.html")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/api/wizard/draft":
            try:
                d = _wizard_load(q.get("id", [""])[0])
                return self._send(200, {"draft": _wizard_view(d)})
            except FileNotFoundError as e:
                return self._send(404, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                return self._send(400, {"error": f"{type(e).__name__}: {e}"})
        if path == "/api/material/frame":
            try:
                fp = _material_frame(q.get("h", [""])[0],
                                     float(q.get("t", ["0.4"])[0]),
                                     int(q.get("w", ["960"])[0]),
                                     int(q.get("h2", ["540"])[0]))
            except Exception as e:  # noqa: BLE001
                return self._send(400, {"error": f"{type(e).__name__}: {e}"})
            data = open(fp, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/cover":
            slug = q.get("slug", [""])[0]
            try:
                w = max(120, min(int(q.get("w", ["260"])[0] or 260), 480))
            except ValueError:
                w = 260
            cover = os.path.join(OUT, slug, "cover_short.png")
            if not os.path.exists(cover):
                return self._send(404, {"error": "no cover"})
            cache = os.path.join(OUT, slug, f".cover_{w}.jpg")
            if not (os.path.exists(cache) and os.path.getsize(cache) > 0):
                from PIL import Image as _Img
                with _Img.open(cover) as im:
                    im.convert("RGB").resize((w, int(im.height * w / im.width)),
                                             _Img.LANCZOS).save(cache, quality=86)
            data = open(cache, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/voice-sample":
            vk = q.get("voice", ["yunxi"])[0]
            try:
                fp = _voice_sample(vk)
            except Exception as e:  # noqa: BLE001
                return self._send(503, {"error": f"试听合成失败（{type(e).__name__}）：{e}"})
            data = open(fp, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "max-age=86400")
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/deliver":
            return self._send(200, _deliver_info(q.get("slug", [""])[0]))
        if path == "/api/stage-status":
            slug = q.get("slug", [""])[0]
            return self._send(200, _qa_items(slug) or {"slug": slug, "items": [], "ok": None})
        if path == "/api/project":
            slug = q.get("slug", [""])[0]
            data = _project_json(slug)
            if data:
                data["rev"] = _rev(slug)
            return self._send(200, data) if data else self._send(404, {"error": "unknown"})
        if path == "/api/frame":
            slug = q.get("slug", [""])[0]
            try:
                t = float(q.get("t", ["0"])[0])
            except ValueError:
                t = 0.0
            try:
                data = PV.frame_png(slug, t)
            except Exception as e:  # noqa: BLE001
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/fx/templates":
            from shortvideo import htmlfx
            return self._send(200, {"templates": htmlfx.list_templates(),
                                    "chrome": htmlfx.chrome_available(),
                                    "llm": bool(_llm_cfg())})
        if path == "/api/fx/preview":
            slug = q.get("slug", [""])[0]
            shot = q.get("shot", [""])[0]
            try:
                t = float(q.get("t", ["0.5"])[0])
            except ValueError:
                t = 0.5
            try:
                data = _fx_preview_png(slug, shot, t)
            except Exception as e:  # noqa: BLE001
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/brief":
            slug = q.get("slug", [""])[0]
            d = os.path.join(OUT, slug, "brief.json")
            if os.path.exists(d):
                return self._send(200, json.load(open(d, encoding="utf-8")))
            return self._send(200, _brief_from_content(slug))
        if path == "/api/fxprogress":
            # 看板用：fx 截帧进度（sv run 渲染时 build/fx/<shot>/ 的帧数会持续增长）。
            # age = 最新一帧距现在的秒数：<30s 视为"正在截"，看板据此标绿。
            slug = q.get("slug", [""])[0]
            if not slug or "/" in slug or ".." in slug:
                return self._send(400, {"error": "bad slug"})
            root = os.path.join(OUT, slug, "build", "fx")
            shots = {}
            if os.path.isdir(root):
                now = time.time()
                for entry in sorted(os.listdir(root)):
                    shot_dir = os.path.join(root, entry)
                    if not os.path.isdir(shot_dir):
                        continue
                    frames = [f for f in os.listdir(shot_dir) if f.startswith("f_")]
                    if not frames:
                        continue
                    try:
                        age = round(now - os.path.getmtime(os.path.join(shot_dir, sorted(frames)[-1])), 1)
                    except OSError:
                        age = None
                    shots[entry] = {"frames": len(frames), "age": age}
            return self._send(200, {"slug": slug, "shots": shots})
        if path == "/api/agentlog":
            # 看板用：tail 某条工程的 agent.log（sv run 写）。GET 只读。
            slug = q.get("slug", [""])[0]
            if not slug or "/" in slug or ".." in slug:
                return self._send(400, {"error": "bad slug"})
            logp = os.path.join(OUT, slug, "agent.log")
            if not os.path.exists(logp):
                return self._send(200, {"slug": slug, "lines": [], "exists": False})
            try:
                want = max(10, min(int(q.get("lines", ["200"])[0]), 1000))
            except ValueError:
                want = 200
            with open(logp, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-want:]
            return self._send(200, {"slug": slug, "exists": True,
                                    "lines": [l.rstrip("\n") for l in lines]})
        if path == "/api/report":
            # 看板用：取 sv report 写的 report.md 原文（看板自行渲染）。
            slug = q.get("slug", [""])[0]
            if not slug or "/" in slug or ".." in slug:
                return self._send(400, {"error": "bad slug"})
            rp = os.path.join(OUT, slug, "report.md")
            if not os.path.exists(rp):
                return self._send(200, {"slug": slug, "exists": False, "markdown": ""})
            return self._send(200, {"slug": slug, "exists": True,
                                    "markdown": open(rp, encoding="utf-8", errors="replace").read()})
        if path == "/api/projects":
            rows = []
            for slug in _slug_list():
                st, detail = _stage_status(slug)
                meta = _project_meta(slug)
                rows.append({"slug": slug, "title": _title_of(slug), "stages": st,
                             "detail": detail, "done": sum(1 for v in st.values() if v),
                             **meta})
            # 工作台是待办清单：没走完的排前面，走完的沉底
            rows.sort(key=lambda r: (r["done"] == len(STAGES), r["done"], r["slug"]))
            return self._send(200, {"stages": [{"id": a, "name": b, "desc": c} for a, b, c in STAGES],
                                    "projects": rows})
        if path == "/api/job":
            j = _job(q.get("id", [""])[0])
            return self._send(200, j or {"status": "unknown"})
        # ---- 视频工作台（上传视频）----
        if path in ("/media", "/media/"):
            path = "/app/media.html"
        if path == "/api/renders":
            rows = []
            for f in os.listdir(OUT):
                mp4 = os.path.join(OUT, f, f"{f}.mp4")
                if os.path.isfile(mp4):
                    try:
                        rows.append({"slug": f, "title": _title_of(f),
                                     "url": f"/files/{f}/{f}.mp4",
                                     "size": os.path.getsize(mp4),
                                     "mtime": int(os.path.getmtime(mp4))})
                    except OSError:
                        pass
            rows.sort(key=lambda r: -r["mtime"])
            return self._send(200, {"items": rows[:30]})
        if path == "/api/latest":
            best, bt = None, 0
            for f in os.listdir(EX):
                if f.endswith(".content.json"):
                    mt = os.path.getmtime(os.path.join(EX, f))
                    if mt > bt:
                        best, bt = f[:-len(".content.json")], mt
            return self._send(200, {"slug": best})
        if path == "/api/media/list":
            tl = _tl_load()
            cfg = _llm_cfg()
            return self._send(200, {"media": _media_all(), "timeline": tl,
                                    "exports": _media_exports(),
                                    "folders": _folders_all(),
                                    "project": _proj_name(tl),
                                    "projects": _proj_list(),
                                    "llm": bool(cfg),
                                    "llm_model": (cfg or {}).get("model") or ""})
        if path == "/api/media/file":
            mid = q.get("id", [""])[0]
            fp = _media_path(mid)
            if not fp:
                return self._send(404, {"error": "unknown media"})
            dl = (q.get("dl", [""])[0] or "").lower() in ("1", "true", "yes")
            name = ""
            if dl:  # 下载用素材名（用户重命名过的），不是 mN.ext
                name = (_media_get(mid) or {}).get("name") or os.path.basename(fp)
            return _serve_with_range(self, fp, "video/mp4", download=name or None)
        if path == "/api/media/export-file":
            name = os.path.basename(q.get("name", [""])[0])
            fp = os.path.join(MEDIA_EXPORTS, name)
            if not name.endswith(".mp4") or not os.path.isfile(fp):
                return self._send(404, {"error": "unknown export"})
            return _serve_with_range(self, fp, "video/mp4")
        if path == "/api/media/thumb":
            fp = _media_thumb(q.get("id", [""])[0],
                              float(q.get("t", ["0"])[0] or 0),
                              int(q.get("w", ["160"])[0] or 160))
            if not fp:
                return self._send(404, {"error": "no thumb"})
            data = open(fp, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/batch":
            path = "/app/batch.html"
        if path in ("/app", "/app/"):
            # #hash 不发给服务端 → 客户端路由页（「剪辑工作台」落地页）：
            # 有 hash = 直接进该项目剪辑台；无 hash = 项目封面墙。
            # 深色版式与剪辑台同一套 token（接片场感）；封面走 /api/cover 缩略。
            # 跳转目标必须写裸字面量 "/app/…"：代理会重写文本响应里引号紧跟的
            # "/app/" 字面量；必须显式 text/html（_send 默认 json，会整页转义）。
            return self._send(200, """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>剪辑工作站 · 项目</title>
<style>
  :root{--bg:#0B0F18;--panel:#121826;--line:rgba(148,166,200,.16);
        --ink:#E8EEF9;--dim:#93A0B8;--accent:#3DE8FF;--amber:#FFC22E}
  *{box-sizing:border-box}
  body{margin:0;color:var(--ink);
       background:radial-gradient(120vw 60vh at 85% -10%, rgba(61,232,255,.07), transparent 60%),var(--bg);
       font-family:-apple-system,"PingFang SC","Noto Sans SC","Helvetica Neue",sans-serif}
  .wrap{max-width:1180px;margin:0 auto;padding:44px 28px 90px}
  header{display:flex;align-items:flex-end;justify-content:space-between;gap:16px;margin-bottom:26px;flex-wrap:wrap}
  .chip{display:inline-block;font-size:11px;font-weight:800;letter-spacing:.12em;color:var(--accent);
        border:1px solid rgba(61,232,255,.4);padding:5px 10px;border-radius:999px}
  h1{font-size:24px;font-weight:800;margin:10px 0 6px;letter-spacing:-.01em}
  .sub{font-size:13px;color:var(--dim);line-height:1.7}
  .toMedia{font-size:12.5px;color:var(--dim);text-decoration:none;border:1px solid var(--line);
           padding:9px 14px;border-radius:8px;white-space:nowrap}
  .toMedia:hover{color:var(--ink);border-color:rgba(61,232,255,.5)}
  .grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:18px}
  .card{display:block;text-decoration:none;color:inherit;background:var(--panel);
        border:1px solid var(--line);border-radius:12px;overflow:hidden;
        transition:transform .12s ease,border-color .12s ease}
  .card:hover{transform:translateY(-2px);border-color:rgba(61,232,255,.55)}
  .cov{aspect-ratio:3/4;background:#0e1420;position:relative}
  .cov .ph{position:absolute;inset:0;display:grid;place-content:center;gap:4px;
           color:#3A4557;font-size:11px;text-align:center}
  .cov img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;display:block}
  .pc{padding:10px 12px 12px}
  .t{font-size:13.5px;font-weight:700;line-height:1.45;height:2.9em;
     display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
  .m{margin-top:6px;font:11px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--dim)}
  .tag{display:inline-block;margin-left:8px;font-size:10px;font-weight:800;letter-spacing:.08em;
       color:var(--amber);border:1px solid rgba(255,194,46,.45);border-radius:5px;padding:2px 7px;
       vertical-align:2px}
  .empty{color:var(--dim);font-size:13px;padding:44px 0;line-height:2}
  .empty a{color:var(--accent)}
  @media (prefers-reduced-motion: reduce){.card{transition:none}}
</style></head><body>
<div class="wrap">
  <header>
    <div>
      <span class="chip">后期 · 剪映式成片</span>
      <h1>剪辑工作站</h1>
      <div class="sub">选一个项目进入帧级剪辑 —— 多轨时间线 · fx 动效 · 配音 · 字幕 · 转场 · 2K/4K 导出</div>
    </div>
    <a class="toMedia" href="/app/media.html">前期素材 → 视频工作站</a>
  </header>
  <div id="list" class="grid"></div>
  <div id="hint" class="empty" hidden>还没有项目。<a href="/app/media.html">去视频工作站上传素材</a>，或回对话里说一句选题，直接生成一条。</div>
</div>
<script>
// 带 #slug 的深链直接进剪辑台。关键：从封面墙点项目是**同文档 hash 变化**
// （/app/ → /app/#slug，页面不重载），只在加载时查一次 hash 会永远漏掉。
function routeHash() {
  const h = (location.hash || "").replace("#", "").trim();
  if (!h) return false;
  location.replace("/app/editor.html#" + encodeURIComponent(h));
  return true;
}
if (!routeHash()) window.addEventListener("hashchange", routeHash);
fetch("/api/projects").then(r => r.json()).then(d => {
  const rows = d.projects || [];
  const list = document.getElementById("list");
  if (!rows.length) { document.getElementById("hint").hidden = false; return; }
  list.innerHTML = rows.map(p => {
    const noRender = !(p.stages && p.stages.render);
    const tag = noRender ? '<span class="tag">未导出</span>' : "";
    return `<a class="card" href="/app/#${encodeURIComponent(p.slug)}">` +
      `<div class="cov"><span class="ph">封面未生成</span>` +
      `<img loading="lazy" src="/api/cover?slug=${encodeURIComponent(p.slug)}&w=260" alt=""` +
      ` onerror="this.remove()"></div>` +
      `<div class="pc"><div class="t">${p.title}${tag}</div>` +
      `<div class="m">${p.duration ? p.duration.toFixed ? p.duration.toFixed(1) + "s" : p.duration + "s" : "—"} · ${p.slug}</div></div></a>`;
  }).join("");
}).catch(() => { document.getElementById("list").innerHTML =
  '<div class="empty">服务没响应，刷新重试。</div>'; });
</script></body></html>""", "text/html; charset=utf-8")
        if path.startswith("/app/") or path == "/batch.html":
            fp = os.path.join(os.path.dirname(os.path.abspath(__file__)), path.lstrip("/"))
            if os.path.isfile(fp):
                ext = os.path.splitext(fp)[1]
                ctype = {".html": "text/html; charset=utf-8",
                         ".css": "text/css; charset=utf-8",
                         ".js": "application/javascript; charset=utf-8",
                         ".svg": "image/svg+xml"}.get(ext, "application/octet-stream")
                data = open(fp, "rb").read()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return
        if path.startswith("/files/"):
            rel = path[len("/files/"):]
            target = os.path.normpath(os.path.join(OUT, rel))
            if not target.startswith(OUT + os.sep):
                return self._send(403, {"error": "forbidden"})
            return self._file(target)
        # ---- AI 文生视频（RunComfy）----
        tv = t2v.handle_get(path, q)
        if tv is not None:
            return self._send(tv[0], tv[1])
        return self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        # 只读看板模式（SV_VIEWER=1）：界面只许看，不许改——制作全部走
        # DSH agent（文件+CLI）。物理闸比"界面隐藏按钮"可靠，多 agent 并发
        # 也不会和人的手滑打架。GET 不受限。
        if os.environ.get("SV_VIEWER") == "1":
            return self._send(403, {"error": "看板只读模式（SV_VIEWER=1）：制作请走 DSH agent / sv 命令"})
        u = urllib.parse.urlparse(self.path)
        # 跨站写防护：浏览器发的表单/fetch 会带 Sec-Fetch-Site: cross-site，
        # 恶意网页能借用户的本机端口发无预检 POST。curl/CLI 不带这个头，
        # DSH 反代与隧道里是 same-origin，都不受影响。
        sfs = (self.headers.get("Sec-Fetch-Site") or "").lower()
        if sfs == "cross-site":
            return self._send(403, {"error": "拒绝跨站请求"})
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n or 0)
        ctype = (self.headers.get("Content-Type") or "")
        if ctype.startswith("multipart/"):
            body = {"__files__": _parse_multipart(self.headers, raw)}
        else:
            try:
                body = json.loads(raw or b"{}")
            except Exception:  # noqa: BLE001
                body = {}
        # ---- 视频工作台（上传视频）----
        if u.path == "/api/media/upload":
            files = body.get("__files__") or []
            if not files:
                return self._send(400, {"error": "没有收到文件（要用 multipart/form-data，字段名 files）"})
            added, failed = [], []
            for fn, data in files:
                if not data:
                    failed.append(f"{fn}（空文件）")
                    continue
                tmp = os.path.join(MEDIA_FILES, ".upload-tmp")
                with open(tmp, "wb") as f:
                    f.write(data)
                try:
                    added.append(_media_register(tmp, fn))
                except Exception as e:  # noqa: BLE001
                    failed.append(f"{fn}（{e}）")
                finally:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
            return self._send(200, {"added": added, "failed": failed})
        if u.path == "/api/media/import":
            added, missing = _import_paths(body.get("paths"), body.get("scan_dirs"))
            return self._send(200, {"added": added, "missing": missing})
        if u.path == "/api/media/project":
            clips = body.get("clips")
            if not isinstance(clips, list):
                return self._send(400, {"error": "clips 要是数组"})
            clean = []
            for c in clips:
                if not _media_path(str(c.get("media") or "")):
                    continue
                cin, cout = float(c.get("in") or 0), float(c.get("out") or 0)
                if cout - cin < 0.1:
                    continue
                clean.append({"id": str(c.get("id") or _next_clip_id(clean)),
                              "media": str(c.get("media")),
                              "in": round(cin, 3), "out": round(cout, 3)})
            tl = _tl_save(clean, body.get("name"))
            if body.get("playhead") is not None or body.get("sel") is not None:
                with _TL_LOCK:
                    cur = _tl_load()
                    cur["playhead"] = float(body.get("playhead") or 0)
                    cur["sel"] = int(body.get("sel") or 0)
                    json.dump(cur, open(MEDIA_TL, "w", encoding="utf-8"),
                              ensure_ascii=False, indent=1)
            return self._send(200, {"ok": True, "timeline": _tl_load()})
        if u.path == "/api/media/delete":
            mid = str(body.get("id") or "")
            fp = _media_path(mid)
            if not fp:
                return self._send(404, {"error": "unknown media"})
            os.unlink(fp)
            meta = os.path.join(MEDIA_FILES, mid + ".json")
            if os.path.exists(meta):
                os.unlink(meta)
            for f in os.listdir(MEDIA_THUMBS):
                if f.startswith(mid + "_"):
                    try:
                        os.unlink(os.path.join(MEDIA_THUMBS, f))
                    except OSError:
                        pass
            tl = _tl_load()
            kept = [c for c in (tl.get("clips") or []) if c.get("media") != mid]
            _tl_save(kept)
            return self._send(200, {"ok": True, "timeline": _tl_load(),
                                    "media": _media_all()})
        if u.path == "/api/media/rename":
            # 只改元数据里的名字，不动 id 和文件本体——时间线按 id 引用，重命名不会断链。
            mid = str(body.get("id") or "")
            meta, fp = _media_get(mid), _media_path(mid)
            if not meta or not fp:
                return self._send(404, {"error": "unknown media"})
            # 注意不能用 _safe_name 清洗——它对空串兜底成 "video.mp4"，空名就漏过去了
            raw = re.sub(r'[\\/:*?"<>|\r\n]', "_", str(body.get("name") or "")).strip().strip(".")
            if not raw:
                return self._send(400, {"error": "名字不能为空"})
            stem, ext = os.path.splitext(raw)
            if ext.lower() not in VIDEO_EXTS:
                stem = raw  # 输入没带合法视频扩展名 → 原样当名字，保留原扩展名
                ext = meta.get("ext") or ".mp4"
            meta["name"] = (stem.strip() or "素材") + ext.lower()
            json.dump(meta, open(os.path.join(MEDIA_FILES, mid + ".json"), "w",
                                 encoding="utf-8"), ensure_ascii=False, indent=1)
            return self._send(200, {"ok": True, "media": _media_all()})
        if u.path == "/api/media/reveal":
            mid = str(body.get("id") or "")
            fp = _media_path(mid)
            if not fp:
                return self._send(404, {"error": "unknown media"})
            try:
                if sys.platform == "darwin":
                    subprocess.Popen(["open", "-R", fp])
                elif os.name == "nt":
                    subprocess.Popen(["explorer", "/select,", os.path.normpath(fp)])
                else:
                    subprocess.Popen(["xdg-open", os.path.dirname(fp)])
            except Exception as e:  # noqa: BLE001
                return self._send(500, {"error": f"打不开文件管理器：{e}"})
            return self._send(200, {"ok": True})
        if u.path == "/api/media/folder/create":
            # 传 "旅行/2024/五一" 就自动补齐缺失的上级——嵌套路径一次建到位。
            # 路径已存在不算错误（「新建并移入」流程要的就是幂等），但带 existed
            # 标记回去，前端好区分「新建成功」和「你输的名字本来就存在」。
            p = _safe_folder_path(body.get("path"))
            if not p:
                return self._send(400, {"error": "文件夹名不能为空"})
            paths = _folders_all()
            existed = p in paths
            acc = []
            for seg in p.split("/"):
                acc.append(seg)
                cur = "/".join(acc)
                if cur not in paths:
                    paths.append(cur)
            _folders_save(paths)
            return self._send(200, {"ok": True, "folders": paths,
                                    "created": p, "existed": existed})
        if u.path == "/api/media/folder/rename":
            p = _safe_folder_path(body.get("path"))
            # 只改末级名字：new_name 里不允许再带 "/"（整棵子树跟着前缀走）
            raw = re.sub(r'[\\/:*?"<>|\r\n]', "_", str(body.get("name") or "")).strip().strip(".")
            if not p:
                return self._send(400, {"error": "文件夹名不能为空"})
            if not raw or "/" in raw:
                return self._send(400, {"error": "新名字不能为空，且不能包含 /"})
            paths = _folders_all()
            if p not in paths:
                return self._send(404, {"error": f"没有这个文件夹：{p}"})
            parent = p.rsplit("/", 1)[0] if "/" in p else ""
            new = f"{parent}/{raw}" if parent else raw
            if new != p and new in paths:
                return self._send(400, {"error": f"已存在同名文件夹：{new}"})
            old_prefix = p + "/"
            new_paths = []
            for x in paths:
                if x == p:
                    new_paths.append(new)
                elif x.startswith(old_prefix):  # 子文件夹整棵重定向
                    new_paths.append(new + x[len(p):])
                else:
                    new_paths.append(x)
            _folders_save(new_paths)
            for m in _media_all():
                f = m.get("folder") or ""
                if f == p or f.startswith(old_prefix):
                    _media_set_folder(m["id"], new + f[len(p):])
            return self._send(200, {"ok": True, "folders": new_paths, "media": _media_all()})
        if u.path == "/api/media/folder/delete":
            p = _safe_folder_path(body.get("path"))
            paths = _folders_all()
            if p not in paths:
                return self._send(404, {"error": f"没有这个文件夹：{p}"})
            keep = [x for x in paths if x != p and not x.startswith(p + "/")]
            _folders_save(keep)
            prefix = p + "/"
            for m in _media_all():
                f = m.get("folder") or ""
                if f == p or f.startswith(prefix):
                    _media_set_folder(m["id"], "")  # 素材本身不删，移回未分类
            return self._send(200, {"ok": True, "folders": keep, "media": _media_all()})
        if u.path == "/api/media/move":
            ids = body.get("ids")
            if not isinstance(ids, list) or not ids:
                return self._send(400, {"error": "ids 要是非空数组"})
            p = _safe_folder_path(body.get("folder"))  # "" 合法 = 移回未分类
            paths = _folders_all()
            if p and p not in paths:
                return self._send(404, {"error": f"没有这个文件夹：{p}"})
            moved = 0
            for mid in ids:
                if _media_path(str(mid)):
                    _media_set_folder(str(mid), p)
                    moved += 1
            return self._send(200, {"ok": True, "moved": moved, "media": _media_all()})
        if u.path == "/api/media/export":
            clips = body.get("clips")
            if not isinstance(clips, list) or not clips:
                clips = (_tl_load().get("clips") or [])
            if not clips:
                return self._send(400, {"error": "时间线是空的，没有可导出的内容"})
            return self._send(200, {"job": _start_job("media_export", "media", {
                "clips": clips, "name": body.get("name"), "preset": body.get("preset") or "xhs"})})
        if u.path == "/api/media/project/save-as":
            name = _safe_name(str(body.get("name") or "")).rstrip(".")
            if not name:
                return self._send(400, {"error": "工程名不能为空"})
            tl = _tl_load()
            data = _tl_save(tl.get("clips") or [], name)
            return self._send(200, {"ok": True, "timeline": data,
                                    "project": name, "projects": _proj_list()})
        if u.path == "/api/media/project/open":
            data = _tl_switch(body.get("name"))
            if data is None:
                return self._send(404, {"error": f"没有这个工程：{body.get('name')}"})
            return self._send(200, {"ok": True, "timeline": data,
                                    "project": data.get("name"),
                                    "projects": _proj_list(),
                                    "media": _media_all()})
        if u.path == "/api/media/project/delete":
            name = _safe_name(str(body.get("name") or "")).rstrip(".")
            if name == _proj_name():
                return self._send(400, {"error": "不能删除当前工程——先切到别的工程再删"})
            fp = _proj_path(name)
            if os.path.isfile(fp):
                os.unlink(fp)
            return self._send(200, {"ok": True, "projects": _proj_list()})
        if u.path == "/api/media/undo":
            data = _tl_undo()
            if data is None:
                return self._send(200, {"ok": False,
                                        "reply": "没有更早的历史了（服务端只留最近 40 步，且重做仍在前端）。",
                                        "timeline": _tl_load()})
            return self._send(200, {"ok": True, "reply": "已回到上一步（服务端历史）。",
                                    "timeline": data, "project": data.get("name")})
        if u.path == "/api/generate":
            req = str(body.get("req") or "").strip()
            if not req:
                return self._send(400, {"error": "先写需求：想生成什么视频？"})
            title = re.sub(r"[。！？；]", "", req.split("。")[0] or req)[:20] or req[:20]
            slug = _next_slug(title)
            return self._send(200, {"job": _start_job("generate", slug, {"req": req}),
                                    "slug": slug, "title": title})
        if u.path == "/api/project/nl":
            slug = str(body.get("slug") or "").strip()
            text = str(body.get("text") or "").strip()
            if not slug or not text:
                return self._send(400, {"error": "slug/text 都要有"})
            cfg = _load(slug)
            if cfg is None:
                return self._send(404, {"error": f"没有这个项目：{slug}"})
            import project_nl
            sel = int(body.get("sel") or 0)
            ph = float(body.get("playhead") or 0)
            r = project_nl.apply(text, cfg, sel=sel, playhead=ph)
            if r.get("changed"):
                content = os.path.join(EX, f"{slug}.content.json")
                with open(content, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, ensure_ascii=False, indent=1)
            return self._send(200, {"ok": r.get("ok", False), "reply": r.get("reply", ""),
                                    "actions": r.get("actions") or [], "changed": r.get("changed", False),
                                    "sel": r.get("sel")})
        if u.path == "/api/media/nl":
            text = str(body.get("text") or "").strip()
            if not text:
                return self._send(400, {"error": "说点什么吧"})
            r = _media_nl_apply(text)
            if r.get("media_dirty") or isinstance(r.get("clips"), list):
                r["media"] = _media_all()
                r["timeline"] = _tl_load()
            return self._send(200, r)
        if u.path == "/api/material/make":
            try:
                return self._send(200, _material_make(body))
            except SystemExit as e:
                return self._send(400, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                code = 502 if isinstance(e, RuntimeError) and "LLM" in str(e) else 400
                return self._send(code, {"error": f"{type(e).__name__}: {e}"})
        if u.path == "/api/material/render":
            try:
                return self._send(200, _material_render(body))
            except SystemExit as e:
                return self._send(400, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})
        # ---- 素材向导：目标 → 剧本 → 逐镜画面 → 后台渲染（草稿落盘可续作）----
        if u.path == "/api/wizard/start":
            try:
                return self._send(200, {"draft": _wizard_view(_wizard_start(body))})
            except RuntimeError as e:
                return self._send(502 if "LLM" in str(e) else 400, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                return self._send(400, {"error": f"{type(e).__name__}: {e}"})
        if u.path == "/api/wizard/script":
            try:
                return self._send(200,
                                  {"draft": _wizard_view(_wizard_script(str(body.get("id") or "")))})
            except RuntimeError as e:
                return self._send(502, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                return self._send(400, {"error": f"{type(e).__name__}: {e}"})
        if u.path == "/api/wizard/shot":
            try:
                return self._send(200,
                                  {"draft": _wizard_view(_wizard_shot(str(body.get("id") or ""), body))})
            except RuntimeError as e:
                return self._send(502, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                return self._send(400, {"error": f"{type(e).__name__}: {e}"})
        if u.path == "/api/wizard/style":
            # 输入风格解析：文字关键词 / 图片色板 / 链接 og:image+正文 / 手选主题
            # → 主题+色板+风格指令。纯程序化（零 LLM / 零 GPU），结果可被前端主题下拉覆盖。
            try:
                import media_style
                kind = str(body.get("kind") or "text")
                if kind == "image":
                    st = media_style.style_from_image_bytes(
                        media_style.decode_image_b64(body.get("data")))
                elif kind == "url":
                    st = media_style.style_from_url(str(body.get("url") or ""),
                                                    fetcher=_fetch_page_text)
                elif kind == "theme":
                    st = media_style.style_from_theme(str(body.get("theme") or ""))
                else:
                    st = media_style.style_from_text(str(body.get("text") or ""))
                return self._send(200, {"style": st, "themes": _themes()})
            except ValueError as e:
                return self._send(400, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                return self._send(400, {"error": f"{type(e).__name__}: {e}"})
        if u.path == "/api/wizard/render":
            try:
                return self._send(200, _wizard_render(str(body.get("id") or ""), body))
            except Exception as e:  # noqa: BLE001
                return self._send(400, {"error": f"{type(e).__name__}: {e}"})
        if u.path == "/api/wizard/auto":
            # 免费出片一条龙：一句话 → LLM 分镜 → 本地逐帧渲染 → 进素材池。
            # 任务化（wizard_auto），前端轮询 /api/job?id=。
            goal = str(body.get("goal") or "").strip()
            if not goal:
                return self._send(400, {"error": "goal 不能为空：一句话说清这条片子讲什么"})
            return self._send(200, {"job": _start_job("wizard_auto", "wizard", {
                "goal": goal[:300],
                "orientation": body.get("orientation") or "portrait",
                "name": str(body.get("name") or "").strip()[:40],
            })})
        if u.path == "/api/fx/build":
            slug = str(body.get("slug") or "").strip()
            shot = str(body.get("shot") or "").strip()
            if not slug or not shot:
                return self._send(400, {"error": "slug/shot required"})
            try:
                r = _fx_build(slug, shot, body.get("template"),
                              body.get("params") or {})
            except SystemExit as e:
                return self._send(400, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})
            return self._send(200, r)
        if u.path == "/api/fx/ai":
            slug = str(body.get("slug") or "").strip()
            shot = str(body.get("shot") or "").strip()
            brief = str(body.get("brief") or "").strip()
            if not slug or not shot or not brief:
                return self._send(400, {"error": "slug/shot/brief required"})
            try:
                r = _fx_ai(slug, shot, brief, dur=body.get("dur"))
            except Exception as e:  # noqa: BLE001
                return self._send(502, {"error": f"{type(e).__name__}: {e}"})
            return self._send(200, r)
        if u.path == "/api/new":
            title = str(body.get("title") or "").strip()
            lines = [str(x).strip() for x in (body.get("lines") or []) if str(x).strip()]
            if not title or not lines:
                return self._send(400, {"error": "title 和 lines 都要有"})
            slug = _next_slug(title, body.get("slug"))
            req = {"title": title, "lines": lines, "kicker": body.get("kicker"),
                   "theme": body.get("theme"), "voice": body.get("voice"),
                   "short": bool(body.get("short")),
                   "orientation": body.get("orientation")}
            return self._send(200, {"job": _start_job("new", slug, {"req": req}), "slug": slug})
        if u.path == "/api/theme":
            slug, theme = body.get("slug"), body.get("theme")
            if not slug:
                return self._send(400, {"error": "slug required"})
            return self._send(200, {"job": _start_job("theme", slug, {"theme": theme})})
        if u.path == "/api/project":
            # 同一个路径两种语义：带 slug 且项目存在 = 保存改动，否则 = 新建项目。
            # （之前是两个 if 并列，保存那段永远先命中，新建直接 400 slug required。）
            slug = str(body.get("slug") or "").strip()
            exists = bool(slug) and os.path.exists(os.path.join(EX, f"{slug}.content.json"))
            if slug and exists:
                ok, msg = _save_project(slug, body)
                return self._send(200 if ok else 400, {"ok": ok, "message": msg})
            if slug and not exists and not body.get("lines"):
                return self._send(404, {"error": f"没有这个项目：{slug}"})
        if u.path == "/api/brief":
            slug = str(body.get("slug") or "").strip()
            if not slug:
                return self._send(400, {"error": "slug required"})
            lines = [str(x).strip() for x in (body.get("lines") or []) if str(x).strip()]
            title = str(body.get("title") or "").strip()
            if not title or len(lines) < 3:
                return self._send(400, {"error": "标题必填，句子至少 3 句"})
            d = os.path.join(OUT, slug)
            os.makedirs(d, exist_ok=True)
            brief = {"title": title, "lines": lines, "kicker": body.get("kicker"),
                     "theme": body.get("theme"), "voice": body.get("voice"),
                     "short": bool(body.get("short")),
                     "orientation": body.get("orientation"),
                     "at": time.strftime("%Y-%m-%d %H:%M:%S")}
            json.dump(brief, open(os.path.join(d, "brief.json"), "w", encoding="utf-8"),
                      ensure_ascii=False, indent=2)
            job = _start_job("stage", slug, {"stage": "script"}) if body.get("rerun", True) else None
            return self._send(200, {"ok": True, "job": job, "slug": slug})
        if u.path in ("/api/project/new",):
            title = str(body.get("title") or "").strip()
            lines = [str(x).strip() for x in (body.get("lines") or []) if str(x).strip()]
            if not title or len(lines) < 3:
                return self._send(400, {"error": "标题必填，句子至少 3 句（推荐 5 句）"})
            slug = _next_slug(title, body.get("slug"))
            d = os.path.join(OUT, slug)
            os.makedirs(d, exist_ok=True)
            # brief.json 是这条项目的"需求单"：脚本工序以后每次重跑都读它，
            # 这样改一句话只需改 brief 再点重跑，不必记住命令行。
            brief = {"title": title, "lines": lines, "kicker": body.get("kicker"),
                     "theme": body.get("theme"), "voice": body.get("voice"),
                     "short": bool(body.get("short")),
                     "orientation": body.get("orientation"),
                     "at": time.strftime("%Y-%m-%d %H:%M:%S")}
            json.dump(brief, open(os.path.join(d, "brief.json"), "w", encoding="utf-8"),
                      ensure_ascii=False, indent=2)
            tpl = str(body.get("template") or "").strip()
            return self._send(200, {"job": _start_job("stage", slug, {
                "stage": "script", "template": tpl}), "slug": slug})
        if u.path == "/api/project" and not slug:
            return self._send(400, {"error": "slug required"})
        if u.path == "/api/publish":
            slug = str(body.get("slug") or "").strip()
            if not slug:
                return self._send(400, {"error": "slug required"})
            cur = _save_publish(slug, {"cover": body.get("cover"),
                                       "title": body.get("title")})
            return self._send(200, {"ok": True, "publish": cur})
        if u.path == "/api/stage":
            slug, stage = body.get("slug"), body.get("stage")
            if not slug or stage not in [k for k, _, _ in STAGES]:
                return self._send(400, {"error": "slug/stage 不对"})
            return self._send(200, {"job": _start_job("stage", slug, {
                "stage": stage, "opts": body.get("opts") or {}}),
                                    "slug": slug, "stage": stage})
        if u.path == "/api/render":
            slug = body.get("slug")
            if not slug:
                return self._send(400, {"error": "slug required"})
            return self._send(200, {"job": _start_job("render", slug)})
        if u.path == "/api/verify":
            slug = body.get("slug")
            if not slug:
                return self._send(400, {"error": "slug required"})
            return self._send(200, {"job": _start_job("verify", slug)})
        # ---- AI 文生视频（RunComfy）----
        tv = t2v.handle_post(u.path, body)
        if tv is not None:
            return self._send(tv[0], tv[1])
        return self._send(404, {"error": "not found"})


def main():
    ap = argparse.ArgumentParser(description="片库预览台")
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--export", default=None, metavar="SLUG",
                    help="不开服务器，直接导出这条片子（sv export）")
    ap.add_argument("--stages", default=None, metavar="SLUG",
                    help="不开服务器，打印这条片子的五道工序状态（sv status）")
    ap.add_argument("--stage", default=None, nargs=2, metavar=("SLUG", "STAGE"),
                    help="不开服务器，跑一道工序：script/render/assets/qa/deliver（sv run）")
    a = ap.parse_args()
    if a.stages:
        st, detail = _stage_status(a.stages)
        print(json.dumps({"slug": a.stages, "stages": st,
                          "detail": {k: v for k, v in detail.items() if v}}, ensure_ascii=False))
        raise SystemExit(0)
    if a.stage:
        slug, stage = a.stage
        if stage not in {s for s, _n, _d in STAGES}:
            raise SystemExit(f"[x] 未知工序 {stage!r}；可选：{[s for s, _n, _d in STAGES]}")
        ok, tail = _run_stage(slug, stage)
        print(tail)
        print(f"[{'ok' if ok else 'x'}] 工序 {stage}：{'完成' if ok else '失败'}（slug={slug}）")
        raise SystemExit(0 if ok else 1)
    if a.export:
        ok, tail = _run_stage(a.export, "render")
        print(tail)
        raise SystemExit(0 if ok else 1)
    try:
        srv = ThreadingHTTPServer((a.host, a.port), Handler)
    except OSError as e:
        raise SystemExit(f"[x] 端口 {a.port} 被占用（{e}）。换一个：sv app --port 8100")
    print(f"[preview] http://{a.host}:{a.port}  ({len(_slug_list())} 条片子)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
