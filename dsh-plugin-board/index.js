/**
 * Host half of the board bundle（视频看板 · 只读端）.
 *
 * 人-DSH-插件链里的「查看端」：
 *   人 ──对话──> DSH agent ──文件+CLI──> 视频工作台插件（流水线）
 *                                    └── 本插件：/boardview 只读看板
 *
 * 设计决定（和视频工作台插件的区别）：
 *   - 复用同一条 shortvideo 后端（ui/preview.py，默认 8099）。后端进程**优先归
 *     视频工作台插件 / `sv app` 管**；只有端口空闲（没人管）时本插件才兜底拉起，
 *     且以 SV_VIEWER=1 只读模式拉起——看板只需要 GET，物理上写不了状态。
 *   - 只挂一个只读前缀 /boardview，非 GET 一律 405。
 *   - 与现有插件相同的 rewrite 规则：页面里的 /api/ /files/ /app/ /batch 改写到
 *     /boardview 前缀下，看板代码对挂载位置零感知。
 *
 * 稳定性铁律（2026-11-08 事故教训：一个未捕获 ReferenceError 打崩整个宿主）：
 *   - 模块内所有 handler（proxy 回调、fetch 路由、webServer prefix）一律
 *     try/catch 兜底，任何异常只降级为 500 响应，绝不向上抛。
 *   - 发版前必须过 tools/host-sim.mjs 宿主模拟测试（真跑 textual/二进制/405/down 四条路径）。
 */

import { spawn, spawnSync } from 'node:child_process';
import { appendFileSync, existsSync, mkdirSync, openSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import http from 'node:http';

export const name = 'svboard';
export const inject = ['webServer', 'connection'];

/** Same-origin mount point（只读看板）. */
const PREFIX = '/boardview';
/** Host probe route（GET，看板页用它判断后端在不在）. */
const ROUTE = '/api/svboard';
/** Absolute paths the page emits that must become prefix-relative. */
const REWRITE_PREFIXES = ['/api/', '/files/', '/app/', '/batch'];
/** Response types worth buffering for a rewrite; everything else streams. */
const TEXTUAL = /^(text\/|application\/(json|javascript|x-javascript)|image\/svg)/i;

/** Repo root: this file lives in <repo>/dsh-plugin-board/, two levels up is the repo. */
const DEFAULT_REPO = join(dirname(fileURLToPath(import.meta.url)), '..');

/** --------------------------------------------------------------- 工具（host 侧通用） */

function json(value, status = 200) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' },
  });
}

/** Decode a body we intend to rewrite; unknown charsets are treated as UTF-8. */
function decode(buffer, contentType) {
  const charset = /charset=([\w-]+)/i.exec(contentType)?.[1]?.toLowerCase() ?? 'utf-8';
  try { return new TextDecoder(charset).decode(buffer); }
  catch { return buffer.toString('utf8'); }
}

/** Point every absolute editor path at the mounted prefix（与主插件同规则）. */
function rewrite(body) {
  let out = body;
  for (const prefix of REWRITE_PREFIXES) {
    const pattern = new RegExp(`([\\"'\`(])${prefix.replace(/\//g, '\\/')}`, 'g');
    out = out.replace(pattern, `$1${PREFIX}${prefix}`);
  }
  return out;
}

/** 兜底提示页（HTML 字符串）。meta refresh 5s：iframe 无需人工重试，
 *  拉起成功后自动进入看板（board.html 自身也 5s 轮询，双保险）。 */
function downPageHtml() {
  return `<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8">
<meta http-equiv="refresh" content="5">
<body style="background:#0b0f16;color:#93a0b8;font:13px/1.8 -apple-system,'PingFang SC',sans-serif;
display:grid;place-content:center;height:100vh;margin:0;text-align:center">
<div style="color:#e8eef9;font-weight:700;font-size:14px">正在以只读模式拉起看板后端…</div>
<div style="margin-top:8px">几秒内自动进入；长时间没动静可在终端跑 <code style="color:#3de8ff">sv app</code>。</div></body></html>`;
}

/** 统一的"安全结束响应"：任何异常都收窄成 500，不让宿主崩。 */
function safeEnd(response, fn) {
  try {
    fn();
  } catch (error) {
    try {
      const payload = Buffer.from(JSON.stringify({ error: `svboard: ${error?.message ?? error}` }), 'utf8');
      if (!response.headersSent) {
        response.writeHead(500, { 'content-type': 'application/json; charset=utf-8', 'content-length': String(payload.length) });
      }
      response.end(payload);
    } catch { /* 连 500 都写不出去（连接已断），只能放弃 */ }
  }
}

/** --------------------------------------------------------------- 插件主体 */

export function apply(ctx, config = {}) {
  const port = Number(config.port ?? 8099);
  const repo = String(config.repo ?? DEFAULT_REPO);
  const spawnIfDown = config.spawnIfDown !== false;
  const home = process.env.DSH_HOME ?? join(homedir(), '.dsh');
  const logPath = join(home, 'svboard', 'server.log');
  const editorPath = join(repo, 'ui', 'preview.py');

  let child = null; // 本插件兜底拉起的实例（仅端口空闲时才会存在）

  function probe(timeout = 900) {
    return new Promise((resolve) => {
      let settled = false;
      const done = (ok) => { if (!settled) { settled = true; resolve(ok); } };
      try {
        const req = http.get({ host: '127.0.0.1', port, path: '/api/projects', timeout }, (res) => {
          res.resume();
          done(res.statusCode === 200);
        });
        req.on('timeout', () => { req.destroy(); done(false); });
        req.on('error', () => done(false));
      } catch { done(false); }
    });
  }

  function portFree() {
    // Electron 宿主的 PATH 可能与终端不同：lsof 用绝对路径 + PATH 两级候选，
    // 全失败按"端口被占"处理（宁可不出兜底拉起，也不能误杀/撞端口）。
    for (const lsof of ['/usr/sbin/lsof', 'lsof']) {
      try {
        const listing = spawnSync(lsof, ['-ti', `tcp:${port}`, '-sTCP:LISTEN'], { encoding: 'utf8', timeout: 5000 });
        if (listing.error === undefined) return String(listing.stdout ?? '').trim() === '';
      } catch { /* 换下一个候选 */ }
    }
    return false;
  }

  /** 端口空闲且编辑器存在时，以只读模式兜底拉起后端（SV_VIEWER=1）。
   *  绝不杀已占用端口的进程——那是视频工作台插件 / `sv app` 的领地
   *  （它们起的实例非只读、功能更全）。拉不起来就回落兜底页。 */
  async function ensureBackend() {
    try {
      if (await probe()) return true;
      if (!spawnIfDown || !existsSync(editorPath) || !portFree()) return await probe();
      const candidates = [process.env.SV_PY ?? '', join(repo, '.venv', 'bin', 'python'), 'python3']
        .filter(Boolean);
      let interpreter = 'python3';
      for (const c of candidates) {
        try {
          const probeRun = spawnSync(c, ['-c', 'import PIL'], { stdio: 'ignore', timeout: 15000 });
          if (probeRun.status === 0) { interpreter = c; break; }
        } catch { /* 候选探测失败就换下一个 */ }
      }
      mkdirSync(dirname(logPath), { recursive: true });
      const logFd = openSync(logPath, 'a');
      try { appendFileSync(logPath, `[svboard] ${new Date().toISOString()} spawn (SV_VIEWER=1) port=${port} py=${interpreter}\n`); }
      catch { /* logging must never block a start */ }
      child = spawn(interpreter, [editorPath, '--port', String(port)], {
        cwd: repo,
        detached: true,
        stdio: ['ignore', logFd, logFd],
        env: { ...process.env, PYTHONUNBUFFERED: '1', SV_VIEWER: '1' },
      });
      child.on('error', () => { child = null; }); // 解释器起不来：留给 probe 兜底页
      child.unref();
      const deadline = Date.now() + 12000;
      while (Date.now() < deadline) {
        if (await probe(500)) return true;
        await new Promise((r) => setTimeout(r, 300));
      }
      return await probe();
    } catch {
      return false; // 兜底拉起自身的任何异常都只意味着"没起来"
    }
  }

  /** GET 反代 + 文本 rewrite（Node request/response 风格，与主插件一致）。 */
  function proxy(request, response) {
    if (request.method !== 'GET') {
      const payload = Buffer.from(JSON.stringify({
        error: '看板只读：制作请走 DSH agent / sv 命令（status · run · report）',
      }), 'utf8');
      response.writeHead(405, { 'content-type': 'application/json; charset=utf-8', 'content-length': String(payload.length) });
      response.end(payload);
      return;
    }
    const incoming = new URL(request.url ?? '/', 'http://127.0.0.1');
    let rest = incoming.pathname.slice(PREFIX.length);
    if (rest === '') rest = '/';
    const headers = { ...request.headers };
    delete headers.host;
    delete headers['accept-encoding'];
    headers['x-sv-prefix'] = PREFIX;

    const upstream = http.request({
      host: '127.0.0.1', port, method: 'GET',
      path: `${rest}${incoming.search}`, headers,
    }, (answer) => {
      const contentType = String(answer.headers['content-type'] ?? '');
      const outHeaders = { ...answer.headers };
      delete outHeaders['content-length'];
      delete outHeaders['transfer-encoding'];
      const location = outHeaders.location;
      if (typeof location === 'string' && location.startsWith('/')) {
        outHeaders.location = `${PREFIX}${location}`;
      }
      if (!TEXTUAL.test(contentType)) {
        safeEnd(response, () => {
          response.writeHead(answer.statusCode ?? 502, outHeaders);
          answer.pipe(response);
        });
        return;
      }
      const chunks = [];
      answer.on('data', (chunk) => chunks.push(chunk));
      answer.on('end', () => safeEnd(response, () => {
        const body = rewrite(decode(Buffer.concat(chunks), contentType));
        const buffer = Buffer.from(body, 'utf8');
        outHeaders['content-length'] = String(buffer.length);
        response.writeHead(answer.statusCode ?? 200, outHeaders);
        response.end(buffer);
      }));
    });
    upstream.on('error', (error) => {
      safeEnd(response, () => {
        const payload = Buffer.from(JSON.stringify({ error: `看板后端不可用：${error.message}` }), 'utf8');
        response.writeHead(502, { 'content-type': 'application/json; charset=utf-8', 'content-length': String(payload.length) });
        response.end(payload);
      });
    });
    request.pipe(upstream);
  }

  ctx.inject(['webServer'], (webCtx) => {
    webCtx.effect(() => webCtx.webServer.register({
      kind: 'prefix',
      path: PREFIX,
      handler: async (request, response) => {
        try {
          await ensureBackend();
          if (!(await probe())) {
            const body = downPageHtml();
            response.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'content-length': String(Buffer.byteLength(body)) });
            response.end(body);
            return;
          }
          proxy(request, response);
        } catch (error) {
          safeEnd(response, () => { throw error; }); // safeEnd 会收窄成 500
        }
      },
    }), 'svboard: proxy route');
  });

  ctx.effect(() => ctx.connection.fetch.register({
    path: ROUTE,
    methods: ['GET'],
    // 探测即兜底：先 ensureBackend 再 probe。否则 client 探测失败 → 不渲染 iframe
    // → proxy 永不触发 → 永不拉起（鸡生蛋死循环，实测踩过）。
    fetch: async () => {
      try {
        await ensureBackend();
        return json({
          running: await probe(),
          port,
          url: `${PREFIX}/app/board.html`,
          readonly: true,
        });
      } catch (error) {
        return json({ running: false, port, error: String(error?.message ?? error), readonly: true }, 200);
      }
    },
  }), 'svboard: fetch route');

  ctx.logger?.info?.(`svboard: mount ${PREFIX} -> 127.0.0.1:${port} (repo ${repo}, readonly)`);
}
