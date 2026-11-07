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
  for (const m of l.media || [])
    if ((m.name || '').startsWith('多选测试'))
      await page.request.post(API + '/api/media/delete', { data: { id: m.id } });
  const l2 = await (await page.request.get(API + '/api/media/list')).json();
  for (const f of (l2.folders || [])) if (f === '多选夹') await page.request.post(API + '/api/media/folder/delete', { data: { path: f } });
};
try {
  await clean();
  await page.goto(API + '/app/media.html', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1300);
  await page.click('#vtab [data-tab="lib"]'); await page.waitForTimeout(400);
  // 造 3 个测试素材
  for (const f of ['green_test.mp4', 'green_test.mp4', 'green_test.mp4']) {
    await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(300);
    await page.setInputFiles('#fileInput', [`/tmp/sv_test/${f}`]);
    await page.waitForTimeout(1400);
    const card = page.locator('#medialist .mcard', { hasText: 'green_test' }).last();
    await card.click({ button: 'right' }); await page.waitForTimeout(250);
    await page.locator('#ctxmenu .ctxitem', { hasText: '重命名' }).click(); await page.waitForTimeout(250);
    await page.fill('#rnInput', '多选测试.mp4');
    await page.click('#rnGo'); await page.waitForTimeout(600);
  }
  const trio = await page.evaluate(() => M.media.filter(m => m.name.startsWith('多选测试')).map(m => m.name));
  ok(`准备 3 份（${trio.join(' / ')}）`, trio.length === 3);

  await page.click('#vtab [data-tab="lib"]'); await page.waitForTimeout(400);

  // 1. 单击勾选两张 → 操作条 + 勾选角标
  const cards = page.locator('#medialist2 .mcard', { hasText: '多选测试' });
  await cards.nth(0).click(); await cards.nth(1).click(); await page.waitForTimeout(300);
  const sel1 = await page.evaluate(() => ({ n: M.msel.size, bar: !document.getElementById('selbar').hidden,
    mark: document.querySelectorAll('#medialist2 .mcard.selx').length }));
  ok(`单击勾选两张（${sel1.n} 选，操作条显=${sel1.bar}，角标 ${sel1.mark}）`, sel1.n === 2 && sel1.bar && sel1.mark === 2);
  // 再点一下取消勾选
  await cards.nth(0).click(); await page.waitForTimeout(250);
  ok('再点取消勾选', (await page.evaluate(() => M.msel.size)) === 1);
  await cards.nth(0).click(); await page.waitForTimeout(250);

  // 2. Esc 清空多选
  await page.keyboard.press('Escape'); await page.waitForTimeout(250);
  ok('Esc 清空多选', (await page.evaluate(() => M.msel.size)) === 0);
  await cards.nth(0).click(); await cards.nth(1).click(); await cards.nth(2).click();
  await page.waitForTimeout(250);

  // 3. 批量移动到 新建文件夹并移入…
  await page.click('#selbar [data-a="move"]'); await page.waitForTimeout(250);
  await page.locator('#ctxsub .ctxitem', { hasText: '新建文件夹并移入' }).click(); await page.waitForTimeout(250);
  await page.fill('#fdInput', '多选夹');
  await page.click('#fdGo'); await page.waitForTimeout(800);
  const moved = await page.evaluate(() => ({
    folderOk: M.folders.includes('多选夹'),
    inFolder: M.media.filter(m => m.name.startsWith('多选测试') && m.folder === '多选夹').length,
    sel: M.msel.size,
  }));
  ok(`批量移动（夹存在=${moved.folderOk}，夹内 ${moved.inFolder}/3，选择已清=${moved.sel === 0}）`,
     moved.folderOk && moved.inFolder === 3 && moved.sel === 0);

  // 4. 批量删除（确认框自动接受）
  await page.locator('#ftree .fnode', { hasText: '多选夹' }).click(); await page.waitForTimeout(300);
  const dcards = page.locator('#medialist2 .mcard', { hasText: '多选测试' });
  await dcards.nth(0).click(); await dcards.nth(1).click(); await dcards.nth(2).click();
  await page.waitForTimeout(250);
  await page.click('#selbar [data-a="del"]'); await page.waitForTimeout(1400);
  const left = await page.evaluate(() => M.media.filter(m => m.name.startsWith('多选测试')).length);
  ok(`批量删除（剩 ${left}）`, left === 0);

  console.log(R.join('\n'));
  console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
} finally { await clean(); }
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
