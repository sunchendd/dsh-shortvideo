import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
page.on('console', (m) => { if (m.type() === 'error') errors.push('console: ' + m.text()); });
const R = []; const ok = (n, c) => R.push(`${c ? '✅' : '❌'} ${n}`);

await page.goto('http://127.0.0.1:8099/app/media.html', { waitUntil: 'networkidle' });
await page.waitForTimeout(1300);
await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);

// 1. 工具栏瘦身：高频 4 + ?，静音不在工具栏但在检查器
const tlBtns = await page.evaluate(() =>
  [...document.querySelectorAll('.tltools .tbtn')].map(b => b.id));
ok(`工具栏 = ${tlBtns.join(',').replace('btn','')}`,
   ['btnSplit','btnDelTl','btnSnap','btnFit','btnKeys'].every(id => tlBtns.includes(id)) && !tlBtns.includes('btnMuteTl'));
ok('? 图标按钮呼出速查', await page.click('#btnKeys').then(() => true) && await page.locator('#keysScrim .keysgrid').isVisible());
await page.keyboard.press('Escape'); await page.waitForTimeout(150);

// 2. 放一段进时间线 → 检查器有 定位/静音（静音的新家）
const card = page.locator('#medialist .mcard').nth(0);
await card.click({ button: 'right' }); await page.waitForTimeout(250);
await page.locator('#ctxmenu .ctxitem', { hasText: '加到时间线末尾' }).click(); await page.waitForTimeout(500);
await page.locator('#track .clip').first().click(); await page.waitForTimeout(250);
const inspBtns = await page.evaluate(() =>
  [...document.querySelectorAll('#clipProps button')].map(b => b.textContent));
ok(`检查器按钮 = ${inspBtns.join('/')}`, inspBtns.some(t => t.includes('静音')) && inspBtns.some(t => t.includes('定位')));
await page.locator('#clipProps button', { hasText: '静音' }).click(); await page.waitForTimeout(300);
ok('检查器静音生效', (await page.locator('#track .mmute').count()) === 1);
await page.keyboard.press('m'); await page.waitForTimeout(250);

// 3. 折叠区：指令日志默认收起、NL 执行后计数+1；成品计数来自 /api/renders
const folds = await page.evaluate(() =>
  [...document.querySelectorAll('.mins details.fold')].map(d => ({ open: d.open, id: d.querySelector('.pill').id })));
ok('指令日志/成品默认折叠', folds.length === 2 && folds.every(f => !f.open));
const r0 = parseInt(await page.locator('#renderCount').textContent());
ok(`成品计数来自接口（${r0}）`, r0 >= 0);
await page.fill('#nlInput', '这句话是故意的乱语测试xyz');
await page.keyboard.press('Enter'); await page.waitForTimeout(900);
const nlCount = parseInt(await page.locator('#nlCount').textContent());
ok(`NL 执行写日志且计数+1（${nlCount}）`, nlCount >= 2);  // 问+答两行
await page.locator('.mins details.fold summary', { hasText: '指令日志' }).click();
await page.waitForTimeout(200);
ok('点开折叠区能看到日志行', (await page.locator('#nlLog .nlrow').count()) >= 2);
await page.locator('.mins details.fold summary', { hasText: '指令日志' }).click();

// 4. ⋯ 工程菜单：另存（prompt）→ 自动切换 → 删除（confirm）→ 回原工程
let promptName = 'zz-临时工程';
page.on('dialog', async (d) => {
  if (d.type() === 'prompt') await d.accept(promptName);
  else await d.accept();
});
await page.click('#btnProjMenu'); await page.waitForTimeout(250);
const menuLbls = (await page.locator('#ctxmenu .ctxitem .lb').allTextContents()).join('|');
ok(`⋯ 菜单含另存/删除（${menuLbls}）`, menuLbls.includes('另存为新工程') && menuLbls.includes('删除工程'));
await page.locator('#ctxmenu .ctxitem', { hasText: '另存为新工程' }).click();
await page.waitForTimeout(900);
const cur1 = await page.evaluate(() => M.project);
ok(`另存并自动切到「${cur1}」`, cur1 === promptName);
// 删除须针对非当前工程：先经工程选择器切回工作台
await page.selectOption('#projSel', '工作台'); await page.waitForTimeout(900);
await page.click('#btnProjMenu'); await page.waitForTimeout(250);
await page.locator('#ctxmenu .ctxitem', { hasText: '删除工程' }).click(); await page.waitForTimeout(250);
await page.locator('#ctxsub .ctxitem', { hasText: promptName }).click(); await page.waitForTimeout(900);
const cur2 = await page.evaluate(() => M.project);
const projList = await page.evaluate(() => M.projects);
ok(`删除临时工程后回到「${cur2}」，列表=${projList.join('/')}`, cur2 !== promptName && !projList.includes(promptName));

console.log(R.join('\n'));
console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
