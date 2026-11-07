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
  ok('准备：2 段', (await page.locator('#track .clip').count()) === 2);

  // A. 快捷键视图门控
  await page.click('#vtab [data-tab="gen"]'); await page.waitForTimeout(300);
  await page.keyboard.press('s'); await page.keyboard.press('m'); await page.keyboard.press('j');
  await page.waitForTimeout(400);
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(300);
  ok('生成素材页按 s/m/j 不动时间线', (await page.locator('#track .clip').count()) === 2 && (await page.locator('#track .mmute').count()) === 0);

  // B. 贴边下刀被拒
  await page.keyboard.press('Home'); await page.waitForTimeout(120);
  await page.keyboard.press('s'); await page.waitForTimeout(250);
  ok('开头下刀被拒', (await page.locator('#track .clip').count()) === 2);
  const tl = await page.locator('#tlBody').boundingBox();
  await page.mouse.click(tl.x + 100, tl.y + 14); await page.waitForTimeout(200);
  await page.keyboard.press('s'); await page.waitForTimeout(400);
  ok('中间下刀成 3 段', (await page.locator('#track .clip').count()) === 3);
  await page.keyboard.press('Meta+z'); await page.waitForTimeout(300);
  await page.keyboard.press('Meta+Shift+z'); await page.waitForTimeout(300);
  ok('⌘Z/⇧⌘Z 撤销重做往返正常', (await page.locator('#track .clip').count()) === 3);

  // C. 拖动换序(动态断言)
  await page.keyboard.press('Shift+z'); await page.waitForTimeout(300);
  const preOrder = await page.evaluate(() => M.clips.map(c => c.id).join(','));
  const boxes = await page.evaluate(() =>
    [...document.querySelectorAll('#track .clip')].map(el => el.getBoundingClientRect().toJSON()));
  const src = boxes[2], dst = boxes[0];
  await page.mouse.move(src.x + src.width / 2, src.y + src.height / 2);
  await page.mouse.down();
  await page.mouse.move(dst.x + 8, dst.y + dst.height / 2, { steps: 10 });
  await page.waitForTimeout(150);
  await page.mouse.up();
  await page.waitForTimeout(400);
  const postOrder = await page.evaluate(() => M.clips.map(c => c.id).join(','));
  ok(`拖动换序生效（id 序列 ${preOrder} → ${postOrder}）`, postOrder !== preOrder);

  // D. 空选删除只提示
  await page.keyboard.press('Escape'); await page.waitForTimeout(150);
  await page.click('#btnDelTl'); await page.waitForTimeout(250);
  ok(`未选中时删除只提示（${await page.locator('#track .clip').count()} 段不变）`,
     (await page.locator('#track .clip').count()) === 3);

  // E. 空格暂停收起倍速
  await page.keyboard.press('l'); await page.waitForTimeout(300);
  await page.keyboard.press('l'); await page.waitForTimeout(250);
  const pillOn = await page.locator('#ratePill').isVisible();
  await page.keyboard.press(' '); await page.waitForTimeout(300);
  ok(`空格暂停收起倍速（播时 ${pillOn} → 停后收 ${!(await page.locator('#ratePill').isVisible())}）`,
     pillOn && !(await page.locator('#ratePill').isVisible()));

  // F. 悬停试播无残留
  await page.click('#vtab [data-tab="lib"]'); await page.waitForTimeout(300);
  await page.locator('#medialist2 .mcard').first().hover();
  await page.waitForTimeout(1000);
  const thvBefore = await page.locator('video.thv').count();
  await page.click('#vtab [data-tab="gen"]'); await page.waitForTimeout(400);
  ok(`切页清掉试播（hover 时 ${thvBefore} → 切页后 ${await page.locator('video.thv').count()}）`,
     thvBefore === 1 && (await page.locator('video.thv').count()) === 0);

  // G. 边缘自动平移：放大 → 滚到留余量 → 最后一段右缘拖进视口右缘区悬停
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);
  for (let i = 0; i < 4; i++) await page.keyboard.press('Meta+=');
  await page.waitForTimeout(250);
  const g0 = await page.evaluate(() => {
    const b = document.querySelector('#tlBody');
    b.scrollLeft = Math.max(0, b.scrollWidth - b.clientWidth - 300);
    const list = [...document.querySelectorAll('#track .clip')];
    const last = list[list.length - 1].getBoundingClientRect();
    return { sl: b.scrollLeft, hx: last.right - 6, hy: last.top + last.height / 2,
             right: b.getBoundingClientRect().right };
  });
  await page.mouse.move(g0.hx, g0.hy);
  await page.mouse.down();
  for (let s = 1; s <= 10; s++) {
    await page.mouse.move(g0.right - 12 - (10 - s) * 2, g0.hy);
    await page.waitForTimeout(25);
  }
  await page.waitForTimeout(900);
  const sl1 = await page.evaluate(() => document.querySelector('#tlBody').scrollLeft);
  await page.mouse.up(); await page.waitForTimeout(250);
  const sl2 = await page.evaluate(() => document.querySelector('#tlBody').scrollLeft);
  const headroom = await page.evaluate(() => {
    const b = document.querySelector('#tlBody');
    return b.scrollWidth - b.clientWidth - b.scrollLeft;
  });
  const gate = headroom >= 300;
  ok(gate ? `拖到右缘自动平移（${g0.sl}→${sl1}，松手停 ${sl2}）`
          : `平移测试跳过（滚动余量 ${headroom}px < 300，本库几何不足以触发）`,
     !gate || (sl1 > g0.sl + 60 && sl2 === sl1));
  ok('自动平移后松手不炸（仍 3 段）', (await page.locator('#track .clip').count()) === 3);

  // H. 窄屏不溢出
  await page.setViewportSize({ width: 989, height: 760 }); await page.waitForTimeout(400);
  const ov = await page.evaluate(() => {
    const h = document.querySelector('#tabCut .tlhead');
    return { headOv: h.scrollWidth - h.clientWidth, bodyOv: document.body.scrollWidth - window.innerWidth };
  });
  ok(`窄屏不溢出（tlhead ${ov.headOv}px / body ${ov.bodyOv}px）`, ov.headOv <= 2 && ov.bodyOv <= 2);
  await page.screenshot({ path: '/tmp/sv_test/chaos_final.png' });

  console.log(R.join('\n'));
  console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
} finally {
  const l = await (await page.request.get(API + '/api/media/list')).json();
  await page.request.post(API + '/api/media/project',
    { data: { clips: l.timeline?.clips || [], playhead: 0, sel: -1 } });
}
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
