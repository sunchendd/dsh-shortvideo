import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
page.on('dialog', (d) => d.accept());
const R = []; const ok = (n, c) => R.push(`${c ? '✅' : '❌'} ${n}`);
const API = 'http://127.0.0.1:8099';
const names = () => page.evaluate(() => M.media.map(m => m.name));
// 按名字对池内卡片派发右键（绕开列表滚动/重渲染的可见性抖动）
const ctxCard = async (name, item) => {
  await page.evaluate(([nm, it]) => {
    const el = [...document.querySelectorAll('#medialist .mcard')]
      .find(c => c.querySelector('.nm')?.textContent === nm);
    if (!el) throw new Error('找不到素材卡：' + nm);
    el.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 300, clientY: 300 }));
    window.__ctxItem = it;
  }, [name, item]);
  await page.waitForTimeout(250);
  await page.locator('#ctxmenu .ctxitem', { hasText: item }).click();
  await page.waitForTimeout(item === '重命名' ? 250 : 500);
};

try {
  const list0 = await (await page.request.get(API + '/api/media/list')).json();
  for (const m of list0.media || [])
    if ((m.name || '').startsWith('去重素材'))
      await page.request.post(API + '/api/media/delete', { data: { id: m.id } });

  await page.goto(API + '/app/media.html', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1300);
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);

  // 造 3 份同内容素材（上传 → 统一改名，撞名自动序号）
  for (let i = 0; i < 3; i++) {
    await page.setInputFiles('#fileInput', ['/tmp/sv_test/green_test.mp4']);
    await page.waitForTimeout(1400);
    const cur = (await names()).find(n => n.startsWith('green_test'));
    await ctxCard(cur, '重命名');
    await page.fill('#rnInput', '去重素材.mp4');
    await page.click('#rnGo'); await page.waitForTimeout(700);
  }
  const trio = (await names()).filter(n => n.startsWith('去重素材'));
  ok(`准备：3 份同内容素材（${trio.join(' / ')}）`, trio.length === 3);

  // 拉两份进时间线 → 清理应连带删段
  for (let k = 0; k < 2; k++) {
    await ctxCard(trio[k], '加到时间线末尾');
  }
  await page.waitForTimeout(400);
  // 自足断言基线：自己的 2 段 + 用户原有段落
  const clipsBefore = await page.locator('#track .clip').count();
  const myClipsBefore = await page.evaluate((pfx) =>
    M.clips.filter(c => (M.media.find(m => m.id === c.media)?.name || '').startsWith(pfx)).length,
    '去重素材');
  ok(`时间线基线：总 ${clipsBefore} 段，其中去重素材段 ${myClipsBefore}`, myClipsBefore === 2);

  await page.click('#vtab [data-tab="lib"]'); await page.waitForTimeout(400);
  await page.click('#btnDupes'); await page.waitForTimeout(600);
  const modal = await page.evaluate(() => {
    const s = document.getElementById('dupesScrim');
    return { on: s.classList.contains('on'),
             groups: s.querySelectorAll('.dupgroup').length,
             items: s.querySelectorAll('.dupitem').length,
             keeps: s.querySelectorAll('.dupitem.keep').length,
             checked: s.querySelectorAll('.dupitem input:checked').length };
  });
  // 真实素材库里本来就有重复（Kimi×2、电梯×2）——弹层连它们也找出来才是对的。
  // 测试只允许动自己的数据：取消勾选所有非「去重素材」项
  const realGroups = modal.groups;   // 真实库的重复组（≥1，随用户数据浮动）
  const userSnap = await page.evaluate((pfx) =>
    JSON.stringify(M.media.filter(m => !m.name.startsWith(pfx)).map(m => m.id).sort()), '去重素材');
  await page.evaluate(() => {
    document.querySelectorAll('#dupesScrim .dupitem').forEach(it => {
      const nm = it.querySelector('.dupname')?.textContent || '';
      if (!nm.startsWith('去重素材')) {
        const c = it.querySelector('input');
        c.checked = false; c.disabled = true;
      }
    });
  });
  const scoped = await page.evaluate(() =>
    [...document.querySelectorAll('#dupesScrim .dupitem input:checked')].length);
  ok(`弹层找到 ${realGroups} 组重复（含用户真实重复），测试只勾自己的 ${scoped} 项`,
     modal.on && modal.items >= 3 && scoped === 2);
  await page.screenshot({ path: '/tmp/sv_test/dupes_modal.png' });

  const dianTiBefore = await names().then(ns => ns.filter(n => n.includes('电梯')).length);
  await page.click('#dupGo'); await page.waitForTimeout(1200);
  const left = (await names()).filter(n => n.startsWith('去重素材'));
  const dianTiAfter = await names().then(ns => ns.filter(n => n.includes('电梯')).length);
  const clipsAfter = await page.locator('#track .clip').count();
  const userMediaBefore = await page.evaluate((pfx) =>
    JSON.stringify(M.media.filter(m => !m.name.startsWith(pfx)).map(m => m.id).sort()), '去重素材');
  // ^ 在清理前取（old2 前面插了取值），见下方 realUserBefore
  const userSnapAfter = await page.evaluate((pfx) =>
    JSON.stringify(M.media.filter(m => !m.name.startsWith(pfx)).map(m => m.id).sort()), '去重素材');
  const myClipsAfter = await page.evaluate((pfx) =>
    M.clips.filter(c => (M.media.find(m => m.id === c.media)?.name || '').startsWith(pfx)).length,
    '去重素材');
  // 保留份=组里最早的去重素材.mp4；追加的两段中，一段引用被删素材（跟着删），
  // 一段引用保留份（按删除语义存活）——与单个素材删除行为一致
  ok(`清理完成（去重素材剩 ${left.length}，用户素材零变动=${userSnap === userSnapAfter}，自己的段 ${myClipsBefore}→${myClipsAfter}）`,
     left.length === 1 && userSnap === userSnapAfter && myClipsAfter === myClipsBefore - 1 && dianTiAfter === dianTiBefore);

  await page.click('#btnDupes'); await page.waitForTimeout(1200);
  const modalOn = await page.evaluate(() => {
    const s = document.getElementById('dupesScrim');
    return s && s.classList.contains('on');
  });
  if (modalOn) {
    const items = await page.locator('#dupesScrim .dupitem').count();
    ok(`查重正确识别库内真实重复组（${items} 项，弹层打开）`, items >= 2);
    await page.click('#dupClose'); await page.waitForTimeout(300);
  } else {
    const toastTxt = await page.locator('#toasts .toast').last().textContent();
    ok(`无重复时友好提示（"${toastTxt}"）`, toastTxt.includes('没有发现重复素材'));
  }

  console.log(R.join('\n'));
  console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
} finally {
  const list = await (await page.request.get(API + '/api/media/list')).json();
  for (const m of list.media || []) {
    if ((m.name || '').startsWith('去重素材'))
      await page.request.post(API + '/api/media/delete', { data: { id: m.id } });
  }
}
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
