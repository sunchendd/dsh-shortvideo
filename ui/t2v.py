# ============================================================
# AI 文生视频（RunComfy CLI 桥）
# ------------------------------------------------------------
# 把一句话 prompt 变成一条真实 AI 生成视频，完成后自动进素材池。
#
# 外呼通道只有一条：runcomfy CLI（模型在 RunComfy 云端跑，本机零 GPU）。
# 铁律（AGENTS.md）：没登录 / CLI 缺失必须显式报错终止，绝不静默降级。
#
# 设计：
#   - 任务状态落盘 media/t2v/jobs/<id>.json + <id>.log，服务重启后历史还在；
#   - 生成子进程 start_new_session 脱离，取消走 killpg(SIGINT)——CLI 收到
#     中断会先取消远端请求再退出；
#   - 完成后取输出目录里最大的视频文件，走 _media_register 进素材池
#     （media/files），前端素材库/剪辑时间线立刻可用，零新文件路由。
# ============================================================

import json
import os
import random
import re
import shutil
import subprocess
import threading
import time

# ---- 模型目录（与 ai-video-generation skill 的路由表一致）----
# accepts：该模型 input schema 吃哪些参数，多余参数一律不传（避免 schema 65）。
MODELS = {
    "happyhorse-1-0": {
        "endpoint": "happyhorse/happyhorse-1-0/text-to-video",
        "label": "HappyHorse 1.0（默认 · Arena #1 · 自带音效）",
        "accepts": ["duration", "aspect_ratio", "resolution", "seed"],
        "default_duration": 8, "max_duration": 15,
    },
    "seedance-v2-pro": {
        "endpoint": "bytedance/seedance-v2/pro",
        "label": "Seedance v2 Pro（多参考 · 电影感 · 自带音效）",
        "accepts": ["duration", "aspect_ratio", "seed"],
        "default_duration": 10, "max_duration": 12,
    },
    "seedance-v2-fast": {
        "endpoint": "bytedance/seedance-v2/fast",
        "label": "Seedance v2 Fast（同上 · 快版）",
        "accepts": ["duration", "aspect_ratio", "seed"],
        "default_duration": 10, "max_duration": 12,
    },
    "kling-3-0-4k": {
        "endpoint": "kling/kling-3.0/4k/text-to-video",
        "label": "Kling 3.0 4K（终极画质 · 贵）",
        "accepts": ["duration", "aspect_ratio", "seed"],
        "default_duration": 5, "max_duration": 10,
    },
    "kling-2-6-pro": {
        "endpoint": "kling/kling-2-6/pro/text-to-video",
        "label": "Kling 2.6 Pro（上一代 · 便宜些）",
        "accepts": ["duration", "aspect_ratio", "seed"],
        "default_duration": 5, "max_duration": 10,
    },
    "wan-2-7": {
        "endpoint": "wan-ai/wan-2-7/text-to-video",
        "label": "Wan 2.7（开源旗舰 · 支持 audio_url 对口型）",
        "accepts": ["duration", "seed"],
        "default_duration": 5, "max_duration": 10,
    },
}
DEFAULT_MODEL = "happyhorse-1-0"
ASPECTS = ("16:9", "9:16", "1:1", "4:3", "21:9")
RESOLUTIONS = ("720p", "1080p")
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".avi"}

# ---- 由 preview.configure() 注入 ----
_MEDIA_ROOT = None          # .../media
_JOBS_DIR = None            # .../media/t2v/jobs
_media_register = None      # preview._media_register（完成后进素材池）
_lock = threading.Lock()
_pids = {}                  # job_id -> Popen（本进程拉起的）
_poller = None
_status_cache = {"at": 0.0, "data": None}


def configure(media_root, media_register):
    """preview.py 启动时调用一次：注入路径与素材池注册函数，并启动轮询线程。"""
    global _MEDIA_ROOT, _JOBS_DIR, _media_register, _poller
    _MEDIA_ROOT = media_root
    _JOBS_DIR = os.path.join(media_root, "t2v", "jobs")
    _media_register = media_register
    os.makedirs(_JOBS_DIR, exist_ok=True)
    with _lock:
        if _poller is None or not _poller.is_alive():
            _poller = threading.Thread(target=_poll_loop, daemon=True, name="t2v-poller")
            _poller.start()


# ---------------------------------------------------------------- CLI 定位与登录

def _cli_argv():
    """runcomfy CLI 的 argv 前缀；找不到返回 None（显式报错，绝不静默降级）。
    Electron 宿主的 PATH 常缺 homebrew：绝对路径候选 + npx 兜底。"""
    override = os.environ.get("RUNCOMFY_BIN", "").strip()
    for candidate in [override, shutil.which("runcomfy") or "",
                      "/opt/homebrew/bin/runcomfy", "/usr/local/bin/runcomfy",
                      os.path.expanduser("~/.npm-global/bin/runcomfy")]:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return [candidate]
    npx = shutil.which("npx") or "/opt/homebrew/bin/npx"
    if os.path.isfile(npx):
        return [npx, "-y", "@runcomfy/cli"]
    return None


def _run_cli(args, timeout=25):
    """跑一条查询类 CLI 命令，返回 (returncode, stdout, stderr)。"""
    argv = _cli_argv()
    if argv is None:
        return 127, "", "runcomfy CLI 未找到（npm i -g @runcomfy/cli）"
    try:
        p = subprocess.run(argv + args, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout or "", p.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", "CLI 超时"
    except OSError as e:
        return 126, "", f"CLI 执行失败：{e}"


def _cli_status():
    """登录态 + 余额，30s 缓存（每次轮询都 spawn 太重）。"""
    now = time.time()
    if now - _status_cache["at"] < 30 and _status_cache["data"] is not None:
        return _status_cache["data"]
    cli = _cli_argv()
    data = {"cli": (cli or ["runcomfy"])[0], "cli_found": cli is not None,
            "logged_in": False, "account": None, "balance": None}
    if cli is not None:
        rc, out, _err = _run_cli(["whoami", "--output", "json"])
        if rc == 0:
            data["logged_in"] = True
            try:
                who = json.loads(out)
                data["account"] = who.get("user") or who.get("email") or who.get("id") or "已登录"
            except Exception:  # noqa: BLE001
                data["account"] = "已登录"
            rc2, out2, _e2 = _run_cli(["balance", "--output", "json"])
            if rc2 == 0:
                try:
                    bal = json.loads(out2)
                    data["balance"] = bal.get("balance", bal.get("credits", bal))
                except Exception:  # noqa: BLE001
                    pass
    _status_cache["at"] = time.time()
    _status_cache["data"] = data
    return data


# ---------------------------------------------------------------- 任务落盘

def _job_path(jid):
    return os.path.join(_JOBS_DIR, jid + ".json")


def _job_load(jid):
    try:
        with open(_job_path(jid), encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return None


def _job_save(job):
    tmp = _job_path(job["id"]) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(job, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _job_path(job["id"]))


def jobs_list():
    out = []
    if _JOBS_DIR and os.path.isdir(_JOBS_DIR):
        for f in os.listdir(_JOBS_DIR):
            if f.endswith(".json"):
                j = _job_load(f[:-5])
                if j:
                    out.append(j)
    out.sort(key=lambda j: j.get("created", ""), reverse=True)
    return out


# ---------------------------------------------------------------- 生成主流程

def _validate_params(model_id, body):
    m = MODELS.get(model_id)
    if m is None:
        raise ValueError(f"未知模型 {model_id!r}；可选：{', '.join(MODELS)}")
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("prompt 不能为空：一句话说清主体、动作、场景（音效可直接写 Audio: …）")
    if len(prompt) > 4000:
        raise ValueError("prompt 太长（>4000 字符）")
    params = {}
    if "duration" in m["accepts"]:
        try:
            dur = int(body.get("duration") or m["default_duration"])
        except (TypeError, ValueError):
            dur = m["default_duration"]
        params["duration"] = max(3, min(dur, m["max_duration"]))
    if "aspect_ratio" in m["accepts"]:
        ar = str(body.get("aspect_ratio") or "9:16")
        if ar not in ASPECTS:
            raise ValueError(f"aspect_ratio 只支持 {'/'.join(ASPECTS)}")
        params["aspect_ratio"] = ar
    if "resolution" in m["accepts"]:
        res = str(body.get("resolution") or "1080p")
        if res not in RESOLUTIONS:
            raise ValueError(f"resolution 只支持 {'/'.join(RESOLUTIONS)}")
        params["resolution"] = res
    seed = body.get("seed")
    if seed not in (None, "", "null") and "seed" in m["accepts"]:
        try:
            params["seed"] = int(seed)
        except (TypeError, ValueError):
            raise ValueError("seed 必须是整数")
    if body.get("audio_url") and model_id == "wan-2-7":
        params["audio_url"] = str(body["audio_url"])  # 对口型：口播 MP3 的 URL
    return prompt, params


def generate(body):
    """POST /api/t2v/generate：建任务、拉起 runcomfy 子进程，立刻返回任务卡。"""
    if _media_register is None:
        raise RuntimeError("t2v 模块还没 configure()（服务启动顺序问题）")
    st = _cli_status()
    if not st.get("cli_found"):
        raise RuntimeError("runcomfy CLI 未安装：终端跑 npm i -g @runcomfy/cli")
    if not st.get("logged_in"):
        raise RuntimeError("RunComfy 未登录：终端跑一次 runcomfy login（浏览器设备码授权），或设 RUNCOMFY_TOKEN")

    model_id = str(body.get("model") or DEFAULT_MODEL)
    prompt, params = _validate_params(model_id, body)
    model = MODELS[model_id]

    jid = "t2v-" + time.strftime("%Y%m%d-%H%M%S") + "-" + f"{random.Random().randrange(16**4):04x}"
    outdir = os.path.join(_MEDIA_ROOT, "t2v", "out", jid)
    os.makedirs(outdir, exist_ok=True)
    payload = dict(params)
    payload["prompt"] = prompt

    job = {"id": jid, "prompt": prompt, "model": model_id, "endpoint": model["endpoint"],
           "label": model["label"], "params": params, "status": "queued",
           "created": time.strftime("%Y-%m-%d %H:%M:%S"), "outdir": outdir, "media_id": None,
           "error": None, "pid": None}
    _job_save(job)

    logf = open(os.path.join(_JOBS_DIR, jid + ".log"), "ab")
    logf.write(f"\n===== {time.strftime('%F %T')} runcomfy run {model['endpoint']}\n".encode())
    logf.flush()
    argv = _cli_argv() + ["run", model["endpoint"], "--input", json.dumps(payload, ensure_ascii=False),
                          "--output", "json", "--output-dir", outdir]
    try:
        p = subprocess.Popen(argv, stdout=logf, stderr=subprocess.STDOUT,
                             cwd=outdir, stdin=subprocess.DEVNULL, start_new_session=True)
    except OSError as e:
        logf.close()
        job.update(status="failed", error=f"拉起 runcomfy 失败：{e}")
        _job_save(job)
        raise RuntimeError(f"拉起 runcomfy 失败：{e}")
    logf.close()
    job.update(status="running", pid=p.pid, started=time.strftime("%Y-%m-%d %H:%M:%S"))
    _job_save(job)
    with _lock:
        _pids[jid] = p
    return job


def cancel(body):
    """POST /api/t2v/cancel：SIGINT 进程组（CLI 会先取消远端请求再退出）。"""
    jid = str(body.get("id") or "")
    job = _job_load(jid)
    if job is None:
        raise ValueError(f"任务不存在：{jid}")
    if job.get("status") not in ("queued", "running"):
        return {"id": jid, "status": job["status"], "note": "已结束，无需取消"}
    with _lock:
        p = _pids.get(jid)
    try:
        if p is not None:
            os.killpg(os.getpgid(p.pid), 2)  # SIGINT
        elif job.get("pid"):
            os.killpg(os.getpgid(job["pid"]), 2)
    except (ProcessLookupError, PermissionError, OSError):
        pass  # 进程已退：轮询线程会按退出码收尾
    return {"id": jid, "status": "cancelling"}


def delete(body):
    """POST /api/t2v/delete：删任务记录+输出目录；已入素材池的成片保留。"""
    jid = str(body.get("id") or "")
    job = _job_load(jid)
    if job is None:
        raise ValueError(f"任务不存在：{jid}")
    with _lock:
        p = _pids.pop(jid, None)
    if p is not None and job.get("status") in ("queued", "running"):
        try:
            os.killpg(os.getpgid(p.pid), 2)
        except OSError:
            pass
    for path in (_job_path(jid), _job_path(jid) + ".log"):
        try:
            os.unlink(path)
        except OSError:
            pass
    shutil.rmtree(job.get("outdir") or "", ignore_errors=True)
    return {"deleted": jid}


# ---------------------------------------------------------------- 轮询收尾

def _pick_video(outdir):
    """输出目录里最大的视频文件（CLI 把生成结果下载到 --output-dir）。"""
    best, best_size = None, -1
    for root, _dirs, files in os.walk(outdir):
        for f in files:
            fp = os.path.join(root, f)
            if os.path.splitext(f)[1].lower() in VIDEO_EXTS:
                try:
                    size = os.path.getsize(fp)
                except OSError:
                    continue
                if size > best_size:
                    best, best_size = fp, size
    return best


def _finish(job, code):
    """子进程退出后的收尾：0 → 找成片进素材池；130/143 → 用户取消；
    非 0 → 带日志尾巴报错。"""
    if code in (130, 143):  # SIGINT/SIGTERM：CLI 收到取消（cancel() 发的或终端 Ctrl-C）
        job.update(status="cancelled", error="已取消",
                   finished=time.strftime("%Y-%m-%d %H:%M:%S"))
        _job_save(job)
        return
    if code == 0:
        video = _pick_video(job["outdir"])
        if video is None:
            job.update(status="failed", error="CLI 返回成功但输出目录没有视频文件（看任务日志）")
        else:
            stem = re.sub(r"\s+", " ", job["prompt"]).strip()[:24] or "AI视频"
            try:
                meta = _media_register(video, f"AI·{stem}.mp4")
                meta["made_by"] = "t2v"           # 来源标记：素材墙的「AI 生成」徽标用
                meta["goal"] = job["prompt"][:200]
                with open(os.path.join(os.path.dirname(video),
                                       meta["id"] + ".json"), "w", encoding="utf-8") as f:
                    json.dump(meta, f, ensure_ascii=False, indent=1)
                job.update(status="done", media_id=meta["id"],
                           finished=time.strftime("%Y-%m-%d %H:%M:%S"))
            except Exception as e:  # noqa: BLE001
                job.update(status="failed", error=f"成片入素材池失败：{e}")
    else:
        tail = ""
        try:
            with open(os.path.join(_JOBS_DIR, job["id"] + ".log"), "rb") as f:
                tail = f.read()[-600:].decode("utf-8", "replace").strip()
        except OSError:
            pass
        hints = {64: "CLI 参数错误", 65: "输入 JSON 不合模型 schema", 69: "RunComfy 上游 5xx",
                 75: "超时/限流（可重试）", 77: "未登录或 token 失效（runcomfy login）"}
        hint = hints.get(code, "")
        job.update(status="failed", error=f"runcomfy 退出码 {code}{('：' + hint) if hint else ''}"
                   + (f"｜{tail[-300:]}" if tail else ""),
                   finished=time.strftime("%Y-%m-%d %H:%M:%S"))
    _job_save(job)


def _poll_loop():
    while True:
        try:
            for job in jobs_list():
                if job.get("status") != "running":
                    continue
                jid = job["id"]
                with _lock:
                    p = _pids.get(jid)
                if p is not None:
                    code = p.poll()
                    if code is None:
                        continue
                    with _lock:
                        _pids.pop(jid, None)
                    _finish(job, code)
                else:
                    # 服务重启后遗留的 running：pid 还活着说明是上一进程的孤儿，
                    # 等它退出；pid 没了按失败收尾（没法拿退出码，看日志）。
                    pid = job.get("pid")
                    alive = False
                    if pid:
                        try:
                            os.kill(pid, 0)
                            alive = True
                        except OSError:
                            alive = False
                    if not alive:
                        _finish(job, 1)
        except Exception:  # noqa: BLE001  轮询线程绝不能死
            pass
        time.sleep(2)


# ---------------------------------------------------------------- HTTP 分发

def handle_get(path, _q):
    """do_GET 分发；不是 t2v 路由返回 None 让调用方继续。"""
    if path == "/api/t2v/status":
        return 200, {"models": [{"id": k, "endpoint": v["endpoint"], "label": v["label"],
                                 "accepts": v["accepts"], "max_duration": v["max_duration"],
                                 "default_duration": v["default_duration"],
                                 "defaults": {"aspect_ratio": "9:16", "resolution": "1080p"}}
                                for k, v in MODELS.items()],
                     **_cli_status()}
    if path == "/api/t2v/jobs":
        return 200, {"jobs": jobs_list()}
    return None


def handle_post(path, body):
    """do_POST 分发；不是 t2v 路由返回 None 让调用方继续。
    校验/环境类错误（ValueError/RuntimeError）收窄成 400 人话，
    绝不让异常穿透到 Handler——空响应比报错更让人摸不着头脑。"""
    if path == "/api/t2v/generate":
        try:
            return 200, generate(body)
        except (ValueError, RuntimeError) as e:
            return 400, {"error": str(e)}
    if path == "/api/t2v/cancel":
        try:
            return 200, cancel(body)
        except (ValueError, RuntimeError) as e:
            return 400, {"error": str(e)}
    if path == "/api/t2v/delete":
        try:
            return 200, delete(body)
        except (ValueError, RuntimeError) as e:
            return 400, {"error": str(e)}
    return None
