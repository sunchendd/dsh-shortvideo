import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
const R = []; const ok = (n, c) => R.push(`${c ? '✅' : '❌'} ${n}`);
const API = 'http://127.0.0.1:8099';
const clean = async () => {
  const l = await (await page.request.get(API + '/api/media/list')).json();
  for (const m of l.media || []) if ((m.name || '').startsWith('夹内_'))
    await page.request.post(API + '/api/media/delete', { data: { id: m.id } });
};
try {
  await clean();
  await page.goto(API + '/app/media.html', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1300);
  await page.click('#vtab [data-tab="lib"]'); await page.waitForTimeout(400);
  await page.setInputFiles('#dirInput', '/tmp/sv_test/夹内夹');
  await page.waitForFunction(() => {
    const p = document.getElementById('upPanel');
    return p.hidden || /上传(完成|结束)/.test(p.querySelector('.uphead')?.textContent || '');
  }, null, { timeout: 60000 });
  const st = await page.evaluate(() => ({
    n: M.media.filter(m => m.name.startsWith('夹内_')).length,
    names: M.media.filter(m => m.name.startsWith('夹内_')).map(m => m.name),
  }));
  ok(`夹内文件入库（${st.names.join(' / ')}）`, st.n === 2);
  console.log(R.join('\n'));
  console.log(errors.length ? '⚠️ ' + errors.join(';') : '✅ 无 JS 错误');
} finally { await clean(); }
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
