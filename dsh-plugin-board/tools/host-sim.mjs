#!/usr/bin/env node
/**
 * svboard 宿主模拟测试：不发版不打崩宿主的唯一保证。
 *
 * 背景：2026-11-08 事故——index.js 重写时丢了模块级 rewrite/decode/json，
 * proxy 的 textual 路径一被走到就 ReferenceError，未捕获异常把整个 DSH 宿主打崩。
 * 从此发版前必须过这个测试：mock 宿主 API → 真 import 模块 → 真 http server
 * → 四条路径全跑（textual rewrite / 二进制流 / 非 GET 405 / 后端 down）。
 *
 * 用法：node tools/host-sim.mjs（退出码 0 = 全过）
 */
import http from 'node:http';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const PLUGIN_DIR = join(dirname(fileURLToPath(import.meta.url)), '..');
const mod = await import(join(PLUGIN_DIR, 'index.js'));

let failures = 0;
const ok = (name, cond, extra = '') => {
  console.log(`${cond ? '✅' : '❌'} ${name}${extra ? `  ${extra}` : ''}`);
  if (!cond) failures += 1;
};

// ---- mock 宿主：收下注册，供测试驱动 ----
let prefixHandler = null;
let fetchHandler = null;
const ctx = {
  logger: { info: () => {}, warn: () => {} },
  effect(fn, label) { fn(); },
  inject(names, fn) {
    if (names.includes('webServer')) {
      fn({ effect(f) { f(); }, webServer: { register(spec) { prefixHandler = spec.handler; } } });
    }
  },
  connection: {
    fetch: { register(spec) { fetchHandler = spec.fetch; } },
  },
};

const UPSTREAM_PORT = 18771;
const SIM_PORT = 18772;
const config = { port: UPSTREAM_PORT, repo: PLUGIN_DIR, spawnIfDown: false };

// 上游假后端按需启停：up=true 时返回夹带 /api/ 字面量的 HTML、PNG、重定向
function startUpstream() {
  const png = Buffer.from('89504e470d0a1a0a0000000d49484452', 'hex'); // PNG 头
  return new Promise((resolve) => {
    const srv = http.createServer((req, res) => {
      if (req.url.startsWith('/app/board.html')) {
        res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
        res.end('<script>fetch("/api/projects");const v="/files/x.png"</script>');
      } else if (req.url.startsWith('/files/')) {
        res.writeHead(200, { 'content-type': 'image/png', 'content-length': String(png.length) });
        res.end(png);
      } else if (req.url.startsWith('/redirect')) {
        res.writeHead(302, { location: '/app/board.html' });
        res.end();
      } else {
        res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
        res.end('{"ok":true}');
      }
    });
    srv.listen(UPSTREAM_PORT, '127.0.0.1', () => resolve(srv));
  });
}

// 模拟宿主 webServer：把 prefix handler 挂到真 http server
function startSim() {
  return new Promise((resolve) => {
    const srv = http.createServer((req, res) => {
      prefixHandler(req, res).catch((e) => {
        res.writeHead(500); res.end(JSON.stringify({ fatal: String(e) }));
      });
    });
    srv.listen(SIM_PORT, '127.0.0.1', () => resolve(srv));
  });
}

const get = (port, path, method = 'GET') => new Promise((resolve, reject) => {
  const req = http.request({ host: '127.0.0.1', port, path, method }, (res) => {
    const chunks = [];
    res.on('data', (c) => chunks.push(c));
    res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks) }));
  });
  req.on('error', reject);
  req.end();
});

const upstream = await startUpstream();
mod.apply(ctx, config);
const sim = await startSim();

try {
  // ① textual rewrite：事故现场路径
  const html = await get(SIM_PORT, '/boardview/app/board.html');
  const text = html.body.toString('utf8');
  ok('textual 200', html.status === 200);
  ok('rewrite /api/ → /boardview/api/', text.includes('/boardview/api/projects') && !text.includes('"/api/'));
  ok('rewrite /files/ → /boardview/files/', text.includes('/boardview/files/x.png'));

  // ② 二进制原样流式
  const bin = await get(SIM_PORT, '/boardview/files/a.png');
  ok('binary 200 + 字节原样', bin.status === 200 && bin.body.slice(0, 4).toString('hex') === '89504e47');

  // ③ 重定向 Location 改写
  const redir = await get(SIM_PORT, '/boardview/redirect');
  ok('Location 改写', redir.status === 302 && redir.headers.location === '/boardview/app/board.html');

  // ④ 非 GET 405
  const post = await get(SIM_PORT, '/boardview/api/projects', 'POST');
  ok('非 GET 405', post.status === 405);

  // ⑤ fetch 路由（upstream 在线）
  const routeResp = await fetchHandler();
  const route = await routeResp.json();
  ok('fetch 路由 running=true', route.running === true && route.readonly === true);

  // ⑥ 后端 down：关掉上游再走 prefix → 兜底页；fetch 路由 running=false
  await new Promise((r) => upstream.close(r));
  await new Promise((r) => setTimeout(r, 200));
  const down = await get(SIM_PORT, '/boardview/app/board.html');
  const downHtml = down.body.toString('utf8');
  ok('后端 down → 兜底页', down.status === 200 && downHtml.includes('正在以只读模式拉起'));
  ok('兜底页 meta refresh（iframe 自愈）', /http-equiv="refresh" content="5"/.test(downHtml));
  const routeDown = await (await fetchHandler()).json();
  ok('后端 down → fetch running=false', routeDown.running === false);
} finally {
  await new Promise((r) => sim.close(r));
}

console.log(failures === 0 ? '\n全部通过 ✅' : `\n${failures} 项失败 ❌`);
process.exit(failures === 0 ? 0 : 1);
