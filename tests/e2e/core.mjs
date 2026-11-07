import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
page.on('console', (m) => { if (m.type() === 'error') errors.push('console: ' + m.text()); });

// ---------- 测试隔离：备份当前工程时间线，清空；结束恢复 ----------
const init = await (await page.request.get('http://127.0.0.1:8099/api/media/list')).json();
const backup = init.timeline || { clips: [], playhead: 0, sel: -1 };
await page.request.post('http://127.0.0.1:8099/api/media/project',
  { data: { clips: [], playhead: 0, sel: -1 } });

const R = [];
const ok = (name, cond) => { R.push(`${cond ? '✅' : '❌'} ${name}`); };

await page.goto('http://127.0.0.1:8099/app/media.html', { waitUntil: 'networkidle' });
await page.waitForTimeout(1500);

const resp = await page.request.get('http://127.0.0.1:8099/app/media/', { maxRedirects: 0, failOnStatusCode: false });
ok('`/app/media/` 302 → media.html', resp.status() === 302 && resp.headers().location === '/app/media.html');

await page.click('#vtab [data-tab="cut"]');
await page.waitForTimeout(600);
ok('时间线工具栏出现', await page.isVisible('#btnSplit') && await page.isVisible('#btnSnap') && await page.isVisible('#btnFit') && await page.isVisible('#btnKeys'));
ok('吸附默认开', await page.getAttribute('#btnSnap', 'aria-pressed') === 'true');

for (let k = 0; k < 2; k++) {
  const card = page.locator('#medialist .mcard').nth(k);
  await card.click({ button: 'right' });
  await page.waitForTimeout(300);
  await page.locator('#ctxmenu .ctxitem', { hasText: '加到时间线末尾' }).click();
  await page.waitForTimeout(500);
}
ok('两个素材已入时间线', await page.locator('#track .clip').count() === 2);

// 点刻度把播放头挪到第一段中间（第一段 81.8s，x=60 → t≈1.6s），按 S 分割
const tl = await page.locator('#tlBody').boundingBox();
await page.mouse.click(tl.x + 60, tl.y + 14);
await page.waitForTimeout(300);
await page.keyboard.press('s');
await page.waitForTimeout(500);
ok('S 分割成 3 段', await page.locator('#track .clip').count() === 3);

// M 静音
await page.locator('#track .clip').first().click();
await page.waitForTimeout(300);
const hadMute = await page.locator('#track .clip').first().locator('.mmute').count();
await page.keyboard.press('m');
await page.waitForTimeout(400);
const hasMute = await page.locator('#track .clip').first().locator('.mmute').count();
ok(`M 键切换静音 (${hadMute}→${hasMute})`, hasMute === 1 && hadMute === 0);
await page.keyboard.press('m');
await page.waitForTimeout(300);

// 工具栏分割按钮：播放头挪到 ~6s（在第 2 段里），选中另一段也能下刀
await page.mouse.click(tl.x + 220, tl.y + 14);
await page.waitForTimeout(300);
await page.locator('#track .clip').last().click();
await page.waitForTimeout(200);
await page.click('#btnSplit');
await page.waitForTimeout(400);
ok('工具栏分割按钮生效（共 4 段）', (await page.locator('#track .clip').count()) === 4);

// 段右键菜单
await page.locator('#track .clip').first().click({ button: 'right' });
await page.waitForTimeout(300);
const menuItems = await page.locator('#ctxmenu .ctxitem .lb').allTextContents();
ok('段右键菜单齐全', ['在播放头处分割', '复制一段'].every(t => menuItems.some(m => m.includes(t))));
await page.keyboard.press('Escape');
await page.waitForTimeout(200);

// 快捷键面板
await page.keyboard.press('?');
await page.waitForTimeout(300);
ok('? 呼出快捷键面板', await page.isVisible('#keysScrim .keysgrid'));
await page.screenshot({ path: '/tmp/jianying_learn/keys.png' });
await page.keyboard.press('Escape');
await page.waitForTimeout(200);
ok('Esc 关闭快捷键面板', !(await page.locator('#keysScrim').evaluate(el => el.classList.contains('on'))));

// JKL
await page.keyboard.press('l');
await page.waitForTimeout(400);
await page.keyboard.press('l');
await page.waitForTimeout(300);
ok('连按 L 变速 2×', await page.locator('#ratePill').isVisible() && (await page.locator('#ratePill').textContent()).includes('2'));
await page.keyboard.press('k');
await page.waitForTimeout(300);
ok('K 停止并隐藏倍速', !(await page.locator('#ratePill').isVisible()));

// ↑↓ 跳段边界
await page.keyboard.press('Home');
await page.waitForTimeout(200);
await page.keyboard.press('ArrowDown');
await page.waitForTimeout(200);
const t2 = await page.locator('#tcNow').textContent();
await page.keyboard.press('ArrowUp');
await page.waitForTimeout(200);
const t3 = await page.locator('#tcNow').textContent();
ok(`↓ 跳下一段边界（到 ${t2}）↑ 跳回（到 ${t3}）`, t2 !== '00:00.0' && t3 === '00:00.0');

// ⌘± 缩放 / ⇧Z 适配
const z0 = parseFloat(await page.locator('#zoom').inputValue());
await page.keyboard.press('Meta+=');
await page.waitForTimeout(200);
const z1 = parseFloat(await page.locator('#zoom').inputValue());
await page.keyboard.press('Shift+z');
await page.waitForTimeout(300);
const z2 = parseFloat(await page.locator('#zoom').inputValue());
ok(`⌘+ 放大 (${z0}→${z1})，⇧Z 适配 (${z1}→${z2})`, z1 > z0 && z2 !== z1 && z2 > 0);

// 吸附开关 + 持久化
await page.click('#btnSnap');
await page.waitForTimeout(200);
const off = await page.getAttribute('#btnSnap', 'aria-pressed') === 'false';
const stored = await page.evaluate(() => localStorage.getItem('sv_snap'));
await page.click('#btnSnap');
await page.waitForTimeout(200);
ok('吸附开关可切且写 localStorage', off && stored === '0');

// 素材库搜索
await page.click('#vtab [data-tab="lib"]');
await page.waitForTimeout(400);
const allN = await page.locator('#medialist2 .mcard').count();
const searchName = await page.evaluate(() => (M.media[0]?.name || "").slice(0, 6));
await page.fill('#libSearch', searchName || 'zzz');
await page.waitForTimeout(400);
const filtN = await page.locator('#medialist2 .mcard').count();
ok(`素材库搜索过滤 (${allN}→${filtN})`, allN >= filtN && filtN >= 1 && filtN < allN);
await page.fill('#libSearch', '');

// 悬停试播
const card0 = page.locator('#medialist2 .mcard').first();
await card0.hover();
await page.waitForTimeout(1100);
const thv = await page.locator('#medialist2 .mcard').first().locator('video.thv').count();
ok('悬停 0.5s 出现试播视频', thv === 1);
await page.mouse.move(10, 500);
await page.waitForTimeout(400);
ok('挪开后试播移除', (await page.locator('video.thv').count()) === 0);

// 回剪辑页收尾截图
await page.click('#vtab [data-tab="cut"]');
await page.waitForTimeout(600);
await page.screenshot({ path: '/tmp/jianying_learn/wb_cut_after.png' });

// ---------- 恢复现场 ----------
await page.request.post('http://127.0.0.1:8099/api/media/project',
  { data: { clips: backup.clips || [], playhead: backup.playhead || 0, sel: backup.sel ?? -1 } });

console.log(R.join('\n'));
console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
