#!/usr/bin/env bash
# 一键全验：把 14 道门禁串起来跑，任何一道红就非 0 退出。
#
# 为什么需要它：单条片子要验的项太多，靠记忆逐条敲命令必然漏；
# 而且漏掉的那道恰好是最容易出问题的那道（静默裁字、缺 AI 标注都是这么漏的）。
#
#   ./verify.sh                    # 全库
#   ./verify.sh short-09           # 只验名字以 short-09 开头的
#   ./verify.sh --no-slow          # 跳过慢的（抽帧类 / 界面自检）
#
# 退出码：0 = 全部通过；1 = 有门禁失败（末尾会列出失败的项）

set -uo pipefail
cd "$(dirname "$0")"

# 解释器探测：与 sv 同一条链（哪个装了依赖用哪个）。
# 优先级：PY（显式覆盖，兼容既有调用方）> SV_PY > 仓库 .venv > 相邻/家目录 shortvideo-lab/.venv > python3。
# 探针语义：能 import PIL 且（有 imageio_ffmpeg 或 系统 ffmpeg 在 PATH）——
# macOS 上系统 python3 + brew ffmpeg 也算可用；探针不过的候选直接跳过。
ROOT="$(pwd)"
pick_py() {
  local c
  for c in "${PY:-}" "${SV_PY:-}" "$ROOT/.venv/bin/python" "$ROOT/../shortvideo-lab/.venv/bin/python" \
           "$HOME/shortvideo-lab/.venv/bin/python" python3; do
    [ -n "$c" ] || continue
    command -v "$c" >/dev/null 2>&1 || [ -x "$c" ] || continue
    if "$c" -c 'import PIL, shutil, importlib.util, sys; sys.exit(0 if importlib.util.find_spec("imageio_ffmpeg") or shutil.which("ffmpeg") else 1)' >/dev/null 2>&1; then
      echo "$c"; return 0
    fi
  done
  echo "python3"
}
PY="$(pick_py)"
echo "解释器: ${PY}（探测链：PY > SV_PY > 仓库.venv > shortvideo-lab > python3）"
TOOLS=skills/shortvideo/tools
DIR=examples
ONLY=""
SLOW=1

for a in "$@"; do
  case "$a" in
    --no-slow) SLOW=0 ;;
    -*) echo "未知参数 $a"; exit 2 ;;
    *) ONLY="$a" ;;
  esac
done

FAILED=()
run() {  # run <名字> <命令...>
  local name="$1"; shift
  printf '%-22s' "$name"
  local out
  if out=$("$@" 2>&1); then
    echo "✅"
    [[ -n "${VERBOSE:-}" ]] && echo "$out"
  else
    echo "❌"
    echo "$out" | tail -12 | sed 's/^/    /'
    FAILED+=("$name")
  fi
}

# 只验单条时，给支持 --only 的工具传参
if [[ -n "$ONLY" ]]; then
  run "清单+总分"    $PY $TOOLS/score.py --content "$(ls $DIR/$ONLY*.content.json | head -1)"
else
  run "清单+总分"    bash -c "for f in $DIR/*.content.json; do $PY $TOOLS/score.py --content \"\$f\" >/dev/null || { echo \"FAIL \$f\"; exit 1; }; done"
fi
run "图形事实链"    $PY $TOOLS/graphicaudit.py --dir $DIR
run "文档完整度"    $PY $TOOLS/brief.py --dir $DIR
run "发布可行性"    $PY $TOOLS/publishcheck.py --dir $DIR
run "长短版一致"    $PY $TOOLS/paircheck.py --dir $DIR
run "响度一致"      $PY $TOOLS/loudaudit.py --dir $DIR
run "配音情绪"      $PY $TOOLS/voiceaudit.py --dir $DIR
run "封面可读性"    $PY $TOOLS/coveraudit.py --dir $DIR/out

if [[ "$SLOW" == "1" ]]; then
  # 单条模式必须把 --video 传进去，否则 `./verify.sh short-09` 会扫全库跑 3 分钟
  if [[ -n "$ONLY" ]]; then
    MP4=$(ls $DIR/out/$ONLY*/"$ONLY"*.mp4 2>/dev/null | head -1)
    run "前3秒留人" $PY $TOOLS/hookaudit.py --video "${MP4:-/dev/null}"
    run "画面体检"  $PY $TOOLS/qa.py --video "${MP4:-/dev/null}" --fps 4
  else
    run "前3秒留人" $PY $TOOLS/hookaudit.py --dir $DIR
    run "画面体检"  $PY $TOOLS/qa.py --dir $DIR --fps 4
  fi
fi

# 界面自检：需要 Chrome + 一个端口，跑 ~40 秒，所以只在全量模式下跑。
# 检查的是"改了没生效"那一类（选择器写错、UI 变了磁盘没变、撤销丢镜头）。
if [[ "$SLOW" == "1" && -z "$ONLY" ]]; then
  if command -v node >/dev/null 2>&1; then
    run "界面自检" node ui/tools/selftest.js --port 8124
  else
    printf '%-22s' "界面自检"; echo "⏭  没有 node，跳过"
  fi
fi

# 视频工作台 · 指令解析器门禁：纯规则自测，很快，任何模式都跑。
run "指令解析自检" $PY ui/media_nl.py --selftest
run "剪辑台指令自检" $PY ui/project_nl.py --selftest

# htmlfx 动效引擎门禁：模板 → 生成 → headless Chrome 截 3 帧 → 验 PNG。
# 没有 Chrome/node 时如实 SKIP（fx 镜头导出时也会给出同样的提示），不算失败。
if [[ -z "$ONLY" ]]; then
  printf '%-22s' "htmlfx 自检"
  OUT_HTMLFX=$($PY $TOOLS/shortvideo/htmlfx.py --selftest 2>&1)
  case "$OUT_HTMLFX" in
    PASS*) echo "✅ ($OUT_HTMLFX)" ;;
    SKIP*) echo "⏭  $OUT_HTMLFX" ;;
    *)     echo "❌"; echo "$OUT_HTMLFX" | tail -6 | sed 's/^/    /'; FAILED+=("htmlfx 自检") ;;
  esac
fi

if [[ -n "$ONLY" ]]; then
  run "总检(checklist)" $PY $TOOLS/checklist.py --dir $DIR --only "$ONLY"
else
  run "总检(checklist)" $PY $TOOLS/checklist.py --dir $DIR
fi

echo
if [[ ${#FAILED[@]} -eq 0 ]]; then
  echo "全部通过 ✅"
  exit 0
fi
echo "未通过 ${#FAILED[@]} 项：${FAILED[*]}"
exit 1
