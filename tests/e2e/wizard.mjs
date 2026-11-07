import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
page.on('console', (m) => { if (m.type() === 'error') errors.push('console: ' + m.text()); });
page.on('dialog', (d) => d.accept());
const R = []; const ok = (n, c) => R.push(`${c ? '✅' : '❌'} ${n}`);

await page.goto('http://127.0.0.1:8099/app/media.html', { waitUntil: 'networkidle' });
await page.waitForTimeout(1400);

// ---- 1. 模式页签切换 ----
const modes = ['sentence', 'link', 'image', 'template'];
const fieldFor = { sentence: '#wzMSentence', link: '#wzMLink', image: '#wzMImage', template: '#wzMTemplate' };
let modeOk = true;
for (const m of modes) {
  await page.click(`#wizModes [data-m="${m}"]`);
  await page.waitForTimeout(200);
  const vis = await page.locator(fieldFor[m]).isVisible();
  if (!vis) modeOk = false;
}
ok('四个模式页签切换（一句话/链接/图片/模板）', modeOk);

// ---- 2. 空目标校验 ----
await page.click('#wizModes [data-m="sentence"]');
await page.click('#wizNext'); await page.waitForTimeout(300);
const vState = await page.locator('#wizGoalState').textContent();
ok(`空目标被拦（"${vState}"）`, vState.includes('先写一句目标'));

// ---- 3. 图片模式：参考图 + 风格解析（零 LLM 纯程序化）----
await page.click('#wizModes [data-m="image"]');
await page.setInputFiles('#wizRefFile', ['/tmp/sv_test/ref_style.png']);
await page.waitForTimeout(1200);
const imgSt = await page.evaluate(() => ({
  hasImg: !!document.querySelector('#wizRefImg'),
  mood: document.getElementById('wizStyleMood').textContent,
  swatches: document.querySelectorAll('#wizStyleSwatches i, #wizStyleSwatches .sw').length,
}));
ok(`参考图预览 + 风格解析（mood="${imgSt.mood.slice(0, 18)}…"，色板 ${imgSt.swatches} 色）`,
   imgSt.hasImg && imgSt.mood.length > 0 && imgSt.mood.length < 200);

// ---- 4. 模板模式：参数表单渲染 ----
await page.click('#wizModes [data-m="template"]'); await page.waitForTimeout(400);
const tplOpts = await page.locator('#matTpl option').count();
await page.selectOption('#matTpl', 'metric-count'); await page.waitForTimeout(400);
const paramInputs = await page.locator('#matParams [data-p]').count();
ok(`模板下拉 ${tplOpts} 项，选中 metric-count 出参数表单（${paramInputs} 项）`, tplOpts >= 3 && paramInputs >= 1);
// 模板直接出第一镜 → 进画面阶段
await page.click('#wizNext'); await page.waitForTimeout(2500);
const boardShots = await page.locator('#wizShots .shotc').count();
ok(`模板模式下一步直出第一镜（${boardShots} 镜）`, boardShots >= 1);

// ---- 5. 断点续做：刷新后回到画面阶段 ----
await page.reload({ waitUntil: 'networkidle' }); await page.waitForTimeout(1500);
const resumed = await page.evaluate(() => ({
  stage: (window.WIZ || {}).stage, shots: document.querySelectorAll('#wizShots .shotc').length,
}));
ok(`刷新续做（stage=${resumed.stage}，shots=${resumed.shots}）`, resumed.shots >= 1);

// ---- 6. 换剧本按钮存在且可用（重写分镜需确认）----
const rescriptVisible = await page.locator('#wizRescript').isVisible();
ok('换剧本按钮在画面阶段可见', rescriptVisible);

// ---- 7. 真实出片：回目标页，走一句话全流程渲染 ----
await page.click('#wizReset'); await page.waitForTimeout(400);
const libBefore = await page.evaluate(() => M.media.length);
await page.click('#wizModes [data-m="sentence"]');
await page.fill('#wizGoal', '为什么电梯会失重感：加速度与视重的 30 秒科普');
await page.click('#wizNext');
// 等进入画面阶段（分镜生成可能需要几十秒）
await page.waitForSelector('#wizShots .shotc', { timeout: 120000 });
const shots = await page.locator('#wizShots .shotc').count();
ok(`一句话 → AI 分镜 ${shots} 镜`, shots >= 2);
// 逐镜出画面（自动开始）：等渲染按钮可用
await page.waitForFunction(() => !document.getElementById('wizRender').disabled, null, { timeout: 240000 });
ok('逐镜出画面完成，渲染按钮解锁', true);
await page.click('#wizRender');
await page.waitForSelector('#wizDone:not([hidden])', { timeout: 480000 });
const doneLine = await page.locator('#wizDoneLine').textContent();
const libAfter = await page.evaluate(() => M.media.length);
ok(`成片就绪（${doneLine.slice(0, 30)}…），素材库 ${libBefore}→${libAfter}`, libAfter > libBefore);
// ③ 页出口按钮
const exits = await page.evaluate(() => ({
  down: document.getElementById('wizDown').style.display !== 'none',
  cut: !!document.getElementById('wizToCut'), lib: !!document.getElementById('wizToLib'),
  again: !!document.getElementById('wizAgain'),
}));
ok('出口齐全（下载/去剪辑/去素材库/再做一条）', exits.down && exits.cut && exits.lib && exits.again);
await page.screenshot({ path: '/tmp/sv_test/wizard_done.png' });

console.log(R.join('\n'));
console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
