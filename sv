#!/usr/bin/env bash
# shortvideo 命令行入口
#
#   sv                 启动剪辑台（默认 8099）
#   sv app --port 8100  指定端口
#   sv list            列出所有项目
#   sv new "标题"       新建一条（五句话可留空，进剪辑台再写）
#   sv export <slug>   导出成片
#   sv qa <slug>       跑质检
#   sv status [slug]   五道工序状态（script/render/assets/qa/deliver）
#   sv run <slug>      缺哪步跑哪步，跑到 deliver（写 agent.log）
#   sv report <slug>   人话门禁报告（写 report.md）
#   sv check           跑全仓门禁（verify.sh）
#
# 设计原则：这个脚本只做"入口"，所有逻辑都在 python 里，
# 免得命令行和界面各写一套规则。
set -euo pipefail

SELF="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${SV_ROOT:-$SELF}"
# 解释器：SV_PY > 仓库 .venv > 相邻的 shortvideo-lab/.venv（本机开发布局）> python3。
# 关键不是"哪个存在"，而是"哪个装了依赖"——之前只看路径存在，
# 结果落到系统 python3，跑 sv export 直接报缺依赖，而 .venv 明明就在隔壁。
# 探针语义：能 import PIL 且（有 imageio_ffmpeg 或 系统 ffmpeg 在 PATH）——
# macOS 上系统 python3 + brew ffmpeg 也算可用（ffmpeg 取用有两级回退）。
pick_py() {
  local c
  for c in "${SV_PY:-}" "$ROOT/.venv/bin/python" "$ROOT/../shortvideo-lab/.venv/bin/python" \
           "$HOME/shortvideo-lab/.venv/bin/python" python3; do
    [ -n "$c" ] || continue
    command -v "$c" >/dev/null 2>&1 || [ -x "$c" ] || continue
    if "$c" -c 'import PIL, shutil, importlib.util, sys; sys.exit(0 if importlib.util.find_spec("imageio_ffmpeg") or shutil.which("ffmpeg") else 1)' >/dev/null 2>&1; then echo "$c"; return 0; fi
  done
  echo "python3"
}
PY="$(pick_py)"

cmd="${1:-app}"
shift || true

case "$cmd" in
  app|serve|ui)
    port=8099
    while [ $# -gt 0 ]; do
      case "$1" in
        --port) port="$2"; shift 2 ;;
        *) shift ;;
      esac
    done
    echo "剪辑台： http://127.0.0.1:$port"
    exec "$PY" "$ROOT/ui/preview.py" --port "$port"
    ;;
  list)
    "$PY" - "$ROOT" <<'PY'
import glob, json, os, sys
root = sys.argv[1]
rows = []
for p in sorted(glob.glob(os.path.join(root, "examples", "short-*.content.json"))) + \
        sorted(glob.glob(os.path.join(root, "examples", "*.content.json"))):
    slug = os.path.basename(p).replace(".content.json", "")
    if slug.startswith("short-") and slug in [r[0] for r in rows]:
        continue
    try:
        cfg = json.load(open(p, encoding="utf-8"))
    except Exception:
        continue
    dur = sum(float(s.get("min_dur") or 0) for s in cfg.get("shots") or [])
    mp4 = os.path.join(root, "examples", "out", slug, f"{slug}.mp4")
    title = cfg.get("title") or cfg.get("publish_title") or slug
    rows.append((slug, title, round(dur, 1), os.path.exists(mp4)))
seen, out = set(), []
for r in rows:
    if r[0] in seen:
        continue
    seen.add(r[0]); out.append(r)
print(f"{len(out)} 条项目")
for slug, title, dur, has in out:
    print(f"  {'●' if has else '○'} {slug:<28} {dur:>5.1f}s  {title}")
PY
    ;;
  new)
    title="${1:-}"
    if [ -z "$title" ]; then
      read -r -p "标题: " title
    fi
    shift || true
    tmp=$(mktemp)
    if [ $# -gt 0 ]; then
      printf '%s\n' "$@" > "$tmp"
    elif [ -t 0 ]; then
      echo "输入 3~5 句话（每行一句，空行结束）："
      n=0
      while [ $n -lt 5 ]; do
        read -r -p "  $((n+1)). " line || break
        [ -z "$line" ] && break
        printf '%s\n' "$line" >> "$tmp"
        n=$((n+1))
      done
    else
      cat > "$tmp"
    fi
    "$PY" - "$ROOT" "$title" "$(cat "$tmp")" <<'PY'
import json, os, sys, urllib.request
root, title, raw = sys.argv[1], sys.argv[2], sys.argv[3]
lines = [l.strip() for l in raw.splitlines() if l.strip()]
if len(lines) < 3:
    raise SystemExit(f"[x] 至少 3 句口播，现在只有 {len(lines)} 句。"
                     "（每行一句：钩子 / 规则 / 原理 / 高潮 / 实战）")
port = os.environ.get("SV_PORT", "8099")
body = json.dumps({"title": title, "lines": lines}).encode()
try:
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/project/new",
                                 data=body, headers={"Content-Type": "application/json"})
    d = json.loads(urllib.request.urlopen(req, timeout=20).read())
    slug = d.get("slug")
    print(f"已建项目 {slug}（{len(lines)} 句）")
    print(f"  打开 http://127.0.0.1:{port}/app/#{slug}")
except Exception as e:
    msg = getattr(e, "read", lambda: b"")()
    raise SystemExit(f"[x] 创建失败：{msg.decode()[:200] if msg else e}\n"
                     "    需要先启动剪辑台：sv app")
PY
    rm -f "$tmp"
    ;;
  export)
    slug="${1:?用法: sv export <slug>}"
    "$PY" "$ROOT/ui/preview.py" --export "$slug"
    ;;
  qa)
    slug="${1:?用法: sv qa <slug>}"
    ( cd "$ROOT" && ./verify.sh "$slug" )
    ;;
  check)
    ( cd "$ROOT" && ./verify.sh --no-slow )
    ;;
  status)
    # 五道工序状态：script/render/assets/qa/deliver。slug 省略 = 全部项目一行一条。
    "${PY}" - "$ROOT" "${1:-}" <<'PY'
import importlib, json, os, sys
root = sys.argv[1]
sys.path.insert(0, os.path.join(root, "ui"))
os.environ.setdefault("SV_ROOT", root)
import preview as P  # noqa: E402  （复用服务端同一套工序推导，不另写规则）
if sys.argv[2]:
    st, _ = P._stage_status(sys.argv[2])
    print(json.dumps({"slug": sys.argv[2], "stages": st}, ensure_ascii=False))
    raise SystemExit(0)
slugs = P._slug_list()
print(f"{len(slugs)} 条项目（●=成片 已有）")
for slug in slugs:
    st, detail = P._stage_status(slug)
# 标记文件存在 ≠ 完成：qa/deliver 失败也会留 .qa.json/.deliver.json，
# 里面 ok:false —— 这种要重跑（sv run 的承诺是"跑到为止"，不是"跳过失败"）
for k in ("qa", "deliver"):
    if st.get(k) and isinstance(detail.get(k), dict) and detail[k].get("ok") is False:
        st[k] = False
    marks = " ".join(("✓" if st[k] else "·") for k in ("script", "render", "assets", "qa", "deliver"))
    done = sum(st.values())
    print(f"  {'●' if st['render'] else '○'} {slug:<30} [{marks}]  {done}/5")
PY
    ;;
  run)
    # 把一条片子跑到指定工序（默认 deliver）：缺哪步跑哪步，幂等可重入。
    # 每步日志同步追加到 examples/out/<slug>/agent.log —— 看板/人都可 tail。
    slug="${1:?用法: sv run <slug> [到哪步] }"
    upto="${2:-deliver}"
    order="script render assets qa deliver"
    case "$upto" in script|render|assets|qa|deliver) ;; *) echo "[x] 工序名不对：$order"; exit 2 ;; esac
    "${PY}" - "$ROOT" "$slug" "$upto" <<'PY'
import importlib, json, os, subprocess, sys
root, slug, upto = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, os.path.join(root, "ui"))
os.environ.setdefault("SV_ROOT", root)
import preview as P  # noqa: E402
order = ["script", "render", "assets", "qa", "deliver"][: "script render assets qa deliver".split().index(upto) + 1]
st, detail = P._stage_status(slug)
# 标记文件存在 ≠ 完成：qa/deliver 失败也会留 .qa.json/.deliver.json，
# 里面 ok:false —— 这种要重跑（sv run 的承诺是"跑到为止"，不是"跳过失败"）
for k in ("qa", "deliver"):
    if st.get(k) and isinstance(detail.get(k), dict) and detail[k].get("ok") is False:
        st[k] = False
log_path = os.path.join(P.OUT, slug, "agent.log")
os.makedirs(os.path.dirname(log_path), exist_ok=True)
def log(msg):
    line = msg if msg.endswith("\n") else msg + "\n"
    sys.stdout.write(line); sys.stdout.flush()
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(line)
log(f"===== sv run {slug} → {upto} · {__import__('datetime').datetime.now():%m-%d %H:%M:%S} =====")
if not any(st.values()) and not os.path.exists(os.path.join(P.EX, f"{slug}.content.json")):
    raise SystemExit(f"[x] 没有 {slug} 的 content.json。先 sv new / 让 agent 写脚本（script 工序需要 brief.json 或现成 content.json）")
rc = 0
for stage in order:
    if st.get(stage):
        log(f"[skip] {stage} 已完成")
        continue
    log(f"[run ] {stage} …")
    ok, tail = P._run_stage(slug, stage)
    log(tail.strip() + "\n" if tail.strip() else "")
    if ok:
        log(f"[ ok ] {stage}")
    else:
        log(f"[FAIL] {stage} —— 修复提示：qa/lint 类失败先 sv report 看人话原因；"
            "TTS 抖动重跑一次即好；配音降级必须 make.py --clean 重跑")
        rc = 1
        break
raise SystemExit(rc)
PY
    ;;
  report)
    # 人话门禁报告：score / qa / hookaudit / publishcheck 逐项 ✓✗ + 原因，
    # 同时写 examples/out/<slug>/report.md（看板可直接展示）。
    slug="${1:?用法: sv report <slug>}"
    "${PY}" - "$ROOT" "$slug" <<'PY'
import json, os, subprocess, sys
root, slug = sys.argv[1], sys.argv[2]
PYEXE = sys.executable
ex = os.path.join(root, "examples")
content = os.path.join(ex, f"{slug}.content.json")
mp4 = os.path.join(ex, "out", slug, f"{slug}.mp4")
if not os.path.exists(content):
    raise SystemExit(f"[x] 缺 {content}")
tools = os.path.join(root, "skills", "shortvideo", "tools")
rows = []
def run(name, cmd):
    r = subprocess.run(cmd, cwd=root, capture_output=True, text=True)
    out = (r.stdout or "") + (r.stderr or "")
    ok = r.returncode == 0
    rows.append((name, ok, out))
    return ok
run("score 爆款分", [PYEXE, os.path.join(tools, "score.py"), "--content", content,
                    "--video", mp4] + (["--video", mp4] if os.path.exists(mp4) else []))
run("发布可行性", [PYEXE, os.path.join(tools, "publishcheck.py"), "--content", content])
run("前3秒留人", [PYEXE, os.path.join(tools, "hookaudit.py"), "--video", mp4] if os.path.exists(mp4)
    else ["true"])
run("画面体检", [PYEXE, os.path.join(tools, "qa.py"), "--video", mp4, "--fps", "4"] if os.path.exists(mp4)
    else ["true"])
lines = [f"# 门禁报告 · {slug}", ""]
allok = True
for name, ok, out in rows:
    mark = "✅" if ok else "❌"
    lines.append(f"## {mark} {name}")
    tail = "\n".join(out.strip().splitlines()[-14:])
    lines += ["```", tail or "（无输出）", "```", ""]
    allok = allok and ok
lines.insert(1, f"**总判定：{'GO 可发布' if allok else 'NO-GO 有红项（看上面原因）'}**")
md = "\n".join(lines)
out_path = os.path.join(ex, "out", slug, "report.md")
os.makedirs(os.path.dirname(out_path), exist_ok=True)
open(out_path, "w", encoding="utf-8").write(md)
print(md)
print(f"\n[ok] 报告已写 {out_path}")
raise SystemExit(0 if allok else 1)
PY
    ;;
  *)
    sed -n '2,13p' "$0"
    exit 1
    ;;
esac
