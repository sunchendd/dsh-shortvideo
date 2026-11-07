import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
const R = []; const ok = (n, c) => R.push(`${c ? '✅' : '❌'} ${n}`);
const API = 'http://127.0.0.1:8099';

// 派发完整 HTML5 拖拽序列：dragstart(源) → dragover(落点) → drop(落点) → dragend(源)
const dnd = async (cardSel, dropX, dropY) => {
  await page.evaluate(([cs, x, y]) => {
    const card = document.querySelector(cs);
    const dt = new DataTransfer();
    dt.setData("text/plain", card.dataset.id);
    card.dispatchEvent(new DragEvent("dragstart", { bubbles: true, cancelable: true, dataTransfer: dt }));
    const body = document.getElementById("tlBody");
    body.dispatchEvent(new DragEvent("dragover", { bubbles: true, cancelable: true, dataTransfer: dt, clientX: x, clientY: y }));
    body.dispatchEvent(new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: dt, clientX: x, clientY: y }));
    card.dispatchEvent(new DragEvent("dragend", { bubbles: true, dataTransfer: dt }));
  }, [cardSel, dropX, dropY]);
  await page.waitForTimeout(400);
};

try {
  const init = await (await page.request.get(API + '/api/media/list')).json();
  const backup = init.timeline || { clips: [], playhead: 0, sel: -1 };
  await page.request.post(API + '/api/media/project', { data: { clips: [], playhead: 0, sel: -1 } });

  await page.goto(API + '/app/media.html', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1300);
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);
  await page.setInputFiles('#fileInput', ['/tmp/sv_test/green_test.mp4']);
  await page.waitForTimeout(1300);
  await page.setInputFiles('#fileInput', ['/tmp/sv_test/红色测试片.mp4']);
  await page.waitForTimeout(1400);
  const pool = await page.evaluate(() => M.media.map(m => ({ id: m.id, name: m.name })));
  const g = pool.find(m => m.name.startsWith('green_test'));
  const r = pool.find(m => m.name.startsWith('红色测试片'));
  const cardSel = (id) => `#medialist .mcard[data-id="${id}"]`;

  // A. 拖入空时间线 → 追加（落点在轨道区中部）
  const tb = await page.locator('#tlBody').boundingBox();
  await dnd(cardSel(g.id), tb.x + 200, tb.y + 40);
  let seq = await page.evaluate(() => M.clips.map(c => c.media));
  ok(`拖入空时间线追加（${seq.length} 段）`, seq.length === 1 && seq[0] === g.id);

  // B. 拖另一份到第 1 段前 1/4 处 → 插到最前（落点过中点前）
  await dnd(cardSel(r.id), tb.x + 8, tb.y + 40);   // 落点在第1段中点之前 → 插到最前
  seq = await page.evaluate(() => M.clips.map(c => c.media));
  ok(`落点插入最前（${seq.map(s => s === g.id ? '绿' : '红').join('')}）`,
     seq.length === 2 && seq[0] === r.id);

  // C. ⌘Z 撤回，拖到末尾 → 追加
  await page.keyboard.press('Meta+z'); await page.waitForTimeout(500);
  await dnd(cardSel(r.id), tb.x + tb.width - 30, tb.y + 40);
  seq = await page.evaluate(() => M.clips.map(c => c.media));
  ok(`拖到尾部追加（${seq.length} 段）`, seq.length === 2);

  console.log(R.join('\n'));
  console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
} finally {
  const l = await (await page.request.get(API + '/api/media/list')).json();
  await page.request.post(API + '/api/media/project',
    { data: { clips: l.timeline?.clips || [], playhead: 0, sel: -1 } });
}
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
