"""htmlfx —— AI 生成 HTML 动效 → 确定性逐帧截屏 → 接进成片管线。

## 这是什么

原来的画面全部由 Pillow 程序化逐帧渲染（可解释、可门禁、零版权风险），但表达力有
上限：像素网格组装、毛玻璃卡片、大数字滚动这类「网页级动效」写起来又慢又丑。
htmlfx 补的就是这一块：动效写成 **HTML 页面**（AI 生成或模板填充），由 headless
Chrome 按 `seek(t)` 契约**逐帧截屏**，作为一类新镜头（`kind: "fx"`）接进既有管线——

    content.json (deck 里 kind="fx")
        └─> make.py / preview_render.py 渲染前调用 prerender()
              └─> ui/tools/htmlfx_render.js（CDP：seek(t) → captureScreenshot）
                    └─> examples/out/<slug>/build/fx/<shot>/f_XXXX.png
                          └─> deck._fx 按帧号取图贴上画布（字幕/进度条照常叠加）

## 页面契约（docs/design/htmlfx.md 有完整说明）

    window.__fx = { duration: 6.0, seek(tSeconds) { ... } }

- `seek(t)` 必须是**纯函数式的**：第 t 秒长什么样只由 t 决定。禁止 rAF / Date.now()
  / 依赖 CSS animation 自动播放（页面没写 seek 时渲染器会兜底：pause 全部动画并拨
  currentTime，对纯 CSS 动画同样精确，但契约仍要求显式 seek）。
- `duration` 单位秒；渲染范围超出 duration 的帧用末帧定格（镜头时长由配音决定，
  HTML 时长应 ≥ 预计镜头时长）。

## 诚实约束

- fx 帧是位图，不再走 Pillow 矢量绘制：门禁里"图形事实链"对 fx 镜头只查参数
  JSON 与 HTML 里的字面量一致性，不查像素。
- Chrome 缺失时 prerender 直接报错（提示装 Chrome 或删掉 fx 镜头），绝不静默黑屏。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time

# ---------------------------------------------------------------- 路径定位
# 与 preview.py / preview_render.py 同一套约定：向上找带 examples/ 的目录当仓库根。


def _find_root(start):
    cur = os.path.abspath(start)
    for _ in range(6):
        if os.path.isdir(os.path.join(cur, "examples")):
            return cur
        nxt = os.path.dirname(cur)
        if nxt == cur:
            break
        cur = nxt
    return os.path.dirname(os.path.abspath(start))


ROOT = os.environ.get("SV_ROOT") or _find_root(__file__)
EX = os.path.join(ROOT, "examples")
_TOOLS_CANDS = (os.path.join(ROOT, "skills", "shortvideo", "tools"),
                os.path.join(ROOT, "tools"))
TOOLS = next((p for p in _TOOLS_CANDS if os.path.isdir(p)), _TOOLS_CANDS[0])


def _render_js():
    cands = (os.path.join(ROOT, "ui", "tools", "htmlfx_render.js"),
             os.path.join(TOOLS, "ui", "tools", "htmlfx_render.js"))
    for p in cands:
        if os.path.exists(p):
            return p
    return cands[0]


RENDER_JS = _render_js()
FX_TEMPLATES = os.path.join(TOOLS, "fx_templates")

# ---------------------------------------------------------------- Chrome 探测

_CHROME_CACHE = {"path": None, "done": False}


def find_chrome():
    """找一个能跑的 Chrome/Chromium；找不到返回 None（调用方如实报错）。"""
    if _CHROME_CACHE["done"]:
        return _CHROME_CACHE["path"]
    cands = []
    if os.environ.get("SV_CHROME"):
        cands.append(os.environ["SV_CHROME"])
    cands += ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              "/Applications/Chromium.app/Contents/MacOS/Chromium",
              "/opt/homebrew/bin/chromium",
              shutil.which("google-chrome") or "",
              shutil.which("chromium") or "",
              shutil.which("chromium-browser") or ""]
    for c in cands:
        if not c or not os.path.exists(c):
            continue
        try:
            r = subprocess.run([c, "--version"], capture_output=True, timeout=10)
            if r.returncode == 0 and r.stdout.strip():
                _CHROME_CACHE.update(path=c, done=True)
                return c
        except Exception:  # noqa: BLE001
            continue
    _CHROME_CACHE.update(path=None, done=True)
    return None


def chrome_available() -> bool:
    return find_chrome() is not None


# ---------------------------------------------------------------- 模板

def list_templates():
    """fx 模板清单（id / 名称 / 参数）。元数据在 fx_templates/templates.json。"""
    meta_path = os.path.join(FX_TEMPLATES, "templates.json")
    if not os.path.exists(meta_path):
        return []
    return json.load(open(meta_path, encoding="utf-8")).get("templates") or []


def _coerce_param(v, default):
    """按模板默认值的类型收敛参数值（默认值类型是唯一权威——
    LLM 的值可能是任何形状：list 落进字符串槽、带单位的字符串落进数字槽）。

    数值默认剥单位："100%"→100、"5.2×"→5.2；解析不出数字回退默认值——
    宁可要模板样例，也绝不把裸 "%" 塞进 JS 表达式（2026-12-01 白屏事故：
    FRAC1="100%" → 模板替换后 (w1 * 100%) SyntaxError，整页脚本不执行，
    成片全是白屏）。字符串默认收到 list → 顿号拼接（HL=['16小时','烧脂肪'] →
    "16小时、烧脂肪"）；直引号/反斜杠/控制字符一律清掉——它们会把替换进去的
    JS 字符串字面量顶破（同一事故的第二处）。"""
    if isinstance(default, bool):
        if isinstance(v, str):
            return v.strip().lower() in ("true", "1", "yes", "是", "开")
        return bool(v)
    if isinstance(default, (int, float)) and not isinstance(default, bool):
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return v
        if isinstance(v, str):
            m = re.search(r"-?\d+(?:\.\d+)?", str(v).replace(",", ""))
            if m:
                num = float(m.group())
                if isinstance(default, int) and num == int(num):
                    return int(num)
                return num
        return default
    if isinstance(default, str):
        if isinstance(v, (list, tuple)):
            return "、".join(str(_coerce_param(x, "")) for x in v)
        s = str(v).strip()
        if s[:1] == "[":   # 字符串槽收到 JSON 数组串：按意图拆开
            try:
                arr = json.loads(s)
                if isinstance(arr, list):
                    s = "、".join(str(x) for x in arr)
            except Exception:  # noqa: BLE001  不是 JSON 就当普通文案
                pass
        s = s.replace('"', "").replace("\\", "")
        s = re.sub(r"[\r\n\t]+", " ", s)
        return s
    if isinstance(default, list):
        if isinstance(v, str):
            try:
                parsed = json.loads(v)
                return parsed if isinstance(parsed, list) else [v.replace('"', "")]
            except Exception:  # noqa: BLE001
                return [v]
        return v
    if isinstance(default, dict):
        if isinstance(v, str):
            try:
                parsed = json.loads(v)
                return parsed if isinstance(parsed, dict) else default
            except Exception:  # noqa: BLE001
                return default
        return v
    return v


def gen_html(template_id, params, out_path):
    """按模板 + 参数生成 fx.html。未提供的参数用模板默认值。"""
    tpls = {t["id"]: t for t in list_templates()}
    tpl = tpls.get(template_id)
    if tpl is None:
        raise SystemExit(f"[x] 没有 fx 模板 {template_id!r}；可选：{sorted(tpls)}")
    src = os.path.join(FX_TEMPLATES, tpl["file"])
    if not os.path.exists(src):
        raise SystemExit(f"[x] 模板文件缺失：{src}")
    merged = dict(tpl.get("defaults") or {})
    for k, v in (params or {}).items():
        if k not in merged:
            raise SystemExit(f"[x] 模板 {template_id} 不认识参数 {k!r}；"
                             f"可用：{sorted(merged)}")
        merged[k] = _coerce_param(v, merged[k])
    html = open(src, encoding="utf-8").read()
    for k, v in merged.items():
        token = "{{" + k.upper() + "}}"
        if token not in html:
            continue
        if isinstance(v, (list, dict)):
            html = html.replace(token, json.dumps(v, ensure_ascii=False))
        else:
            html = html.replace(token, str(v))
    leftover = re.findall(r"\{\{[A-Z_]+\}\}", html)
    if leftover:
        raise SystemExit(f"[x] 模板 {template_id} 有未填充的占位符：{leftover}")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    open(out_path, "w", encoding="utf-8").write(html)
    return out_path


def read_duration(html_path, default=6.0):
    try:
        m = re.search(r'duration["\s\':]*([0-9]+(?:\.[0-9]+)?)',
                      open(html_path, encoding="utf-8").read())
        return float(m.group(1)) if m else default
    except Exception:  # noqa: BLE001
        return default


# ---------------------------------------------------------------- 渲染驱动

def _run_node(args, log=None, env_extra=None):
    node = shutil.which("node") or "node"
    env = dict(os.environ)
    chrome = find_chrome()
    if chrome:
        env["SV_CHROME"] = chrome     # 免去 js 侧逐个 --version 试探
    if env_extra:
        env.update(env_extra)         # 单次调用的环境覆盖（如 SV_FX_AUDIT=0）
    p = subprocess.run([node, RENDER_JS] + args, capture_output=True,
                       text=True, env=env, timeout=3600)
    if log and p.stderr:
        for line in p.stderr.strip().splitlines()[-3:]:
            log(f"  {line}")
    if p.returncode != 0:
        raise SystemExit(f"[x] htmlfx 渲染失败：{(p.stderr or p.stdout).strip()[-400:]}")
    lines = [l for l in p.stdout.strip().splitlines() if l.strip()]
    return json.loads(lines[-1])


def _audit_or_die(html_path, info):
    """渲染器回传的 DOM 碰撞审计结果非空 → fail build（人话报错）。

    开关与 JS 侧同源：SV_FX_AUDIT=0 关闭（默认开）。violations 是渲染器在
    t=0.3/1.0/中点/duration-0.3 四个时间点同步扫出来的：
      text-overlap 不同父元素文本盒相交 >4px²（父子包含豁免）
      text-clip    文本越出画布 / 被 overflow!=visible 的祖先裁掉
      off-canvas   视觉元素越出画布（装饰出血需 data-audit-ignore 显式豁免）
      cjk-squeeze  CJK 被挤成一字一行的窄柱
    """
    audit = (info or {}).get("audit") or {}
    vs = audit.get("violations") or []
    if not vs or os.environ.get("SV_FX_AUDIT", "1") == "0":
        return info
    by_type = {}
    for v in vs:
        by_type[v.get("type")] = by_type.get(v.get("type"), 0) + 1
    summary = "、".join(f"{k}×{n}" for k, n in sorted(by_type.items()))
    lines = [f"[x] fx 页面 {os.path.basename(html_path)} DOM 碰撞审计不通过："
             f"{len(vs)} 处（{summary}；时间点 {audit.get('checked')}）"]
    for v in vs[:12]:
        lines.append(f"    t={v.get('t', 0):.2f}s [{v.get('type')}] "
                     f"{v.get('selector', '-')}"
                     f"{('「' + v.get('text') + '」') if v.get('text') else ''}"
                     f" {v.get('detail', '')}".rstrip())
    if len(vs) > 12:
        lines.append(f"    …另有 {len(vs) - 12} 处")
    lines.append("    装饰性出血层可加 data-audit-ignore 豁免；SV_FX_AUDIT=0 可关闭审计。")
    raise SystemExit("\n".join(lines))


def render_frames(html_path, out_dir, w, h, fps=30, t0=0.0, t1=None,
                  jpeg=False, log=None, dpr=2, audit=None):
    """渲染 [t0, t1] 的整段帧。返回 {frames, duration, dir, mode}。

    dpr=2 超采样（物理 2× 截图），交给调用方缩回目标尺寸——小字抗锯齿
    是成片清晰度的主要来源；dpr=1 用于快速预览。
    DOM 碰撞审计随截帧一并执行（audit=False 可显式关闭，仅子进程环境生效；
    violations 非空时渲染器不出帧，这里直接抛 SystemExit fail build）。
    """
    a = ["--out", out_dir, "--w", str(int(w)), "--h", str(int(h)),
         "--fps", str(fps), "--dpr", str(dpr)]
    if t0:
        a += ["--t0", str(t0)]
    if t1 is not None:
        a += ["--t1", str(t1)]
    if jpeg:
        a.append("--jpeg")
    env_extra = {"SV_FX_AUDIT": "0"} if audit is False else None
    return _audit_or_die(html_path,
                         _run_node([os.path.abspath(html_path)] + a, log=log,
                                   env_extra=env_extra))


def render_single(html_path, out_dir, t, w, h, jpeg=False, dpr=1):
    """单帧（编辑器预览用）。返回帧文件绝对路径（CSS 尺寸）。"""
    a = ["--out", os.path.abspath(out_dir), "--w", str(int(w)),
         "--h", str(int(h)), "--single", str(float(t)), "--dpr", str(dpr)]
    if jpeg:
        a.append("--jpeg")
    info = _run_node([os.path.abspath(html_path)] + a)
    ext = "jpg" if jpeg else "png"
    name = f"f_{str(int(round(float(t) * 1000))).zfill(6)}.{ext}"
    path = os.path.join(out_dir, name)
    if dpr != 1 and os.path.exists(path):
        # 物理分辨率缩回 CSS 尺寸：预览文件别按 4 倍大小存
        from PIL import Image
        with Image.open(path) as im:
            im.resize((int(w), int(h)), Image.LANCZOS).save(path)
    return path


# ---------------------------------------------------------------- 工程集成

def slug_of(content_path):
    base = os.path.basename(str(content_path))
    for suf in (".content.json", ".json"):
        if base.endswith(suf):
            return base[: -len(suf)]
    return os.path.splitext(base)[0]


def fx_file(content_path, shot_id):
    """某镜头的 fx.html 约定路径：examples/fx/<slug>/<shot_id>.html。"""
    return os.path.join(EX, "fx", slug_of(content_path), f"{shot_id}.html")


def cache_dir(content_path, shot_id):
    """帧缓存：examples/out/<slug>/build/fx/<shot_id>/。"""
    return os.path.join(EX, "out", slug_of(content_path), "build", "fx",
                        str(shot_id))


def _stale(html_path, cache, expect_frames, jpeg=False):
    """缓存是否失效：帧数对不上，或任何帧比 html 旧。"""
    ext = "jpg" if jpeg else "png"
    paths = [os.path.join(cache, f"f_{str(i).zfill(4)}.{ext}")
             for i in range(expect_frames)]
    if not all(os.path.exists(p) for p in paths):
        return True
    html_mtime = os.path.getmtime(html_path)
    return any(os.path.getmtime(p) < html_mtime for p in paths)


def prerender(content_path, shots, w, h, fps=30, log=None):
    """导出/预览前把所有 fx 镜头截成帧缓存。

    shots: timeline 项（带 id/dur）。deck 里 kind=="fx" 才处理；html 缺失或
    Chrome 不可用都直接抛错 —— fx 镜头绝不静默降级成黑屏。
    超采样自适应：目标 ≤1080p 时 DPR=2（物理 2×，缩回更细腻）；
    2K/4K 导出原生分辨率已经够细，DPR=1（否则物理会到 5K/8K，白费）。
    """
    log = log or (lambda s: print(s))
    dpr = 2 if int(w) <= 1920 else 1
    # 超采样逃生口：个别机器 Chrome 软合成在 dpr=2 下楔死（captureScreenshot
    # 60s 超时），SV_FX_DPR=1 降到原生分辨率截帧，牺牲抗锯齿换可用。
    try:
        dpr = int(os.environ.get("SV_FX_DPR", dpr))
    except ValueError:
        pass
    done = []
    for it in shots:
        sid = str(it.get("id") or "")
        deck = (it.get("_deck") or {})
        if str(deck.get("kind")) != "fx":
            continue
        html_path = fx_file(content_path, sid)
        if not os.path.exists(html_path):
            raise SystemExit(
                f"[x] fx 镜头 {sid} 缺页面：{html_path}\n"
                f"    先 `htmlfx.py gen` 生成或把 AI 生成的 HTML 放到这个路径。")
        if not chrome_available():
            raise SystemExit(
                f"[x] fx 镜头 {sid} 需要 headless Chrome 截帧，但找不到 Chrome。"
                f"装 Google Chrome，或用 SV_CHROME 指定路径；"
                f"也可以把该镜头的 kind 改回普通类型。")
        dur = max(float(it.get("dur") or it.get("min_dur") or 4.0), 0.2)
        expect = int(round(dur * fps)) + 1
        cache = cache_dir(content_path, sid)
        # 缓存元数据：记录物理分辨率。不同导出档位的超采样档不同
        # （1080p→dpr2 物理 3840×2160；2K/4K→dpr1），物理尺寸不一致就重截，
        # 避免"小物理帧上采样到 4K"把画面糊掉。物理 ≥ 目标画布即可用。
        meta_path = os.path.join(cache, "meta.json")
        pw, ph = int(w) * dpr, int(h) * dpr
        reuse = False
        if not _stale(html_path, cache, expect):
            try:
                m = json.load(open(meta_path, encoding="utf-8"))
                reuse = (m.get("pw", 0) >= pw and m.get("ph", 0) >= ph)
            except Exception:  # noqa: BLE001
                reuse = True          # 老缓存没有 meta：按原规则放行
        if reuse:
            done.append({"shot": sid, "frames": expect, "cached": True})
            continue
        os.makedirs(cache, exist_ok=True)
        for p in os.listdir(cache):
            if p.startswith("f_") or p == "meta.json":
                os.remove(os.path.join(cache, p))
        t0 = time.time()
        info = render_frames(html_path, cache, w, h, fps, t0=0.0,
                             t1=min(read_duration(html_path), dur), log=log,
                             dpr=dpr)
        json.dump({"pw": int(w) * dpr, "ph": int(h) * dpr, "dpr": dpr,
                   "fps": fps}, open(meta_path, "w", encoding="utf-8"))
        log(f"[fx] {sid}: {info['frames']} 帧（页面 duration={info['duration']}"
            f"s，模式={info['mode']}，物理 {int(w)*dpr}x{int(h)*dpr}）"
            f"用时 {time.time() - t0:.1f}s")
        done.append({"shot": sid, "frames": info["frames"], "cached": False})
    return done


def make_fx_scene(spec, slug, shot_id, w, h, fps=30):
    """deck 用的 fx 场景函数：按帧号取缓存 PNG 贴上画布。

    超出缓存范围的 t 用末帧定格（镜头被配音撑长时画面停住，不崩）。
    """
    from PIL import Image

    cache = cache_dir(f"{slug}.content.json", shot_id)
    ext = "png"
    n_last = [None]

    def _last_index():
        if n_last[0] is None:
            try:
                files = [f for f in os.listdir(cache) if f.startswith("f_")]
                n_last[0] = max([int(f[2:6]) for f in files]) if files else 0
            except OSError:
                n_last[0] = 0
        return n_last[0]

    def _draw(img, t, dur, spec):
        idx = max(0, min(int(round(t * fps)), _last_index()))
        path = os.path.join(cache, f"f_{str(idx).zfill(4)}.{ext}")
        frame = Image.open(path).convert("RGB")
        if frame.size != (img.width, img.height):
            # 超采样帧（dpr=2 是物理 2×）缩回画布尺寸：LANCZOS 保小字锐度
            frame = frame.resize((img.width, img.height), Image.LANCZOS)
        img.paste(frame, (0, 0))

    return _draw


# ---------------------------------------------------------------- 自检 / CLI

def selftest():
    """端到端冒烟：模板 → 生成 → 截 3 帧 → 验 PNG。通过打印 PASS。"""
    import tempfile
    if not chrome_available():
        print("SKIP: 找不到 Chrome/Chromium（可设 SV_CHROME）")
        return 1
    if not os.path.exists(RENDER_JS):
        print(f"FAIL: 缺渲染器 {RENDER_JS}")
        return 1
    if shutil.which("node") is None:
        print("FAIL: 找不到 node（htmlfx 截帧需要）")
        return 1
    tmp = tempfile.mkdtemp(prefix="htmlfx-selftest-")
    # 自检只冒烟"截帧链路"本身：审计会命中现存模板的已知问题（网格出血等），
    # 那是审计器在干活，不该把渲染自检搞挂——审计有自己的验证路径。
    old_audit = os.environ.get("SV_FX_AUDIT")
    os.environ["SV_FX_AUDIT"] = "0"
    try:
        html = gen_html("pixel-title", {"TITLE": "自检 K3.1", "SUB": "htmlfx selftest"},
                        os.path.join(tmp, "sample.html"))
        info = render_frames(html, os.path.join(tmp, "f"), 640, 360, fps=2,
                             t1=1.0, log=lambda s: None)
        assert info["frames"] >= 3, f"只截到 {info['frames']} 帧"
        for i in range(info["frames"]):
            p = os.path.join(tmp, "f", f"f_{str(i).zfill(4)}.png")
            with open(p, "rb") as fh:
                assert fh.read(8) == b"\x89PNG\r\n\x1a\n", f"{p} 不是 PNG"
        print(f"PASS: htmlfx 自检 {info['frames']} 帧 / {info['ms']}ms"
              f"（chrome={os.path.basename(find_chrome())}）")
        return 0
    finally:
        if old_audit is None:
            os.environ.pop("SV_FX_AUDIT", None)
        else:
            os.environ["SV_FX_AUDIT"] = old_audit
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="htmlfx 动效工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("gen", help="按模板生成 fx.html")
    p_gen.add_argument("--template", required=True)
    p_gen.add_argument("--set", dest="params", default="{}", help="JSON 参数")
    p_gen.add_argument("--out", required=True)

    p_render = sub.add_parser("render", help="把 fx.html 截成帧")
    p_render.add_argument("html")
    p_render.add_argument("--out", required=True)
    p_render.add_argument("--w", type=int, default=1920)
    p_render.add_argument("--h", type=int, default=1080)
    p_render.add_argument("--fps", type=float, default=30)
    p_render.add_argument("--t1", type=float, default=None)
    p_render.add_argument("--mp4", default=None, help="顺手编码成 mp4")

    sub.add_parser("list", help="列出模板")

    args = ap.parse_args(argv)

    if args.cmd == "gen":
        print(gen_html(args.template, json.loads(args.params), args.out))
    elif args.cmd == "render":
        info = render_frames(args.html, args.out, args.w, args.h, args.fps,
                             t1=args.t1, log=lambda s: print(s))
        print(json.dumps(info, ensure_ascii=False))
        if args.mp4:
            import tts as _tts
            ff = _tts.ffmpeg_exe()
            subprocess.run([ff, "-y", "-loglevel", "error",
                            "-framerate", str(args.fps),
                            "-i", os.path.join(args.out, "f_%04d.png"),
                            "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                            "-pix_fmt", "yuv420p", args.mp4], check=True)
            print(f"[mp4] {args.mp4}")
    elif args.cmd == "list":
        for t in list_templates():
            print(f"{t['id']:<14} {t.get('name','')}  参数: {sorted((t.get('defaults') or {}).keys())}")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        raise SystemExit(selftest())
    raise SystemExit(main())
