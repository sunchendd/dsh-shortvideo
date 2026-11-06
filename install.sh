#!/usr/bin/env bash
# shortvideo 一键安装/更新脚本（macOS 优先，Linux/WSL 兼容）
#
#   ./install.sh               # 建仓库根 .venv + 装依赖（Pillow/edge-tts/imageio-ffmpeg）+ 字体检查 + 冒烟
#   ./install.sh --no-deps     # 只做检查，不建 venv / 不装依赖
#   ./install.sh --no-smoke    # 跳过 --preview 冒烟
#   ./install.sh --sync-skills # （可选）把 skills/ 同步到 ~/.dsh/skills，暴露给 DSH 会话技能系统
#   DSH_SKILLS_DIR=/path ./install.sh --sync-skills
#
# 主链路（dsh-plugins/reports/02-architecture.md §6.3）：仓库直跑 + DSH 插件反代。
# 本脚本默认只把仓库自身配置好（.venv + 依赖 + 字体 + 冒烟），不再往 ~/.dsh/skills
# 拷贝副本——想用会话技能系统时显式加 --sync-skills，改代码永远回仓库改。
# 做的事：
#   1) 在仓库根建 .venv 并装 requirements.txt（Pillow / edge-tts / imageio-ffmpeg）
#   2) 按跨平台候选表检查中文字体（macOS 系统字体应直接命中；缺了给 brew/apt 建议）
#   3) 用 --preview 跑一条最小样例，真实渲染出预览帧（不是只起服务）
#   4) --sync-skills 时才同步 skills/shortvideo 与角色技能到 <skills_dir>
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$REPO_DIR/skills/shortvideo"
VENV="$REPO_DIR/.venv"
PIP_INDEX="${SHORTVIDEO_PIP_INDEX:-}"
DO_DEPS=1
DO_SMOKE=1
DO_SYNC=0
# 角色技能（纯提示词，无依赖）：创意总监 / 短视频大师 / 一张图总结 / AI 画室等
ROLE_SKILLS=(xhs-creative-director xhs-art-director shortvideo-master one-image-summary ai-art-studio ui-ux-pro-max brand banner-design design-system)

while [ $# -gt 0 ]; do
  case "$1" in
    --no-deps) DO_DEPS=0; DO_SMOKE=0 ;;
    --no-smoke) DO_SMOKE=0 ;;
    --sync-skills) DO_SYNC=1 ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "未知参数: $1"; exit 2 ;;
  esac
  shift
done

PY_BIN="${PYTHON:-python3}"
if ! command -v "$PY_BIN" >/dev/null 2>&1; then
  echo "[x] 找不到 python3。macOS: brew install python3（或从 python.org 安装）"; exit 1
fi

if [ "$DO_DEPS" = "1" ]; then
  if [ ! -x "$VENV/bin/python" ]; then
    echo "==> 建 venv：$VENV"
    "$PY_BIN" -m venv "$VENV"
  fi
  echo "==> 安装依赖（requirements.txt：Pillow / edge-tts / imageio-ffmpeg）"
  if [ -n "$PIP_INDEX" ]; then
    "$VENV/bin/pip" install -q -i "$PIP_INDEX" -r "$SRC_DIR/requirements.txt"
  else
    "$VENV/bin/pip" install -q -r "$SRC_DIR/requirements.txt"
  fi
  "$VENV/bin/python" - <<'PY'
import PIL, edge_tts, imageio_ffmpeg
print(f"    Pillow {PIL.__version__} / edge-tts {getattr(edge_tts,'__version__','?')} / "
      f"ffmpeg {imageio_ffmpeg.get_ffmpeg_exe()}")
PY
fi
VENV_PY="$VENV/bin/python"
if [ ! -x "$VENV_PY" ]; then VENV_PY="$PY_BIN"; fi

echo "==> 准备配音缓存目录"
# edge-tts 是唯一的外部网络依赖。网络/代理不可用时，没有缓存就只能出静音片，
# 所以缓存默认放在仓库根的 .audiocache/，安装时建好并检查可用性。
AUDIO_CACHE="$REPO_DIR/.audiocache"
mkdir -p "$AUDIO_CACHE"
if ls "$AUDIO_CACHE"/*.wav >/dev/null 2>&1; then
  n=$(ls "$AUDIO_CACHE"/*.wav 2>/dev/null | wc -l | tr -d ' ')
  echo "    已有 $n 条配音缓存（断网也能重渲）"
else
  echo "    缓存为空：首次出片需要能连 speech.platform.bing.com"
fi

echo "==> 检查中文字体（按 runtime._FONT_CANDIDATES 跨平台候选表）"
FONT_OUT="$("$VENV_PY" -c "import sys; sys.path.insert(0, '$SRC_DIR/tools'); \
from shortvideo import runtime as R; print(R.font_info())" 2>&1)" && {
  echo "    命中: $FONT_OUT"
} || {
  echo "    [!] 没找到可用字体，字幕会变豆腐块。建议："
  echo "        macOS: brew install font-noto-cjk"
  echo "               或显式指定：export SV_FONT=\"/System/Library/Fonts/Hiragino Sans GB.ttc\""
  echo "        Linux: sudo apt-get install -y fonts-wqy-zenhei   # 或 fonts-noto-cjk"
}

if [ "$DO_SYNC" = "1" ]; then
  SKILLS_DIR="${DSH_SKILLS_DIR:-$HOME/.dsh/skills}"
  DEST_DIR="$SKILLS_DIR/shortvideo"
  echo "==> 同步技能代码：$SRC_DIR -> $DEST_DIR"
  mkdir -p "$DEST_DIR"
  if command -v rsync >/dev/null 2>&1; then
    # --delete 但保留编辑器与示例（ui/ examples/ sv 不在 skills/shortvideo 下），
    # 并保留目标目录里已存在的 .venv / tts_cache
    rsync -a --delete --exclude '.venv' --exclude '__pycache__' --exclude 'tts_cache' \
          --exclude 'ui' --exclude 'examples' --exclude 'sv' \
          "$SRC_DIR/" "$DEST_DIR/"
  else
    (cd "$SRC_DIR" && tar -cf - --exclude '.venv' --exclude '__pycache__' --exclude 'tts_cache' .) \
      | (cd "$DEST_DIR" && tar -xf -)
  fi

  echo "==> 同步角色技能：${ROLE_SKILLS[*]}"
  DRIFT=0
  for role in "${ROLE_SKILLS[@]}"; do
    [ -d "$REPO_DIR/skills/$role" ] || continue
    # 漂移检测：装好的 skill 若被直接改过（而不是改仓库副本），同步会把它冲掉。
    if [ -f "$SKILLS_DIR/$role/SKILL.md" ] && [ -f "$REPO_DIR/skills/$role/SKILL.md" ] \
       && ! cmp -s "$SKILLS_DIR/$role/SKILL.md" "$REPO_DIR/skills/$role/SKILL.md"; then
      if grep -qxF "$(cat "$REPO_DIR/skills/$role/SKILL.md")" "$SKILLS_DIR/$role/SKILL.md" 2>/dev/null; then
        :
      else
        DRIFT=1
        echo "    [!] $role/SKILL.md 与仓库不一致，已备份为 SKILL.md.bak（今后请改仓库副本）"
        cp -f "$SKILLS_DIR/$role/SKILL.md" "$SKILLS_DIR/$role/SKILL.md.bak"
      fi
    fi
    mkdir -p "$SKILLS_DIR/$role"
    if command -v rsync >/dev/null 2>&1; then
      rsync -a --delete --exclude '__pycache__' "$REPO_DIR/skills/$role/" "$SKILLS_DIR/$role/"
    else
      cp -r "$REPO_DIR/skills/$role/." "$SKILLS_DIR/$role/"
    fi
    echo "    $SKILLS_DIR/$role"
  done
  if [ "$DRIFT" = "1" ]; then
    echo "    注意：检测到直接改装的副本，已覆盖。角色 skill 的正确改法是"
    echo "          编辑仓库 skills/<role>/SKILL.md 后重跑 install.sh --sync-skills"
  fi

  echo "==> 同步编辑器与示例：$REPO_DIR/ui -> $DEST_DIR/ui"
  mkdir -p "$DEST_DIR/ui" "$DEST_DIR/examples"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete --exclude '__pycache__' "$REPO_DIR/ui/" "$DEST_DIR/ui/"
  else
    cp -r "$REPO_DIR/ui/." "$DEST_DIR/ui/"
  fi
  # 只拷配置（content.json / oneimage-*.json），不拷出片产物
  cp -f "$REPO_DIR"/examples/*.content.json "$DEST_DIR/examples/" 2>/dev/null || true
  cp -f "$REPO_DIR"/examples/oneimage-*.json "$DEST_DIR/examples/" 2>/dev/null || true
  cp -f "$REPO_DIR/sv" "$DEST_DIR/sv" && chmod +x "$DEST_DIR/sv"
  mkdir -p "$HOME/.local/bin"
  ln -sf "$DEST_DIR/sv" "$HOME/.local/bin/sv"
fi

if [ "$DO_SMOKE" = "1" ]; then
  echo "==> 冒烟测试（make.py --preview，真实渲染预览帧，数秒）"
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP"' EXIT
  cp "$SRC_DIR/topics-content/sorting.content.json" "$TMP/content.json"
  ( cd "$TMP" && "$VENV_PY" "$REPO_DIR/skills/shortvideo/tools/make.py" \
      --content content.json --topic sorting --out out/smoke.mp4 --preview --no-bgm ) \
      | sed 's/^/    /'
  ls "$TMP"/build/preview/*.png >/dev/null 2>&1 \
    && ls "$TMP"/build/preview/*.png | head -3 | sed 's/^/    预览帧: /' \
    || { echo "[x] 冒烟没有产出预览帧"; exit 1; }
fi

cat <<EOF

✅ 安装完成

  仓库       : ${REPO_DIR}（主链路：仓库直跑 + DSH 插件反代，无副本漂移）
  Python     : ${VENV_PY}（sv / verify.sh 会自动选到它）
  冒烟       : $( [ "$DO_SMOKE" = "1" ] && echo "已渲染真实预览帧 ✅" || echo "已跳过" )

打开剪辑台（推荐）：
  ./sv                      # 启动后浏览器打开 http://127.0.0.1:8099
  ./sv list                 # 列出项目
  ./sv new "为什么飞机窗户是圆的"
  ./sv export <slug>

DSH 侧边栏插件：
  dsh-plugin/ 目录以 link: 装进 desktop profile 后，侧边栏「短视频」直接打开工作台，
  见 dsh-plugin/README.md（macOS 指引，DSH_HOME=$HOME/.dsh）。
EOF
