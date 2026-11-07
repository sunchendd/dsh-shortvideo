import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
const R = []; const ok = (n, c) => R.push(`${c ? '✅' : '❌'} ${n}`);

await page.goto('http://127.0.0.1:8099/app/media.html', { waitUntil: 'networkidle' });
await page.waitForTimeout(1300);
await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);

// 1. 常驻自夸胶囊已移除
const seamGone = await page.evaluate(() => !document.getElementById('seamNote'));
ok('常驻「段间已预载」胶囊已移除', seamGone);

// 2. 闪现组件：立即显示 → 1.6s 后自动收
await page.evaluate(() => flashSwapNote());
await page.waitForTimeout(200);
const shown = await page.locator('#swapNote').isVisible();
await page.waitForTimeout(1600);
const autoHidden = await page.evaluate(() => document.getElementById('swapNote').hidden);
ok(`无缝换段闪现（显=${shown} → 1.2s 自动收=${autoHidden}）`, shown && autoHidden);

// 3. 极窄屏走带条：音量控件加入后不溢出
await page.setViewportSize({ width: 989, height: 760 });
await page.waitForTimeout(400);
const ov = await page.evaluate(() => {
  const t = document.querySelector('.transport');
  return { ov: t.scrollWidth - t.clientWidth, h: Math.round(t.getBoundingClientRect().height) };
});
ok(`窄屏走带条不溢出（溢出 ${ov.ov}px，高 ${ov.h}px）`, ov.ov <= 2);
await page.screenshot({ path: '/tmp/sv_test/transport_narrow.png' });

console.log(R.join('\n'));
console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
