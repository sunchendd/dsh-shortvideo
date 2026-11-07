#!/usr/bin/env bash
# 生成 E2E 测试夹具（小视频 / 假文本 / 参考图 / 批量小片）。
# 幂等：已存在且非空就跳过。用法：bash tests/fixtures/make-fixtures.sh
set -e
cd "$(dirname "$0")"
ROOT="$(cd ../.. && pwd)"
FF=${FF:-${FF:-$(command -v ffmpeg || echo /opt/homebrew/bin/ffmpeg)}}

# 1) 红绿两段 1s 素材（素材库/剪辑矩阵的主力夹具）
[ -s red.mp4 ]  || "$FF" -y -loglevel error -f lavfi -i "color=c=red:size=240x136:duration=1"   -pix_fmt yuv420p red.mp4
[ -s green.mp4 ]|| "$FF" -y -loglevel error -f lavfi -i "color=c=green:size=240x136:duration=1" -pix_fmt yuv420p green.mp4
# 2) 假 mp4（内容坏）与纯文本（服务端必拒 → 上传失败行夹具）
[ -s broken.mp4 ] || printf 'not a video' > broken.mp4
[ -s broken.txt ] || printf 'not a video' > broken.txt
# 3) 向导图片模式的风格参考图（需要 Pillow）
[ -s ref_style.png ] || "$ROOT/.venv/bin/python" - <<'PY'
from PIL import Image, ImageDraw
im = Image.new('RGB', (200, 200), '#2B6CB0')
d = ImageDraw.Draw(im)
d.rectangle([40, 40, 160, 160], fill='#F6AD55')
im.save('ref_style.png')
print('ref_style.png 生成')
PY
# 4) 批量小片 lazy_01..60（懒加载/上传队列的规模夹具）
need=0
for i in $(seq 1 60); do [ -s "lazy_$(printf %02d $i).mp4" ] || { need=1; break; }; done
if [ "$need" = 1 ]; then
  for i in $(seq 1 60); do cp green.mp4 "lazy_$(printf %02d $i).mp4"; done
fi
echo "夹具就绪：$(ls *.mp4 *.txt *.png 2>/dev/null | wc -l | tr -d ' ') 个文件"
