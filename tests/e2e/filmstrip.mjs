import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
const R = []; const ok = (n, c) => R.push(`${c ? '✅' : '❌'} ${n}`);
const API = 'http://127.0.0.1:8099';
try {
  const init = await (await page.request.get(API + '/api/media/list')).json();
  const backup = init.timeline || { clips: [], playhead: 0, sel: -1 };
  await page.request.post(API + '/api/media/project', { data: { clips: [], playhead: 0, sel: -1 } });

  await page.goto(API + '/app/media.html', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1300);
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);
  for (let k = 0; k < 2; k++) {
    const card = page.locator('#medialist .mcard').nth(0);
    await card.click({ button: 'right' }); await page.waitForTimeout(250);
    await page.locator('#ctxmenu .ctxitem', { hasText: '加到时间线末尾' }).click();
    await page.waitForTimeout(400);
  }
  // 缩小（zoom 12）→ 帧数少
  await page.evaluate(() => { M.zoom = 12; document.getElementById('zoom').value = 12; renderTimeline(); });
  await page.waitForTimeout(400);
  const low = await page.evaluate(() =>
    [...document.querySelectorAll('#track .clip .strip')].map(s => s.children.length));
  // 放大（zoom 120）→ 帧数显著增加，缩略图宽度升档
  await page.evaluate(() => { M.zoom = 120; document.getElementById('zoom').value = 120; renderTimeline(); });
  await page.waitForTimeout(600);
  const high = await page.evaluate(() =>
    [...document.querySelectorAll('#track .clip .strip')].map(s => ({
      n: s.children.length,
      w: [...s.children].map(i => (i.style.backgroundImage.match(/w=(\d+)/) || [])[1]).filter(Boolean),
    })));
  ok(`小缩放帧数 ${low.join('/')} ≤ 大缩放 ${high.map(h => h.n).join('/')}`,
     low.every(x => x <= 6) && high.every(h => h.n >= 8));
  ok(`缩略图宽度量化生效（${high.map(h => h.w.join('+')).join(' | ')}，≥120 即 2.2× 超采样）`,
     high.every(h => h.w.every(x => +x >= 120)));
  await page.screenshot({ path: '/tmp/sv_test/strip_zoom.png' });

  console.log(R.join('\n'));
  console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
} finally {
  const init = await (await page.request.get(API + '/api/media/list')).json();
  await page.request.post(API + '/api/media/project',
    { data: { clips: [], playhead: 0, sel: -1 } });
}
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
