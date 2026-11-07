#!/usr/bin/env node
/**
 * 一键回归入口：串行跑全部 E2E 专项，汇总 ✅/❌。
 *
 * 用法：
 *   node tests/run-all.mjs            # 全量（含真实出片，约 15-25 分钟）
 *   node tests/run-all.mjs --fast     # 跳过慢套件（wizard/deep/chaos）
 *   node tests/run-all.mjs --only nl-matrix,export
 *   node tests/run-all.mjs --list
 *
 * 前置：工作台服务已起（127.0.0.1:8099）；playwright 模块可用（homebrew 全局）；
 *       夹具由 tests/fixtures/make-fixtures.sh 生成（缺件自动补）。
 * 每个套件自带"备份→测试→恢复现场"，可重复执行，不污染真实工程。
 */
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const ROOT = path.dirname(fileURLToPath(import.meta.url));   // tests/
const DIR = path.join(ROOT, "e2e");                            // tests/e2e/
const args = process.argv.slice(2);
const FAST = args.includes("--fast");
const onlyIdx = args.indexOf("--only");
const ONLY = onlyIdx >= 0 ? (args[onlyIdx + 1] || "").split(",") : undefined;
const LIST = args.includes("--list");

// [名称, 文件, 是否慢（真实渲染/大规模）]
const SUITES = [
  ["core", "core.mjs", false],               // 端到端主线（骨架/工具栏/JKL/搜索/试播）
  ["media-library", "media-library.mjs", false], // 素材库全链路 10 项
  ["cut-focus", "cut-focus.mjs", false],     // 剪辑页减负 11 项
  ["nl-matrix", "nl-matrix.mjs", false],     // NL 指令矩阵 15 项
  ["export", "export.mjs", false],           // 导出面板 8 项（真实 ffmpeg）
  ["dedupe", "dedupe.mjs", false],           // 重复清理 5 项
  ["multiselect", "multiselect.mjs", false], // 多选 6 项
  ["batch-rename", "batch-rename.mjs", false], // 批量重命名 2 项
  ["batch-rename-start", "batch-rename-start.mjs", false], // 起始序号增强 2 项
  ["folder-import", "folder-import.mjs", false], // 文件夹批量导入 1 项
  ["file-drop", "file-drop.mjs", false],        // Finder 拖文件入池 1 项
  ["volume", "volume.mjs", false],           // 主音量 4 项
  ["transport", "transport.mjs", false],     // 走带条降噪 3 项
  ["filmstrip", "filmstrip.mjs", false],     // 胶片条密度 2 项
  ["sort", "sort.mjs", false],               // 素材库排序 5 项
  ["lazy-thumbs", "lazy-thumbs.mjs", false], // 缩略图懒加载（只读）
  ["server-undo", "server-undo.mjs", false], // 服务端撤销跨会话
  ["snap", "snap.mjs", false],               // 吸附参考线 3 项
  ["wizard", "wizard.mjs", true],            // 向导全流程 + 真实出片（慢）
  ["deep", "deep.mjs", true],                // 深水区（链接抓取/源预设/静音导出）
  ["chaos", "chaos.mjs", true],              // 混沌（误触/贴边/拖拽/自动平移/窄屏）
  ["shot-regen", "shot-regen.mjs", true],    // 向导单镜 ↻ 重生成（真实出画面）
];

if (LIST) {
  for (const [n, f, slow] of SUITES) console.log(`${slow ? "[慢] " : "    "}${n.padEnd(14)} ${f}`);
  process.exit(0);
}

// 夹具自动补齐
const mk = path.join(ROOT, "fixtures", "make-fixtures.sh");
if (existsSync(mk)) {
  const r = spawnSync("bash", [mk], { stdio: "inherit" });
  if (r.status !== 0) { console.error("夹具生成失败"); process.exit(1); }
}

const pick = SUITES.filter(([n, , slow]) =>
  (ONLY ? ONLY.includes(n) : true) && !(FAST && slow));
if (!pick.length) { console.log("没有匹配的套件"); process.exit(0); }

console.log(`\n== dsh-shortvideo E2E 回归：${pick.length} 套件 ==\n`);
const results = [];
let fail = 0;
for (const [name, file] of pick) {
  const t0 = Date.now();
  const r = spawnSync("node", [path.join(DIR, file)], {
    cwd: path.join(DIR, ".."), encoding: "utf8", timeout: 15 * 60_000,
  });
  const dt = ((Date.now() - t0) / 1000).toFixed(0);
  const okCount = (r.stdout.match(/✅/g) || []).length;
  const bad = r.status !== 0 || /❌/.test(r.stdout) || /⚠️/.test(r.stdout);
  if (bad) fail++;
  results.push({ name, okCount, dt, bad });
  console.log(`${bad ? "❌" : "✅"} ${name.padEnd(14)} ${okCount}✅ ${dt}s`);
  if (bad) {
  }
}

console.log(`\n== 汇总 ==`);
for (const r of results)
  console.log(`${r.bad ? "❌" : "✅"} ${r.name.padEnd(14)} ${r.okCount} 项  ${r.dt}s`);
console.log(`\n${fail ? `❌ ${fail} 个套件失败` : "✅ 全部通过"}（${pick.length} 套件）`);
process.exit(fail ? 1 : 0);
