/* ============================================================
   视频工作台 · 极简版逻辑
   ------------------------------------------------------------
   人只做四件事：写一句话生成 / 看片 / 上传实拍 / 删除废片。
   其余生产工序全部属于 agent（sv 命令 + 同一套 HTTP API）。
   URL 约定沿用工作台口诀：裸字面量（"/api/…"），代理改写交给宿主。
   ============================================================ */
const $ = (s) => document.querySelector(s);

const S = {
  media: [], jobs: [], auto: [], st: null, q: "", timer: 0, cur: null, dragDepth: 0,
  mode: (() => { try { return localStorage.getItem("sv_gen_mode") || "free"; } catch { return "free"; } })(),
  llm: null,
};

async function jget(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
  return r.json();
}
async function jpost(url, body) {
  const r = await fetch(url, {
    method: "POST",
    headers: body instanceof FormData ? undefined : { "Content-Type": "application/json" },
    body: body instanceof FormData ? body : JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}
function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"]/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}
function toast(msg, err) {
  const el = document.createElement("div");
  el.className = "toast" + (err ? " bad" : "");
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => { el.style.opacity = "0"; el.style.transition = "opacity .3s"; }, err ? 4600 : 2100);
  setTimeout(() => el.remove(), err ? 5200 : 2600);
}
const fmtSize = (n) => !n ? "" : n < 1 << 20 ? `${Math.round(n / 1024)} KB` : `${(n / (1 << 20)).toFixed(1)} MB`;
const fmtDur = (d) => (d == null ? "—" : `${Number(d).toFixed(1)}s`);
const isAI = (m) => String(m.name || "").startsWith("AI·");
// 来源徽标：made_by 是服务端烙的出处（wizard=免费出片，t2v=RunComfy），AI· 前缀是旧约定
const madeByAI = (m) => m.made_by === "wizard" || m.made_by === "t2v" || isAI(m);

/* ------------------------------------------------------------ 素材墙 */

async function loadMedia() {
  try {
    const d = await jget("/api/media/list");
    S.media = d.media || [];
    S.llm = !!d.llm;
    updateWarn();
    renderWall();
  } catch (e) {
    toast(`素材加载失败：${e.message}`, true);
  }
}

function renderWall() {
  const wall = $("#wall");
  const q = S.q.trim().toLowerCase();
  const items = S.media.filter((m) => !q || String(m.name || "").toLowerCase().includes(q)).slice().reverse();
  const jobCards = [
    ...S.auto.map((a) => ({ ...a, kind: "free" })),
    ...S.jobs
      .filter((j) => ["running", "queued", "cancelling"].includes(j.status))
      .map((j) => ({ ...j, kind: "ai" })),
  ];
  $("#wallCount").textContent = S.media.length ? `（${S.media.length}）` : "";
  $("#wallEmpty").hidden = items.length > 0 || jobCards.length > 0;

  wall.innerHTML = jobCards.map((j) => {
    if (j.kind === "free") {
      const failed = j.status === "failed";
      return `<div class="card job${failed ? " jobfail" : ""}" data-jid="${esc(j.jid)}" title="${esc(j.goal)}">
        <div class="thumb">${failed ? '<span class="fx">✕</span>' : '<i class="spin"></i>'}</div>
        <div class="ci"><div class="nm">${esc(j.goal)}</div>
        <div class="mt">${esc(failed ? (j.err || "出片失败") : (j.log || "排队中…"))}</div>
        ${failed ? '<div class="jrow"><button type="button" class="tbtn" data-dismiss="' + esc(j.jid) + '">关闭</button></div>' : ""}
        </div></div>`;
    }
    const secs = Math.max(0, Math.round((Date.now() - new Date(String(j.created || "").replace(" ", "T")).getTime()) / 1000));
    return `<div class="card job" title="${esc(j.prompt)}">
      <div class="thumb"><i class="spin"></i></div>
      <div class="ci"><div class="nm">${esc(j.prompt)}</div>
      <div class="mt">AI 生成中 · 已用时 ${secs}s · ${esc(j.label || "")}</div></div>
    </div>`;
  }).join("") + items.map((m) => {
    const ar = m.w && m.h ? `${m.w} / ${m.h}` : "9 / 16";
    const badge = madeByAI(m) ? '<span class="badge ai">AI 生成</span>' : '<span class="badge cam">实拍</span>';
    const src = `/api/media/file?id=${encodeURIComponent(m.id)}`;
    const thumb = `/api/media/thumb?id=${encodeURIComponent(m.id)}&t=0.3&w=420`;
    const when = String(m.at || "").slice(5, 16);   // MM-DD HH:MM
    return `<div class="card" data-id="${esc(m.id)}" title="${esc(m.name)}">
      <div class="thumb" style="--ar:${ar}">${badge}
        <img loading="lazy" src="${thumb}" alt="" onerror="this.remove()">
        <video muted loop playsinline preload="none" data-src="${src}"></video>
      </div>
      <div class="ci"><div class="nm">${esc(m.name)}</div>
      <div class="mt">${fmtDur(m.dur)} · ${m.w && m.h ? m.w + "×" + m.h : "—"} · ${fmtSize(m.size)} · ${esc(when)}</div></div>
    </div>`;
  }).join("");
}

/* 悬停试播：把 data-src 换成真 src 才发起请求；划走即停。 */
function bindWall() {
  const wall = $("#wall");
  wall.addEventListener("click", (ev) => {
    const dis = ev.target.closest("[data-dismiss]");
    if (dis) {
      S.auto = S.auto.filter((x) => x.jid !== dis.dataset.dismiss);
      saveAuto();
      renderWall();
      return;
    }
    const card = ev.target.closest(".card");
    if (!card || card.classList.contains("job")) return;
    const m = S.media.find((x) => x.id === card.dataset.id);
    if (m) openLightbox(m);
  });
  wall.addEventListener("mouseover", (ev) => {
    const card = ev.target.closest(".card:not(.job)");
    if (!card || card.classList.contains("playing")) return;
    const v = card.querySelector("video");
    if (!v) return;
    if (!v.src) v.src = v.dataset.src;
    v.play().then(() => card.classList.add("playing")).catch(() => { /* 自动播放策略拒绝就算了 */ });
  });
  wall.addEventListener("mouseout", (ev) => {
    const card = ev.target.closest(".card.playing");
    if (!card) return;
    if (card.contains(ev.relatedTarget)) return;
    const v = card.querySelector("video");
    if (v) v.pause();
    card.classList.remove("playing");
  });
}

/* ------------------------------------------------------------ 详情弹层 */

function openLightbox(m) {
  S.cur = m;
  const src = `/api/media/file?id=${encodeURIComponent(m.id)}`;
  $("#lbVideo").src = src;
  $("#lbName").textContent = m.name || m.id;
  $("#lbMeta").textContent = [
    fmtDur(m.dur), m.w && m.h ? `${m.w}×${m.h}` : null,
    `${m.has_audio ? "有" : "无"}声`, m.codec, fmtSize(m.size), m.at,
    madeByAI(m) ? (m.made_by === "t2v" ? "AI 生成（RunComfy）" : "AI 免费出片") : "实拍导入",
  ].filter(Boolean).join(" · ");
  $("#lbDl").href = src + "&dl=1";
  $("#lightbox").hidden = false;
  $("#lbVideo").play().catch(() => { /* 让用户自己点播放 */ });
}

function closeLightbox() {
  $("#lbVideo").pause();
  $("#lbVideo").removeAttribute("src");
  $("#lbVideo").load();
  $("#lightbox").hidden = true;
  S.cur = null;
}

function bindLightbox() {
  $("#lbClose").onclick = closeLightbox;
  $("#lightbox").addEventListener("click", (ev) => { if (ev.target.id === "lightbox") closeLightbox(); });
  $("#lbDel").onclick = async () => {
    const m = S.cur;
    if (!m) return;
    if (!confirm(`删除「${m.name}」？时间线上引用它的段会一并移除。`)) return;
    try {
      await jpost("/api/media/delete", { id: m.id });
      closeLightbox();
      toast("已删除");
      loadMedia();
    } catch (e) { toast(e.message, true); }
  };
  $("#lbReveal").onclick = async () => {
    if (!S.cur) return;
    try { await jpost("/api/media/reveal", { id: S.cur.id }); } catch (e) { toast(e.message, true); }
  };
  $("#lbCopy").onclick = async () => {
    if (!S.cur) return;
    try { await navigator.clipboard.writeText(S.cur.path || ""); toast("路径已复制"); }
    catch { toast("复制失败（浏览器没给剪贴板权限）", true); }
  };
}

/* ------------------------------------------------------------ 生成（composer，双模式）
   free：一句话 → /api/wizard/auto（LLM 分镜 + 本地渲染，零付费）
   ai  ：一句话 → /api/t2v/generate（RunComfy 云端，按量计费） */

const SUB_TEXTS = {
  free: "一句话讲清这条片子说什么。LLM 写分镜 → 本地逐帧渲染<b>无声动效片</b>，零付费；横屏 16:9，约 2–5 分钟。要配音字幕成片，找 agent 走 sv 全流程。",
  ai: '画面主体 + 动作 + 场景；要音效直接写 <b>Audio: …</b>。成片自动出现在下方素材墙。',
};

function setMode(m) {
  S.mode = m;
  try { localStorage.setItem("sv_gen_mode", m); } catch { /* 忽略 */ }
  document.querySelectorAll("#genModes [data-m]").forEach((b) => b.classList.toggle("on", b.dataset.m === m));
  const free = m === "free";
  $("#aiOrient").hidden = !free;
  for (const id of ["aiModel", "aiDur", "aiAspect", "aiRes", "aiSeed"]) {
    $("#" + id).style.display = free ? "none" : "";
  }
  $("#genSub").innerHTML = SUB_TEXTS[m];
  updateWarn();
}

function t2vModel() { return (S.st.models || []).find((m) => m.id === $("#aiModel").value) || (S.st.models || [])[0]; }

function fillParams() {
  const m = t2vModel();
  const acc = (m && m.accepts) || [];
  const cands = [...new Set([5, 8, 10, 12, 15, (m && m.max_duration) || 15].filter((d) => d <= ((m && m.max_duration) || 15)))]
    .sort((a, b) => a - b);
  const want = m ? (m.default_duration || cands[0]) : 8;
  $("#aiDur").innerHTML = cands.map((d) => `<option value="${d}"${d === want ? " selected" : ""}>${d} 秒</option>`).join("");
  $("#aiDur").disabled = !acc.includes("duration");
  $("#aiAspect").disabled = !acc.includes("aspect_ratio");
  $("#aiRes").disabled = !acc.includes("resolution");
  $("#aiSeed").disabled = !acc.includes("seed");
}

async function loadStatus() {
  try {
    S.st = await jget("/api/t2v/status");
    const sel = $("#aiModel");
    sel.innerHTML = (S.st.models || []).map((m) => `<option value="${esc(m.id)}">${esc(m.label)}</option>`).join("");
    fillParams();
  } catch { /* 服务没起：提交时会报具体错误 */ }
  updateWarn();
}

/** 按当前模式给出前置条件红条：免费出片看 LLM 桥，AI 视频看 runcomfy 登录。 */
function updateWarn() {
  const warn = $("#aiWarn");
  let msg = "";
  if (S.mode === "free") {
    if (S.llm === false) {
      msg = "未配置 LLM：免费出片需要 LLM 写分镜。设 SV_LLM_BASE_URL / LLM_API_KEY，或写 media/llm.json（本机已接智谱 coding plan 的话无需改动）。";
    }
  } else if (S.st) {
    if (!S.st.cli_found) {
      msg = "runcomfy CLI 未安装：终端跑一次 npm i -g @runcomfy/cli，装完刷新本页。";
    } else if (!S.st.logged_in) {
      msg = "RunComfy 未登录：终端跑一次 runcomfy login（浏览器设备码授权），或设 RUNCOMFY_TOKEN。不想付费就切回「免费出片」。";
    }
  }
  warn.hidden = !msg;
  warn.textContent = msg;
}

async function submitGen() {
  const prompt = $("#aiPrompt").value.trim();
  if (!prompt) { toast("先写一句话：这条片子讲什么", true); return; }
  $("#aiGo").disabled = true;
  try {
    if (S.mode === "free") {
      const r = await jpost("/api/wizard/auto", {
        goal: prompt,
        orientation: $("#aiOrient").value,
      });
      S.auto.push({ jid: r.job, goal: prompt, status: "running", log: "排队中…" });
      saveAuto();
      $("#aiPrompt").value = "";
      toast("已提交免费出片，进度就在素材墙的任务卡里");
      pollJobs();
    } else {
      const m = t2vModel();
      await jpost("/api/t2v/generate", {
        prompt,
        model: m ? m.id : undefined,
        duration: Number($("#aiDur").value) || undefined,
        aspect_ratio: $("#aiAspect").disabled ? undefined : $("#aiAspect").value,
        resolution: $("#aiRes").disabled ? undefined : $("#aiRes").value,
        seed: $("#aiSeed").value.trim() || undefined,
      });
      $("#aiPrompt").value = "";
      toast("已提交生成，成片会自动出现在素材墙");
      pollJobs();
    }
  } catch (e) {
    toast(e.message, true);
  } finally {
    $("#aiGo").disabled = false;
  }
}

function bindComposer() {
  $("#aiGo").onclick = submitGen;
  $("#aiPrompt").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submitGen(); }
  });
  $("#aiModel").onchange = fillParams;
  document.querySelectorAll("#genModes [data-m]").forEach((b) => {
    b.onclick = () => setMode(b.dataset.m);
  });
}

/** 运行中的免费出片任务记到 localStorage：页面重开也能续上进度。 */
function saveAuto() {
  try {
    localStorage.setItem("sv_auto_jobs",
      JSON.stringify(S.auto.filter((x) => x.status === "running")));
  } catch { /* 存不了就算了 */ }
}

async function pollJobs() {
  try {
    const d = await jget("/api/t2v/jobs");
    S.jobs = d.jobs || [];
  } catch { /* 下轮再试 */ }
  let doneAuto = 0;
  for (const a of S.auto.filter((x) => x.status === "running")) {
    try {
      const j = await jget("/api/job?id=" + encodeURIComponent(a.jid));
      if (j.status === "done") {
        a.status = "done";
        a.log = (j.log || []).slice(-1)[0] || "";
        doneAuto++;
      } else if (j.status === "fail") {
        a.status = "failed";
        a.err = (j.log || []).slice(-3).join(" ").slice(-260) || "出片失败";
      } else {
        a.log = (j.log || []).slice(-1)[0] || a.log;
      }
    } catch { /* 下轮再试 */ }
  }
  if (doneAuto) {
    S.auto = S.auto.filter((x) => x.status !== "done");
    toast(`免费出片完成 ×${doneAuto}，已进素材墙`);
    loadMedia();
  }
  const activeT2V = S.jobs.some((j) => ["running", "queued", "cancelling"].includes(j.status));
  const activeAuto = S.auto.some((x) => x.status === "running");
  const activeCount = S.auto.filter((x) => x.status === "running").length
    + S.jobs.filter((j) => ["running", "queued"].includes(j.status)).length;
  $("#jobChip").hidden = !(activeT2V || activeAuto);
  $("#jobChipN").textContent = activeCount;
  renderWall();
  const justFailed = S.auto.find((x) => x.status === "failed" && !x.notified);
  if (justFailed) {
    S.auto.forEach((x) => { x.notified = true; });
    toast("出片失败：" + (justFailed.err || "看任务卡"), true);
  }
  saveAuto();
  if ((activeT2V || activeAuto) && !S.timer) S.timer = setInterval(pollJobs, 3000);
  if (!(activeT2V || activeAuto) && S.timer) { clearInterval(S.timer); S.timer = 0; }
}

/* ------------------------------------------------------------ 上传 / 拖拽 */

async function uploadFiles(files) {
  const vids = [...files].filter((f) => /\.(mp4|mov|webm|mkv|avi)$/i.test(f.name));
  if (!vids.length) { toast("只吃视频文件（mp4 / mov / webm / mkv / avi）", true); return; }
  const fd = new FormData();
  for (const f of vids) fd.append("files", f);
  try {
    const r = await jpost("/api/media/upload", fd);
    const n = (r.added || []).length, bad = (r.failed || []).length;
    toast(`已导入 ${n} 条${bad ? `，失败 ${bad} 条` : ""}`);
    loadMedia();
  } catch (e) { toast(e.message, true); }
}

function bindUpload() {
  $("#btnUpload").onclick = () => $("#fileInput").click();
  $("#fileInput").addEventListener("change", (e) => {
    uploadFiles(e.target.files);
    e.target.value = "";
  });
  const dz = $("#dropzone");
  window.addEventListener("dragenter", (e) => {
    e.preventDefault();
    if (![...(e.dataTransfer?.types || [])].includes("Files")) return;
    S.dragDepth++;
    dz.hidden = false;
  });
  window.addEventListener("dragleave", (e) => {
    e.preventDefault();
    S.dragDepth = Math.max(0, S.dragDepth - 1);
    if (!S.dragDepth) dz.hidden = true;
  });
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("drop", (e) => {
    e.preventDefault();
    S.dragDepth = 0;
    dz.hidden = true;
    if (e.dataTransfer?.files?.length) uploadFiles(e.dataTransfer.files);
  });
}

/* ------------------------------------------------------------ 看板 / 主题 / 全局 */

function bindChrome() {
  $("#btnBoard").onclick = () => {
    const f = $("#boardFrame");
    if (!f.src) f.src = "/app/board.html";
    $("#boardbox").hidden = false;
  };
  $("#boardClose").onclick = () => { $("#boardbox").hidden = true; };
  $("#boardbox").addEventListener("click", (ev) => { if (ev.target.id === "boardbox") $("#boardbox").hidden = true; });

  const btnTheme = $("#btnTheme");
  const paint = () => { btnTheme.textContent = document.documentElement.dataset.theme === "light" ? "🌙" : "☀️"; };
  btnTheme.onclick = () => {
    const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("sv_theme", next); } catch { /* 忽略 */ }
    paint();
  };
  paint();

  $("#wallSearch").addEventListener("input", (e) => { S.q = e.target.value; renderWall(); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (!$("#lightbox").hidden) closeLightbox();
      $("#boardbox").hidden = true;
    }
  });
}

/* ------------------------------------------------------------ boot */

/* 页面重开：把上次运行中的免费出片任务接回来继续跟进度 */
try { S.auto = JSON.parse(localStorage.getItem("sv_auto_jobs") || "[]"); } catch { S.auto = []; }
setMode(S.mode);
bindWall();
bindLightbox();
bindComposer();
bindUpload();
bindChrome();
loadStatus();
loadMedia();
pollJobs();
