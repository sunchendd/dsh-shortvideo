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
 * stdout 最后一行永远是 JSON：{frames, duration, dir, ms, audit}，失败则以非零退出。
 * audit = DOM 碰撞审计结果（SV_FX_AUDIT=0 关闭）：{checked:[t...], violations:[...]}；
 * violations 非空时不截帧，由上游（htmlfx.py）转成人话报错并 fail build。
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

// ---------------------------------------------------------------- DOM 碰撞审计
//
// 与截帧共用同一 seek 契约：拨到关键时间点后**同步**遍历 DOM（不等 rAF、不依赖
// 时机），抓三类审核肉眼看到过的问题：
//   text-overlap  不同父元素的文本盒相交 >4px²（父子包含关系豁免——行内强调
//                 <b>/<span> 与宿主文本天然共处一行）
//   off-canvas    会"画东西"的元素（背景/边框/阴影/图片/文本）越出画布
//   text-clip     文本被 overflow!=visible 的祖先裁掉边角
//   cjk-squeeze   CJK 文本被挤成"一字一行"（盒高/行宽>3 且行宽<1.5 字号）
// 装饰性出血层（极光/暗角/满幅网格）是刻意设计：在元素上加 data-audit-ignore
// 豁免（属性写在自身或任何祖先上都生效），逼"出血"显式声明。
// 开关：SV_FX_AUDIT=0 关闭（默认开）。

const AUDIT_FN = String(function auditFx(t) {
  const W = window.innerWidth, H = window.innerHeight;
  const TOL = 2, MIN_OVERLAP_PX2 = 4, MAX_VIOLATIONS = 40;
  const violations = [];
  const push = (type, selector, text, detail) => {
    if (violations.length < MAX_VIOLATIONS)
      violations.push({ type, selector, text: (text || "").slice(0, 24), detail });
  };
  const clipText = (s) => (s || "").replace(/\s+/g, " ").trim().slice(0, 24);
  const CJK = /[\u3400-\u9fff\uf900-\ufaff\u3005\u3007]/;

  function ignored(el) {
    for (let n = el; n && n.nodeType === 1; n = n.parentElement)
      if (n.hasAttribute && n.hasAttribute("data-audit-ignore")) return true;
    return false;
  }
  // 有效可见性沿祖先链检查：display:none / visibility:hidden / opacity:0 都算不可见
  function visible(el) {
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
      const cs = getComputedStyle(n);
      if (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity) === 0)
        return false;
    }
    return true;
  }
  function sel(el) {
    const parts = [];
    for (let n = el; n && n.nodeType === 1 && parts.length < 4; n = n.parentElement) {
      let s = n.tagName.toLowerCase();
      if (n.id) { s += "#" + n.id; parts.unshift(s); break; }
      if (n.className && typeof n.className === "string" && n.className.trim())
        s += "." + n.className.trim().split(/\s+/).slice(0, 2).join(".");
      parts.unshift(s);
    }
    return parts.join(">");
  }
  // 元素是否"画东西"（纯定位容器不算，避免满屏空 div 噪声）
  function drawn(el) {
    const tag = el.tagName;
    if (tag === "IMG" || tag === "VIDEO" || tag === "CANVAS" || tag === "SVG") return true;
    const cs = getComputedStyle(el);
    if (cs.backgroundImage !== "none") return true;
    const m = (cs.backgroundColor || "").match(/rgba?\(([^)]+)\)/);
    if (m) {
      const parts = m[1].split(",");
      if (parts.length < 4 || parseFloat(parts[3]) > 0.02) return true;
    }
    if (parseFloat(cs.borderTopWidth) > 0 && cs.borderTopStyle !== "none") return true;
    if (cs.boxShadow && cs.boxShadow !== "none") return true;
    return false;
  }
  // 最近的会裁剪的祖先（overflow != visible）；没有返回 null
  function clipAncestor(el) {
    for (let n = el.parentElement; n && n.nodeType === 1; n = n.parentElement) {
      const cs = getComputedStyle(n);
      if (cs.overflow !== "visible" || cs.overflowX !== "visible" || cs.overflowY !== "visible")
        return n;
    }
    return null;
  }

  // ---- 收集可见文本节点（range 逐行盒，比父元素盒准——多行文本只占自己的行）
  // 行盒做一次"元素盒垂直收缩"：Range 行盒带字体度量级的 leading/descent
  //（实测 158px 大数字行盒 221px），字墨并不落在那圈空隙里——不收缩会把
  // 「大数字 + 下方标签」的基线排版误报成重叠。真溢出（nowrap 撑出容器）会
  // 同时把元素盒推出界，收缩后依然命中。
  const nodes = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let tn;
  while ((tn = walker.nextNode())) {
    const raw = tn.nodeValue || "";
    if (!raw.trim()) continue;
    const el = tn.parentElement;
    if (!el || ignored(el) || !visible(el)) continue;
    const eb = el.getBoundingClientRect();
    const range = document.createRange();
    range.selectNodeContents(tn);
    const rects = [];
    for (const r of range.getClientRects()) {
      if (r.width <= 1 || r.height <= 1) continue;
      const top = Math.max(r.top, eb.top), bottom = Math.min(r.bottom, eb.bottom);
      if (bottom - top > 1)
        rects.push({ left: r.left, right: r.right, top, bottom,
                     width: r.right - r.left, height: bottom - top });
    }
    if (!rects.length) continue;
    nodes.push({ el, sel: sel(el), text: clipText(raw), rects,
                 fs: parseFloat(getComputedStyle(el).fontSize) || 16 });
  }

  // ---- a) 文本两两相交
  // 纵向留 fs 比例的余量：相邻行/基线排版里 em 盒会"亲吻"（实测标题两行在
  // 静止态盒叠 3px 而字墨之间还有 ~6px 空隙），按 8% 字号豁免这类亚像素级
  // 接触；真叠印（如药丸盖住数字 29px/32px 字）远超这个量级。
  for (let i = 0; i < nodes.length; i++) {
    for (let j = i + 1; j < nodes.length; j++) {
      const a = nodes[i], b = nodes[j];
      if (a.el === b.el) continue;
      if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
      const oyNeed = Math.max(1, 0.08 * Math.min(a.fs, b.fs));
      let best = null;
      for (const ra of a.rects) for (const rb of b.rects) {
        const ox = Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left);
        const oy = Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top);
        if (ox > 1 && oy > oyNeed && ox * oy > MIN_OVERLAP_PX2 && (!best || ox * oy > best.a))
          best = { a: ox * oy, ox, oy };
      }
      if (best)
        push("text-overlap", a.sel + " × " + b.sel, a.text + " × " + b.text,
             "重叠 " + Math.round(best.ox) + "×" + Math.round(best.oy) + "px");
    }
  }

  // ---- b) 文本裁切（越出画布 / 被裁剪祖先切边）
  for (const n of nodes) {
    for (const r of n.rects) {
      if (r.left < -TOL || r.top < -TOL || r.right > W + TOL || r.bottom > H + TOL) {
        push("text-clip", n.sel, n.text,
             "文本越出画布 (" + Math.round(r.left) + "," + Math.round(r.top) + ")-(" +
             Math.round(r.right) + "," + Math.round(r.bottom) + ")");
        break;
      }
    }
    const ca = clipAncestor(n.el);
    if (ca) {
      // 裁剪祖先边上的 fs 比例余量：mask 常给 4px padding，em 盒静止态会探出
      // 6~9px（字墨实际只被削 0~2px，不可见）。>12% 字号的探出才值得报——
      // 真裁切（文字半截在容器外）与"扫入式揭示动画"（探出几十 px）都会命中；
      // 后者是模板的刻意动效，用 data-audit-ignore 在 mask 上显式豁免。
      const slack = Math.max(TOL, 0.12 * n.fs);
      const cr = ca.getBoundingClientRect();
      for (const r of n.rects) {
        if (r.left < cr.left - slack || r.top < cr.top - slack ||
            r.right > cr.right + slack || r.bottom > cr.bottom + slack) {
          push("text-clip", n.sel, n.text,
               "被 " + sel(ca) + " 裁掉（文本盒越出容器 " +
               Math.round(Math.max(cr.left - r.left, r.right - cr.right, 0)) + "px 横向 / " +
               Math.round(Math.max(cr.top - r.top, r.bottom - cr.bottom, 0)) + "px 纵向）");
          break;
        }
      }
    }
  }

  // ---- b') 视觉元素越出画布（装饰出血要显式 data-audit-ignore）
  const all = document.querySelectorAll("*");
  for (const el of all) {
    if (ignored(el) || !visible(el) || !drawn(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    const out = {
      l: Math.max(0, -r.left), t: Math.max(0, -r.top),
      r: Math.max(0, r.right - W), b: Math.max(0, r.bottom - H),
    };
    if (out.l > TOL || out.t > TOL || out.r > TOL || out.b > TOL) {
      const parts = [];
      for (const [k, v] of Object.entries(out))
        if (v > TOL) parts.push(k + "=" + Math.round(v) + "px");
      push("off-canvas", sel(el), clipText(el.textContent),
           "越出画布 " + parts.join(" "));
    }
  }

  // ---- c) CJK 竖排挤压（一字一行的窄柱）
  for (const n of nodes) {
    if (!CJK.test(n.text)) continue;
    const wMax = Math.max(...n.rects.map(r => r.width));
    const h = n.rects.reduce((s, r) => s + r.height, 0);
    if (h / Math.max(1, wMax) > 3 && wMax < 1.5 * n.fs)
      push("cjk-squeeze", n.sel, n.text,
           "盒高/行宽=" + (h / Math.max(1, wMax)).toFixed(1) +
           " 行宽=" + Math.round(wMax) + "px < 1.5×字号" + Math.round(n.fs) + "px");
  }
  return { violations };
});

// 审计时间点：开场元素出场后(0.3s)、标题显形(1.0s)、中点、收尾前(duration-0.3s)
function auditPoints(duration) {
  const pts = [0.3, 1.0, duration / 2, duration - 0.3]
    .map(v => Math.min(duration, Math.max(0, v)))
    .map(v => Math.round(v * 1000) / 1000);
  return [...new Set(pts)].sort((a, b) => a - b);
}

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
    const audit = { checked: [], violations: [] };
    const auditOn = process.env.SV_FX_AUDIT !== "0";
    if (opt.single !== null) {
      await seek(t0s);
      const buf = await shot();
      const name = `${opt.prefix}${String(Math.round(t0s * 1000)).padStart(6, "0")}.${opt.jpeg ? "jpg" : "png"}`;
      fs.writeFileSync(path.join(opt.out, name), buf);
      frames = 1;
    } else {
      // ---- DOM 碰撞审计（截帧前先跑：坏页面直接停，不浪费整段截帧时间）。
      // 与 seek 同一次 evaluate 里同步执行：样式改完 → getBoundingClientRect
      // 强制同步 reflow，结果只由 t 决定，确定性可复现。
      if (auditOn) {
        for (const p of auditPoints(duration)) {
          const r = await cdp.send("Runtime.evaluate", {
            expression: `window.__fx.seek(${p}); JSON.stringify((${AUDIT_FN})(${p}))`,
            returnByValue: true,
          }, sessionId);
          audit.checked.push(p);
          try {
            const res = JSON.parse(r.result.value || "{}");
            for (const v of (res.violations || [])) audit.violations.push(Object.assign({ t: p }, v));
          } catch (e) {
            audit.violations.push({ t: p, type: "audit-error", selector: "-",
                                    text: "", detail: String(e && e.message || e) });
          }
        }
      }
      if (audit.violations.length) {
        // 审计不通过：不出帧，把 violations 交给上游（htmlfx.py）转成人话报错
        process.stdout.write(JSON.stringify({ frames: 0, duration, dir: opt.out,
                                               mode: info.mode, audit,
                                               ms: Date.now() - t0 }) + "\n",
                             () => process.exit(0));
        return;
      }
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
                                          mode: info.mode, audit, ms: Date.now() - t0 }) + "\n",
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
