/**
 * Host half of the shortvideo bundle.
 *
 * Owns three things:
 *   1. the local editor process (`ui/preview.py` in the shortvideo repo) — started
 *      on demand, so a fresh Harness boot does not need a second terminal;
 *   2. a `/shortvideo/*` reverse proxy on this server, so the workbench is served
 *      from the same origin as the Harness window. This matters: the editor used
 *      to be reached at `http://<host>:8099`, which breaks whenever the Harness is
 *      opened through a tunnel or a different port mapping;
 *   3. one `/api/shortvideo` Fetch route plus a `shortvideo` tool, so the sidebar
 *      page and the agent drive the same code path.
 *
 * The proxy rewrites absolute paths inside text assets (`/api/`, `/files/`,
 * `/app/`, `/batch`) to the prefixed form. The editor is a zero-build app whose
 * URLs are all quoted literals, so a textual rewrite is enough and keeps the
 * editor code free of any knowledge about where it is mounted.
 */

import { spawn, spawnSync } from 'node:child_process';
import { appendFileSync, existsSync, mkdirSync, openSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import http from 'node:http';

export const name = 'shortvideo';
export const inject = ['webServer', 'connection', 'tools'];

/** Same-origin mount points. One sidebar panel, one backend process:
 *  /videowork  → 视频工作台（侧边栏面板指向这里；上传/剪辑实拍视频 + AI 文生视频）
 *  /shortvideo → 帧级剪辑台（/app/…；只保留直连挂载，侧边栏已无独立入口，
 *                工作台页面里也没有跳过去的链接）
 *  /boardview  → 视频看板（原 @local/dsh-board 插件的只读验收端，2026-11-30 并入：
 *                项目×五道工序灯 / 成片播放 / agent.log tail / 门禁报告。纯 GET，
 *                非只读不正确——与看板「只读闸」契约一致）
 *  面板页发起的内部请求会被 rewrite 统一归到所属前缀下
 *  ——三个挂载指向同一条后端，跨挂载引用同源可用。 */
const PREFIXES = ['/shortvideo', '/videowork', '/boardview'];
const PREFIX = PREFIXES[0];
/** 只读挂载：除 GET/HEAD 外一律 405（看板零操作契约）。 */
const READONLY_PREFIXES = new Set(['/boardview']);
/** Host action route the sidebar calls. */
const ROUTE = '/api/shortvideo';
/** Actions shared by the route and the tool. */
const ACTIONS = ['status', 'start', 'stop', 'restart', 't2v_status', 't2v_generate', 't2v_jobs'];
/** Absolute paths the editor emits that must become prefix-relative. */
const REWRITE_PREFIXES = ['/api/', '/files/', '/app/', '/batch'];
/** Response types worth buffering for a rewrite; everything else streams. */
const TEXTUAL = /^(text\/|application\/(json|javascript|x-javascript)|image\/svg)/i;

function json(value, status = 200) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' },
  });
}

/** Decode a body we intend to rewrite; unknown charsets are treated as UTF-8. */
function decode(buffer, contentType) {
  const charset = /charset=([\w-]+)/i.exec(contentType)?.[1]?.toLowerCase() ?? 'utf-8';
  try {
    return new TextDecoder(charset).decode(buffer);
  } catch {
    return buffer.toString('utf8');
  }
}

/** Point every absolute editor path at the mounted prefix. */
export function rewrite(body) {
  let out = body;
  for (const prefix of REWRITE_PREFIXES) {
    // Only rewrite when the path starts right after a quote or a parenthesis:
    // that covers href/src attributes, string literals and template strings
    // while leaving prose like "见 /api/ 文档" alone.
    const pattern = new RegExp(`([\\"'\`(])${prefix.replace(/\//g, '\\/')}`, 'g');
    out = out.replace(pattern, `$1${PREFIX}${prefix}`);
  }
  return out;
}

/** Repo root: this file lives in <repo>/dsh-plugin/, so two levels up is the repo.
 *  Zero-config and follows the repo when it moves (link: installs keep the symlink
 *  resolved to the real repo path, so import.meta.url still lands inside it). */
const DEFAULT_REPO = join(dirname(fileURLToPath(import.meta.url)), '..');

export function apply(ctx, config = {}) {
  const port = Number(config.port ?? 8099);
  const repo = String(config.repo ?? DEFAULT_REPO);
  const home = process.env.DSH_HOME ?? join(homedir(), '.dsh');
  const logPath = join(home, 'shortvideo', 'server.log');
  const pythonOverride = typeof config.python === 'string' && config.python !== '' ? config.python : '';

  /** Spawned child, when this plugin owns the process. */
  let child = null;
  /** Resolved interpreter, cached after the first successful probe. */
  let python = '';

  const editorPath = join(repo, 'ui', 'preview.py');
  const installed = existsSync(editorPath);

  function candidates() {
    return [
      pythonOverride,
      process.env.SV_PY ?? '',
      join(repo, '.venv', 'bin', 'python'),
      join(dirname(repo), 'shortvideo-lab', '.venv', 'bin', 'python'),
      join(homedir(), 'shortvideo-lab', '.venv', 'bin', 'python'),
      'python3',
    ].filter((candidate) => candidate !== '');
  }

  /** First interpreter that can render: import PIL plus (imageio_ffmpeg OR a system
   *  ffmpeg on PATH — the toolchain falls back to it). macOS + brew ffmpeg passes. */
  function pickPython() {
    if (python !== '') return python;
    const probe = 'import PIL, shutil, importlib.util, sys; '
      + 'sys.exit(0 if importlib.util.find_spec("imageio_ffmpeg") or shutil.which("ffmpeg") else 1)';
    for (const candidate of candidates()) {
      const probeRun = spawnSync(candidate, ['-c', probe], { stdio: 'ignore', timeout: 15000 });
      if (probeRun.status === 0) {
        python = candidate;
        return python;
      }
    }
    return '';
  }

  /** True when the editor answers on its port. */
  function probe(timeout = 1200) {
    return new Promise((resolveProbe) => {
      const request = http.get({ host: '127.0.0.1', port, path: '/api/projects', timeout }, (response) => {
        response.resume();
        resolveProbe(response.statusCode === 200);
      });
      request.on('timeout', () => { request.destroy(); resolveProbe(false); });
      request.on('error', () => resolveProbe(false));
    });
  }

  async function waitUntilUp(ms = 12000) {
    const deadline = Date.now() + ms;
    while (Date.now() < deadline) {
      if (await probe(600)) return true;
      await new Promise((resolveWait) => setTimeout(resolveWait, 300));
    }
    return false;
  }

  /** PIDs of OUR editor listening on the port: stale instances this Harness
   *  process has no handle on (spawned detached, outlived an app restart).
   *  Only preview.py is ever reclaimed — a foreign squatter is left alone. */
  function stalePids() {
    const listing = spawnSync('lsof', ['-ti', `tcp:${port}`, '-sTCP:LISTEN'], { encoding: 'utf8', timeout: 5000 });
    const pids = String(listing.stdout ?? '').split('\n')
      .map((line) => Number.parseInt(line, 10)).filter((pid) => Number.isInteger(pid) && pid > 0);
    const ours = [];
    for (const pid of pids) {
      const command = spawnSync('ps', ['-p', String(pid), '-o', 'command='], { encoding: 'utf8', timeout: 5000 });
      if (String(command.stdout ?? '').includes(editorPath)) ours.push(pid);
    }
    return ours;
  }

  /** SIGTERM stale editor instances (whole process group, so render children go too). */
  function killStale() {
    const pids = stalePids();
    for (const pid of pids) {
      try { process.kill(-pid, 'SIGTERM'); }
      catch { try { process.kill(pid, 'SIGTERM'); } catch { /* already gone */ } }
    }
    return pids.length;
  }

  /** Wait until reclaimed instances have released the port. */
  async function waitPortFree(ms = 3000) {
    const deadline = Date.now() + ms;
    while (Date.now() < deadline) {
      if (stalePids().length === 0) return true;
      await new Promise((resolveWait) => setTimeout(resolveWait, 200));
    }
    return false;
  }

  /** One timestamped line per spawn: the log used to hold bare banners,
   *  so a history of 30 restarts could not be told apart from a crash loop. */
  function logSpawn(interpreter) {
    try { appendFileSync(logPath, `[shortvideo] ${new Date().toISOString()} spawn port=${port} python=${interpreter}\n`); }
    catch { /* logging must never block a start */ }
  }

  /** Describe whatever is listening on the port right now (for error hints). */
  function portHolder() {
    const listing = spawnSync('lsof', ['-nP', '-iTCP', `:${port}`, '-sTCP:LISTEN'], { encoding: 'utf8', timeout: 5000 });
    return String(listing.stdout ?? '').split('\n').slice(1).map((line) => line.trim()).filter(Boolean).join('; ');
  }

  /** Start the editor if it is not already listening. */
  async function start() {
    if (await probe()) return { running: true, port, spawned: false };
    if (!installed) {
      return { running: false, port, error: `找不到编辑器：${editorPath}（在 config.repo 里指定仓库路径）` };
    }
    // Probe failed but a stale editor may still hold the port — reclaim it first,
    // otherwise the fresh spawn cannot bind and every retry burns 12 seconds.
    killStale();
    if (!(await waitPortFree())) {
      const holder = portHolder();
      return { running: false, port,
        error: `端口 ${port} 被非本插件的进程占用，无法启动${holder ? `（占用者：${holder}）` : ''}` };
    }
    const interpreter = pickPython() || 'python3';
    mkdirSync(dirname(logPath), { recursive: true });
    logSpawn(interpreter);
    const logFd = openSync(logPath, 'a');
    child = spawn(interpreter, [editorPath, '--port', String(port)], {
      cwd: repo,
      detached: true,
      stdio: ['ignore', logFd, logFd],
      env: { ...process.env, PYTHONUNBUFFERED: '1' },
    });
    child.unref();
    const up = await waitUntilUp();
    if (!up) {
      const holder = portHolder();
      return { running: false, port, spawned: true, pid: child.pid, python: interpreter, log: logPath,
        error: `启动 12 秒仍未响应${holder ? `；端口占用：${holder}` : ''}，看日志：${logPath}` };
    }
    return { running: true, port, spawned: true, pid: child.pid, python: interpreter, log: logPath };
  }

  function stop() {
    if (child === null) {
      // Handle lost (the detached editor survived a Harness restart): reclaim by port.
      const reclaimed = killStale();
      return reclaimed > 0
        ? { running: false, stopped: true, reclaimed }
        : { running: false, stopped: false, reason: '端口上没有旧编辑器实例' };
    }
    try {
      process.kill(-child.pid, 'SIGTERM');
    } catch {
      try { child.kill('SIGTERM'); } catch { /* already gone */ }
    }
    child = null;
    return { running: false, stopped: true };
  }

  async function status() {
    const running = await probe();
    return {
      running,
      installed,
      repo,
      port,
      url: `${PREFIX}/app/`,
      log: logPath,
      python: python !== '' ? python : (pythonOverride || '（未探测）'),
      ownedByPlugin: child !== null,
    };
  }

  /** 确保编辑器在跑（t2v 动作的前置）；起不来抛错给调用方。 */
  async function ensureUp() {
    if (await probe()) return;
    const started = await start();
    if (!started.running) throw new Error(started.error ?? '短视频服务没能启动');
  }

  /** 调编辑器自己的 HTTP API（agent 侧 t2v 动作与界面同一条后端路径）。 */
  function backendApi(portNum, method, path, body) {
    return new Promise((resolveApi, rejectApi) => {
      const payload = body === undefined ? null : Buffer.from(JSON.stringify(body), 'utf8');
      const request = http.request({
        host: '127.0.0.1', port: portNum, method, path,
        headers: payload === null ? {} : { 'content-type': 'application/json', 'content-length': payload.length },
      }, (answer) => {
        const chunks = [];
        answer.on('data', (chunk) => chunks.push(chunk));
        answer.on('end', () => {
          const text = Buffer.concat(chunks).toString('utf8');
          let data;
          try { data = JSON.parse(text); } catch { data = { raw: text.slice(0, 500) }; }
          if ((answer.statusCode ?? 500) >= 400) rejectApi(new Error(data?.error ?? `HTTP ${answer.statusCode}`));
          else resolveApi(data);
        });
      });
      request.on('error', rejectApi);
      request.setTimeout(30000, () => request.destroy(new Error('后端 API 超时')));
      if (payload !== null) request.write(payload);
      request.end();
    });
  }

  async function run(action, args = {}) {
    switch (action) {
      case 'status': return status();
      case 'start': return start();
      case 'stop': return stop();
      case 'restart': stop(); return start();
      case 't2v_status': await ensureUp(); return backendApi(port, 'GET', '/api/t2v/status');
      case 't2v_jobs': await ensureUp(); return backendApi(port, 'GET', '/api/t2v/jobs');
      case 't2v_generate': {
        await ensureUp();
        return backendApi(port, 'POST', '/api/t2v/generate', {
          prompt: args.prompt, model: args.model, duration: args.duration,
          aspect_ratio: args.aspect_ratio, resolution: args.resolution, seed: args.seed,
        });
      }
      default: throw new Error(`unhandled action: ${action}`);
    }
  }

  /** Proxy one request to the editor, rewriting textual responses. */
  function proxy(request, response, prefix) {
    const incoming = new URL(request.url ?? '/', 'http://127.0.0.1');
    let rest = incoming.pathname.slice(prefix.length);
    if (rest === '') rest = '/';
    const headers = { ...request.headers };
    delete headers.host;
    delete headers['accept-encoding'];      // keep bodies intact for rewriting
    // 告诉后端这次请求来自哪个挂载：/shortvideo（帧级剪辑台）的根要落到
    // 项目选择页，/videowork（视频工作台）的根才是素材中心——裸 8099 直连
    // 没有这个头，保持历史行为（根 = 素材中心）。
    headers['x-sv-prefix'] = prefix;

    const upstream = http.request({
      host: '127.0.0.1',
      port,
      method: request.method,
      path: `${rest}${incoming.search}`,
      headers,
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
        response.writeHead(answer.statusCode ?? 502, outHeaders);
        answer.pipe(response);
        return;
      }

      const chunks = [];
      answer.on('data', (chunk) => chunks.push(chunk));
      answer.on('end', () => {
        const body = rewrite(decode(Buffer.concat(chunks), contentType));
        const buffer = Buffer.from(body, 'utf8');
        outHeaders['content-length'] = String(buffer.length);
        response.writeHead(answer.statusCode ?? 200, outHeaders);
        response.end(buffer);
      });
    });

    upstream.on('error', (error) => {
      const payload = Buffer.from(JSON.stringify({
        error: `短视频服务不可用：${error.message}`,
        hint: '侧边栏里点「启动」，或检查端口是否被占用',
      }), 'utf8');
      response.writeHead(502, { 'content-type': 'application/json; charset=utf-8', 'content-length': String(payload.length) });
      response.end(payload);
    });

    request.pipe(upstream);
  }

  ctx.inject(['webServer'], (webCtx) => {
    for (const mountPrefix of PREFIXES) {
    webCtx.effect(() => webCtx.webServer.register({
      kind: 'prefix',
      path: mountPrefix,
      handler: async (request, response) => {
        // 只读挂载闸（看板）：写请求一律 405，提示制作走 agent / sv 命令。
        if (READONLY_PREFIXES.has(mountPrefix) && !['GET', 'HEAD'].includes(request.method ?? 'GET')) {
          const payload = Buffer.from(JSON.stringify({
            error: '看板只读：制作请走 DSH agent / sv 命令（status · run · report）',
          }), 'utf8');
          response.writeHead(405, { 'content-type': 'application/json; charset=utf-8', 'content-length': String(payload.length) });
          response.end(payload);
          return;
        }
        if (!(await probe())) {
          const started = await start();
          if (!started.running) {
            const payload = Buffer.from(JSON.stringify({ error: started.error ?? '短视频服务没起来', log: logPath }), 'utf8');
            response.writeHead(503, { 'content-type': 'application/json; charset=utf-8', 'content-length': String(payload.length) });
            response.end(payload);
            return;
          }
        }
        proxy(request, response, mountPrefix);
      },
    }), `shortvideo: proxy route ${mountPrefix}`);
    }
  });

  ctx.effect(() => ctx.connection.fetch.register({
    path: ROUTE,
    methods: ['POST'],
    requestBody: 'buffered',
    fetch: async (request) => {
      let body;
      try {
        body = await request.json();
      } catch {
        return json({ error: '请求体不是 JSON' }, 400);
      }
      try {
        return json(await run(String(body?.action ?? 'status'), body ?? {}));
      } catch (error) {
        ctx.logger?.warn?.(`shortvideo: action failed: ${error?.message ?? error}`);
        return json({ error: error?.message ?? String(error) }, 400);
      }
    },
  }), 'shortvideo: fetch route');

  ctx.effect(() => ctx.tools.register({
    name: 'shortvideo',
    description: '本地短视频工作台（侧边栏「视频工作台」同一条后端）：服务启停 + AI 文生视频（RunComfy）。'
      + 't2v_status=模型目录与登录态；t2v_generate=提交一条文生视频（prompt 必填，完成后自动进工作台素材库，'
      + '提交即返回任务卡，用 t2v_jobs 轮询进度）；t2v_jobs=任务列表。',
    parameters: {
      type: 'object',
      properties: {
        action: {
          type: 'string', enum: ACTIONS,
          description: 'status=看状态，start=启动服务，stop=停止，restart=重启，'
            + 't2v_status=AI生成状态（模型/登录），t2v_generate=提交AI文生视频，t2v_jobs=AI生成任务列表。',
        },
        prompt: { type: 'string', description: 't2v_generate：一句话画面描述（主体+动作+场景，音效可直接写 Audio: …）。' },
        model: { type: 'string', description: 't2v_generate：模型 id（t2v_status 里列出的），默认 happyhorse-1-0。' },
        duration: { type: 'number', description: 't2v_generate：时长秒数（按模型上限裁剪）。' },
        aspect_ratio: { type: 'string', enum: ['16:9', '9:16', '1:1', '4:3', '21:9'], description: 't2v_generate：画幅，默认 9:16 竖屏。' },
        resolution: { type: 'string', enum: ['720p', '1080p'], description: 't2v_generate：分辨率（仅部分模型支持）。' },
        seed: { type: 'number', description: 't2v_generate：随机种子（复现构图用，可省）。' },
      },
      required: ['action'],
      additionalProperties: false,
    },
    output: {
      schema: { type: 'object', additionalProperties: true },
      render(_args, value) {
        return [{ type: 'text', text: JSON.stringify(value, null, 2) }];
      },
    },
    async execute(args) {
      return run(String(args?.action ?? 'status'), args ?? {});
    },
  }), 'shortvideo: tool');

  ctx.logger?.info?.(`shortvideo: mount ${PREFIX} -> 127.0.0.1:${port} (repo ${repo})`);
}
