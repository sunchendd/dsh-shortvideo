"""输入风格解析：文字 / 图片 / 链接参考 → 语义主题 + 色板 + 画面风格指令。

制作方式不变：解析出的「风格画像」只做两件事——
1. 选一套语义主题（shortvideo.themes.THEMES），渲染管线原样生效；
2. 生成一段风格指令，注入分镜与单镜画面（fx prompt），让镜头 HTML 跟着参考走。

零 GPU、零 LLM：文字走关键词规则，图片走 Pillow 色板统计（中位切分 + 亮度/饱和度/
色相族），链接复用页面的 og:image + 正文关键词。解析结果一律可被用户手动改主题。
"""
from __future__ import annotations

import base64
import binascii
import colorsys
import io
import math
import re
import urllib.parse
import urllib.request

# ---------------------------------------------------------------- 主题元数据
# 运行环境里有 shortvideo.themes（install.sh 装好的仓库包）；拿不到就用这里的
# 精简元数据兜底——匹配和指令生成不因环境缺包而失效。
_FALLBACK_THEMES = {
    "midnight": {"name": "深海夜", "light": False, "note": "默认。通用科普，冷静、信息密度高"},
    "jade": {"name": "苔玉", "light": False, "note": "生物/自然/健康题材。深绿底 + 玉青"},
    "aubergine": {"name": "紫檀", "light": False, "note": "科技/抽象/心理题材。深紫底 + 藕荷"},
    "noir-gold": {"name": "黑金", "light": False, "note": "财经/历史/权威题材。近黑底 + 金"},
    "graphite": {"name": "石墨", "light": False, "note": "极简/工程/数据题材。纯中性灰"},
    "porcelain": {"name": "青花瓷", "light": True, "note": "白底 + 靛蓝，最像正规出版物"},
    "rice-paper": {"name": "宣纸", "light": True, "note": "人文/生活题材。暖白纸感 + 朱砂"},
    "arctic": {"name": "极地", "light": True, "note": "医学科普/数据题材。冷白底 + 深青"},
    "vllm-tech": {"name": "科技快讯", "light": True, "note": "横屏科技快讯。白底像素矩阵 + 品牌蓝/琥珀"},
}


def _themes_meta():
    try:
        from shortvideo.themes import THEMES
        meta = {}
        for k, v in THEMES.items():
            meta[k] = {"name": v.get("name") or k, "light": bool(v.get("light")),
                       "note": v.get("note") or ""}
        return meta
    except Exception:  # noqa: BLE001
        return dict(_FALLBACK_THEMES)


def _theme_swatch_colors(theme_key: str):
    """主题 → 展示用代表色（brand/底/字/高亮/状态）。文字类输入没有真实色板，
    风格条用这套色示意；真实 THEMES 缺失时退回兜底色。"""
    try:
        from shortvideo.themes import THEMES
        t = THEMES.get(theme_key) or {}
    except Exception:  # noqa: BLE001
        t = _FALLBACK_SWATCHES.get(theme_key) or {}
    light = bool(t.get("light"))
    cols = []
    brand = (t.get("brand") or {}).get("500") or (t.get("brand") or {}).get("600")
    base = (t.get("ink") or {}).get("50" if light else "950") or (t.get("ink") or {}).get("0")
    ink = (t.get("ink") or {}).get("900" if light else "100")
    amber = (t.get("amber") or {}).get("500")
    state = (t.get("state") or {}).get("500")
    for c in (base, brand, ink, amber, state):
        if c:
            cols.append(tuple(c[:3]))
    return cols


def theme_keys():
    return list(_themes_meta().keys())


# 兜底展示色（仅当真实 THEMES 不可用时用于风格条示意）
_FALLBACK_SWATCHES = {
    "midnight": {"light": False, "ink": {"950": (4, 6, 14), "100": (214, 224, 240)},
                 "brand": {"500": (61, 232, 255)}, "amber": {"500": (255, 194, 46)}, "state": {"500": (255, 61, 99)}},
    "jade": {"light": False, "ink": {"950": (3, 10, 8), "100": (216, 234, 224)},
             "brand": {"500": (63, 214, 164)}, "amber": {"500": (240, 196, 90)}, "state": {"500": (240, 96, 72)}},
    "aubergine": {"light": False, "ink": {"950": (8, 5, 11), "100": (224, 216, 234)},
                  "brand": {"500": (192, 140, 240)}, "amber": {"500": (245, 201, 123)}, "state": {"500": (255, 92, 138)}},
    "noir-gold": {"light": False, "ink": {"950": (5, 5, 6), "100": (228, 224, 214)},
                  "brand": {"500": (217, 180, 91)}, "amber": {"500": (232, 196, 104)}, "state": {"500": (200, 84, 66)}},
    "graphite": {"light": False, "ink": {"950": (8, 8, 9), "100": (230, 230, 234)},
                 "brand": {"500": (188, 188, 198)}, "amber": {"500": (240, 200, 96)}, "state": {"500": (240, 100, 90)}},
    "porcelain": {"light": True, "ink": {"950": (247, 250, 253), "900": (240, 244, 249)},
                  "brand": {"500": (29, 78, 216)}, "amber": {"500": (194, 65, 12)}, "state": {"500": (200, 40, 66)}},
    "rice-paper": {"light": True, "ink": {"950": (247, 242, 232), "900": (241, 235, 223)},
                   "brand": {"500": (47, 93, 98)}, "amber": {"500": (176, 120, 30)}, "state": {"500": (177, 74, 46)}},
    "arctic": {"light": True, "ink": {"950": (243, 247, 251), "900": (235, 241, 247)},
               "brand": {"500": (12, 111, 168)}, "amber": {"500": (217, 72, 15)}, "state": {"500": (185, 40, 160)}},
    "vllm-tech": {"light": True, "ink": {"950": (247, 250, 253), "900": (240, 244, 249)},
                  "brand": {"500": (48, 162, 255)}, "amber": {"500": (240, 168, 32)}, "state": {"500": (214, 40, 57)}},
}


# ---------------------------------------------------------------- 文字 → 风格
# 关键词规则按顺序命中第一个即停；每条对应主题注释里的题材倾向。
_TEXT_RULES = (
    (("快讯", "发布", "day0", "day-0", "更新日志", "版本发布", "release", "首发"), "vllm-tech"),
    (("财经", "金融", "股票", "基金", "投资", "黄金", "奢侈", "奢華", "权威", "黑金", "高端", "商业"), "noir-gold"),
    (("自然", "生物", "植物", "动物", "生态", "环保", "健康", "养生", "绿色", "森林", "气候", "光合", "物种", "进化", "海洋"), "jade"),
    (("医学", "医疗", "医生", "临床", "药物", "疫苗", "细胞", "基因", "体检"), "arctic"),
    (("心理", "情感", "情绪", "抽象", "艺术", "梦境", "紫色", "温柔", "氛围"), "aubergine"),
    (("极简", "工程", "代码", "黑白", "灰色", "素雅", "极客", "架构"), "graphite"),
    (("人文", "生活", "美食", "旅行", "手作", "国风", "中式", "民俗", "纸张", "宣纸", "烟火气"), "rice-paper"),
    (("白皮书", "报告", "出版", "正式", "教程", "明快", "简洁", "白底"), "porcelain"),
)


def parse_text_style(text: str):
    """目标文字 → (主题 key, 命中的关键词)。没有任何命中时返回 (None, [])。"""
    t = str(text or "").lower()
    if not t:
        return None, []
    for kws, theme in _TEXT_RULES:
        hits = [kw for kw in kws if kw in t]
        if hits:
            return theme, hits[:4]
    return None, []


# ---------------------------------------------------------------- 图片 → 色板
def decode_image_b64(data) -> bytes:
    """dataURL 或裸 base64 → 图片字节。格式不对就抛 ValueError。"""
    s = str(data or "").strip()
    m = re.match(r"^data:image/[\w.+-]+;base64,(.*)$", s, re.S)
    if m:
        s = m.group(1)
    s = re.sub(r"\s+", "", s)
    if not s:
        raise ValueError("没有收到图片数据")
    try:
        return base64.b64decode(s, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("图片数据不是合法的 base64")


def palette_from_image_bytes(raw: bytes, n_colors: int = 5):
    """图片字节 → {palette: [(r,g,b)*n], lum, sat, hue}。小图统计，失败抛 ValueError。"""
    try:
        from PIL import Image
    except ImportError:
        raise ValueError("服务器缺少 Pillow，无法解析图片风格")
    try:
        im = Image.open(io.BytesIO(raw))
        im = im.convert("RGB")
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"图片打不开：{e}")
    im.thumbnail((96, 96))
    q = im.quantize(colors=max(4, n_colors), method=Image.MEDIANCUT)
    dom = sorted(q.getcolors(maxcolors=256) or [], reverse=True)
    pal = q.getpalette() or []
    # getpalette() 是扁平的 [r,g,b, r,g,b, …]；dom 是 (数量, 调色板序号)
    cols = [tuple(pal[idx * 3: idx * 3 + 3]) for _, idx in dom[:n_colors] if idx * 3 + 2 < len(pal)]
    px = list(im.getdata())
    tot = max(1, len(px))
    lum = sum(0.2126 * r + 0.7152 * g + 0.0722 * b for r, g, b in px) / tot / 255.0
    sat = 0.0
    hues, weights = [], []
    for r, g, b in px:
        h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        sat += s
        if s >= 0.18 and v >= 0.12:      # 只统计看得见颜色的像素
            hues.append(h)               # 角度本身
            weights.append(v * s)        # 明度×饱和度做权重
    sat /= tot
    hue = -1.0
    if weights:
        # 圆周均值（色相是环）
        sin_sum = sum(w * math.sin(2 * math.pi * h) for h, w in zip(hues, weights))
        cos_sum = sum(w * math.cos(2 * math.pi * h) for h, w in zip(hues, weights))
        if abs(sin_sum) + abs(cos_sum) > 1e-9:
            hue = (math.atan2(sin_sum, cos_sum) / (2 * math.pi)) % 1.0
    return {"palette": [tuple(c[:3]) for c in cols], "lum": round(lum, 3),
            "sat": round(sat, 3), "hue": round(hue, 3)}


def _hue_family(h: float) -> str:
    if h < 0:
        return "none"
    if h < 0.07:
        return "red"
    if h < 0.17:
        return "gold"
    if h < 0.28:
        return "yellow-green"
    if h < 0.5:
        return "green"
    if h < 0.68:
        return "cyan-blue"
    if h < 0.78:
        return "blue-violet"
    return "purple-magenta"


def match_theme_from_palette(st: dict):
    """色板统计 → (主题 key, 理由)。确定性规则，与各主题 note 的题材倾向对齐。"""
    lum, sat, hue = st["lum"], st["sat"], st["hue"]
    fam = _hue_family(hue)
    if lum >= 0.62:  # 浅底
        if fam in ("cyan-blue", "blue-violet"):
            return "arctic" if sat < 0.3 else "porcelain", "浅底蓝青，干净出版感"
        if fam in ("gold", "red", "yellow-green"):
            return "rice-paper", "浅底暖色，纸感人文气"
        return "porcelain", "浅底万能白"
    # 深底
    if fam == "green":
        return "jade", "深底绿色，自然生命感"
    if fam in ("purple-magenta", "blue-violet"):
        return "aubergine", "深底紫调，抽象柔和"
    if fam == "gold" and sat >= 0.25:
        return "noir-gold", "深底金色，财经权威感"
    if sat < 0.12:
        return "graphite", "低饱和中性，极简工程感"
    return "midnight", "深底蓝调，通用科普"


def _mood_words(lum, sat):
    if lum >= 0.62:
        return "明快、干净、信息密度友好" if sat < 0.35 else "明亮有活力"
    if sat >= 0.4:
        return "浓烈、有戏剧感"
    if sat < 0.12:
        return "冷静、克制、工程感"
    return "沉稳、耐看"


# ---------------------------------------------------------------- 画像组装
def _profile(source, theme, palette, mood, keywords, extra=None):
    meta = _themes_meta().get(theme) or {"name": theme, "light": False, "note": ""}
    p = {"source": source, "theme": theme, "theme_name": meta["name"],
         "palette": ["#%02X%02X%02X" % c for c in (palette or [])][:6],
         "mood": mood, "keywords": keywords,
         "prompt": build_prompt(theme, palette, mood)}
    if extra:
        p.update(extra)
    return p


def style_from_text(text: str):
    theme, hits = parse_text_style(text)
    if theme is None:
        theme = "midnight"
        return _profile("text", theme, _theme_swatch_colors(theme),
                        "冷静、克制（默认主题，可在下方换）", [])
    meta = _themes_meta()[theme]
    return _profile("text", theme, _theme_swatch_colors(theme),
                    f"命中关键词，走「{meta['name']}」", hits)


def style_from_theme(theme: str):
    """用户在风格条手动选了主题：给出该主题的展示色板与风格指令。
    主题名不合法就抛 ValueError，前端如实显示。"""
    if theme not in _themes_meta():
        raise ValueError(f"没有「{theme}」这套主题")
    meta = _themes_meta()[theme]
    return _profile("theme", theme, _theme_swatch_colors(theme),
                    f"手动选定「{meta['name']}」", [])


def style_from_image_bytes(raw: bytes):
    st = palette_from_image_bytes(raw)
    theme, reason = match_theme_from_palette(st)
    mood = _mood_words(st["lum"], st["sat"])
    return _profile("image", theme, st["palette"], f"{mood}——{reason}", [],
                    extra={"lum": st["lum"], "sat": st["sat"]})


def style_from_url(url: str, fetcher=None):
    """链接参考：og:image 提色板 + 正文关键词，两路证据合并。"""
    title, text = "", ""
    img_bytes = None
    if fetcher:
        try:
            title, text = fetcher(url, cap=2500)
        except Exception:  # noqa: BLE001
            title, text = "", ""
    og = _fetch_og_image_url(url)
    if og:
        img_bytes = _fetch_bytes(og, limit=3_000_000)
    if img_bytes:
        try:
            st = palette_from_image_bytes(img_bytes)
            theme, reason = match_theme_from_palette(st)
            prof = _profile("link", theme, st["palette"], _mood_words(st["lum"], st["sat"]) + f"——{reason}",
                            [], extra={"link_title": title})
            return prof
        except ValueError:
            pass  # og 图打不开 → 落到文字关键词
    if text or title:
        theme, hits = parse_text_style(f"{title} {text[:800]}")
        if theme:
            meta = _themes_meta()[theme]
            return _profile("link", theme, _theme_swatch_colors(theme),
                            f"页面内容倾向「{meta['name']}」", hits,
                            extra={"link_title": title})
    raise ValueError("这个链接解析不出风格（没有 og:image，正文也没有题材词）——可直接选主题")


# ---------------------------------------------------------------- 画面风格指令
def build_prompt(theme_key: str, palette=None, mood: str = "") -> str:
    meta = _themes_meta().get(theme_key)
    if not meta:
        return ""
    cols = "、".join(str(x).upper() for x in (palette or [])[:5])
    base = (f"整套片子走「{meta['name']}」配色体系（{meta['note']}）："
            f"底色用{'浅色' if meta['light'] else '深色'}基，"
            + (f"主色只从这些色相里取：{cols}；" if cols else "配色用体系自带语义色；")
            + f"整体气质{mood or '克制、信息清楚'}。"
              "装饰少而准，文字与底色对比拉满，不要引入体系外的随口配色。")
    return base


# ---------------------------------------------------------------- 链接辅助
def _fetch_bytes(url: str, limit: int = 3_000_000):
    u = urllib.parse.urlparse(str(url or ""))
    if u.scheme not in ("http", "https") or not u.netloc:
        return None
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                          "AppleWebKit/537.36 dsh-shortvideo-style",
        })
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.read(limit)
    except Exception:  # noqa: BLE001
        return None


def _fetch_og_image_url(page_url: str):
    u = urllib.parse.urlparse(str(page_url or ""))
    if u.scheme not in ("http", "https") or not u.netloc:
        return None
    try:
        req = urllib.request.Request(page_url, headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                          "AppleWebKit/537.36 dsh-shortvideo-style",
        })
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read(300_000)
    except Exception:  # noqa: BLE001
        return None
    html = raw.decode("utf-8", "replace")
    m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
                  html, re.I) or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
                                           html, re.I)
    if not m:
        return None
    src = m.group(1).strip()
    if src.startswith("//"):
        src = f"{u.scheme}:{src}"
    elif not src.startswith("http"):
        src = urllib.parse.urljoin(page_url, src)
    return src
