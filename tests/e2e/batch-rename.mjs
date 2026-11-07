import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
page.on('dialog', (d) => d.accept());
const R = []; const ok = (n, c) => R.push(`${c ? '✅' : '❌'} ${n}`);
const API = 'http://127.0.0.1:8099';
const clean = async () => {
  const l = await (await page.request.get(API + '/api/media/list')).json();
  for (const m of l.media || []) if ((m.name || '').startsWith('科普_'))
    await page.request.post(API + '/api/media/delete', { data: { id: m.id } });
};
try {
  await clean();
  await page.goto(API + '/app/media.html', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1300);
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);
  for (let i = 0; i < 3; i++) {
    await page.setInputFiles('#fileInput', ['/tmp/sv_test/green_test.mp4']);
    await page.waitForTimeout(1400);
    const card = page.locator('#medialist .mcard', { hasText: 'green_test' }).last();
    await card.click({ button: 'right' }); await page.waitForTimeout(250);
    await page.locator('#ctxmenu .ctxitem', { hasText: '重命名' }).click(); await page.waitForTimeout(250);
    await page.fill('#rnInput', `素材源 ${i + 1}.mp4`);
    await page.click('#rnGo'); await page.waitForTimeout(600);
  }
  await page.click('#vtab [data-tab="lib"]'); await page.waitForTimeout(400);
  const cards = page.locator('#medialist2 .mcard', { hasText: '素材源' });
  for (let i = 0; i < 3; i++) { await cards.nth(i).click(); await page.waitForTimeout(250); }
  await page.click('#selbar [data-a="rename"]'); await page.waitForTimeout(400);
  const pre = await page.locator('#brPreview').textContent();
  ok(`预览行显示映射（${pre.split('「').length - 1} 条）`, (pre.match(/→/g) || []).length === 3);
  await page.fill('#brPrefix', '科普_测试');
  await page.waitForTimeout(200);
  await page.screenshot({ path: '/tmp/sv_test/batch_rename.png' });
  await page.click('#brGo'); await page.waitForTimeout(1600);
  const names = await page.evaluate(() => M.media.map(m => m.name).filter(n => n.startsWith('科普_测试')));
  ok(`重命名结果（${names.join(' / ')}）`,
     names.includes('科普_测试-01.mp4') && names.includes('科普_测试-02.mp4') && names.includes('科普_测试-03.mp4'));
  // 选择保留（id 未变）→ 清理
  await page.keyboard.press('Escape'); await page.waitForTimeout(200);
  console.log(R.join('\n'));
  console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
} finally { await clean(); }
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
