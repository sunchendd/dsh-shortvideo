import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
const R = []; const ok = (n, c) => R.push(`${c ? '✅' : '❌'} ${n}`);
const API = 'http://127.0.0.1:8099';
let thumbReqs = 0;

// 只读验证：不增删任何素材，仅观察真实素材库的懒加载行为
await page.goto(API + '/app/media.html', { waitUntil: 'networkidle' });
await page.waitForTimeout(1200);
const total = await page.evaluate(() => M.media.length);

await page.on('response', (r) => { if (r.url().includes('/api/media/thumb') && r.status() === 200) thumbReqs++; });
await page.click('#vtab [data-tab="lib"]');
await page.waitForTimeout(1200);
const reqsInitial = thumbReqs;
const inViewLoaded = await page.evaluate(() =>
  [...document.querySelectorAll('#medialist2 .th')]
    .filter(el => el.getBoundingClientRect().top < innerHeight + 120 && el.style.backgroundImage).length);
const scaleOk = total < 20
  ? (reqsInitial <= total && inViewLoaded > 0)      // 小库全可见：只验证正确性
  : (reqsInitial < total - 4 && inViewLoaded > 0);  // 大库：首屏请求 < 总量
ok(`首屏：可视已加载 ${inViewLoaded}，请求 ${reqsInitial}/${total}（规模门控）`, scaleOk);

// 慢速滚到底：请求应持续增长
for (let y = 0; y <= 20000; y += 600) {
  await page.evaluate((yy) => { const el = document.querySelector('#medialist2'); el.scrollTop = yy; }, y);
  await page.waitForTimeout(150);
}
await page.waitForTimeout(1500);
const reqsAfter = thumbReqs;
const allLoaded = await page.evaluate(() =>
  [...document.querySelectorAll('#medialist2 .th')].every(el => el.style.backgroundImage));
const growthOk = total >= 20 ? reqsAfter > reqsInitial : allLoaded;
ok(`滚动后懒加载跟进（请求 ${reqsInitial}→${reqsAfter}，全部已加载=${allLoaded}）`,
   growthOk && allLoaded);

console.log(R.join('\n'));
console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
