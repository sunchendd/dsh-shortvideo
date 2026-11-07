import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
const R = []; const ok = (n, c) => R.push(`${c ? '✅' : '❌'} ${n}`);
const API = 'http://127.0.0.1:8099';
let backup;
try {
  const init = await (await page.request.get(API + '/api/media/list')).json();
  backup = init.timeline || { clips: [], playhead: 0, sel: -1 };
  await page.request.post(API + '/api/media/project', { data: { clips: [], playhead: 0, sel: -1 } });

  await page.goto(API + '/app/media.html', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1300);
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);
  for (let k = 0; k < 2; k++) {
    const card = page.locator('#medialist .mcard').nth(0);
    await card.click({ button: 'right' }); await page.waitForTimeout(250);
    await page.locator('#ctxmenu .ctxitem', { hasText: '加到时间线末尾' }).click();
    await page.waitForTimeout(450);
  }
  const n0 = await page.evaluate(() => M.clips.length);
  ok(`准备 2 段`, n0 === 2);

  // 刷新（本地撤销栈清空）→ ⌘Z 走服务端历史
  await page.reload({ waitUntil: 'networkidle' }); await page.waitForTimeout(1600);
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);
  const snapBefore = await page.evaluate(() => JSON.stringify(M.clips));
  await page.keyboard.press('Meta+z'); await page.waitForTimeout(1000);
  const snapAfter = await page.evaluate(() => JSON.stringify(M.clips));
  const nAfter = await page.evaluate(() => M.clips.length);
  ok(`跨会话服务端撤销（${n0} 段 → ${nAfter} 段，恢复到不同的历史快照）`,
     snapBefore !== snapAfter && nAfter !== n0);

  console.log(R.join('\n'));
  console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
} finally {
  await page.request.post(API + '/api/media/project',
    { data: { clips: backup.clips || [], playhead: backup.playhead || 0, sel: backup.sel ?? -1 } });
}
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
