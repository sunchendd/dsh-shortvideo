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
  for (const m of l.media || []) if ((m.name || '').startsWith('finder拖入'))
    await page.request.post(API + '/api/media/delete', { data: { id: m.id } });
};
try {
  await clean();
  await page.goto(API + '/app/media.html', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1300);
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);

  // 用现有素材的真实字节构造 File,模拟 Finder 拖放
  const fid = await page.evaluate(() => M.media[0].id);
  const before = await page.evaluate(() => M.media.length);
  await page.evaluate(async (mid) => {
    const buf = await (await fetch(`/api/media/file?id=${encodeURIComponent(mid)}`)).arrayBuffer();
    const file = new File([buf], 'finder拖入.mp4', { type: 'video/mp4' });
    const dt = new DataTransfer();
    dt.items.add(file);
    const drop = document.getElementById('drop');
    drop.dispatchEvent(new DragEvent('dragenter', { bubbles: true, dataTransfer: dt }));
    drop.dispatchEvent(new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer: dt }));
    drop.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt }));
  }, fid);
  // 等上传队列完成 + 池刷新
  await page.waitForFunction(() => {
    const p = document.getElementById('upPanel');
    return p.hidden || /上传(完成|结束)/.test(p.querySelector('.uphead')?.textContent || '');
  }, null, { timeout: 60000 });
  await page.waitForTimeout(800);
  const after = await page.evaluate((n0) => ({
    n: M.media.length,
    hit: M.media.some(m => m.name === 'finder拖入.mp4'),
    dropHas: document.getElementById('drop').classList.contains('over') === false,
  }), before);
  ok(`Finder 拖放入池（${before} → ${after.n}，含「finder拖入.mp4」=${after.hit}）`,
     after.n === before + 1 && after.hit);
  console.log(R.join('\n'));
  console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
} finally { await clean(); }
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
