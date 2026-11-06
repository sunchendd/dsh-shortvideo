#!/usr/bin/env python3
"""把大模型生成的原始背景图加工成主题背景资产。

输入：raw/ 下的生成图（任意尺寸，<主题名>.png/.jpg/.webp），
输出：同目录 <主题名>.jpg（1080×1920，cover-fit + 可读性处理）。

## 为什么要有这一步

模型直出的图细节偏多、明度飘，直接垫在文字底下会伤害对比度门禁。
这里做三件事，一次入库、渲染零成本：

1. cover-fit 裁到 1080×1920（视频/封面/一张图共用一份母版）；
2. 向主题底色（INK.950）压色：深底压暗 0.45、浅底提亮 0.40，保证
   「底图永不抢文字」的旧纪律在照片级背景上仍然成立；
3. 轻微高斯模糊（半径 1.2），抹掉会跟细线/小字打架的高频细节。

跑法：.venv/bin/python skills/shortvideo/tools/assets/build_bg_assets.py
"""
import os
import sys

from PIL import Image, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(HERE, "raw")
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "shortvideo"))
from themes import THEMES  # noqa: E402

W, H = 1080, 1920
SCRIM_ALPHA = {"dark": 0.45, "light": 0.40}


def cover(img, w, h):
    sw, sh = img.size
    scale = max(w / sw, h / sh)
    nw, nh = max(w, int(sw * scale + 0.5)), max(h, int(sh * scale + 0.5))
    img = img.resize((nw, nh), Image.LANCZOS)
    x, y = (nw - w) // 2, (nh - h) // 2
    return img.crop((x, y, x + w, y + h))


def main():
    if not os.path.isdir(RAW):
        raise SystemExit(f"没有 {RAW}——先把模型生成的原图放进去（<主题名>.png/.jpg）")
    made = []
    for name, t in THEMES.items():
        src = None
        for ext in (".png", ".jpg", ".jpeg", ".webp"):
            p = os.path.join(RAW, name + ext)
            if os.path.isfile(p):
                src = p
                break
        if not src:
            print(f"[skip] {name}: raw/ 里没有原图")
            continue
        img = cover(Image.open(src).convert("RGB"), W, H)
        img = img.filter(ImageFilter.GaussianBlur(1.2))
        base = t["ink"]["950"]
        a = SCRIM_ALPHA["light" if t.get("light") else "dark"]
        img = Image.blend(img, Image.new("RGB", (W, H), base), a)
        out = os.path.join(HERE, f"{name}.jpg")
        img.save(out, quality=87)
        kb = os.path.getsize(out) // 1024
        made.append(name)
        print(f"[ok] {name}.jpg  {kb} KB  scrim={a}")
    if not made:
        raise SystemExit("一张都没生成——检查 raw/ 文件名是否与主题名一致："
                         + "、".join(THEMES))


if __name__ == "__main__":
    main()
