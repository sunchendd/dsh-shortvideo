import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const init = await (await page.request.get('http://127.0.0.1:8099/api/media/list')).json();
const backup = init.timeline || { clips: [], playhead: 0, sel: -1 };
await page.request.post('http://127.0.0.1:8099/api/media/project', { data: { clips: [], playhead: 0, sel: -1 } });
await page.goto('http://127.0.0.1:8099/app/media.html', { waitUntil: 'networkidle' });
await page.waitForTimeout(1400);
await page.click('#vtab [data-tab="cut"]');
await page.waitForTimeout(600);
for (let k = 0; k < 2; k++) {
  const card = page.locator('#medialist .mcard').nth(k);
  await card.click({ button: 'right' });
  await page.waitForTimeout(250);
  await page.locator('#ctxmenu .ctxitem', { hasText: '加到时间线末尾' }).click();
  await page.waitForTimeout(400);
}
await page.keyboard.press('Shift+z');      // 先适配：让整条时间线进视口
await page.waitForTimeout(400);
const c1 = await page.locator('#track .clip').nth(0).boundingBox();
const zoom = parseFloat(await page.locator('#zoom').inputValue());
const boundary = c1.x + c1.width;          // 第一段右边缘 = 第二段左边缘
const hx = boundary - 5, hy = c1.y + c1.height / 2;
await page.mouse.move(hx, hy);
await page.mouse.down();
// 向右拉 30px（离开容差区），再往回收 6px（容差 = 8px）
for (let s = 1; s <= 15; s++) { await page.mouse.move(hx + s * 2, hy); await page.waitForTimeout(15); }
let sawLine = false;
for (let s = 1; s <= 12; s++) {
  await page.mouse.move(hx + 30 - s * 2, hy);
  await page.waitForTimeout(35);
  if (await page.locator('#snapline').isVisible()) sawLine = true;
}
const edgeAbs = await page.evaluate((z) => {
  const c = document.querySelectorAll('#track .clip')[0];
  return Math.round((parseFloat(c.style.left) + parseFloat(c.style.width)) / z * 1000) / 1000;
}, zoom);
await page.mouse.up();
await page.waitForTimeout(200);
const lineGone = !(await page.locator('#snapline').isVisible());
const atBoundary = Math.abs(edgeAbs - Math.round(c1.width / zoom * 100) / 100) < 0.02; // 第一段从轨道 0 开始：宽/zoom 即其时长
console.log(`${sawLine ? '✅' : '❌'} 拖近相邻段边缘时出现吸附参考线`);
console.log(`${atBoundary ? '✅' : '❌'} 边缘磁吸回原边界（期望 ${Math.round(boundary / zoom * 100) / 100}s，实际 ${edgeAbs}s）`);
console.log(`${lineGone ? '✅' : '❌'} 松手后参考线收起`);
await page.screenshot({ path: '/tmp/jianying_learn/snap.png' });
await page.request.post('http://127.0.0.1:8099/api/media/project',
  { data: { clips: backup.clips || [], playhead: backup.playhead || 0, sel: backup.sel ?? -1 } });
await browser.close();
process.exit(sawLine && lineGone && atBoundary ? 0 : 1);
