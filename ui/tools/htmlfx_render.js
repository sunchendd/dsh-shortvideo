#!/usr/bin/env node
/**
 * htmlfx 渲染器：把「可寻址的 HTML 动效」逐帧截成 PNG，交给 ffmpeg 编码。
 *
 * ## 为什么是 CDP 而不是 --screenshot
 *
 * `chrome --headless --screenshot` 一次进程一张图，900 帧 = 900 次进程启动，直接不可用。
 * 这里起**一个** headless Chrome，用 DevTools 协议（CDP）在同一页面里反复
 * `seek(t) → captureScreenshot`，帧间只花截图时间。
 *
 * ## htmlfx 页面契约（详见 docs/design/htmlfx.md）
 *
 *   window.__fx = { duration: 6.0, seek(tSeconds) { 把整页设到 t 时刻的状态 } }
 *
 * 页面若没写 __fx，本渲染器会注入一个兜底 seek：用 Web Animations API 把所有
 * CSS/JS 动画 pause 后直接拨 currentTime —— 对纯 CSS 动画的页面同样逐帧精确；
 * 对 rAF 驱动的页面无法兜底（契约禁止用 rAF 表达"第 t 秒长什么样"）。
 *
 * ## 用法
 *
 *   node htmlfx_render.js <page.html> --out <dir> [--w 1920] [--h 1080] [--fps 30]
 *        [--t0 0] [--t1 <duration>] [--prefix f_] [--jpeg] [--quality 92]
 *        [--single 2.5]        # 只出一帧（编辑器预览用，文件名带时间戳）
 *
 * stdout 最后一行永远是 JSON：{frames, duration, dir, ms}，失败则以非零退出。
 * 零 npm 依赖：WebSocket / fetch 都是 Node 22 内置。
 */
"use strict";

const { spawn } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");

// ---------------------------------------------------------------- 参数

function parseArgs(argv) {
  const out = { _: [], w: 1920, h: 1080, fps: 30, t0: null, t1: null,
                prefix: "f_", jpeg: false, quality: 92, single: null, out: null,
                dpr: 1 };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--out") out.out = argv[++i];
    else if (a === "--w") out.w = parseInt(argv[++i], 10);
    else if (a === "--h") out.h = parseInt(argv[++i], 10);
    else if (a === "--fps") out.fps = parseFloat(argv[++i], 10);
    else if (a === "--t0") out.t0 = parseFloat(argv[++i], 10);
    else if (a === "--t1") out.t1 = parseFloat(argv[++i], 10);
    else if (a === "--prefix") out.prefix = argv[++i];
    else if (a === "--jpeg") out.jpeg = true;
    else if (a === "--quality") out.quality = parseInt(argv[++i], 10);
    else if (a === "--single") out.single = parseFloat(argv[++i], 10);
    else if (a === "--dpr") out.dpr = parseFloat(argv[++i], 10) || 1;
    else if (!a.startsWith("--")) out._.push(a);
  }
  if (!out._[0]) throw new Error("缺 html 路径");
  if (!out.out) throw new Error("缺 --out");
  return out;
}

function findChrome() {
  const cands = [];
  if (process.env.SV_CHROME) cands.push(process.env.SV_CHROME);
  if (process.platform === "darwin") {
    cands.push("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
               "/Applications/Chromium.app/Contents/MacOS/Chromium",
               "/opt/homebrew/bin/chromium");
  } else {
    cands.push("chromium", "chromium-browser", "google-chrome");
  }
  const { execFileSync } = require("child_process");
  for (const c of cands) {
    try {
      fs.accessSync(c, fs.constants.X_OK);
      // 占位包装脚本可能指向已卸载的 app（如 homebrew chromium 死链），
      // 所以不能只看文件在不在 —— 实跑 --version 验证一次。
      execFileSync(c, ["--version"], { timeout: 8000, stdio: "pipe" });
      return c;
    } catch { /* next candidate */ }
  }
  throw new Error("找不到可用的 Chrome/Chromium；可用环境变量 SV_CHROME 指定路径");
}

// ---------------------------------------------------------------- CDP 客户端（最小实现）

class CDP {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this._id = 0;
    this._pending = new Map();   // id -> {resolve, reject}
    this._waiters = [];          // {method, sessionId, resolve}
    this.ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && this._pending.has(msg.id)) {
        const { resolve, reject, timer } = this._pending.get(msg.id);
        clearTimeout(timer);   // 响应回来必须摘掉超时守卫，否则句柄吊住事件循环
        this._pending.delete(msg.id);
        if (msg.error) reject(new Error(`${msg.error.message || "cdp error"}`));
        else resolve(msg.result);
      } else if (msg.method) {
        for (let i = this._waiters.length - 1; i >= 0; i--) {
          const w = this._waiters[i];
          if (w.method === msg.method && (w.sessionId || null) === (msg.sessionId || null)) {
            this._waiters.splice(i, 1);
            w.resolve(msg.params);
            return;
          }
        }
      }
    };
  }

  static connect(wsUrl, timeoutMs = 15000) {
    const cdp = new CDP(wsUrl);
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("CDP websocket 连接超时")), timeoutMs);
      cdp.ws.onopen = () => { clearTimeout(timer); resolve(cdp); };
      cdp.ws.onerror = () => { clearTimeout(timer); reject(new Error("CDP websocket 连接失败")); };
    });
  }

  send(method, params = {}, sessionId) {
    const id = ++this._id;
    const payload = { id, method, params };
    if (sessionId) payload.sessionId = sessionId;
    this.ws.send(JSON.stringify(payload));
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this._pending.delete(id);
        reject(new Error(`CDP ${method} 超时`));
      }, 60000);
      this._pending.set(id, { resolve, reject, timer });
    });
  }

  waitEvent(method, sessionId, timeoutMs = 30000) {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(`等待 ${method} 超时`)), timeoutMs);
      this._waiters.push({ method, sessionId: sessionId || null,
        resolve: (p) => { clearTimeout(timer); resolve(p); } });
    });
  }

  close() {
    for (const p of this._pending.values()) {
      clearTimeout(p.timer);
      try { p.reject(new Error("cdp closed")); } catch { /* already settled */ }
    }
    this._pending.clear();
    try { this.ws.close(); } catch { /* already */ }
  }
}

// ---------------------------------------------------------------- 兜底 seek（纯 CSS/WAAPI 页面）

const SEEK_SHIM = `(function () {
  if (window.__fx && typeof window.__fx.seek === "function") return "contract";
  const seekAll = (t) => {
    const ms = t * 1000;
    for (const a of document.getAnimations()) {
      try { a.pause(); a.currentTime = ms; } catch (e) {}
    }
  };
  let dur = 6.0;
  for (const a of document.getAnimations()) {
    try { if (isFinite(a.effect && a.effect.getTiming ? a.effect.getTiming().duration : NaN))
            dur = Math.max(dur, (a.effect.getTiming().duration + (a.effect.getTiming().delay || 0)) / 1000); } catch (e) {}
  }
  window.__fx = Object.assign(window.__fx || {}, { duration: (window.__fx && window.__fx.duration) || dur, seek: seekAll, _shim: true });
  return "shim";
})()`;

// ---------------------------------------------------------------- 主流程

async function main() {
  const t0 = Date.now();
  const opt = parseArgs(process.argv.slice(2));
  const htmlPath = path.resolve(opt._[0]);
  if (!fs.existsSync(htmlPath)) throw new Error(`找不到 ${htmlPath}`);
  fs.mkdirSync(opt.out, { recursive: true });

  const chrome = findChrome();
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "htmlfx-chrome-"));
  const portFile = path.join(profile, "port.txt");
  const proc = spawn(chrome, [
    "--headless=new", "--no-first-run", "--disable-extensions", "--disable-gpu",
    "--force-device-scale-factor=1", "--hide-scrollbars", "--mute-audio",
    `--remote-debugging-port=0`, `--user-data-dir=${profile}`,
    "about:blank",
  ], { stdio: ["ignore", "pipe", "pipe"] });

  let wsUrl = null;
  const wsDeadline = Date.now() + 20000;
  proc.stderr.on("data", (d) => {
    const s = d.toString();
    const m = s.match(/DevTools listening on (ws:\/\/\S+)/);
    if (m && !wsUrl) wsUrl = m[1];
  });
  while (!wsUrl && Date.now() < wsDeadline) await new Promise(r => setTimeout(r, 100));
  if (!wsUrl) throw new Error("Chrome DevTools 端口未就绪（20s）");

  let lastError = null;
  try {
    const cdp = await CDP.connect(wsUrl);
    const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
    await cdp.send("Page.enable", {}, sessionId);
    await cdp.send("Runtime.enable", {}, sessionId);
    // deviceScaleFactor>1 = 超采样：物理分辨率 = w*dpr × h*dpr，vh/vw 布局不变，
    // 小字号的抗锯齿在缩回目标尺寸后明显更细腻（成片清晰度的主要来源之一）
    await cdp.send("Emulation.setDeviceMetricsOverride",
      { width: opt.w, height: opt.h, deviceScaleFactor: opt.dpr, mobile: false }, sessionId);
    await cdp.send("Page.navigate", { url: "file://" + htmlPath }, sessionId);
    await cdp.waitEvent("Page.loadEventFired", sessionId);
    // 字体就绪 + 渲染稳定：两帧 rAF + fonts.ready，避免首帧缺字形
    await cdp.send("Runtime.evaluate", {
      expression: `(async () => { await document.fonts.ready; await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return "ready"; })()`,
      awaitPromise: true,
    }, sessionId);

    const probe = await cdp.send("Runtime.evaluate", {
      expression: SEEK_SHIM + `; JSON.stringify({mode: window.__fx._shim ? "shim" : "contract", duration: Number(window.__fx.duration) || 6.0, hasSeek: typeof window.__fx.seek === "function"})`,
      returnByValue: true,
    }, sessionId);
    const info = JSON.parse(probe.result.value);
    if (!info.hasSeek) throw new Error("页面没有 window.__fx.seek，兜底安装失败");
    const duration = Math.max(0.1, info.duration);

    const t0s = opt.single !== null ? Math.max(0, opt.single)
              : (opt.t0 !== null ? Math.max(0, opt.t0) : 0);
    const t1s = opt.single !== null ? opt.single
              : (opt.t1 !== null ? Math.min(opt.t1, duration) : duration);

    const seek = (t) => cdp.send("Runtime.evaluate",
      { expression: `window.__fx.seek(${t.toFixed(6)}); "ok"`, returnByValue: true }, sessionId);
    const shot = async () => {
      const r = await cdp.send("Page.captureScreenshot", {
        format: opt.jpeg ? "jpeg" : "png", quality: opt.quality,
        optimizeForSpeed: true,
      }, sessionId);
      return Buffer.from(r.data, "base64");
    };

    let frames = 0;
    if (opt.single !== null) {
      await seek(t0s);
      const buf = await shot();
      const name = `${opt.prefix}${String(Math.round(t0s * 1000)).padStart(6, "0")}.${opt.jpeg ? "jpg" : "png"}`;
      fs.writeFileSync(path.join(opt.out, name), buf);
      frames = 1;
    } else {
      const step = 1 / opt.fps;
      const n = Math.max(1, Math.round((t1s - t0s) / step));
      for (let i = 0; i <= n; i++) {
        const t = t0s + i * step;
        await seek(Math.min(t, t1s));
        const buf = await shot();
        fs.writeFileSync(path.join(opt.out, `${opt.prefix}${String(i).padStart(4, "0")}.${opt.jpeg ? "jpg" : "png"}`), buf);
        frames++;
        if (i % 30 === 0) process.stderr.write(`htmlfx: ${frames} frames\n`);
      }
    }
    cdp.close();
    // 活干完即退出（等 stdout 刷完再退，别让残留句柄把进程吊 60 秒）
    process.stdout.write(JSON.stringify({ frames, duration, dir: opt.out,
                                          mode: info.mode, ms: Date.now() - t0 }) + "\n",
                         () => process.exit(0));
  } catch (e) {
    lastError = e;
    throw e;
  } finally {
    try { proc.kill("SIGKILL"); } catch { /* already */ }
    try { fs.rmSync(profile, { recursive: true, force: true }); } catch { /* tmp */ }
  }
}

main().catch((e) => {
  console.error("htmlfx_render failed:", e && e.message || e);
  process.exit(1);
});
