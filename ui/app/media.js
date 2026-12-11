/* ============================================================
   视频工作台 —— 上传 → 时间线 → 自然语言 → 导出
   ------------------------------------------------------------
   状态唯一来源是 M.clips（每段 {id, media, in, out}）。
   手动改动走 snapshot→mutate→save；自然语言改动由服务端算好
   clips 整体换回来，两条路汇到同一个渲染函数，不会各画各的。
   ============================================================ */
const $ = (s) => document.querySelector(s);
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));

/* 挂载约定：所有 URL 用裸字面量（"/api/…" "/app/…" "/files/…"），
   DSH 代理统一改写加前缀，直连时不改写、路径本来就对。
   不要从 location.pathname 推前缀再拼接——代理改写后必然双重前缀 → 404。 */

const M = {
  media: [], clips: [], sel: -1, t: 0, playing: false, curIdx: -1,
  zoom: 36, undo: [], redo: [], rev: 0, raf: 0, pendingSeek: null,
  project: "工作台",
  folders: [],        // 文件夹路径清单（"旅行/2024"，"/" 分层级）
  view: "@all",       // "@all" 全部 / "@uncat" 未分类 / 路径 = 该文件夹直接内容
  fopen: new Set(),   // 树里手动展开的节点
  snap: (() => { try { return localStorage.getItem("sv_snap") !== "0"; } catch { return true; } })(),
  // 吸附（剪映磁吸）：拖动/裁剪时贴到相邻段边缘和播放头；状态存 localStorage
  rate: 1,            // JKL 变速预览：1 / 2 / 4
  q: "",              // 素材库搜索词（文件名包含即命中）
  sort: (() => { try { return localStorage.getItem("sv_sort") || "new"; } catch { return "new"; } })(),
  // 素材库排序：new 最新 / old 最早 / name 名称 / dur 时长（记忆偏好）
  exports: [],        // 已有导出成片（同名覆盖提示用）
  vol: (() => { const v = parseFloat(localStorage.getItem("sv_vol")); return Number.isFinite(v) ? clamp(v / 100, 0, 1) : 1; })(),
  muteGlobal: localStorage.getItem("sv_mute") === "1",
  msel: new Set(),    // 素材库多选（id 集合）：单击勾选，操作条批量移动/删除
};

let VA = $("#film"), VB = $("#filmB");
const film = () => VA;                 // 兼容旧引用：当前活动画面
const clipSrc = (i) => `/api/media/file?id=${encodeURIComponent(M.clips[i].media)}`;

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

/* ------------------------------------------------------------ 小工具 */
function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"]/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}
function toast(msg, err) {
  const el = document.createElement("div");
  el.className = "toast" + (err ? " bad" : "");
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => { el.style.opacity = "0"; el.style.transition = "opacity .3s"; }, err ? 4200 : 1800);
  setTimeout(() => el.remove(), err ? 4800 : 2300);
}
function fmtTC(t) {
  t = Math.max(0, t || 0);
  const mm = Math.floor(t / 60), ss = t - mm * 60;
  return `${String(mm).padStart(2, "0")}:${ss < 10 ? "0" : ""}${ss.toFixed(1)}`;
}
function mediaById(id) { return M.media.find((m) => m.id === id); }
function clipStartAbs(i) {
  let s = 0;
  for (let k = 0; k < i && k < M.clips.length; k++) s += M.clips[k].out - M.clips[k].in;
  return s;
}
function totalDur() { return clipStartAbs(M.clips.length); }
function clipAt(t) {
  let s = 0;
  for (let i = 0; i < M.clips.length; i++) {
    const d = M.clips[i].out - M.clips[i].in;
    if (t < s + d - 1e-6) return i;
    s += d;
  }
  return M.clips.length ? M.clips.length - 1 : -1;
}
const thumbURL = (mid, t, w = 160) =>
  `/api/media/thumb?id=${encodeURIComponent(mid)}&t=${t.toFixed(2)}&w=${w}`;

/* ------------------------------------------------------------ 素材池
   卡片不放操作按钮：右键素材出完整菜单（预览/下载/加时间线/重命名/
   移动到文件夹/删除），双击直接预览，空白处右键可上传/新建文件夹/刷新。
   素材库（#medialist2）按当前文件夹视图过滤，且卡片可拖去左侧文件夹树归类；
   粗剪台素材池（#medialist）永远显示全部——干活的地方不打折。 */
function renderPool() {
  const list = $("#medialist");
  const lib = $("#medialist2");
  stopHoverPreview();                          // 列表重画，悬停预览作废
  const sorters = {
    new: (a, b) => (b.at || "").localeCompare(a.at || "") || b.id.localeCompare(a.id),
    old: (a, b) => (a.at || "").localeCompare(b.at || "") || a.id.localeCompare(b.id),
    name: (a, b) => (a.name || "").localeCompare(b.name || "", "zh-Hans-CN"),
    dur: (a, b) => (b.dur || 0) - (a.dur || 0),
  };
  const libSeen = M.media.filter(inView)
    .filter((m) => !M.q || (m.name || "").toLowerCase().includes(M.q))
    .sort(sorters[M.sort] || sorters.new);
  const poolCnt = document.getElementById("poolCountB");
  const libCnt = $("#poolCount");
  if (poolCnt) poolCnt.textContent = M.media.length;
  if (libCnt) libCnt.textContent = libSeen.length;   // 跟网格同口径：文件夹视图 × 搜索词
  $("#drop").classList.toggle("has", M.media.length > 0);
  const card = (m) => `
    <div class="mcard" data-id="${esc(m.id)}" title="双击预览 · 右键更多操作 · 悬停试播">
      <div class="th" data-thumb="${thumbURL(m.id, Math.min(1, (m.dur || 1) * 0.25), 160)}"></div>
      <div class="inf">
        <div class="nm" title="${esc(m.name)}">${esc(m.name)}</div>
        <div class="mt">${(m.dur || 0).toFixed(1)}s · ${m.w || "?"}×${m.h || "?"}${m.has_audio ? "" : " · 无声"}${m.probe_error ? " · 探测失败" : ""}</div>
      </div>
    </div>`;

  // 缩略图懒加载：可见才向服务端要图（素材多了首屏请求减半以上）。
  // rootMargin 预载一屏外 120px，滚动不闪；观察器全局单例。
  window.__thumbObs = window.__thumbObs || new IntersectionObserver((es) => {
    for (const e of es) {
      if (!e.isIntersecting) continue;
      const el = e.target;
      el.style.backgroundImage = `url('${el.dataset.thumb}')`;
      window.__thumbObs.unobserve(el);
    }
  }, { rootMargin: "120px" });
  const libEmpty = M.q
    ? `<div class="meta" style="padding:2px 2px 10px">没有名字带「${esc(M.q)}」的素材。</div>`
    : M.view === "@uncat"
      ? `<div class="meta" style="padding:2px 2px 10px">没有未分类的素材，都归置好了。</div>`
      : M.view !== "@all"
        ? `<div class="meta" style="padding:2px 2px 10px">这个文件夹还没有素材。右键素材选「移动到」，或直接把素材拖到左侧文件夹上。</div>`
        : `<div class="meta" style="padding:2px 2px 10px">还没有素材。拖文件进来、点「＋上传」，或右键空白处上传。</div>`;
  list.innerHTML = M.media.map(card).join("") || libEmpty;
  lib.innerHTML = libSeen.map(card).join("") || libEmpty;
  const bind = (container, ctx) => (container || list).querySelectorAll(".mcard").forEach((cardEl) => {
    const id = cardEl.dataset.id;
    cardEl.addEventListener("contextmenu", (e) => {
      e.preventDefault(); e.stopPropagation();
      mediaContextMenu(mediaById(id), ctx, e.clientX, e.clientY);
    });
    cardEl.ondblclick = () => openPreview(id);
    // 素材库单击 = 多选勾选（文件管理器习惯；双击仍是预览）
    if (ctx === "lib") {
      cardEl.classList.toggle("selx", M.msel.has(id));
      cardEl.onclick = () => {
        M.msel.has(id) ? M.msel.delete(id) : M.msel.add(id);
        renderPool();
      };
    }
    // 悬停 0.5s 自动试播（剪映素材面板的手感）；挪开立即停
    cardEl.addEventListener("mouseenter", () => armHoverPreview(cardEl, mediaById(id)));
    cardEl.addEventListener("mouseleave", stopHoverPreview);
    if (ctx === "pool") {                 // 素材池卡片可拖进时间线（剪映主手势）
      cardEl.draggable = true;
      cardEl.ondragstart = (e) => {
        e.dataTransfer.setData("text/plain", id);
        e.dataTransfer.effectAllowed = "copy";
      };
    }
    if (ctx === "lib") {                  // 只有素材库的卡片可拖去文件夹树
      cardEl.draggable = true;
      cardEl.ondragstart = (e) => {
        e.dataTransfer.setData("text/plain", id);
        e.dataTransfer.effectAllowed = "move";
      };
    }
  });
  bind(list, "pool");
  bind(lib, "lib");
  document.querySelectorAll("#medialist .th[data-thumb], #medialist2 .th[data-thumb]")
    .forEach((el) => window.__thumbObs.observe(el));
  renderSelBar();
  renderFolderTree();
  renderCrumbs();
}

/* ------------------------------------------------------------ 素材库多选
   单击勾选（文件管理器习惯；双击仍是预览）→ 浮出操作条批量移动/删除。 */
function renderSelBar() {
  const tab = document.getElementById("tabLib");
  if (!tab) return;
  let bar = document.getElementById("selbar");
  if (!bar) { bar = document.createElement("div"); bar.id = "selbar"; tab.appendChild(bar); }
  const ids = [...M.msel].filter((id) => mediaById(id));   // 被删素材的引用自动出清
  if (ids.length !== M.msel.size) M.msel = new Set(ids);
  const show = document.body.dataset.tab === "lib" && ids.length > 0;
  bar.hidden = !show;
  if (!show) return;
  const sub = [{ icon: "📥", label: "未分类", fn: () => batchMove(ids, "") }];
  for (const f of flattenFolders())
    sub.push({ icon: "📁", label: f.path, indent: f.depth, fn: () => batchMove(ids, f.path) });
  sub.push("-", { icon: "＋", label: "新建文件夹并移入…",
                  fn: () => createFolderDialog(folderCtxPrefix(), ids) });
  bar.innerHTML = `<b>已选 ${ids.length}</b>
    <button data-a="rename">✎ 重命名</button>
    <button data-a="move">📂 移动到 ▸</button>
    <button data-a="del" class="danger">🗑 删除</button>
    <button data-a="clear">取消选择</button>`;
  bar.querySelector('[data-a="rename"]').onclick = () => batchRenameDialog(ids);
  bar.querySelector('[data-a="move"]').onclick = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    showMenu(r.left, r.top - 8, [{ icon: "📂", label: `移动 ${ids.length} 个素材到`, children: sub }]);
  };
  bar.querySelector('[data-a="del"]').onclick = () => {
    if (!confirm(`删除选中的 ${ids.length} 个素材？时间线上用到它们的段也会删，文件不可恢复。`)) return;
    (async () => {
      let last = null, n = 0;
      for (const id of ids) {
        try { last = await jpost("/api/media/delete", { id }); n++; }
        catch (e) { toast(e.message, true); }
      }
      if (last) { M.media = last.media || []; M.clips = last.timeline?.clips || []; }
      M.msel.clear();
      M.sel = -1; clampTime(); renderAll(); syncVideo(); saveSoon();
      toast(`已删除 ${n} 个素材`);
    })();
  };
  bar.querySelector('[data-a="clear"]').onclick = () => { M.msel.clear(); renderPool(); };
}

async function batchMove(ids, folder) {
  try {
    const r = await jpost("/api/media/move", { ids, folder });
    M.media = r.media || [];
    M.msel.clear();
    renderPool();
    toast(folder ? `已把 ${ids.length} 个素材移到 ${folder}` : "已移回未分类");
  } catch (e) { toast(e.message, true); }
}

/** 批量重命名：前缀 + 两位序号（前缀-01/02…），扩展名各自保留。
    服务端 rename 自带撞名去重，序号模式天然不冲突。 */
function batchRenameDialog(ids) {
  const mats = ids.map(mediaById).filter(Boolean);
  if (mats.length < 2) return toast("选两个以上素材再用批量重命名", true);
  const commonStem = (() => {   // 默认前缀：取第一个名字去扩展名、去序号尾巴
    const stem = (mats[0].name || "").replace(/\.[^.]+$/, "").replace(/\s*\d+$/, "");
    return stem || "素材";
  })();
  let scrim = $("#batchRenameScrim");
  if (!scrim) {
    scrim = document.createElement("div");
    scrim.className = "scrim";
    scrim.id = "batchRenameScrim";
    document.body.appendChild(scrim);
    scrim.onclick = (e) => { if (e.target === scrim) scrim.classList.remove("on"); };
  }
  scrim.innerHTML = `<div class="modal" style="width:440px">
    <header><h2>批量重命名（${ids.length} 个）</h2><button class="tbtn" id="brClose">×</button></header>
    <div class="body">
      <div class="field"><label>前缀（扩展名保留）</label>
        <input id="brPrefix" value="${esc(commonStem)}" autocomplete="off" spellcheck="false">
      </div>
      <div class="field"><label>起始序号</label>
        <input id="brStart" type="number" min="0" step="1" value="1" style="width:110px">
        <div class="meta" id="brPreview" style="margin-top:8px"></div>
      </div>
    </div>
    <footer><button class="tbtn" id="brCancel">取消</button>
      <button class="tbtn primary" id="brGo">重命名</button></footer>
  </div>`;
  const preview = () => {
    const p = $("#brPrefix").value.trim() || "素材";
    const start = Math.max(0, parseInt($("#brStart").value, 10) || 1);
    const joiner = /[-_\s]$/.test(p) ? "" : "-";   // 前缀已带连接符就不重复
    $("#brPreview").innerHTML =
      mats.map((m, i) => `「${esc(m.name)}」→ <b>${esc(p)}${joiner}${String(start + i).padStart(2, "0")}${esc((m.name.match(/\.[^.]+$/) || [""])[0])}</b>`).join("<br>");
  };
  preview();
  $("#brPrefix").oninput = preview;
  $("#brStart").oninput = preview;
  const close = () => scrim.classList.remove("on");
  $("#brClose").onclick = $("#brCancel").onclick = close;
  $("#brGo").onclick = async () => {
    const prefix = $("#brPrefix").value.trim() || "素材";
    const start = Math.max(0, parseInt($("#brStart").value, 10) || 1);
    const joiner = /[-_\s]$/.test(prefix) ? "" : "-";
    if (!confirm(`把这 ${ids.length} 个素材重命名为「${prefix}${joiner}${start}」起？`)) return;
    let n = 0;
    for (let i = 0; i < ids.length; i++) {
      const m = mediaById(ids[i]);
      if (!m) continue;
      try {
        const r = await jpost("/api/media/rename", { id: ids[i], name: `${prefix}${joiner}${String(start + i).padStart(2, "0")}` });
        M.media = r.media || M.media;
        n++;
      } catch (e) { toast(e.message, true); }
    }
    M.msel.clear();
    renderPool();
    close();
    toast(`已重命名 ${n} 个素材`);
  };
  scrim.classList.add("on");
}

/* 悬停试播：0.5s 后往缩略图里塞一个静音循环小视频，整个页面同一时刻最多一个 */
let _hoverTimer = 0, _hoverVid = null;
function stopHoverPreview() {
  clearTimeout(_hoverTimer);
  if (_hoverVid) {
    _hoverVid.pause(); _hoverVid.removeAttribute("src"); _hoverVid.load();
    _hoverVid.remove(); _hoverVid = null;
  }
}
function armHoverPreview(cardEl, m) {
  stopHoverPreview();
  if (!m || !(m.dur > 0) || m.probe_error) return;
  _hoverTimer = setTimeout(() => {
    const th = cardEl.querySelector(".th");
    if (!th || !cardEl.isConnected) return;
    const v = document.createElement("video");
    v.className = "thv"; v.muted = true; v.loop = true;
    v.playsInline = true; v.preload = "auto";
    v.src = `/api/media/file?id=${encodeURIComponent(m.id)}`;
    th.appendChild(v);
    v.play().catch(() => { /* 自动播被拦就算了，静图仍在 */ });
    _hoverVid = v;
  }, 500);
}

/* ------------------------------------------------------------ 右键菜单 */
let ctxEl = null, subEl = null;
function hideSub() { if (subEl) subEl.hidden = true; }
function hideCtxMenu() { hideSub(); if (ctxEl) ctxEl.hidden = true; }

function mkMenuItem(it, inSub = false) {
  const b = document.createElement("button");
  b.className = "ctxitem" + (it.danger ? " danger" : "") + (it.children ? " hassub" : "");
  if (it.indent) b.style.paddingLeft = `${10 + it.indent * 14}px`;
  b.innerHTML = `<span class="ic">${it.icon || ""}</span><span class="lb">${esc(it.label)}</span>` +
    (it.children ? '<span class="hint">▸</span>'
                 : (it.hint ? `<span class="hint">${esc(it.hint)}</span>` : ""));
  if (it.children) {                    // 二级子菜单（如「移动到 ▸」）
    const open = () => openSub(b, it.children);
    b.onmouseenter = open;
    b.onclick = open;
  } else {
    // 父菜单里的普通项：悬停时收起子菜单；子菜单自己的项绝不能绑这个，
    // 否则鼠标一碰它就把所在容器关了（Playwright 实测抓到的真 bug）
    if (!inSub) b.onmouseenter = hideSub;
    b.onclick = () => { hideCtxMenu(); it.fn && it.fn(); };
  }
  return b;
}

/** 单例菜单：items 里 "-" 画分隔线，其余 {icon,label,hint,danger,indent,children,fn}。 */
function showMenu(x, y, items) {
  if (!ctxEl) {
    ctxEl = document.createElement("div");
    ctxEl.id = "ctxmenu";
    document.body.appendChild(ctxEl);
    // 关闭路径：点外部 / Esc / 失焦 / 改窗口尺寸。不挂 scroll——程序性滚动
    // （比如自动化测试滚动入视口）会把菜单无声收掉，剪映也是点别处才关。
    window.addEventListener("pointerdown", (e) => {
      if (ctxEl.contains(e.target) || (subEl && subEl.contains(e.target))) return;
      hideCtxMenu();
    }, true);
    window.addEventListener("blur", hideCtxMenu);
    window.addEventListener("resize", hideCtxMenu);
  }
  ctxEl.innerHTML = "";
  for (const it of items) {
    if (it === "-") {
      const s = document.createElement("i");
      s.className = "ctxsep";
      ctxEl.appendChild(s);
      continue;
    }
    ctxEl.appendChild(mkMenuItem(it));
  }
  ctxEl.hidden = false;
  const r = ctxEl.getBoundingClientRect();          // 贴边翻转，不超出视口
  ctxEl.style.left = `${Math.max(6, Math.min(x, window.innerWidth - r.width - 6))}px`;
  ctxEl.style.top = `${Math.max(6, Math.min(y, window.innerHeight - r.height - 6))}px`;
}

/** 子菜单：贴着父项右侧弹出，放不下就翻到左边。 */
function openSub(anchor, items) {
  if (!subEl) {
    subEl = document.createElement("div");
    subEl.id = "ctxsub";
    document.body.appendChild(subEl);
  }
  subEl.innerHTML = "";
  for (const it of items) {
    if (it === "-") {
      const s = document.createElement("i");
      s.className = "ctxsep";
      subEl.appendChild(s);
      continue;
    }
    const b = mkMenuItem(it, true);
    b.onclick = () => { hideCtxMenu(); it.fn && it.fn(); };
    subEl.appendChild(b);
  }
  subEl.hidden = false;
  const r = anchor.getBoundingClientRect();
  const sr = subEl.getBoundingClientRect();
  let left = r.right + 2;
  if (left + sr.width > window.innerWidth - 6) left = r.left - sr.width - 2;
  subEl.style.left = `${Math.max(6, left)}px`;
  subEl.style.top = `${Math.max(6, Math.min(r.top - 4, window.innerHeight - sr.height - 6))}px`;
}

/** 素材的菜单：文件操作为主，「加到时间线」只对探测出时长的素材给。
    从素材库页加完自动跳粗剪台，让人看到它进了时间线。 */
function mediaContextMenu(m, ctx, x, y) {
  if (!m) return;
  stopHoverPreview();                // 别让浮动试播在菜单底下继续播
  const items = [
    { icon: "▶", label: "预览", hint: "双击", fn: () => openPreview(m.id) },
    { icon: "⬇", label: "下载到本地", fn: () => downloadMedia(m) },
  ];
  if (m.dur > 0) items.push({
    icon: "＋", label: "加到时间线末尾", fn: () => {
      snapshot();
      appendClip(m.id);
      if (ctx === "lib") switchTab("cut");
    },
  });
  items.push("-", { icon: "✎", label: "重命名", fn: () => renameMedia(m) },
    {
      icon: "⧉", label: "复制文件路径", fn: async () => {
        try {
          await navigator.clipboard.writeText(m.path || "");
          toast("路径已复制");
        } catch { toast("复制失败（浏览器不给剪贴板权限）", true); }
      },
    },
    { icon: "↗", label: "在 Finder 中显示", fn: () => revealMedia(m) });
  if (ctx === "lib") {   // 归类动作放素材库：树在这里，移动完看得见结果
    const sub = [{ icon: "📥", label: "未分类", fn: () => moveMedia([m.id], "") }];
    const flat = flattenFolders();
    if (flat.length) sub.push("-");
    for (const f of flat) {
      sub.push({ icon: "📁", label: f.path, indent: f.depth, fn: () => moveMedia([m.id], f.path) });
    }
    sub.push("-", {
      icon: "＋", label: "新建文件夹并移入…",
      fn: () => createFolderDialog(folderCtxPrefix(), [m.id]),
    });
    items.push({ icon: "📂", label: "移动到", children: sub });
  }
  items.push("-",
    { icon: "✕", label: "删除", danger: true, fn: () => deleteMedia(m.id) });
  showMenu(x, y, items);
}

/** 当前视图是文件夹时，新建/移入默认挂在该文件夹下。 */
function folderCtxPrefix() {
  return M.view !== "@all" && M.view !== "@uncat" ? `${M.view}/` : "";
}

/** 空白处的菜单：上传 / 新建文件夹 / 刷新。 */
function blankContextMenu(ctx, x, y) {
  const items = [
    { icon: "⬆", label: "上传素材文件", fn: () => $("#fileInput").click() },
    { icon: "📁", label: "导入整个文件夹", fn: () => $("#dirInput").click() },
  ];
  if (ctx === "lib") {
    items.push({
      icon: "＋",
      label: folderCtxPrefix() ? "新建子文件夹" : "新建文件夹",
      fn: () => createFolderDialog(folderCtxPrefix()),
    });
  }
  items.push({
    icon: "↻", label: "刷新列表", fn: async () => {
      try {
        const d = await jget("/api/media/list");
        M.media = d.media || [];
        M.folders = d.folders || [];
        renderPool();
        toast("已刷新");
      } catch (e) { toast(e.message, true); }
    },
  });
  showMenu(x, y, items);
}

/* ------------------------------------------------------------ 素材操作 */
function downloadMedia(m) {
  const a = document.createElement("a");
  a.href = `/api/media/file?id=${encodeURIComponent(m.id)}&dl=1`;
  a.download = m.name || "";
  document.body.appendChild(a);
  a.click();
  a.remove();
  toast(`正在下载「${m.name}」`);
}

async function deleteMedia(id) {
  const m = mediaById(id);
  if (!confirm(`删除素材「${m && m.name}」？（时间线上用到它的段也会删，文件不可恢复）`)) return;
  try {
    const r = await jpost("/api/media/delete", { id });
    M.media = r.media || []; M.clips = r.timeline?.clips || [];
    M.sel = -1; clampTime(); renderAll(); syncVideo(); saveSoon();
    toast(`已删除 ${m && m.name}`);
  } catch (e) { toast(e.message, true); }
}

async function revealMedia(m) {
  try {
    await jpost("/api/media/reveal", { id: m.id });
    toast("已在 Finder 中定位");
  } catch (e) { toast(e.message, true); }
}

/** 重命名小弹层：预填原名、选中主名（扩展名不动），回车提交。 */
function renameMedia(m) {
  let scrim = $("#renameScrim");
  if (!scrim) {
    scrim = document.createElement("div");
    scrim.className = "scrim";
    scrim.id = "renameScrim";
    scrim.innerHTML = `<div class="modal" style="width:400px">
      <header><h2>重命名素材</h2><button class="tbtn" id="rnClose">×</button></header>
      <div class="body">
        <div class="field"><label>新名字（省略扩展名会保留原格式）</label>
          <input id="rnInput" autocomplete="off" spellcheck="false"></div>
      </div>
      <footer><button class="tbtn" id="rnCancel">取消</button>
        <button class="tbtn primary" id="rnGo">重命名</button></footer>
    </div>`;
    document.body.appendChild(scrim);
    $("#rnClose").onclick = $("#rnCancel").onclick = () => scrim.classList.remove("on");
    scrim.onclick = (e) => { if (e.target === scrim) scrim.classList.remove("on"); };
    const submit = async () => {
      const name = $("#rnInput").value.trim();
      if (!name) return toast("名字不能为空", true);
      try {
        const r = await jpost("/api/media/rename", { id: scrim.dataset.id, name });
        M.media = r.media || [];
        renderPool();
        scrim.classList.remove("on");
        toast("已重命名");
      } catch (e) { toast(e.message, true); }
    };
    $("#rnGo").onclick = submit;
    $("#rnInput").onkeydown = (e) => {
      if (e.key === "Enter") { e.preventDefault(); submit(); }
    };
  }
  scrim.dataset.id = m.id;
  $("#rnInput").value = m.name || "";
  const dot = (m.name || "").lastIndexOf(".");       // 只选主名，扩展名不动
  setTimeout(() => {
    $("#rnInput").focus();
    $("#rnInput").setSelectionRange(0, dot > 0 ? dot : (m.name || "").length);
  }, 30);
  scrim.classList.add("on");
}

/** 预览弹层：大窗播放 + 完整探测属性 + 下载入口。 */
function openPreview(mid) {
  const m = mediaById(mid);
  if (!m) return;
  let scrim = $("#previewScrim");
  if (!scrim) {
    scrim = document.createElement("div");
    scrim.className = "scrim";
    scrim.id = "previewScrim";
    scrim.innerHTML = `<div class="modal" style="width:640px">
      <header><h2 id="pvTitle">素材预览</h2><button class="tbtn" id="pvClose">×</button></header>
      <div class="body">
        <video id="pvVideo" controls playsinline style="width:100%;max-height:52vh;background:#000;border-radius:8px"></video>
        <div id="pvProps" class="meta" style="margin-top:12px"></div>
      </div>
      <footer><button class="tbtn" id="pvOk">关闭</button>
        <a class="btn" id="pvDown" download title="下载原文件">⬇ 下载到本地</a></footer>
    </div>`;
    document.body.appendChild(scrim);
    $("#pvClose").onclick = $("#pvOk").onclick = () => {
      $("#pvVideo").pause();
      scrim.classList.remove("on");
    };
    scrim.onclick = (e) => {
      if (e.target === scrim) { $("#pvVideo").pause(); scrim.classList.remove("on"); }
    };
  }
  $("#pvTitle").textContent = m.name;
  $("#pvVideo").src = `/api/media/file?id=${encodeURIComponent(m.id)}`;
  $("#pvProps").innerHTML = `
    <div class="kv"><span>文件夹</span><b title="${esc(m.folder || "")}">${esc(m.folder || "未分类")}</b></div>
    <div class="kv"><span>时长</span><b>${(m.dur || 0).toFixed(2)}s</b></div>
    <div class="kv"><span>分辨率</span><b>${m.w || "?"}×${m.h || "?"}</b></div>
    <div class="kv"><span>帧率</span><b>${m.fps || "?"} fps</b></div>
    <div class="kv"><span>音轨</span><b>${m.has_audio ? "有" : "无"}</b></div>
    <div class="kv"><span>编码</span><b>${esc(m.codec || "?")}</b></div>
    <div class="kv"><span>体积</span><b>${m.size > 1048576 ? (m.size / 1048576).toFixed(1) + " MB" : Math.round((m.size || 0) / 1024) + " KB"}</b></div>
    <div class="kv"><span>导入时间</span><b>${esc(m.at || "—")}</b></div>
    <div class="kv"><span>文件</span><b title="${esc(m.path || "")}" style="max-width:330px">${esc(m.path || "—")}</b></div>
    ${m.probe_error ? `<div class="kv"><span>探测</span><b style="color:var(--warn)" title="${esc(m.probe_error)}">失败</b></div>` : ""}`;
  const a = $("#pvDown");
  a.href = `/api/media/file?id=${encodeURIComponent(m.id)}&dl=1`;
  a.download = m.name || "";
  scrim.classList.add("on");
}

/* ------------------------------------------------------------ 文件夹（嵌套）
   视图三态："@all" 全部 / "@uncat" 未分类 / 路径字符串 = 该文件夹的直接内容。
   左侧树管导航和归类（点击进视图、拖卡片归类、右键管理），面包屑管回退。 */
function inView(m) {
  if (M.view === "@all") return true;
  const f = m.folder || "";
  return M.view === "@uncat" ? f === "" : f === M.view;
}

/** 递归计数：文件夹自己 + 全部子孙里的素材。 */
function folderCount(path) {
  const pre = `${path}/`;
  return M.media.filter((m) => {
    const f = m.folder || "";
    return f === path || f.startsWith(pre);
  }).length;
}

const uncatCount = () => M.media.filter((m) => !(m.folder || "")).length;

function ancestorsOpen(path) {
  const segs = path.split("/");
  for (let i = 1; i < segs.length; i++) M.fopen.add(segs.slice(0, i).join("/"));
}

function switchView(v) {
  M.view = v;
  M.msel.clear();             // 换了文件夹视图就清空多选（Finder/资源管理器同款习惯）
  if (v && v !== "@all" && v !== "@uncat") ancestorsOpen(v);
  renderPool();               // renderPool 连着刷树和面包屑，一处出口
}

/** 按存储顺序拍平成 [{path, depth}]，喂「移动到」子菜单。 */
function flattenFolders() {
  const out = [];
  const walk = (prefix, depth) => {
    for (const p of M.folders) {
      const parent = p.includes("/") ? p.slice(0, p.lastIndexOf("/")) : "";
      if (parent === prefix) {
        out.push({ path: p, depth });
        walk(p, depth + 1);
      }
    }
  };
  walk("", 0);
  return out;
}

function renderFolderTree() {
  const box = document.getElementById("ftree");
  if (!box) return;
  const node = (path, depth) => {
    const name = path.split("/").pop();
    const kids = M.folders.filter((p) =>
      (p.includes("/") ? p.slice(0, p.lastIndexOf("/")) : "") === path);
    const open = M.fopen.has(path) || M.view === path;
    return `
    <div class="fnode${M.view === path ? " on" : ""}" data-path="${esc(path)}" style="padding-left:${6 + depth * 14}px">
      <span class="tw" data-tw="1">${kids.length ? (open ? "▾" : "▸") : ""}</span>
      <span class="fi">${open && kids.length ? "📂" : "📁"}</span>
      <span class="fn" title="${esc(path)}">${esc(name)}</span>
      <span class="fc">${folderCount(path)}</span>
    </div>` +
      (open && kids.length ? kids.map((k) => node(k, depth + 1)).join("") : "");
  };
  box.innerHTML = `
    <div class="fnode root${M.view === "@all" ? " on" : ""}" data-path="@all">
      <span class="tw"></span><span class="fi">🗂️</span><span class="fn">全部素材</span>
      <span class="fc">${M.media.length}</span>
    </div>` +
    M.folders.filter((p) => !p.includes("/")).map((p) => node(p, 0)).join("") + `
    <div class="fnode${M.view === "@uncat" ? " on" : ""}" data-path="@uncat">
      <span class="tw"></span><span class="fi">📥</span><span class="fn">未分类</span>
      <span class="fc">${uncatCount()}</span>
    </div>`;
  box.querySelectorAll(".fnode").forEach((el) => {
    const path = el.dataset.path;
    el.onclick = (e) => {
      if (e.target.closest(".tw") && e.target.textContent) {   // 点折叠箭头只折叠，不跳视图
        M.fopen.has(path) ? M.fopen.delete(path) : M.fopen.add(path);
        renderFolderTree();
        return;
      }
      switchView(path);
    };
    el.oncontextmenu = (e) => {
      e.preventDefault(); e.stopPropagation();
      folderContextMenu(path, e.clientX, e.clientY);
    };
    if (path === "@all") return;               // 全部素材不是归类的目标
    el.addEventListener("dragover", (e) => { e.preventDefault(); el.classList.add("dropok"); });
    el.addEventListener("dragleave", () => el.classList.remove("dropok"));
    el.addEventListener("drop", (e) => {
      e.preventDefault();
      el.classList.remove("dropok");
      const id = e.dataTransfer?.getData("text/plain");
      if (id) moveMedia([id], path === "@uncat" ? "" : path);
    });
  });
}

function renderCrumbs() {
  const box = document.getElementById("crumbs");
  if (!box) return;
  const parts = [{ label: "全部素材", view: "@all" }];
  if (M.view === "@uncat") parts.push({ label: "未分类", view: "@uncat" });
  else if (M.view !== "@all") {
    const segs = M.view.split("/");
    for (let i = 0; i < segs.length; i++) {
      parts.push({ label: segs[i], view: segs.slice(0, i + 1).join("/") });
    }
  }
  box.innerHTML = parts.map((p, i) =>
    `<button data-view="${esc(p.view)}" class="${i === parts.length - 1 ? "on" : ""}">${esc(p.label)}</button>`)
    .join('<i>›</i>');
  box.querySelectorAll("[data-view]").forEach((b) => {
    b.onclick = () => switchView(b.dataset.view);
  });
}

function folderContextMenu(path, x, y) {
  if (path === "@all" || path === "@uncat") {
    showMenu(x, y, [{ icon: "＋", label: "新建文件夹", fn: () => createFolderDialog("") }]);
    return;
  }
  showMenu(x, y, [
    { icon: "＋", label: "新建子文件夹", fn: () => createFolderDialog(`${path}/`) },
    { icon: "✎", label: "重命名", fn: () => renameFolderDialog(path) },
    "-",
    { icon: "✕", label: "删除文件夹", danger: true, fn: () => deleteFolder(path) },
  ]);
}

async function moveMedia(ids, folder) {
  try {
    const r = await jpost("/api/media/move", { ids, folder });
    M.media = r.media || [];
    renderPool();
    toast(folder ? `已移到 ${folder}` : "已移回未分类");
  } catch (e) { toast(e.message, true); }
}

/** 新建/重命名共用的输入小弹层：onOk 返回 false 表示没成功，弹层不关。 */
let _fdOk = null;
function folderDialog({ title, label, value = "", placeholder = "", onOk }) {
  let scrim = $("#folderScrim");
  if (!scrim) {
    scrim = document.createElement("div");
    scrim.className = "scrim";
    scrim.id = "folderScrim";
    scrim.innerHTML = `<div class="modal" style="width:400px">
      <header><h2 id="fdTitle">新建文件夹</h2><button class="tbtn" id="fdClose">×</button></header>
      <div class="body">
        <div class="field"><label id="fdLabel">路径</label>
          <input id="fdInput" autocomplete="off" spellcheck="false"></div>
      </div>
      <footer><button class="tbtn" id="fdCancel">取消</button>
        <button class="tbtn primary" id="fdGo">确定</button></footer>
    </div>`;
    document.body.appendChild(scrim);
    $("#fdClose").onclick = $("#fdCancel").onclick = () => scrim.classList.remove("on");
    scrim.onclick = (e) => { if (e.target === scrim) scrim.classList.remove("on"); };
    const submit = async () => {
      const v = $("#fdInput").value;
      if (!v.trim()) return toast("名字不能为空", true);
      if (!_fdOk) return scrim.classList.remove("on");
      const ok = await _fdOk(v);
      if (ok !== false) scrim.classList.remove("on");
    };
    $("#fdGo").onclick = submit;
    $("#fdInput").onkeydown = (e) => {
      if (e.key === "Enter") { e.preventDefault(); submit(); }
    };
  }
  _fdOk = onOk;
  $("#fdTitle").textContent = title;
  $("#fdLabel").textContent = label;
  $("#fdInput").value = value;
  $("#fdInput").placeholder = placeholder;
  scrim.classList.add("on");
  setTimeout(() => {
    $("#fdInput").focus();
    const dot = value.lastIndexOf("/");
    $("#fdInput").setSelectionRange(dot + 1, value.length);   // 只选末级名字
  }, 30);
}

/** prefill 形如 "旅行/" 时表示在该文件夹下新建子文件夹。moveIds 非空则建完把素材移进去。 */
function createFolderDialog(prefill = "", moveIds = null) {
  folderDialog({
    title: "新建文件夹",
    label: "路径（用 / 分层，如 旅行/2024，上级没有会自动建）",
    value: prefill, placeholder: "如 旅行/2024",
    onOk: async (v) => {
      try {
        const r = await jpost("/api/media/folder/create", { path: v });
        M.folders = r.folders;
        if (moveIds) {
          const r2 = await jpost("/api/media/move", { ids: moveIds, folder: r.created });
          M.media = r2.media || [];
          toast(r.existed ? `已移到 ${r.created}（文件夹已存在）` : `已移到 ${r.created}`);
          switchView(r.created);
          return true;
        }
        if (r.existed) {   // 普通新建撞名：留在弹层里让人改个新名字
          toast(`已存在同名文件夹：${r.created}`, true);
          return false;
        }
        toast(`已创建 ${r.created}`);
        switchView(r.created);
        return true;
      } catch (e) { toast(e.message, true); return false; }
    },
  });
}

function renameFolderDialog(path) {
  folderDialog({
    title: "重命名文件夹",
    label: `新名字（${path} 下的子文件夹会跟着改）`,
    value: path.split("/").pop(),
    onOk: async (v) => {
      try {
        const r = await jpost("/api/media/folder/rename", { path, name: v });
        M.folders = r.folders;
        M.media = r.media || [];
        const parent = path.includes("/") ? `${path.slice(0, path.lastIndexOf("/"))}/` : "";
        const np = `${parent}${v}`;
        // 展开状态的前缀也跟着映射，否则改名后整棵子树塌回去（走查抓到）
        const nf = new Set();
        for (const p of M.fopen) {
          nf.add(p === path ? np : p.startsWith(`${path}/`) ? np + p.slice(path.length) : p);
        }
        M.fopen = nf;
        if (M.view === path) switchView(np);
        else if (M.view.startsWith(`${path}/`)) switchView(np + M.view.slice(path.length));
        else renderPool();
        toast(`已重命名为 ${np}`);
        return true;
      } catch (e) { toast(e.message, true); return false; }
    },
  });
}

async function deleteFolder(path) {
  const n = folderCount(path);
  if (!confirm(`删除文件夹「${path}」？里面 ${n} 个素材会移回未分类（素材本身不删）。`)) return;
  try {
    const r = await jpost("/api/media/folder/delete", { path });
    M.folders = r.folders;
    M.media = r.media || [];
    if (M.view === path || M.view.startsWith(`${path}/`)) switchView("@all");
    else renderPool();
    toast(`已删除文件夹「${path}」`);
  } catch (e) { toast(e.message, true); }
}

async function appendClip(mid) {
  const m = mediaById(mid);
  if (!m || !(m.dur > 0)) return toast("这段探测不出时长，加不进时间线", true);
  M.clips.push({ id: nextClipId(), media: mid, in: 0, out: round3(m.dur) });
  M.sel = M.clips.length - 1;
  renderAll(); saveSoon();
  toast(`已加「${m.name}」，共 ${M.clips.length} 段`);
}
function nextClipId() {
  const ids = new Set(M.clips.map((c) => c.id));
  let k = 1;
  while (ids.has(`c${k}`)) k++;
  return `c${k}`;
}
const round3 = (v) => Math.round(v * 1000) / 1000;

/* ------------------------------------------------------------ 时间线 */
function renderTimeline() {
  const body = $("#tlBody"), track = $("#track"), ruler = $("#ruler");
  const width = Math.max(body.clientWidth, totalDur() * M.zoom + 240);
  ruler.style.width = track.parentElement.style.width = `${width}px`;

  // 刻度：挑一个像素间距 ≥64px 的整秒档
  const steps = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300];
  const step = steps.find((s) => s * M.zoom >= 64) || 300;
  let marks = "";
  for (let t = 0; t * M.zoom <= width; t += step) {
    marks += `<span style="left:${t * M.zoom}px">${fmtTC(t)}</span><i style="left:${t * M.zoom}px"></i>`;
  }
  ruler.innerHTML = marks;

  track.innerHTML = M.clips.map((c, i) => {
    const m = mediaById(c.media) || {};
    const left = clipStartAbs(i) * M.zoom;
    const w = Math.max(18, (c.out - c.in) * M.zoom);
    const seg = Math.max(c.out - c.in, 0.01);
    // 胶片条密度随缩放自适应：约 54px 一帧，3~14 帧封顶；
    // 缩略图宽度随单帧显示宽放大（量化到 40 档，服务端缓存集合有界）
    const nf = clamp(Math.round(w / 54), 3, 14);
    const tw = clamp(Math.round((w / nf) * 1.8 / 40) * 40, 120, 320);
    const fr = Array.from({ length: nf }, (_, k) => (k + 0.5) / nf);
    const strip = fr.map((f) => {
      const t = clamp(c.in + seg * f, 0, Math.max((m.dur || 0) - 0.05, 0));
      return `<i style="background-image:url('${thumbURL(c.media, t, tw)}')"></i>`;
    }).join("");
    return `
    <div class="clip ${i === M.sel ? "sel" : ""}" data-i="${i}" style="left:${left}px;width:${w}px">
      <div class="strip">${strip}</div>
      <span class="midx">${i + 1}</span>
      <span class="mname">${esc(m.name || c.media)}</span>
      <span class="mdur">${(c.out - c.in).toFixed(1)}s</span>
      ${c.mute ? '<span class="mmute">已静音</span>' : ""}
      <span class="trim-h l" title="拖动裁掉段头"></span>
      <span class="trim-h r" title="拖动裁掉段尾"></span>
    </div>`;
  }).join("");
  $("#stageEmpty").style.display = M.clips.length ? "none" : "";
  $("#tlInfo").textContent = M.clips.length
    ? `${M.clips.length} 段 · 成片约 ${fmtTC(totalDur())} · 导出后以 ffmpeg 实际时长为准`
    : "时间线是空的——右键左侧素材选「加到时间线末尾」，或直接对顶部指令栏说「导入桌面上的 xx.mp4」";
  updatePlayhead();
}

function updatePlayhead() {
  const body = $("#tlBody");
  $("#playhead").style.left = `${M.t * M.zoom}px`;
  $("#tcNow").textContent = fmtTC(M.t);
  $("#tcTotal").textContent = fmtTC(totalDur());
  const px = M.t * M.zoom;
  if (M.playing && (px < body.scrollLeft || px > body.scrollLeft + body.clientWidth - 60)) {
    body.scrollLeft = px - body.clientWidth * 0.25;
  }
  const i = clipAt(M.t);
  const c = M.clips[i];
  $("#clipPill").textContent = c ? `第 ${i + 1} 段` : "—";
  $("#clipBadge").textContent = c ? `${i + 1} / ${M.clips.length}` : "";
  const hint = document.getElementById("stageHint");
  if (hint) hint.hidden = !(M.clips.length && !M.playing && M.t < 0.05);
}

/* ------------------------------------------------------------ 预览同步 */
function ensureOn(v, i, localT, andPlay) {
  const c = M.clips[i];
  if (!c) { v.removeAttribute("src"); v.dataset.src = ""; return; }
  const src = clipSrc(i);
  v.dataset.clip = String(i);
  v.muted = !!c.mute || M.muteGlobal;   // 段静音优先，主静音叠加
  v.volume = M.vol;                     // 主音量（走带条滑杆，记忆偏好）
  if (v.dataset.src !== src) {
    v.dataset.src = src;
    v.dataset.pending = String(localT);
    v.src = src;
    v.load();
    if (andPlay) v.play().catch(() => {});
    const m = mediaById(c.media) || {};
    $("#scaleTag").textContent = m.w
      ? `${m.w}×${m.h}${m.has_audio ? "" : " · 无声"}${c.mute ? " · 已静音" : ""}` : "";
  } else {
    if (Math.abs(v.currentTime - localT) > 0.12) {
      v.dataset.pending = String(localT);
      try { v.currentTime = localT; } catch { /* metadata 未就绪，交给 pending */ }
    }
    // 源已就位时也要真的开始播——之前这个分支把 andPlay 吞掉了，
    // 表现为"同一段里按播放键没反应"（浏览器实测抓到的真 bug）
    if (andPlay) v.play().catch(() => {});
  }
}
function ensureClip(i, localT, andPlay) { ensureOn(VA, i, localT, andPlay); }

function syncVideo() {
  if (!M.clips.length) return;
  const i = clipAt(M.t);
  const c = M.clips[i];
  const local = clamp(c.in + (M.t - clipStartAbs(i)), c.in, c.out);
  ensureClip(i, local, false);
  M.curIdx = i;
}

function seek(t) {
  M.t = clamp(t, 0, Math.max(totalDur() - 0.01, 0));
  syncVideo();
  updatePlayhead();
}

function startPlay() {
  if (!M.clips.length || M.playing) return;
  let i = clipAt(M.t);
  let c = M.clips[i];
  let local = c.in + (M.t - clipStartAbs(i));
  if (local >= c.out - 0.05 && i + 1 < M.clips.length) { i += 1; c = M.clips[i]; local = c.in; }
  M.curIdx = i;
  M.playing = true;
  $("#playIcon").innerHTML = '<path d="M7 5h4v14H7zM13 5h4v14h-4z"/>';
  VA.playbackRate = M.rate;                 // JKL 连按 L 提速从这里生效
  const rp = $("#ratePill");
  if (rp) { rp.hidden = M.rate <= 1; rp.textContent = `${M.rate}×`; }
  ensureClip(i, local, true);
  tick();
}

function pause() {
  M.playing = false;
  cancelAnimationFrame(M.raf);
  VA.pause();
  M.rate = 1; VA.playbackRate = 1;          // 停了就回 1×，下次 L 从头加
  const rp = $("#ratePill");
  if (rp) rp.hidden = true;
  $("#playIcon").innerHTML = '<path d="M7 4l13 8-13 8z"/>';
}

const PRELOAD_S = 1.2;   // 提前多少秒开始预载下一段

/** 无缝换段闪现提示：语义从"常驻自夸"改成"动作发生时才说一句"（1.2s 自动收） */
let _swapTimer = 0;
function flashSwapNote() {
  const el = document.getElementById("swapNote");
  if (!el) return;
  el.hidden = false;
  clearTimeout(_swapTimer);
  _swapTimer = setTimeout(() => { el.hidden = true; }, 1200);
}

function tick() {
  if (!M.playing) return;
  const v = VA;
  const c = M.clips[M.curIdx];
  if (c && v.readyState >= 2) {
    M.t = clipStartAbs(M.curIdx) + (v.currentTime - c.in);
    const ni = M.curIdx + 1;
    const nc = M.clips[ni];
    if (nc && v.currentTime >= c.out - PRELOAD_S &&
        VB.dataset.src !== clipSrc(ni)) {
      ensureOn(VB, ni, nc.in, false);          // 后台预载下一段
    }
    if (v.currentTime >= c.out - 0.03) {
      if (nc) {
        if (VB.dataset.clip === String(ni) && VB.readyState >= 2) {
          v.pause();
          const t = VA; VA = VB; VB = t;       // 无缝换段：预载命中就直接换台
          VA.classList.remove("voff");
          VB.classList.add("voff");
          flashSwapNote();
          M.t = clipStartAbs(ni);
          M.curIdx = ni;
          VA.play().catch(() => {});
        } else {
          M.t = clipStartAbs(ni);
          M.curIdx = ni;
          ensureOn(VA, ni, M.clips[ni].in, true); // 未命中预载 → 老路，顿一下
        }
      } else {
        M.t = totalDur();
        pause();
        updatePlayhead();
        return;
      }
    }
  }
  updatePlayhead();
  M.raf = requestAnimationFrame(tick);
}

/* ------------------------------------------------------------ 撤销 / 保存 */
function snapshot() {
  const s = { clips: JSON.parse(JSON.stringify(M.clips)), sel: M.sel, t: M.t };
  const top = M.undo[M.undo.length - 1];
  // 值没变就不重复压栈：输入框被重渲染时 Chromium 会补发一次合成 change，
  // 把「改完之后」的状态也压进来，下一次 ⌘Z 就成了空操作（Playwright 抓到）。
  if (top && top.sel === s.sel && top.t === s.t &&
      JSON.stringify(top.clips) === s.clips) return;
  M.undo.push(s);
  if (M.undo.length > 60) M.undo.shift();
  M.redo = [];
  updateUndoBtns();
}
function undo() {
  const s = M.undo.pop();
  if (!s) return serverUndo();          // 本地栈空：问服务端的历史快照
  M.redo.push({ clips: JSON.parse(JSON.stringify(M.clips)), sel: M.sel, t: M.t });
  M.clips = s.clips; M.sel = s.sel;
  clampTime(); renderAll(); saveSoon(); updateUndoBtns();
}

/** 服务端撤销：time线每次落盘都留了快照（40 份），关页面重开也能往回退。 */
async function serverUndo() {
  try {
    const r = await jpost("/api/media/undo", {});
    if (r.ok && r.timeline) {
      M.redo.push({ clips: JSON.parse(JSON.stringify(M.clips)), sel: M.sel, t: M.t });
      applyTimeline(r.timeline);
      toast(r.reply || "已回到上一步");
    } else {
      toast(r.reply || "没有可撤销的步骤");
    }
  } catch (e) { toast(e.message, true); }
}
function redo() {
  const s = M.redo.pop();
  if (!s) return toast("没有可重做的步骤");
  M.undo.push({ clips: JSON.parse(JSON.stringify(M.clips)), sel: M.sel, t: M.t });
  M.clips = s.clips; M.sel = s.sel;
  clampTime(); renderAll(); saveSoon(); updateUndoBtns();
}
function updateUndoBtns() {
  $("#btnUndo").disabled = !M.undo.length;
  $("#btnRedo").disabled = !M.redo.length;
}
function clampTime() { M.t = clamp(M.t, 0, Math.max(totalDur() - 0.01, 0)); }

/** 用一份时间线数据整体替换本地状态（工程切换、服务端撤销都用它）。 */
function applyTimeline(tl) {
  M.clips = tl.clips || [];
  M.t = clamp(+tl.playhead || 0, 0, 1e9);
  M.sel = (tl.sel | 0) >= M.clips.length ? -1 : (tl.sel | 0);
  clampTime();
  renderAll();
  syncVideo();
  updatePlayhead();
}

let _saveTimer = 0;
function saveSoon() {
  clearTimeout(_saveTimer);
  _saveTimer = setTimeout(saveNow, 500);
}
async function saveNow() {
  // 防御：M.clips 一旦被异常污染成非数组，原实现会每 500ms 无限弹「保存失败」。
  // 这里直接跳过保存并从服务端回读最后的好状态自愈（磁盘上永远是合法时间线）。
  if (!Array.isArray(M.clips)) {
    console.warn("[media] M.clips 不是数组，跳过保存并从服务端回读自愈:",
                 Object.prototype.toString.call(M.clips), M.clips);
    M.clips = [];
    try {
      const d = await jget("/api/media/list");
      applyTimeline(d.timeline || {});
      renderPool();
    } catch { /* 服务端不在时下次再试 */ }
    return;
  }
  try {
    const r = await jpost("/api/media/project", {
      clips: M.clips, playhead: M.t, sel: M.sel,
    });
    if (r.timeline) M.rev = r.timeline.rev || M.rev;
  } catch (e) { toast(`保存失败：${e.message}`, true); }
}

/* ------------------------------------------------------------ 检查器 */
function renderInspector() {
  const c = M.clips[M.sel];
  const box = $("#clipProps");
  if (!c) {
    box.innerHTML = "在时间线上点一段。";
  } else {
    const m = mediaById(c.media) || {};
    box.innerHTML = `
      <div class="kv"><span>素材</span><b title="${esc(m.name || "")}">${esc(m.name || c.media)}</b></div>
      <div class="kv"><span>段号</span><b>第 ${M.sel + 1} / ${M.clips.length} 段</b></div>
      <div class="row2" style="margin-top:9px">
        <div class="field"><label>入点（秒）</label><input id="fIn" type="number" min="0" step="0.1" value="${c.in}"></div>
        <div class="field"><label>出点（秒）</label><input id="fOut" type="number" step="0.1" value="${c.out}"></div>
      </div>
      <div class="kv"><span>本段时长</span><b>${(c.out - c.in).toFixed(2)}s（源 ${(m.dur || 0).toFixed(2)}s）</b></div>
      <div class="clipops">
        <button class="tbtn" id="btnSeekC" title="播放头跳到这段开头">▶ 定位</button>
        <button class="tbtn" id="btnMuteC" title="预览和导出都不出这段的声音">${c.mute ? "🔊 取消静音" : "🔇 静音"}</button>
        <button class="tbtn" id="btnDupC">复制一段</button>
        <button class="tbtn" id="btnDelC">删除这段</button>
      </div>`;
    $("#fIn").onchange = (e) => {
      const v = parseFloat(e.target.value);
      if (Number.isNaN(v)) return;
      const nv = round3(clamp(v, 0, c.out - 0.2));
      if (nv === c.in) return;               // 合成 change / 重输同值：不动撤销栈
      snapshot();
      c.in = nv;
      clampTime(); renderAll(); saveSoon();
    };
    $("#fOut").onchange = (e) => {
      const v = parseFloat(e.target.value);
      if (Number.isNaN(v)) return;
      const nv = round3(clamp(v, c.in + 0.2, m.dur || c.out));
      if (nv === c.out) return;              // 同上：值没变就不算一步操作
      snapshot();
      c.out = nv;
      clampTime(); renderAll(); saveSoon();
    };
    $("#btnSeekC").onclick = () => { pause(); seek(clipStartAbs(M.sel) + 0.01); };
    $("#btnMuteC").onclick = toggleMuteSel;
    $("#btnDupC").onclick = dupSel;
    $("#btnDelC").onclick = () => deleteSel();
  }
  const sel = M.sel >= 0 ? mediaById(M.clips[M.sel]?.media) : null;
  $("#mediaProps").innerHTML = sel ? `
      <div class="kv"><span>分辨率</span><b>${sel.w || "?"}×${sel.h || "?"}</b></div>
      <div class="kv"><span>帧率</span><b>${sel.fps || "?"} fps</b></div>
      <div class="kv"><span>时长</span><b>${(sel.dur || 0).toFixed(2)}s</b></div>
      <div class="kv"><span>音轨</span><b>${sel.has_audio ? "有" : "无（导出会补静音）"}</b></div>
      <div class="kv"><span>编码</span><b>${esc(sel.codec || "?")}</b></div>
      <div class="kv"><span>体积</span><b>${Math.round((sel.size || 0) / 1024)} KB</b></div>`
    : "选中一段后看它的探测信息。";
}

function deleteSel() {
  if (M.sel < 0 || !M.clips[M.sel]) return toast("先在时间线上选一段");
  snapshot();
  M.clips.splice(M.sel, 1);
  M.sel = Math.min(M.sel, M.clips.length - 1);
  clampTime(); renderAll(); saveSoon();
  toast(`已删掉一段（剩 ${M.clips.length} 段）`);
}

/* ------------------------------------------------------- 剪映式粗剪操作 */
/** 在播放头处分割：选中段里确实有播放头就切它，否则切播放头所在段并顺带选中
    （剪映的手感——S 键永远在播放头位置下刀，不要求先对准再选）。切点离两端
    太近就拒绝，免得产生 <0.15s 的碎段（剪映同样不允许贴边下刀）。 */
function splitSel() {
  if (!M.clips.length) return toast("时间线是空的", true);
  const selC = M.clips[M.sel];
  const under = clipAt(M.t);
  const i = selC && M.t >= clipStartAbs(M.sel) &&
            M.t < clipStartAbs(M.sel) + (selC.out - selC.in) - 1e-6 ? M.sel : under;
  const c = M.clips[i];
  if (!c) return toast("把播放头移到某一段中间再下刀", true);
  const local = M.t - clipStartAbs(i);
  const dur = c.out - c.in;
  if (local < 0.15 || local > dur - 0.15)
    return toast(`播放头要落在第 ${i + 1} 段中间（离两端 ≥0.15s）才能下刀`, true);
  snapshot();
  const right = { id: nextClipId(), media: c.media, in: round3(c.in + local), out: c.out };
  if (c.mute) right.mute = true;
  c.out = round3(c.in + local);
  M.clips.splice(i + 1, 0, right);
  M.sel = i + 1;
  clampTime(); renderAll(); saveSoon();
  toast(`已在 ${fmtTC(M.t)} 分割，第 ${i + 1}、${i + 2} 段`);
}

/** 选中段静音开关（预览、导出都认 c.mute）。 */
function toggleMuteSel() {
  const c = M.clips[M.sel];
  if (!c) return toast("先选一段", true);
  snapshot();
  c.mute = !c.mute;
  syncVideo(); renderTimeline(); renderInspector(); saveSoon();
  toast(c.mute ? `第 ${M.sel + 1} 段已静音` : `第 ${M.sel + 1} 段恢复声音`);
}

function setSnap(on) {
  M.snap = !!on;
  try { localStorage.setItem("sv_snap", M.snap ? "1" : "0"); } catch { /* 隐私模式 */ }
  const b = $("#btnSnap");
  if (b) b.setAttribute("aria-pressed", M.snap ? "true" : "false");
}

/** 吸附目标：0 / 播放头 / 其他段的进出点 / 时间线末端（全部是时间线绝对秒）。 */
function snapTargets(exceptIdx) {
  const pts = [0, M.t];
  for (let i = 0; i < M.clips.length; i++) {
    if (i === exceptIdx) continue;
    const s = clipStartAbs(i);
    pts.push(s, s + (M.clips[i].out - M.clips[i].in));
  }
  pts.push(totalDur());
  return pts;
}
/** 把绝对秒 edge 吸附到最近目标（容差 8px），命中返回目标秒，没命中返回原值。 */
function snapEdge(edge, exceptIdx) {
  if (!M.snap) return edge;
  const tol = 8 / M.zoom;
  let best = edge, bd = tol;
  for (const p of snapTargets(exceptIdx)) {
    const d = Math.abs(p - edge);
    if (d < bd) { bd = d; best = p; }
  }
  const el = $("#snapline");
  if (best !== edge && el) { el.hidden = false; el.style.left = `${best * M.zoom}px`; }
  return round3(best);
}
function hideSnap() { const el = $("#snapline"); if (el) el.hidden = true; }

/** 缩放到完整时间线（剪映 ⇧Z）：整条时间线刚好铺满可视宽。 */
function fitZoom() {
  if (!M.clips.length) return toast("时间线是空的", true);
  const w = $("#tlBody").clientWidth - 60;
  M.zoom = clamp(Math.round(w / Math.max(totalDur(), 1)), 12, 120);
  $("#zoom").value = M.zoom;
  renderTimeline();
}
function zoomStep(dir) {
  M.zoom = clamp(Math.round(M.zoom * (dir > 0 ? 1.25 : 0.8)), 12, 120);
  $("#zoom").value = M.zoom;
  renderTimeline();
}

/** 时间线段边界（含 0 和末尾），↑↓ 在这些点之间跳（剪映 ↑↓ 跳剪辑点）。 */
function clipEdges() {
  const pts = [0];
  for (let i = 1; i < M.clips.length; i++) pts.push(clipStartAbs(i));
  pts.push(totalDur());
  return pts;
}
function jumpEdge(dir) {
  if (!M.clips.length) return;
  const eps = 0.02;
  const pts = clipEdges();
  let to = null;
  if (dir < 0) {
    for (let k = pts.length - 1; k >= 0; k--) if (pts[k] < M.t - eps) { to = pts[k]; break; }
  } else {
    for (const p of pts) if (p > M.t + eps) { to = p; break; }
  }
  if (to == null) return toast(dir < 0 ? "已经在开头了" : "已经在结尾了");
  pause(); seek(to);
}

/* ------------------------------------------------------------ 指令栏 */
function nlLogRow(text, cls) {
  const el = document.createElement("div");
  el.className = `nlrow ${cls}`;
  el.textContent = text;
  $("#nlLog").appendChild(el);
  $("#nlLog").scrollTop = $("#nlLog").scrollHeight;
  const c = document.getElementById("nlCount");
  if (c) c.textContent = $("#nlLog").children.length;
}

async function runNL(text) {
  nlLogRow(text, "q");
  try {
    const r = await jpost("/api/media/nl", { text });
    if (r.media) { M.media = r.media; renderPool(); }
    if (r.timeline && Array.isArray(r.timeline.clips)) {
      if (JSON.stringify(r.timeline.clips) !== JSON.stringify(M.clips)) snapshot();
      M.clips = r.timeline.clips;
    } else if (Array.isArray(r.clips)) {
      if (JSON.stringify(r.clips) !== JSON.stringify(M.clips)) snapshot();
      M.clips = r.clips;
    }
    clampTime();
    (r.actions || []).forEach((a) => {
      const act = typeof a === "string" ? a : a.action;
      if (act === "play") startPlay();
      if (act === "pause") pause();
      if (act === "undo") undo();
      if (act === "redo") redo();
      if (act === "goto") seek(a.t || 0);
      if (act === "select") { M.sel = clamp(a.idx | 0, 0, M.clips.length - 1); }
      if (act === "export") openExport(a.name || "");
    });
    renderAll(); saveSoon();
    nlLogRow(r.reply || (r.ok ? "好了。" : "没听懂这句话。"), r.ok ? "a" : "err");
    toast(r.reply ? r.reply.split("\n")[0] : (r.ok ? "好了" : "没听懂"), !r.ok);
  } catch (e) {
    nlLogRow(e.message, "err");
    toast(e.message, true);
  }
}

/* ------------------------------------------------------------ 上传
   逐文件顺序上传 + 队列面板：多文件不再只有一个总百分比，
   每行有自己的进度条和结果（✓ / ✕+原因），失败不挡后面的文件。 */
function uploadFiles(files) {
  if (!files || !files.length) return;
  // 条目化：{file, rel}——rel 为相对文件夹路径（webkitdirectory 整夹导入时带上，
  // 传完自动建同名文件夹层级并归类；散选文件 rel=""
  const list = [...files].map((f) => ({
    f,
    rel: (f.webkitRelativePath || "").includes("/")
      ? (f.webkitRelativePath.split("/").slice(1, -1).join("/"))
      : "",
  }));
  const panel = $("#upPanel");
  panel.hidden = false;
  panel.innerHTML = `<div class="uphead">上传中 <b id="upDone">0</b>/${list.length}</div>
    <div class="uprows" id="upRows"></div>`;
  const rowsBox = $("#upRows");
  let idx = 0, doneOk = 0, doneBad = 0;
  const idByRow = new Map();   // 行序 → 上传后的素材 id（传完按 rel 归类用）

  const finish = async () => {
    const head = panel.querySelector(".uphead");
    if (head) head.textContent = doneBad
      ? `上传结束：${doneOk} 成功，${doneBad} 失败`
      : `上传完成：${doneOk} 个文件`;
    // 整夹导入：按相对路径建文件夹层级并归类（服务端自动建父级）
    const byRel = new Map();
    for (const [rowIdx, id] of idByRow) {
      const rel = list[rowIdx] ? list[rowIdx].rel : "";
      if (!rel) continue;
      if (!byRel.has(rel)) byRel.set(rel, []);
      byRel.get(rel).push(id);
    }
    try {
      for (const [rel, ids] of byRel) {
        const cr = await jpost("/api/media/folder/create", { path: rel });
        if (cr.folders) M.folders = cr.folders;   // 不写回的话左侧树看不见新文件夹
        await jpost("/api/media/move", { ids, folder: cr.created });
      }
      if (byRel.size) toast(`已按文件夹结构归类（${[...byRel.keys()].join("、")}）`);
    } catch (e) { toast(`归类失败：${e.message}`, true); }
    if (doneBad) toast(`有 ${doneBad} 个文件没传上（见面板）`, true);
    try { M.media = await jget("/api/media/list").then((d) => d.media); renderPool(); } catch {}
    setTimeout(() => { panel.hidden = true; }, doneBad ? 6000 : 2200);
  };

  const next = () => {
    $("#upDone").textContent = doneOk + doneBad;
    if (idx >= list.length) return finish();
    const { f, rel } = list[idx++];
    const row = document.createElement("div");
    row.className = "uprow";
    row.innerHTML = `<span class="upname" title="${esc(f.name)}">${esc(f.name)}</span>
      <div class="upbar"><i style="width:0"></i></div><span class="uppct">0%</span>`;
    rowsBox.appendChild(row);
    const myIndex = idx - 1;
    const bar = row.querySelector(".upbar i");
    const pct = row.querySelector(".uppct");
    const fail = (why) => {
      row.classList.add("bad");
      row.title = why;
      pct.textContent = "✕";
      doneBad++;
      next();
    };
    const fd = new FormData();
    fd.append("files", f, f.name);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/media/upload`);
    xhr.upload.onprogress = (e) => {
      if (!e.lengthComputable) return;
      const p = Math.round((e.loaded / e.total) * 100);
      bar.style.width = `${p}%`;
      pct.textContent = `${p}%`;
    };
    xhr.onload = async () => {
      let r = {};
      try { r = JSON.parse(xhr.responseText); } catch { /* 空 body */ }
      if (xhr.status !== 200) return fail(r.error || `失败（${xhr.status}）`);
      const failed = r.failed || [];
      if (failed.length) return fail(failed.join("、"));
      row.classList.add("ok");
      bar.style.width = "100%";
      pct.textContent = "✓";
      const addedId = (r.added && r.added[0] && r.added[0].id) || null;
      if (addedId) idByRow.set(myIndex, addedId);
      doneOk++;
      try { M.media = await jget("/api/media/list").then((d) => d.media); renderPool(); } catch {}
      next();
    };
    xhr.onerror = () => fail("网络错误");
    xhr.send(fd);
  };
  next();
}

/* ------------------------------------------------------------ 导出 */
/** 同名成片覆盖提示：规格切换/文件名输入/打开弹层时都重算。 */
function refreshExWarn() {
  const w = $("#exNameWarn");
  if (!w) return;
  const name = ($("#exName").value || "export").trim() + ".mp4";
  const hit = (M.exports || []).some((e) => e.name === name);
  w.hidden = !hit;
  if (hit) w.textContent = `⚠ 已有同名成片「${name}」，开始导出会覆盖它`;
}
function setExPreset(v) {
  $("#exPreset").value = v;
  $("#exPresetXhs").setAttribute("aria-checked", v === "xhs" ? "true" : "false");
  $("#exPresetSrc").setAttribute("aria-checked", v === "source" ? "true" : "false");
  if ($("#exportScrim").classList.contains("on")) openExport($("#exName").value);
}
function openExport(name) {
  if (!M.clips.length) return toast("时间线是空的，先放几段进来", true);
  if (name) $("#exName").value = name;
  $("#exMeta").textContent =
    `${M.clips.length} 段 · 约 ${fmtTC(totalDur())} · ` +
    ($("#exPreset").value === "xhs" ? "统一到 1080×1920（留黑边）" : "统一到第一段的分辨率");
  $("#exDown").style.display = "none";
  $("#exBar").style.width = "0";
  $("#exEta").textContent = "—";
  $("#exLog").textContent = "等待开始…";
  const oldPv = document.getElementById("exPrev");
  if (oldPv) { oldPv.src = ""; oldPv.remove(); }
  jget("/api/media/list").then((d) => { M.exports = d.exports || []; refreshExWarn(); })
    .catch(() => { M.exports = M.exports || []; });
  refreshExWarn();
  $("#exportScrim").classList.add("on");
}
let _jobTimer = 0;
let _exportJob = null;   // 进行中的导出任务 id——弹层中途关掉再打开时重连续进度

function openExport(name) {
  if (!M.clips.length) return toast("时间线是空的，先放几段进来", true);
  if (name) $("#exName").value = name;
  $("#exMeta").textContent =
    `${M.clips.length} 段 · 约 ${fmtTC(totalDur())} · ` +
    ($("#exPreset").value === "xhs" ? "统一到 1080×1920（留黑边）" : "统一到第一段的分辨率");
  $("#exDown").style.display = "none";
  $("#exBar").style.width = "0";
  $("#exEta").textContent = "—";
  $("#exLog").textContent = "等待开始…";
  const oldPv = document.getElementById("exPrev");
  if (oldPv) { oldPv.src = ""; oldPv.remove(); }
  jget("/api/media/list").then((d) => { M.exports = d.exports || []; refreshExWarn(); })
    .catch(() => {});
  refreshExWarn();
  // 后台导出进行中 → 重连续进度（弹层中途关掉再打开时不再归零）
  if (_exportJob) {
    $("#exGo").disabled = true;
    $("#exLog").textContent = "后台导出进行中——已重新接上进度。";
    $("#exBar").style.width = "4%";
    const job = _exportJob;
    const reconnect = async () => {
      const j = await jget(`/api/job?id=${job}`);
      if (j.status === "done") {
        $("#exBar").style.width = "100%";
        $("#exEta").textContent = `${Math.round(j.elapsed || 0)}s`;
        const fname = /导出完成 → (.+\.mp4)/.exec((j.log || []).join("\n"));
        if (fname) {
          const url = `/api/media/export-file?name=${encodeURIComponent(fname[1])}`;
          $("#exDown").href = url;
          $("#exDown").style.display = "";
        }
        $("#exGo").disabled = false;
        _exportJob = null;
      } else {
        setTimeout(reconnect, 1000);
      }
    };
    reconnect();
  }
  $("#exportScrim").classList.add("on");
}

async function startExport() {
  const name = ($("#exName").value || "export").trim();
  try {
    const r = await jpost("/api/media/export", {
      clips: M.clips, name, preset: $("#exPreset").value,
    });
    _exportJob = r.job;
    $("#exGo").disabled = true;
    $("#exLog").textContent = "";
    const poll = async () => {
      try {
        const j = await jget(`/api/job?id=${r.job}`);
        const log = (j.log || []).join("\n");
        $("#exLog").textContent = log || "…";
        $("#exLog").scrollTop = $("#exLog").scrollHeight;
        const m = /\[(\d+)\/(\d+)\]/.exec([...(j.log || [])].reverse().join(" ") || "");
        if (m) {
          const pct = (parseInt(m[1], 10) - 1) / parseInt(m[2], 10) * 100;
          $("#exBar").style.width = `${clamp(pct + 4, 4, 96)}%`;
          $("#exEta").textContent = `第 ${m[1]} / ${m[2]} 段`;
        }
        if (j.status === "done") {
          $("#exBar").style.width = "100%";
          $("#exEta").textContent = `${Math.round(j.elapsed || 0)}s`;
          const fname = /导出完成 → (.+\.mp4)/.exec(log);
          if (fname) {
            const url = `/api/media/export-file?name=${encodeURIComponent(fname[1])}`;
            $("#exDown").href = url;
            $("#exDown").style.display = "";
            $("#exLog").textContent += `\n\n✅ ${fname[1]} 已就绪，可下载或直接在片库外链使用。`;
            toast(`✅ 导出完成：「${fname[1]}」`);
            let pv = document.getElementById("exPrev");
            if (!pv) {
              pv = document.createElement("video");
              pv.id = "exPrev";
              pv.playsInline = true;
              pv.style.cssText = "display:block;width:100%;max-height:34vh;background:#000;"
                + "border-radius:9px;margin:12px 0 10px";
              $("#exLog").parentNode.insertBefore(pv, $("#exLog"));
            }
            pv.src = url;
            pv.hidden = false;
            jget("/api/media/list").then((d) => { M.exports = d.exports || []; refreshExWarn(); })
              .catch(() => {});
          }
          $("#exGo").disabled = false;
          _exportJob = null;
        } else if (j.status === "fail") {
          $("#exEta").textContent = "失败";
          $("#exGo").disabled = false;
          toast("导出失败，日志在下方", true);
        } else {
          setTimeout(poll, 700);
        }
      } catch (e) {
        setTimeout(poll, 1500);
      }
    };
    poll();
  } catch (e) { toast(e.message, true); $("#exGo").disabled = false; }
}

/* ------------------------------------------------------------ 时间线交互 */
function bindTimeline() {
  const body = $("#tlBody"), track = $("#track");
  const mark = document.createElement("div");
  mark.className = "dropmark";
  mark.style.display = "none";
  track.appendChild(mark);

  const tAt = (clientX) => {
    const r = track.getBoundingClientRect();
    return clamp((clientX - r.left) / M.zoom, 0, totalDur());
  };

  let mode = null, start = null;
  const deep = () => ({ clips: JSON.parse(JSON.stringify(M.clips)), sel: M.sel, t: M.t });

  body.addEventListener("pointerdown", (e) => {
    const clipEl = e.target.closest(".clip");
    if (e.target.closest(".trim-h") && clipEl) {
      const i = +clipEl.dataset.i;
      select(i);
      mode = "trim";
      start = {
        i, edge: e.target.classList.contains("l") ? "l" : "r",
        x: e.clientX, c: { ...M.clips[i] },
        dur: mediaById(M.clips[i].media)?.dur || M.clips[i].out,
        pre: deep(),
      };
    } else if (clipEl) {
      select(+clipEl.dataset.i);
      mode = "maybe-move";
      start = { i: +clipEl.dataset.i, x: e.clientX, moved: false, pre: deep() };
    } else {
      mode = "scrub";
      pause();
      seek(tAt(e.clientX));
    }
    e.preventDefault();
  });

  /** 把一次指针位置应用到当前拖拽（真实 pointermove 和自动平移补帧共用）。 */
  const applyDrag = (e) => {
    if (!mode) return;
    if (mode === "scrub") { seek(tAt(e.clientX)); return; }
    if (mode === "maybe-move") {
      if (Math.abs(e.clientX - start.x) < 6) return;
      mode = "move";
      track.querySelector(`[data-i="${start.i}"]`)?.classList.add("dragging");
    }
    if (mode === "move") {
      // 落点 = 在"除拖拽段之外"的序列里，指针时间过了几段的中心点
      const t = tAt(e.clientX);
      let acc = 0, to = 0, pxAcc = 0, k = 0;
      for (let i = 0; i < M.clips.length; i++) {
        if (i === start.i) continue;
        const d = M.clips[i].out - M.clips[i].in;
        if (t > acc + d / 2) { to += 1; pxAcc += d; }
        acc += d;
        k++;
      }
      start.to = to;
      mark.style.display = "";
      mark.style.left = `${pxAcc * M.zoom}px`;
      return;
    }
    if (mode === "trim") {
      const dt = (e.clientX - start.x) / M.zoom;
      const c = M.clips[start.i];
      const abs = clipStartAbs(start.i);
      if (start.edge === "l") {
        // 左边缘：先按指针算，再磁吸到相邻段边界/播放头（剪映默认开吸附）
        const raw = start.c.in + dt;
        c.in = round3(clamp(snapEdge(abs + raw, start.i) - abs, 0, start.c.out - 0.2));
      } else {
        const raw = start.c.out + dt;
        c.out = round3(clamp(snapEdge(abs + raw, start.i) - abs, start.c.in + 0.2, start.dur));
      }
      renderTimeline(); renderInspector();
      syncVideo(); saveSoon();
    }
  };

  /* 边缘自动平移：拖拽悬到时间线左右边缘 48px 内时自动横滚，并按当前指针
     位置持续重算拖拽——长时间线不滚过去就没法排后面的段（剪映同款手感）。 */
  let lastPointer = null, panDir = 0, panRaf = 0;
  const stopPan = () => {
    panDir = 0;
    if (panRaf) { cancelAnimationFrame(panRaf); panRaf = 0; }
  };
  const panTick = () => {
    panRaf = 0;
    if (!panDir || !mode) return stopPan();
    body.scrollLeft += panDir * 16;
    if (lastPointer) applyDrag(lastPointer);   // 滚了就按原指针位置重算落点/裁剪
    panRaf = requestAnimationFrame(panTick);
  };

  window.addEventListener("pointermove", (e) => {
    lastPointer = { clientX: e.clientX, clientY: e.clientY };
    if (!mode) { stopPan(); return; }
    const r = body.getBoundingClientRect();
    const dir = e.clientX < r.left + 48 ? -1 : e.clientX > r.right - 48 ? 1 : 0;
    if (dir !== panDir) {
      panDir = dir;
      if (panDir && !panRaf) panTick();
      if (!panDir) stopPan();
    }
    applyDrag(e);
  });

  window.addEventListener("pointerup", () => {
    stopPan();
    lastPointer = null;
    hideSnap();
    if (mode === "trim" && start && start.pre) {
      pushUndo(start.pre); // 撤销点存"改动前"：拖完才把 pre 压栈
    }
    if (mode === "move" && start && start.to != null && start.to !== start.i) {
      pushUndo(start.pre);
      const [c] = M.clips.splice(start.i, 1);
      M.clips.splice(start.to, 0, c); // start.to 是"除自身外"的插入位，直接用
      M.sel = start.to;
      clampTime(); renderAll(); saveSoon();
    }
    mark.style.display = "none";
    track.querySelectorAll(".dragging").forEach((el) => el.classList.remove("dragging"));
    mode = null; start = null;
  });

  $("#zoom").oninput = (e) => { M.zoom = +e.target.value; renderTimeline(); };

  // 素材池 → 时间线 拖放添加：落点即插入位（剪映主手势）。
  // 素材池卡片 dragstart 写 text/plain=素材id；此处按落点算插入下标并亮落点标记。
  const dropIdxAt = (clientX) => {
    const t = tAt(clientX);
    let acc = 0, idx = 0;
    for (const c of M.clips) {
      const d = c.out - c.in;
      if (t > acc + d / 2) { idx++; acc += d; } else break;
    }
    return idx;
  };
  const isMediaDrag = (e) => [...(e.dataTransfer?.types || [])].includes("text/plain");
  body.addEventListener("dragover", (e) => {
    if (!isMediaDrag(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
    mark.style.display = "";
    mark.style.left = `${clipStartAbs(dropIdxAt(e.clientX)) * M.zoom}px`;
  });
  body.addEventListener("dragleave", (e) => {
    if (!body.contains(e.relatedTarget)) mark.style.display = "none";
  });
  body.addEventListener("drop", (e) => {
    if (!isMediaDrag(e)) return;
    e.preventDefault();
    mark.style.display = "none";
    const id = e.dataTransfer.getData("text/plain");
    const m = mediaById(id);
    if (!m || !(m.dur > 0)) return toast("这段探测不出时长，加不进时间线", true);
    const idx = dropIdxAt(e.clientX);
    snapshot();
    M.clips.splice(idx, 0, { id: nextClipId(), media: id, in: 0, out: round3(m.dur) });
    M.sel = idx;
    clampTime(); renderAll(); saveSoon();
    toast(`已把「${m.name}」插到第 ${idx + 1} 段`);
  });

  // 段右键菜单：分割/复制/静音/定位/删除都在刀刃上（剪映的右键效率）
  body.addEventListener("contextmenu", (e) => {
    const clipEl = e.target.closest(".clip");
    if (!clipEl) return;
    e.preventDefault();
    const i = +clipEl.dataset.i;
    select(i);
    const c = M.clips[i];
    showMenu(e.clientX, e.clientY, [
      { icon: "✂", label: "在播放头处分割", hint: "S", fn: splitSel },
      { icon: "⧉", label: "复制一段", fn: dupSel },
      { icon: c.mute ? "🔊" : "🔇", label: c.mute ? "取消静音" : "静音", hint: "M", fn: toggleMuteSel },
      { icon: "▶", label: "从头预览这段", fn: () => { pause(); seek(clipStartAbs(i) + 0.01); } },
      "-",
      { icon: "✕", label: "删除这段", hint: "⌫", danger: true, fn: deleteSel },
    ]);
  });
}

/** 复制选中段到它后面（时间线右键菜单和检查器共用）。 */
function dupSel() {
  const c = M.clips[M.sel];
  if (!c) return toast("先选一段", true);
  snapshot();
  const copy = { ...JSON.parse(JSON.stringify(c)), id: nextClipId() };
  M.clips.splice(M.sel + 1, 0, copy);
  M.sel += 1;
  renderAll(); saveSoon();
  toast(`已复制，现在是第 ${M.sel + 1} 段`);
}

/** 压一个外部快照进撤销栈（快照是改动前状态）。 */
function pushUndo(pre) {
  M.undo.push(pre);
  if (M.undo.length > 60) M.undo.shift();
  M.redo = [];
  updateUndoBtns();
}

function select(i) {
  M.sel = i;
  renderTimeline();
  renderInspector();
}


/* ------------------------------------------------------------ 标签页 + 素材工坊
   视频工作站 = 前期「产素材」：htmlfx（HTML/CSS 动效）生成独立素材片段进素材库。
   页面三个标签：生成素材（默认）/ 素材库 / 剪辑。 */
function bindTabs() {
  document.querySelectorAll("#vtab [data-tab]").forEach((b) => {
    b.onclick = () => switchTab(b.dataset.tab);
  });
}

function switchTab(t) {
  stopHoverPreview();   // 卡片正被 hover 时切页，mouseleave 不保证触发，试播会残留解码
  document.body.dataset.tab = t;
  document.querySelectorAll("#vtab [data-tab]").forEach((x) => x.classList.toggle("on", x.dataset.tab === t));
  const names = { gen: "生成素材", ai: "AI 视频", lib: "素材库", cut: "剪辑" };
  const vt = document.getElementById("viewTag");
  if (vt) vt.textContent = names[t] || t;
  // 标签页显隐：body[data-tab] 管顶栏控件，.active 管页面本体——缺一不可
  document.querySelectorAll(".tabpage").forEach((p) =>
    p.classList.toggle("active", p.id === "tab" + t.charAt(0).toUpperCase() + t.slice(1)));
}

let MAT = { templates: [] };

/* ------------------------------------------------------------ 素材向导
   分时复用单区域：目标（①）→ 画面（②）→ 成片（③），同一时刻只显示一个阶段。
   每步产物在服务端草稿落盘（draft id 存 localStorage），关页回来接着做。 */
let WIZ = { id: null, draft: null, stage: "goal", mode: "sentence", job: 0 };
const WIZ_KEY = "sv_wiz_draft";

async function loadTemplates() {
  try {
    const r = await jget("/api/fx/templates");
    MAT.templates = r.templates || [];
    document.getElementById("matTpl").innerHTML = MAT.templates
      .map((t) => `<option value="${t.id}">${t.name || t.id}</option>`).join("");
    document.getElementById("matTpl").onchange = matForm;
    matForm();
  } catch { /* 服务没起时静默；点生成会再试 */ }
}

function bindMaterial() {
  loadTemplates();
  // ① 目标：模式页签
  document.querySelectorAll("#wizModes [data-m]").forEach((b) => {
    b.onclick = () => {
      WIZ.mode = b.dataset.m;
      document.querySelectorAll("#wizModes [data-m]").forEach((x) => x.classList.toggle("on", x === b));
      // 新增面板缺失时不致命（HTML 被并发编辑覆盖过一次，这里兜底）
      document.getElementById("wzMSentence").hidden = WIZ.mode !== "sentence";
      document.getElementById("wzMLink").hidden = WIZ.mode !== "link";
      const mImg = document.getElementById("wzMImage");
      if (mImg) mImg.hidden = WIZ.mode !== "image";
      document.getElementById("wzMTemplate").hidden = WIZ.mode !== "template";
    };
  });
  // 主题下拉预填：任何时候都能直接选主题（不依赖先解析输入）；
  // 手选主题 = 立刻拉一份该主题的标准画像（色板 + 风格指令），
  // 覆盖之前解析出的旧画像，避免「新主题配旧色板」
  const styleSel = document.getElementById("wizStyleTheme");
  if (styleSel) {
    styleSel.innerHTML = `<option value="">自动（随输入解析）</option>` +
      WIZ_THEMES.map(([k, n]) => `<option value="${k}">${n}</option>`).join("");
    styleSel.dataset.filled = "1";
    styleSel.onchange = async () => {
      if (!styleSel.value) { WIZSTYLE = null; return; }
      await wizParseStyle("theme", { theme: styleSel.value });
    };
  }

  // 分辨率下拉随画幅联动
  const WIZ_RES = {
    portrait: [["1080x1920", "1080×1920"], ["1440x2560", "1440×2560 · 2K"], ["2160x3840", "2160×3840 · 4K"]],
    landscape: [["1920x1080", "1920×1080"], ["2560x1440", "2560×1440 · 2K"], ["3840x2160", "3840×2160 · 4K"]],
  };
  const oriSel = document.getElementById("wizOri");
  const resSel = document.getElementById("wizRes");
  if (oriSel && resSel) {
    // 折叠区摘要跟随选择：收起时也能一眼看到当前画幅
    const updateSpecSummary = () => {
      const sum = document.getElementById("wizSpecSummary");
      if (!sum) return;
      const oriTxt = oriSel.selectedOptions[0] ? oriSel.selectedOptions[0].text : "";
      const resTxt = (resSel.selectedOptions[0] ? resSel.selectedOptions[0].text : resSel.value)
        .replace(" · 2K", "").replace(" · 4K", "").replace("x", "×");
      sum.textContent = `画幅与命名 · ${oriTxt} ${resTxt}`;
    };
    const fillRes = () => {
      resSel.innerHTML = WIZ_RES[oriSel.value].map(([v, n]) => `<option value="${v}">${n}</option>`).join("");
    };
    fillRes();
    updateSpecSummary();
    oriSel.onchange = () => { fillRes(); updateSpecSummary(); };
    resSel.onchange = updateSpecSummary;
  }

  // 风格参考图：点选 / 拖入 / 粘贴
  const refDrop = document.getElementById("wizRefDrop");
  const refFile = document.getElementById("wizRefFile");
  if (refDrop && refFile) {
    refDrop.onclick = () => refFile.click();
    refFile.onchange = () => { wizImageFile(refFile.files[0]); refFile.value = ""; };
    ["dragover", "dragenter"].forEach((ev) => refDrop.addEventListener(ev, (e) => {
      e.preventDefault(); refDrop.classList.add("over");
    }));
    ["dragleave", "drop"].forEach((ev) => refDrop.addEventListener(ev, () => refDrop.classList.remove("over")));
    refDrop.addEventListener("drop", (e) => {
      e.preventDefault();
      const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (f) wizImageFile(f);
    });
  }
  document.addEventListener("paste", wizPasteImage);

  document.getElementById("wizNext").onclick = wizStart;
  document.getElementById("wizGoal").addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") wizStart();
  });
  document.getElementById("wizUrl").addEventListener("keydown", (e) => {
    if (e.key === "Enter") wizStart();
  });
  // 步进条：点已到过的阶段回退
  document.querySelectorAll("#wizSteps .wstep").forEach((b) => {
    b.onclick = () => { if (!b.disabled && b.dataset.s !== WIZ.stage) wizShow(b.dataset.s); };
  });
  // ② 画面
  document.getElementById("wizRescript").onclick = wizRescript;
  document.getElementById("wizRender").onclick = wizStartRender;
  document.getElementById("wizReset").onclick = wizReset;
  // ③ 成片出口
  document.getElementById("wizToCut").onclick = () => {
    const m = WIZ.draft && WIZ.draft.media;
    switchTab("cut");
    if (m && mediaById(m.id)) {
      appendClip(m.id);          // 名字叫"串排"就真的串排：入时间线末尾并选中
    } else {
      toast("素材已进素材库——在左侧池里右键「加到时间线末尾」即可", true);
    }
  };
  document.getElementById("wizToLib").onclick = () => switchTab("lib");
  document.getElementById("wizAgain").onclick = wizReset;
  wizResume();
  document.getElementById("btnUploadLib").onclick = () => document.getElementById("fileInput").click();
  // 素材库整页可拖入文件
  const lib = document.getElementById("tabLib");
  ["dragover", "dragenter"].forEach((ev) => lib.addEventListener(ev, (e) => e.preventDefault()));
  lib.addEventListener("drop", (e) => {
    e.preventDefault();
    const files = [...(e.dataTransfer?.files || [])];
    if (files.length) uploadFiles(files);
  });
}

function matForm() {
  const tpl = MAT.templates.find((t) => t.id === document.getElementById("matTpl").value);
  document.getElementById("matTplNote").textContent = (tpl && tpl.note) || "";
  const box = document.getElementById("matParams");
  if (!tpl) { box.innerHTML = ""; return; }
  const label = { TITLE: "标题", SUB: "副标", LOGOS: "LOGO（每行一个）", KICKER: "角标",
                  META: "元信息", VERSION: "版本", CHIPS: "规格条（每行：标题, 说明）",
                  POINTS: "要点（每行：标题, 说明, 徽标）", STATS: "数据卡（每行：数值, 单位, 说明）",
                  FOOTER: "脚注", SOURCE: "来源（留空隐藏）", VALUE: "数值", DECIMALS: "小数位",
                  SUFFIX: "后缀", LABEL: "标签", BENCH: "基准名", WHEN: "时间", CARDS: "指标卡（每行：值, 单位, 说明）",
                  SPARK: "折线 SVG path", BG: "底色", ACCENT: "品牌色", AMBER: "高亮色", INK: "墨色",
                  DURATION: "页面时长（秒）" };
  box.innerHTML = Object.entries(tpl.defaults || {}).map(([k, v]) => {
    const lb = label[k] || k;
    const val = Array.isArray(v) ? v.join("\n") : String(v);
    return Array.isArray(v) || val.length > 26
      ? `<div class="gfield"><label>${lb}</label><textarea data-p="${k}" rows="3">${val}</textarea></div>`
      : `<div class="gfield"><label>${lb}</label><input data-p="${k}" value="${val}"></div>`;
  }).join("");
}

function matCollect() {
  const tpl = MAT.templates.find((t) => t.id === document.getElementById("matTpl").value);
  const params = {};
  document.querySelectorAll("#matParams [data-p]").forEach((el) => {
    const k = el.dataset.p;
    const defv = ((tpl && tpl.defaults) || {})[k];
    params[k] = Array.isArray(defv) ? el.value.split("\n").map((x) => x.trim()).filter(Boolean)
      : (typeof defv === "number" && el.value !== "" && !isNaN(+el.value) ? +el.value : el.value);
  });
  return { template: document.getElementById("matTpl").value, params };
}

/* ---- 阶段切换与恢复 --------------------------------------------- */
function wizShow(stage) {
  WIZ.stage = stage;
  document.getElementById("wzGoal").hidden = stage !== "goal";
  document.getElementById("wzBoard").hidden = stage !== "board";
  document.getElementById("wzFinal").hidden = stage !== "final";
  document.querySelectorAll("#wizSteps .wstep").forEach((b) => {
    b.classList.toggle("on", b.dataset.s === stage);
    b.disabled = b.dataset.s === "board" ? !WIZ.draft
      : b.dataset.s === "final" ? !(WIZ.draft && (WIZ.draft.media || WIZ.job))
      : false;
  });
  document.getElementById("wizReset").hidden = !WIZ.draft;
}

async function wizResume() {
  const id = localStorage.getItem(WIZ_KEY);
  if (!id) { wizShow("goal"); return; }
  try {
    const r = await jget(`/api/wizard/draft?id=${encodeURIComponent(id)}`);
    WIZ.draft = r.draft; WIZ.id = id;
    if (r.draft.media) {           // 上次渲染已完成 → 直接到成片出口
      wizFillFinal();
      wizShow("final");
    } else if ((r.draft.shots || []).length) {
      await wizEnterBoard(false);
    } else wizShow("goal");
  } catch {
    localStorage.removeItem(WIZ_KEY);
    wizShow("goal");
  }
}

function wizReset() {
  WIZ.draft = null; WIZ.id = null; WIZ.job = 0;
  localStorage.removeItem(WIZ_KEY);
  document.getElementById("wizDone").hidden = true;
  document.getElementById("wizBar").style.width = "0";
  document.getElementById("wizFinalLog").textContent = "…";
  wizShow("goal");
}

/* ---- 输入风格解析：文字 / 图片 / 链接 → 主题 + 色板 + 风格指令。
   制作方式不变：解析结果只挑主题、给画面 prompt 注入风格基调，
   后面的 分镜 → 画面 → 渲染 全走原流水线。 */
let WIZIMG = null;   // 图片参考的 dataURL
let WIZSTYLE = null; // 最近一次解析的 {theme, palette, mood}

/* 主题下拉兜底（后端 themes 拿不到时也有完整列表） */
const WIZ_THEMES = [
  ["midnight", "深海夜"], ["jade", "苔玉"], ["aubergine", "紫檀"], ["noir-gold", "黑金"],
  ["graphite", "石墨"], ["porcelain", "青花瓷"], ["rice-paper", "宣纸"], ["arctic", "极地"],
  ["vllm-tech", "科技快讯"],
];

function renderStyleBar(style, themes) {
  const sw = document.getElementById("wizStyleSwatches");
  const sel = document.getElementById("wizStyleTheme");
  const mood = document.getElementById("wizStyleMood");
  const sum = document.getElementById("wizStyleSummary");
  if (!sw || !sel || !mood) return;
  if (!style) {
    sw.innerHTML = "";
    if (sum) sum.textContent = "风格 · 下一步时自动从输入解析";
    return;
  }
  WIZSTYLE = { theme: style.theme, palette: style.palette || [], mood: style.mood || "" };
  sw.innerHTML = (style.palette || []).map((c) =>
    `<i style="background:${c}" title="${c}"></i>`).join("");
  if (!sel.dataset.filled) {
    const list = (Array.isArray(themes) && themes.length
      ? themes.map((t) => [t.key, t.name]) : WIZ_THEMES);
    sel.innerHTML = `<option value="">自动</option>` +
      list.map(([k, n]) => `<option value="${k}">${n}</option>`).join("");
    sel.dataset.filled = "1";
  }
  sel.value = style.theme;
  mood.textContent = style.mood || "";
  if (sum) {
    const name = sel.selectedOptions[0] ? sel.selectedOptions[0].text : (style.theme_name || "自动");
    sum.textContent = `风格 · ${name}（已解析，点开可换）`;
  }
}

async function wizParseStyle(kind, payload) {
  try {
    const r = await jpost("/api/wizard/style", Object.assign({ kind }, payload));
    renderStyleBar(r.style, r.themes);
    return true;
  } catch (e) {
    renderStyleBar(null, null);
    document.getElementById("wizStyleMood").textContent =
      `风格解析失败：${e.message || e}（不影响出片，可在左侧下拉直接选主题）`;
    return false;
  }
}

function wizSetImage(dataUrl) {
  WIZIMG = dataUrl;
  const img = document.getElementById("wizRefImg");
  const hint = document.getElementById("wizRefHint");
  if (img && hint) { img.src = dataUrl; img.hidden = false; hint.hidden = true; }
  const mood = document.getElementById("wizStyleMood");
  if (mood) mood.textContent = "解析参考图配色…";
  wizParseStyle("image", { data: dataUrl });
}

async function wizImageFile(file) {
  if (!file || !/^image\//.test(file.type)) return;
  const dataUrl = await new Promise((res, rej) => {
    const fr = new FileReader();
    fr.onload = () => res(fr.result); fr.onerror = rej;
    fr.readAsDataURL(file);
  });
  // 客户端先压到 ≤1280px：请求体小，解析也只看色彩
  const im = new Image();
  await new Promise((res, rej) => { im.onload = res; im.onerror = rej; im.src = dataUrl; });
  let out = dataUrl;
  const max = 1280;
  if (im.width > max || im.height > max) {
    const sc = Math.min(max / im.width, max / im.height);
    const cv = document.createElement("canvas");
    cv.width = Math.round(im.width * sc); cv.height = Math.round(im.height * sc);
    cv.getContext("2d").drawImage(im, 0, 0, cv.width, cv.height);
    out = cv.toDataURL("image/jpeg", 0.9);
  }
  wizSetImage(out);
}

function wizPasteImage(e) {
  if (WIZ.mode !== "image") return;
  const items = e.clipboardData && e.clipboardData.items;
  if (!items) return;
  for (const it of items) {
    if (it.type && it.type.startsWith("image/")) { wizImageFile(it.getAsFile()); break; }
  }
}

/* ---- ① 目标 → 建草稿（链接抓正文 / 句子存目标 / 图片存参考图 / 模板直接出第一镜） */
async function wizStart() {
  const mode = WIZ.mode;
  const body = { mode,
                 orientation: document.getElementById("wizOri").value,
                 res: (document.getElementById("wizRes") || {}).value || undefined,
                 name: document.getElementById("wizName").value.trim() };
  const state = document.getElementById("wizGoalState");
  if (mode === "sentence") {
    body.goal = document.getElementById("wizGoal").value.trim();
    if (!body.goal) { state.textContent = "先写一句目标"; return; }
  } else if (mode === "link") {
    body.url = document.getElementById("wizUrl").value.trim();
    if (!body.url) { state.textContent = "先贴一个链接"; return; }
  } else if (mode === "image") {
    if (!WIZIMG) { state.textContent = "先放一张参考图（拖入 / 点选 / ⌘V）"; return; }
    body.image = WIZIMG;
    body.goal = document.getElementById("wizImgGoal").value.trim();
  } else {
    Object.assign(body, matCollect());
  }
  const btn = document.getElementById("wizNext");
  btn.disabled = true;
  // 风格解析：图片在选择时就做完了；句子/链接在开始前解析一次（失败不挡路）
  if (mode === "sentence" && body.goal) {
    state.textContent = "解析文字风格…";
    await wizParseStyle("text", { text: body.goal });
  } else if (mode === "link" && body.url) {
    state.textContent = "抓链接并解析风格…";
    await wizParseStyle("url", { url: body.url });
  }
  if (WIZSTYLE) body.style = WIZSTYLE;
  state.textContent = mode === "link" ? "抓取网页正文…"
    : mode === "template" ? "按模板生成画面…" : "…";
  try {
    const r = await jpost("/api/wizard/start", body);
    WIZ.draft = r.draft; WIZ.id = r.draft.id;
    localStorage.setItem(WIZ_KEY, WIZ.id);
    if (mode === "template") { btn.disabled = false; await wizEnterBoard(false); return; }
    state.textContent = "AI 写分镜中（约 10~30 秒）…";
    const r2 = await jpost("/api/wizard/script", { id: WIZ.id });
    WIZ.draft = r2.draft;
    btn.disabled = false;
    await wizEnterBoard(true);      // 剧本自动通过，直接逐镜生成画面
  } catch (e) {
    state.textContent = `失败：${e.message || e}`;
    if (/LLM/.test(e.message || ""))
      state.textContent += " ——「模板」页签不依赖 LLM，可直接用";
    btn.disabled = false;
  }
}

/* ---- ② 画面：剧本已自动通过，这里只关注画面本身 ------------------ */
async function wizEnterBoard(autogen) {
  const d = WIZ.draft;
  document.getElementById("wizBoardGoal").textContent = d.goal || d.link_title || d.id;
  const resLabel = d.res ? `${d.res.w}×${d.res.h}` : (d.orientation === "portrait" ? "1080×1920" : "1920×1080");
  const linkBit = d.mode === "link" && d.link_len ? ` · 已抓正文 ${d.link_len} 字` : "";
  document.getElementById("wizBoardMeta").textContent =
    `${d.orientation === "portrait" ? "竖屏" : "横屏"} ${resLabel} · ${d.shots.length} 镜 · ` +
    `约 ${d.shots.reduce((a, s) => a + (+s.dur || 4), 0).toFixed(1)}s${linkBit}`;
  document.getElementById("wizShots").classList.toggle("portrait", d.orientation === "portrait");
  wizRenderShots();
  wizShow("board");
  wizScore();
  if (autogen) await wizGenAll();
}

/* ---- 剧本体检（打分） --------------------------------------------- */
/* 与成片管线同源的 playbook 阈值（score.py），阶段②就出分 + 修复项，
   「改词 → 重打分 → 再渲染」的循环不必等一轮配音渲染。 */
function scoreHtml(sc) {
  const bad = (sc.rows || []).filter((r) => !r.pass).slice(0, 4);
  const good = (sc.rows || []).filter((r) => r.pass).length;
  const cls = sc.script_score >= 95 ? "ok" : sc.script_score >= 80 ? "mid" : "low";
  return `<div class="scorehead"><b class="${cls}">剧本体检 ${sc.script_score}</b>` +
    `<span class="spill">/ 100 · ${esc(sc.grade)} · 通过 ${good} 项 · 全六维参考 ${sc.score_all}</span>` +
    `<span class="sgrow"></span>` +
    `<span class="snote">素材口径：钩子 / 节奏 / 信息密度 / 互动合规（封面、成片维度不在素材内计）</span></div>` +
    (bad.length
      ? `<ul>${bad.map((b) => `<li>⚠ ${esc(b.msg)}</li>`).join("")}</ul>`
      : `<div class="sallgood">✔ 四个维度全过——文案层面没有可修的点，直接渲染。</div>`);
}
async function wizScore() {
  const box = document.getElementById("wizScoreBox");
  const fbox = document.getElementById("wizFinalScore");
  try {
    const r = await jpost("/api/wizard/score", { id: WIZ.id });
    WIZ.score = r;
    box.innerHTML = scoreHtml(r);
    box.hidden = false;
    if (fbox) {
      fbox.innerHTML = scoreHtml(r);
      fbox.hidden = false;
    }
  } catch (e) {
    if (box) box.hidden = true;
  }
}

function wizFrameUrl(s) {
  const portrait = document.getElementById("wizShots").classList.contains("portrait");
  const [w, h] = portrait ? [360, 640] : [640, 360];
  return `/api/material/frame?h=${encodeURIComponent(s.html)}` +
         `&t=${((+s.dur || 4) * 0.6).toFixed(1)}&w=${w}&h2=${h}&r=${s._bust || 1}`;
}

function wizRenderShots() {
  const d = WIZ.draft;
  const box = document.getElementById("wizShots");
  const pill = { none: "待生成", gen: "生成中…", ready: "就绪", stale: "镜本已改", error: "生成失败" };
  box.innerHTML = d.shots.map((s) => {
    const st = s.state || "none";
    const img = st === "ready" && s.html
      ? `<img class="simg" loading="lazy" src="${wizFrameUrl(s)}" alt="第${s.i + 1}镜预览">`
      : `<div class="simg" style="display:grid;place-content:center;color:#3A4557;font-size:12px;text-align:center">` +
        (st === "gen" ? "AI 生成中…" : st === "error" ? "生成失败，点 ↻ 重试" : "还没生成画面") + `</div>`;
    return `<div class="shotc ${st === "stale" ? "stale" : ""}" data-i="${s.i}">
      <div class="shd"><b>镜 ${s.i + 1}</b><span class="pill">${pill[st] || st}</span>
        <span class="meta">${(+s.dur || 4).toFixed(1)}s</span><div class="grow"></div>
        <button type="button" class="tbtn" data-act="gen" ${st === "gen" ? "disabled" : ""}
                title="（重）生成这一镜画面">↻</button></div>
      <textarea data-act="text" rows="2" placeholder="这一镜画面上写什么">${esc(s.text || "")}</textarea>
      ${img}
    </div>`;
  }).join("");
  box.querySelectorAll(".shotc").forEach((card) => {
    const i = +card.dataset.i;
    const ta = card.querySelector('[data-act="text"]');
    let t = 0;
    ta.oninput = () => { clearTimeout(t); t = setTimeout(() => wizText(i, ta.value), 600); };
    card.querySelector('[data-act="gen"]').onclick = () => wizGen(i);
  });
  wizRefreshRenderBtn();
}

function wizRefreshRenderBtn() {
  const ss = (WIZ.draft && WIZ.draft.shots) || [];
  const busy = ss.some((s) => s.state === "gen");
  const ready = ss.filter((s) => s.state === "ready").length;
  const b = document.getElementById("wizRender");
  // 全部镜就绪才允许渲染：stale/error 的镜会被渲染静默丢掉，宁可让用户点一下 ↻
  b.disabled = busy || !ss.length || ready !== ss.length;
  b.textContent = ss.length && ready === ss.length
    ? `开始渲染（${ss.length} 镜）` : `开始渲染（${ready}/${ss.length} 镜就绪）`;
}

async function wizText(i, text) {
  try {
    const r = await jpost("/api/wizard/shot", { id: WIZ.id, i, text });
    WIZ.draft = r.draft;
    wizRenderShots();
    wizScore();                      // 改词即重打分：文案循环不留到渲染后
  } catch (e) { toast(e.message || String(e), true); }
}

async function wizGen(i) {
  const s = WIZ.draft.shots[i];
  if (!s || s.state === "gen") return;
  s.state = "gen";
  wizRenderShots();
  try {
    const r = await jpost("/api/wizard/shot", { id: WIZ.id, i, gen: true });
    WIZ.draft = r.draft;
    WIZ.draft.shots[i]._bust = Date.now();   // 重生成后刷新预览帧缓存
    toast(`第 ${i + 1} 镜画面就绪`);
  } catch (e) {
    toast(`第 ${i + 1} 镜失败：${e.message || e}`, true);
  }
  wizRenderShots();
}

async function wizGenAll() {
  for (const s of WIZ.draft.shots) {
    if (s.state === "ready") continue;
    await wizGen(s.i);
  }
  wizRenderShots();
}

async function wizRescript() {
  if (!confirm("重新写分镜会清掉已生成的画面，继续？")) return;
  const st = document.getElementById("wizBoardState");
  st.textContent = "AI 重写分镜中…";
  try {
    const r = await jpost("/api/wizard/script", { id: WIZ.id });
    WIZ.draft = r.draft;
    st.textContent = "镜本文字可直接改，改完点 ↻ 只重生成这一镜。";
    wizRenderShots();
    wizScore();
    wizGenAll();
  } catch (e) { st.textContent = `失败：${e.message || e}`; }
}

/* ---- ③ 成片：后台渲染 + 出口 ------------------------------------- */
async function wizStartRender() {
  try {
    const r = await jpost("/api/wizard/render",
                          { id: WIZ.id, name: document.getElementById("wizName").value.trim() });
    WIZ.job = r.job;
    document.getElementById("wizFinalGoal").textContent = WIZ.draft.goal || WIZ.draft.link_title || "";
    document.getElementById("wizDone").hidden = true;
    document.getElementById("wizBar").style.width = "4%";
    wizShow("final");
    if (WIZ.score) {
      const fbox = document.getElementById("wizFinalScore");
      fbox.innerHTML = scoreHtml(WIZ.score);
      fbox.hidden = false;
    } else {
      wizScore();
    }
    wizPoll(r.job);
  } catch (e) { toast(e.message || String(e), true); }
}

function wizPoll(jid) {
  const bar = document.getElementById("wizBar");
  const log = document.getElementById("wizFinalLog");
  const poll = async () => {
    try {
      const j = await jget(`/api/job?id=${jid}`);
      const lines = j.log || [];
      log.textContent = lines.join("\n") || "…";
      const m = /\[(\d+)\/(\d+)\]/.exec([...lines].reverse().join(" ") || "");
      if (m) bar.style.width =
        `${clamp((parseInt(m[1], 10) - 0.2) / parseInt(m[2], 10) * 100, 4, 96)}%`;
      if (j.status === "done") { bar.style.width = "100%"; WIZ.job = 0; return wizDone(); }
      if (j.status === "fail") {
        WIZ.job = 0;
        log.textContent += "\n\n❌ 渲染失败——可回「画面」重试，或把这段日志发给我。";
        return;
      }
      setTimeout(poll, 900);
    } catch { setTimeout(poll, 1500); }
  };
  poll();
}

async function wizDone() {
  try {
    const r = await jget(`/api/wizard/draft?id=${encodeURIComponent(WIZ.id)}`);
    WIZ.draft = r.draft;
  } catch { /* 用旧数据 */ }
  wizFillFinal();
  try {
    M.media = await jget("/api/media/list").then((d) => d.media);
    renderPool();
  } catch { /* 稍后刷新 */ }
  toast("素材已生成，已自动进素材库");
}

function wizFillFinal() {
  const m = WIZ.draft && WIZ.draft.media;
  // 完成时刻把成果放大：先给预览，再看文案与出口（渲染日志弱化成背景信息）
  const box = document.getElementById("wizDone");
  const old = document.getElementById("wizDoneVideo");
  if (old) old.remove();
  if (m) {
    const v = document.createElement("video");
    v.id = "wizDoneVideo";
    v.src = `/api/media/file?id=${encodeURIComponent(m.id)}`;
    v.controls = true; v.autoplay = true; v.muted = true; v.loop = true; v.playsInline = true;
    v.style.cssText = "display:block;width:min(360px,100%);margin:6px 0 14px;border-radius:12px;"
      + "background:#000;box-shadow:0 10px 30px #0008";
    box.insertBefore(v, box.firstChild);
  }
  document.getElementById("wizDoneLine").textContent =
    m ? `已进素材库：「${m.name}」${m.width ? `（${m.width}×${m.height}）` : ""}` : "成片完成";
  const a = document.getElementById("wizDown");
  if (m) {
    a.href = `/api/media/file?id=${encodeURIComponent(m.id)}&dl=1`;
    a.style.display = "";
  } else a.style.display = "none";
  const log = document.getElementById("wizFinalLog");
  if (log && m) log.style.opacity = ".55";
  document.getElementById("wizDone").hidden = false;
}

/* ============================================================
   AI 视频（文生视频 · RunComfy 云端）
   ------------------------------------------------------------
   一句话 → 选模型 → /api/t2v/generate → 轮询 /api/t2v/jobs →
   完成（服务端已注册进素材池）→ 卡片内直接预览，回「剪辑」串排。
   未登录 / CLI 缺失走 aiWarn 红条显式提示，绝不静默。
   ============================================================ */
const T2V = { models: [], st: null, jobs: [], timer: 0 };

function t2vModel() {
  return T2V.models.find((m) => m.id === $("#aiModel").value) || T2V.models[0] || null;
}

/** 按模型重建时长选项，并把该模型不吃的参数显式置灰（不是悄悄丢弃）。 */
function t2vFillDur() {
  const m = t2vModel();
  const acc = (m && m.accepts) || [];
  const dur = $("#aiDur");
  const cands = [5, 8, 10, 12, 15, (m && m.max_duration) || 15].filter((d, i, a) => d <= a[a.length - 1]);
  const uniq = [...new Set(cands)].sort((a, b) => a - b);
  const want = m ? (m.default_duration || uniq[0]) : 8;
  dur.innerHTML = uniq.map((d) => `<option value="${d}"${d === want ? " selected" : ""}>${d} 秒</option>`).join("");
  $("#aiDur").disabled = !acc.includes("duration");
  $("#aiAspect").disabled = !acc.includes("aspect_ratio");
  $("#aiRes").disabled = !acc.includes("resolution");
  $("#aiSeed").disabled = !acc.includes("seed");
}

async function t2vLoadStatus() {
  try {
    const st = await jget("/api/t2v/status");
    T2V.st = st;
    T2V.models = st.models || [];
    const sel = $("#aiModel");
    sel.innerHTML = T2V.models.map((m) => `<option value="${esc(m.id)}">${esc(m.label)}</option>`).join("");
    t2vFillDur();
    const warn = $("#aiWarn");
    if (!st.cli_found) {
      warn.hidden = false;
      warn.textContent = "runcomfy CLI 未安装：终端跑一次 npm i -g @runcomfy/cli，装完刷新本页。";
    } else if (!st.logged_in) {
      warn.hidden = false;
      warn.textContent = "RunComfy 未登录：终端跑一次 runcomfy login（浏览器设备码授权），或设 RUNCOMFY_TOKEN。登录后刷新本页即可生成。";
    } else {
      warn.hidden = true;
    }
  } catch { /* 服务没起：点生成会再报具体错误 */ }
}

function t2vRender() {
  const wrap = $("#aiJobs");
  const jobs = T2V.jobs || [];
  $("#aiEmpty").hidden = jobs.length > 0;
  $("#aiCount").textContent = jobs.length ? `（${jobs.length}）` : "";
  wrap.innerHTML = jobs.map((j) => {
    const tag = j.status === "running" ? '<span class="jtag running">生成中…</span>'
      : j.status === "done" ? '<span class="jtag done">完成 · 已进素材库</span>'
      : j.status === "failed" ? '<span class="jtag failed">失败</span>'
      : j.status === "cancelled" ? '<span class="jtag failed">已取消</span>'
      : j.status === "cancelling" ? '<span class="jtag running">取消中…</span>'
      : '<span class="jtag running">排队中</span>';
    const video = j.media_id
      ? `<video controls preload="metadata" src="/api/media/file?id=${encodeURIComponent(j.media_id)}"></video>`
      : "";
    const created = (() => { const t = new Date(String(j.created || "").replace(" ", "T")); return isNaN(t) ? "" : Math.max(0, Math.round((Date.now() - t.getTime()) / 1000)); })();
    const meta = `${esc(j.label || j.endpoint || "")} · ${j.params ? Object.entries(j.params).filter(([k]) => k !== "audio_url").map(([k, v]) => `${k}=${v}`).join(" · ") : ""}`;
    const err = j.error ? `<div class="jerr">${esc(j.error)}</div>` : "";
    const btns = [];
    if (j.status === "done") {
      btns.push(`<button type="button" class="tbtn" data-act="golib" data-id="${esc(j.id)}">去素材库</button>`);
    }
    if (j.status === "running" || j.status === "queued" || j.status === "cancelling") {
      btns.push(`<button type="button" class="tbtn" data-act="cancel" data-id="${esc(j.id)}" ${j.status === "cancelling" ? "disabled" : ""}>取消</button>`);
    }
    if (j.status === "failed") {
      btns.push(`<button type="button" class="tbtn" data-act="retry" data-id="${esc(j.id)}">回填重试</button>`);
    }
    btns.push(`<button type="button" class="tbtn" data-act="del" data-id="${esc(j.id)}">删记录</button>`);
    const running = j.status === "running" ? `<div class="jmeta">已用时 ${created}s</div>` : "";
    return `<div class="jobcard">${video}<div class="jbody">
      <div>${tag}</div>
      <div class="jprompt">${esc(j.prompt)}</div>
      <div class="jmeta">${esc(meta)}</div>
      ${running}${err}
      <div class="jrow">${btns.join("")}</div>
    </div></div>`;
  }).join("");
}

/** 状态变化后同步素材库（done 的成片服务端已 _media_register）。 */
async function t2vRefreshPool() {
  try {
    const d = await jget("/api/media/list");
    M.media = d.media || [];
    M.folders = d.folders || [];
    renderPool();
  } catch { /* 素材库刷新失败不致命 */ }
}

async function t2vPoll() {
  try {
    const d = await jget("/api/t2v/jobs");
    const before = JSON.stringify((T2V.jobs || []).map((j) => `${j.id}:${j.status}`));
    T2V.jobs = d.jobs || [];
    t2vRender();
    const after = JSON.stringify(T2V.jobs.map((j) => `${j.id}:${j.status}`));
    if (before !== after) {
      if (T2V.jobs.some((j) => j.status === "done")) t2vRefreshPool();
      if ((T2V.jobs || []).some((j) => j.status === "done" || j.status === "failed")) toast("AI 视频任务有更新");
    }
    const running = T2V.jobs.some((j) => ["running", "queued", "cancelling"].includes(j.status));
    if (running && !T2V.timer) T2V.timer = setInterval(t2vPoll, 3000);
    if (!running && T2V.timer) { clearInterval(T2V.timer); T2V.timer = 0; }
  } catch { /* 服务没起：静默，下轮再试 */ }
}

async function t2vGenerate() {
  const m = t2vModel();
  const body = {
    prompt: $("#aiPrompt").value,
    model: m ? m.id : undefined,
    duration: Number($("#aiDur").value) || undefined,
    aspect_ratio: $("#aiAspect").disabled ? undefined : $("#aiAspect").value,
    resolution: $("#aiRes").disabled ? undefined : $("#aiRes").value,
    seed: $("#aiSeed").value.trim() || undefined,
  };
  $("#aiGo").disabled = true;
  try {
    await jpost("/api/t2v/generate", body);
    toast("已提交生成：" + (m ? m.label : ""));
    t2vPoll();
  } catch (e) {
    toast(e.message, true);
  } finally {
    $("#aiGo").disabled = false;
  }
}

function bindT2V() {
  // 成片被删后的占位：资源错误不冒泡，用捕获阶段接住，把坏 video 换成一行说明
  document.addEventListener("error", (ev) => {
    const v = ev.target;
    if (v && v.tagName === "VIDEO" && v.closest(".jobcard")) {
      const d = document.createElement("div");
      d.className = "jerr";
      d.textContent = "成片已从素材库删除";
      v.replaceWith(d);
    }
  }, true);
  $("#aiModel").onchange = t2vFillDur;
  $("#aiGo").onclick = t2vGenerate;
  $("#aiJobs").onclick = async (ev) => {
    const b = ev.target.closest("[data-act]");
    if (!b) return;
    const id = b.dataset.id;
    try {
      if (b.dataset.act === "golib") switchTab("lib");
      else if (b.dataset.act === "cancel") { await jpost("/api/t2v/cancel", { id }); toast("已请求取消"); t2vPoll(); }
      else if (b.dataset.act === "del") { await jpost("/api/t2v/delete", { id }); t2vPoll(); }
      else if (b.dataset.act === "retry") {
        const j = T2V.jobs.find((x) => x.id === id);
        if (j) {
          $("#aiPrompt").value = j.prompt || "";
          if (T2V.models.some((mm) => mm.id === j.model)) $("#aiModel").value = j.model;
          t2vFillDur();
          switchTab("ai");
        }
      }
    } catch (e) { toast(e.message, true); }
  };
  t2vLoadStatus();
  t2vPoll();
}

/* ------------------------------------------------------------ 绑定 */
/** 快捷键速查弹层（? / ⌨ 按钮呼出）。 */
function toggleKeys(force) {
  const ks = $("#keysScrim");
  if (!ks) return;
  const on = force != null ? force : !ks.classList.contains("on");
  ks.classList.toggle("on", on);
}
function bindUI() {
  bindTabs();
  bindMaterial();
  bindT2V();
  // 主题切换：浅色（默认）↔ 深色，记 localStorage；按钮文案提示"点了会去哪"
  const btnTheme = $("#btnTheme");
  if (btnTheme) {
    const paintThemeIcon = () => {
      btnTheme.textContent = document.documentElement.dataset.theme === "light" ? "🌙" : "☀️";
    };
    btnTheme.onclick = () => {
      const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem("sv_theme", next); } catch { /* 隐私模式存不了就算了 */ }
      paintThemeIcon();
    };
    paintThemeIcon();
  }
  $("#btnUndo").onclick = undo;
  $("#btnRedo").onclick = redo;
  $("#btnExport").onclick = () => openExport("");
  $("#btnUpload").onclick = () => $("#fileInput").click();
  $("#fileInput").onchange = (e) => { uploadFiles([...e.target.files]); e.target.value = ""; };
  $("#projSel").onchange = (e) => switchProject(e.target.value);
  $("#btnProjMenu").onclick = () => {
    const b = $("#btnProjMenu").getBoundingClientRect();
    const others = (M.projects || []).filter((n) => n !== M.project);
    showMenu(b.left, b.bottom + 6, [
      { icon: "⧉", label: "另存为新工程", fn: saveProjectAs },
      "-",
      ...(others.length
        ? [{ icon: "🗑", label: "删除工程", children: others.map((n) => ({
              label: n, danger: true,
              fn: () => deleteProject(n),
            })) }]
        : [{ icon: "🗑", label: "删除工程（没有其他工程）", fn: () => toast("只有当前工程，先「另存」一份再删", true) }]),
    ]);
  };

  // 时间线工具栏（剪映式就地工具组）
  $("#btnSplit").onclick = splitSel;
  $("#btnDelTl").onclick = deleteSel;
  $("#btnSnap").onclick = () => setSnap(!M.snap);
  $("#btnFit").onclick = fitZoom;
  $("#btnKeys").onclick = () => toggleKeys(true);
  $("#keysClose").onclick = $("#keysOk").onclick = () => toggleKeys(false);
  $("#keysScrim").onclick = (e) => { if (e.target === $("#keysScrim")) toggleKeys(false); };
  setSnap(M.snap);

  // 素材库搜索（文件名包含即命中；粗剪台素材池保持全量不打折）
  $("#libSearch").oninput = (e) => { M.q = e.target.value.trim().toLowerCase(); renderPool(); };
  const sortSel = document.getElementById("libSort");
  if (sortSel) {
    sortSel.value = M.sort;
    sortSel.onchange = (e) => {
      M.sort = e.target.value;
      try { localStorage.setItem("sv_sort", M.sort); } catch {}
      renderPool();
    };
  }
  $("#btnDupes").onclick = findDuplicates;
  // 文件夹批量导入：webkitdirectory 选择整夹，逐文件走既有上传队列（去重命名/队列面板全复用）
  $("#btnImportDir").onclick = () => $("#dirInput").click();
  $("#dirInput").onchange = (e) => { uploadFiles([...e.target.files]); e.target.value = ""; };

  const drop = $("#drop");
  ["dragover", "dragenter"].forEach((ev) => drop.addEventListener(ev, (e) => {
    e.preventDefault(); drop.classList.add("over");
  }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => {
    e.preventDefault(); drop.classList.remove("over");
  }));
  drop.addEventListener("drop", (e) => uploadFiles([...(e.dataTransfer?.files || [])]));
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("drop", (e) => e.preventDefault());

  // 空白处右键：上传 / 刷新（卡片右键已 stopPropagation，不会走到这里）
  drop.addEventListener("contextmenu", (e) => {
    if (e.target.closest(".mcard")) return;
    e.preventDefault();
    blankContextMenu("pool", e.clientX, e.clientY);
  });
  const libTab = document.getElementById("tabLib");
  libTab.addEventListener("contextmenu", (e) => {
    if (e.target.closest(".mcard")) return;
    e.preventDefault();
    blankContextMenu("lib", e.clientX, e.clientY);
  });

  $("#nlForm").onsubmit = async (e) => {
    e.preventDefault();
    const v = $("#nlInput").value.trim();
    if (!v) return;
    $("#nlInput").value = "";
    nlLogRow(v, "q");
    // 剪辑页指令栏 = 一句话剪辑（/api/media/nl，规则+LLM 桥）。
    // 生成流水线属于「生成素材」页的向导——别把两条链路接反
    // （曾被人改成 /api/generate，说"剪掉前3秒"会去生成新视频，核心功能直接失效）。
    runNL(v);
  };

  $("#btnPlay").onclick = () => (M.playing ? pause() : startPlay());
  // 主音量：滑杆记忆偏好，喇叭按钮=整条静音开关；段静音仍独立生效
  const ICON_VOL = '<path d="M3 10v4h4l5 5V5L7 10H3z"/><path d="M16 8a6 6 0 010 8" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>';
  const ICON_MUTE = '<path d="M3 10v4h4l5 5V5L7 10H3z"/><path d="M16 9l6 6M22 9l-6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>';
  const applyVol = () => {
    [VA, VB].forEach((v) => { v.volume = M.vol; });
    const ic = $("#volIcon");
    if (ic) ic.innerHTML = (M.muteGlobal || M.vol === 0) ? ICON_MUTE : ICON_VOL;
  };
  const syncClipMute = () => { try { syncVideo(); } catch {} };
  $("#btnVol").onclick = () => {
    M.muteGlobal = !M.muteGlobal;
    localStorage.setItem("sv_mute", M.muteGlobal ? "1" : "0");
    applyVol(); syncClipMute();
  };
  $("#vol").value = Math.round(M.vol * 100);
  $("#vol").oninput = (e) => {
    M.vol = clamp(+e.target.value, 0, 100) / 100;
    if (M.vol > 0 && M.muteGlobal) {          // 拉动滑杆自动解除静音（主流习惯）
      M.muteGlobal = false;
      localStorage.setItem("sv_mute", "0");
    }
    localStorage.setItem("sv_vol", String(Math.round(M.vol * 100)));
    applyVol(); syncClipMute();
  };
  applyVol();
  $("#btnStart").onclick = () => { pause(); seek(0); };
  $("#btnEnd").onclick = () => { pause(); seek(totalDur() - 0.05); };
  [VA, VB].forEach((v) => {
    v.addEventListener("loadedmetadata", () => {
      $("#stage").classList.add("live");
      if (v.dataset.pending) {
        try { v.currentTime = parseFloat(v.dataset.pending); } catch { /* ignore */ }
        v.dataset.pending = "";
      }
    });
    v.addEventListener("ended", () => { if (v === VA) pause(); });
  });

  const scrim = $("#exportScrim");
  $("#exportClose").onclick = $("#exCancel").onclick = () => {
    
    scrim.classList.remove("on");
  };
  $("#exGo").onclick = startExport;
  $("#exPresetXhs").onclick = () => setExPreset("xhs");
  $("#exPresetSrc").onclick = () => setExPreset("source");
  $("#exName").oninput = refreshExWarn;

  window.addEventListener("keydown", (e) => {
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName);
    const meta = e.metaKey || e.ctrlKey;
    if (meta && e.key.toLowerCase() === "k") { e.preventDefault(); $("#nlInput").focus(); $("#nlInput").select(); return; }
    if (e.key === "Escape") {
      e.preventDefault();
      if (ctxEl && !ctxEl.hidden) return hideCtxMenu();
      const pv = $("#previewScrim");
      if (pv && pv.classList.contains("on")) {
        const v = $("#pvVideo");
        if (v) v.pause();
        return pv.classList.remove("on");
      }
      const rn = $("#renameScrim");
      if (rn && rn.classList.contains("on")) return rn.classList.remove("on");
      const fd = $("#folderScrim");
      if (fd && fd.classList.contains("on")) return fd.classList.remove("on");
      if ($("#exportScrim").classList.contains("on")) return $("#exportScrim").classList.remove("on");
      const ks = $("#keysScrim");
      if (ks && ks.classList.contains("on")) return ks.classList.remove("on");
      if (M.msel.size) {                   // 多选优先被 Esc 清掉（文件管理器习惯）
        M.msel.clear();
        if (document.body.dataset.tab === "lib") renderPool();
        return;
      }
      if (typing) return document.activeElement.blur();
      if (M.sel >= 0) {                  // 没弹层可关时，Esc 先取消选择（剪映习惯）
        M.sel = -1; renderTimeline(); renderInspector();
      }
      $("#nlInput").blur();
      return;
    }
    if (meta && e.key.toLowerCase() === "e") { e.preventDefault(); openExport(""); return; }
    if (meta && e.key.toLowerCase() === "z") {
      e.preventDefault(); e.shiftKey ? redo() : undo(); return;
    }
    // 时间线键只在剪辑页生效：在「生成素材/素材库」页按 s/m/j 不能暗地里改
    // 一条看不见的时间线（混沌测试抓到的真 bug），空格也还给浏览器当翻页滚动
    const onCut = document.body.dataset.tab === "cut";
    if (meta && onCut && (e.key === "+" || e.key === "=")) { e.preventDefault(); zoomStep(1); return; }
    if (meta && onCut && e.key === "-") { e.preventDefault(); zoomStep(-1); return; }
    if (meta) return;                       // 其余 ⌘/Ctrl 组合留给浏览器
    if (!meta && e.key === "?" ) { e.preventDefault(); toggleKeys(); return; }
    if (typing) return;
    if (!onCut) return;
    const k = e.key.toLowerCase();
    if (e.shiftKey && k === "z") { e.preventDefault(); fitZoom(); return; }        // 适配
    if (k === "j") { e.preventDefault(); pause(); seek(M.t - 1); return; }        // 后退 1s
    if (k === "k") { e.preventDefault(); pause(); return; }                        // 停
    if (k === "l") {                                                               // 连按加速
      e.preventDefault();
      if (!M.clips.length) return;
      if (!M.playing) { M.rate = 1; startPlay(); }
      else {
        M.rate = M.rate === 1 ? 2 : M.rate === 2 ? 4 : 1;
        VA.playbackRate = M.rate;
        const rp = $("#ratePill");
        if (rp) { rp.hidden = M.rate <= 1; rp.textContent = `${M.rate}×`; }
      }
      return;
    }
    if (k === "s" || k === "b") { e.preventDefault(); splitSel(); return; }
    if (k === "m") { e.preventDefault(); toggleMuteSel(); return; }
    switch (e.key) {
      case " ": e.preventDefault(); M.playing ? pause() : startPlay(); break;
      case "ArrowLeft": e.preventDefault(); pause(); seek(M.t - (e.shiftKey ? 1 : 1 / 30)); break;
      case "ArrowRight": e.preventDefault(); pause(); seek(M.t + (e.shiftKey ? 1 : 1 / 30)); break;
      case "ArrowUp": e.preventDefault(); jumpEdge(-1); break;
      case "ArrowDown": e.preventDefault(); jumpEdge(1); break;
      case "Home": e.preventDefault(); pause(); seek(0); break;
      case "End": e.preventDefault(); pause(); seek(totalDur() - 0.05); break;
      case "Delete": case "Backspace": e.preventDefault(); deleteSel(); break;
    }
  });
}

function pollGenerate(job, slug) {
  const bar = document.createElement("div");
  bar.className = "meta"; bar.id = "gen-" + job;
  $("#nlLog").appendChild(bar);
  const tick = async () => {
    try {
      const j = await jget(`/api/job?id=${job}`);
      const log = (j.log || []).join(" ｜ ");
      bar.textContent = log.slice(-120) || "…";
      $("#nlLog").scrollTop = $("#nlLog").scrollHeight;
      if (j.status === "done") {
        bar.textContent = "✅ 成片就绪";
        loadRenders();
        toast("成片已生成，右侧「成品」里播放/下载");
      } else if (j.status === "fail") {
        bar.textContent = "❌ 生成失败（见上方日志）";
        toast("生成失败", true);
      } else { setTimeout(tick, 900); }
    } catch (e) { setTimeout(tick, 1500); }
  };
  tick();
}

/* ------------------------------------------------------------ 重复素材检测与清理 */
async function findDuplicates() {
  try {
    const d = await jget("/api/media/duplicates");
    if (!d.groups.length) return toast("没有发现重复素材");
    openDupesModal(d.groups);
  } catch (e) { toast(e.message, true); }
}

function openDupesModal(groups) {
  let scrim = $("#dupesScrim");
  if (!scrim) {
    scrim = document.createElement("div");
    scrim.className = "scrim";
    scrim.id = "dupesScrim";
    document.body.appendChild(scrim);
    scrim.onclick = (e) => { if (e.target === scrim) scrim.classList.remove("on"); };
  }
  const rows = groups.map((g, gi) => {
    const items = g.map((m, i) => `
      <label class="dupitem${i === 0 ? " keep" : ""}">
        <input type="checkbox" data-id="${esc(m.id)}" ${i === 0 ? "disabled" : "checked"}>
        <span class="dupname" title="${esc(m.name)}">${esc(m.name)}</span>
        <span class="dupmeta">${(m.dur || 0).toFixed(1)}s · ${m.w || "?"}×${m.h || "?"}
          · ${Math.round((m.size || 0) / 1024)} KB${m.folder ? ` · ${esc(m.folder)}` : ""}</span>
        <span class="duptag">${i === 0 ? "保留第一份" : "删除"}</span>
      </label>`).join("");
    return `<div class="dupgroup"><div class="dupkey">${g.length} 份完全相同（时长 / 分辨率 / 体积一致）</div>${items}</div>`;
  }).join("");
  scrim.innerHTML = `<div class="modal" style="width:640px">
    <header><h2>重复素材</h2><button class="tbtn" id="dupClose">×</button></header>
    <div class="body">
      <div class="duphint">每组保留第一份，勾选的会被删除——时间线上用到它们的段也会一并移除。</div>
      ${rows}
    </div>
    <footer>
      <button class="tbtn" id="dupCancel">关闭</button>
      <button class="tbtn primary" id="dupGo">删除勾选的重复素材</button>
    </footer>
  </div>`;
  const close = () => scrim.classList.remove("on");
  $("#dupClose").onclick = $("#dupCancel").onclick = close;
  $("#dupGo").onclick = async () => {
    const ids = [...scrim.querySelectorAll('.dupitem input:checked')].map(c => c.dataset.id);
    if (!ids.length) return toast("没有勾选要删除的", true);
    if (!confirm(`将删除 ${ids.length} 个重复素材，时间线里用到它们的段也会移除。确定？`)) return;
    try {
      const r = await jpost("/api/media/dedupe", { remove_ids: ids });
      M.media = r.media || []; M.clips = r.timeline?.clips || [];
      M.sel = -1; clampTime(); renderAll(); syncVideo(); saveSoon();
      close();
      toast(`已清理 ${r.removed} 个重复素材`);
    } catch (e) { toast(e.message, true); }
  };
  scrim.classList.add("on");
}

async function loadRenders() {
  try {
    const d = await jget("/api/renders");
    const list = $("#renderList");
    if (!list) return;
    $("#renderCount").textContent = d.items.length;
    list.innerHTML = d.items.map((it) => `
      <div class="ritem" data-slug="${esc(it.slug)}">
        <div class="rt"><div class="t" title="${esc(it.title)}">${esc(it.title)}</div>
          <div class="s">${Math.round(it.size / 1024)} KB</div></div>
        <button data-play="${esc(it.slug)}" title="在播放器里看">▶</button>
        <a href="/files/${esc(it.slug)}/${esc(it.slug)}.mp4" download="${esc(it.slug)}.mp4" title="下载成片">⬇</a>
      </div>`).join("") || '<div class="meta" style="padding:2px">还没有成片。上方输入需求，直接生成。</div>';
    list.querySelectorAll("[data-play]").forEach((b) => {
      b.onclick = () => playRender(b.dataset.play);
    });
  } catch (e) { /* 下次操作再拉 */ }
}

function playRender(slug) {
  let scrim = $("#renderScrim");
  if (!scrim) {
    scrim = document.createElement("div");
    scrim.className = "scrim on";
    scrim.id = "renderScrim";
    scrim.innerHTML = `<div class="modal" style="width:420px">
      <header><h2 id="rvTitle">成片</h2><button class="tbtn" id="rvClose">×</button></header>
      <div class="body">
        <video id="rvVideo" controls playsinline style="width:100%;max-height:60vh;background:#000"></video>
        <div style="margin-top:12px"><a class="btn primary" id="rvDown" download>下载成片</a></div>
      </div>
      <footer><button class="tbtn" id="rvOk">关闭</button></footer>
    </div>`;
    document.body.appendChild(scrim);
    $("#rvClose").onclick = $("#rvOk").onclick = () => scrim.remove();
    scrim.onclick = (e) => { if (e.target === scrim) scrim.remove(); };
  }
  const url = `/files/${encodeURIComponent(slug)}/${encodeURIComponent(slug)}.mp4`;
  $("#rvTitle").textContent = slug;
  $("#rvVideo").src = url;
  $("#rvDown").href = url;
  scrim.classList.add("on");
}

function renderProjects(names) {
  M.projects = names || [M.project];        // ⋯ 菜单（删除工程）要用完整清单
  const sel = $("#projSel");
  sel.innerHTML = (names || [M.project]).map((n) =>
    `<option value="${esc(n)}" ${n === M.project ? "selected" : ""}>${esc(n)}</option>`).join("");
}

/** 删除工程：先确认，删完自动切到剩下的第一个工程（服务端禁止删当前工程）。 */
async function deleteProject(name) {
  if (!name || name === M.project) return toast("当前工程不能删，先切到别的工程", true);
  if (!confirm(`删除工程「${name}」？它的时间线历史一并删除，不可恢复。`)) return;
  try {
    const r = await jpost("/api/media/project/delete", { name });
    toast(`已删除工程「${name}」`);
    const next = (r.projects || [])[0];
    if (next && next !== M.project) await switchProject(next);
    else renderProjects(r.projects);
  } catch (e) { toast(e.message, true); }
}

async function switchProject(name) {
  if (!name || name === M.project) return;
  try {
    const r = await jpost("/api/media/project/open", { name });
    M.undo = []; M.redo = [];            // 换工程后本地撤销栈作废（服务端历史仍在）
    M.project = r.project || name;
    if (r.media) M.media = r.media;
    applyTimeline(r.timeline);
    renderProjects(r.projects);
    toast(`已切到工程「${name}」`);
  } catch (e) {
    toast(e.message, true);
    renderProjects([M.project]);
  }
}

/** 另存当前时间线为新工程；两边从此互不影响。 */
async function saveProjectAs() {
  const name = prompt("另存为新工程，取名：",
    M.project === "工作台" ? "" : `${M.project}-副本`);
  if (!name || !name.trim()) return;
  try {
    const r = await jpost("/api/media/project/save-as", { name: name.trim() });
    M.project = r.project;
    renderProjects(r.projects);
    toast(`已另存为「${r.project}」`);
  } catch (e) { toast(e.message, true); }
}

function renderAll() {
  renderPool();
  renderTimeline();
  renderInspector();
  updateUndoBtns();
}

async function boot() {
  bindUI();
  bindTimeline();
  try {
    const d = await jget("/api/media/list");
    M.media = d.media || [];
    M.folders = d.folders || [];
    M.project = d.project || "工作台";
    renderProjects(d.projects);
    loadRenders();
    const tag = $("#llmTag");
    tag.textContent = d.llm ? `LLM 桥${d.llm_model ? " · " + d.llm_model : ""}` : "规则模式";
    tag.title = d.llm
      ? "规则没听懂时，由 LLM 把这句话翻译成标准操作再执行；执行前有边界校验。"
      : "未配置 LLM（SV_LLM_BASE_URL / LLM_BASE_URL 或 media/llm.json），当前纯规则模式，一样能用。";
    applyTimeline(d.timeline || {});
  } catch (e) {
    toast(`加载失败：${e.message}`, true);
  }
}

boot();
