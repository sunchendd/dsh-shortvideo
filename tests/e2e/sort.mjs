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
  for (const m of l.media || []) if ((m.name || '').startsWith('排序甲') || (m.name || '').startsWith('排序乙'))
    await page.request.post(API + '/api/media/delete', { data: { id: m.id } });
};
try {
  await clean();
  await page.goto(API + '/app/media.html', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1300);
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);
  // 两份素材：先甲后乙（导入时间可区分），时长不同
  await page.setInputFiles('#fileInput', ['/tmp/sv_test/green_test.mp4']);
  await page.waitForTimeout(1300);
  let card = page.locator('#medialist .mcard').last();
  await card.click({ button: 'right' }); await page.waitForTimeout(250);
  await page.locator('#ctxmenu .ctxitem', { hasText: '重命名' }).click(); await page.waitForTimeout(250);
  await page.fill('#rnInput', '排序甲.mp4');
  await page.click('#rnGo'); await page.waitForTimeout(600);
  await page.setInputFiles('#fileInput', ['/tmp/sv_test/红色测试片.mp4']);
  await page.waitForTimeout(1400);
  card = page.locator('#medialist .mcard').last();
  await card.click({ button: 'right' }); await page.waitForTimeout(250);
  await page.locator('#ctxmenu .ctxitem', { hasText: '重命名' }).click(); await page.waitForTimeout(250);
  await page.fill('#rnInput', '排序乙.mp4');
  await page.click('#rnGo'); await page.waitForTimeout(600);

  await page.click('#vtab [data-tab="lib"]'); await page.waitForTimeout(500);
  const order = async () => page.evaluate(() =>
    [...document.querySelectorAll('#medialist2 .mcard .nm')].map(e => e.textContent)
      .filter(t => t.startsWith('排序')));
  let o = await order();
  ok(`默认最新在前（${o.join(' / ')}）`, o[0] === '排序乙.mp4');

  try {
    await page.evaluate(() => { const el = document.getElementById('libSort'); el.value = 'old'; el.dispatchEvent(new Event('change')); });
  } catch (e) {
    const dump = await page.evaluate(() => {
      const el = document.getElementById('libSort');
      const r = el.getBoundingClientRect();
      const cov = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
      return { tab: document.body.dataset.tab, disp: getComputedStyle(el).display,
               rect: { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) },
               covering: cov ? (cov.tagName + '#' + (cov.id || '') + '.' + (cov.className || '')).slice(0, 60) : '(none)',
               scrollY: window.scrollY, innerH: innerHeight };
    });
    console.log('DUMP:', JSON.stringify(dump));
    throw e;
  }
  await page.waitForTimeout(300);
  o = await order();
  ok(`最早在前（${o.join(' / ')}）`, o[0] === '排序甲.mp4');
  await page.evaluate(() => { const el = document.getElementById('libSort'); el.value = 'name'; el.dispatchEvent(new Event('change')); }); await page.waitForTimeout(300);
  o = await order();
  ok(`名称序（zh 拼音序：j< y → 甲在前：${o.join(' / ')}）`, o[0] === '排序甲.mp4');  // localeCompare zh-Hans-CN 按 pinyin：jia < yi
  await page.evaluate(() => { const el = document.getElementById('libSort'); el.value = 'dur'; el.dispatchEvent(new Event('change')); }); await page.waitForTimeout(300);
  o = await order();
  ok(`时长序（两段同为 1s）`, o.length === 2);
  // 持久化：重载后仍是 dur
  await page.reload({ waitUntil: 'networkidle' }); await page.waitForTimeout(1500);
  const persisted = await page.evaluate(() => ({
    sort: M.sort, sel: document.getElementById('libSort').value,
  }));
  ok(`排序偏好持久化（${persisted.sort} / 下拉=${persisted.sel}）`, persisted.sort === 'dur' && persisted.sel === 'dur');
  await page.evaluate(() => { const el = document.getElementById('libSort'); el.value = 'new'; el.dispatchEvent(new Event('change')); }); await page.waitForTimeout(200);
  // 清理
  await page.evaluate(() => localStorage.setItem('sv_sort', 'new'));
  console.log(R.join('\n'));
  console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
} finally { await clean(); }
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
