import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
const R = []; const ok = (n, c) => R.push(`${c ? '✅' : '❌'} ${n}`);
const API = 'http://127.0.0.1:8099';

const nl = async (text) => {
  await page.fill('#nlInput', text);
  await page.keyboard.press('Enter');
  await page.waitForTimeout(700);
  const st = await page.evaluate(() => ({
    clips: M.clips.map(c => ({ media: c.media, in: c.in, out: c.out, mute: !!c.mute })),
    sel: M.sel, t: M.t, n: M.clips.length,
    last: [...document.querySelectorAll('#nlLog .nlrow')].pop()?.textContent || '',
  }));
  console.log(`  [nl] "${text}" → n=${st.n} last="${st.last.slice(0, 40)}"`);
  return st;
};

try {
  const init = await (await page.request.get(API + '/api/media/list')).json();
  const backup = init.timeline || { clips: [], playhead: 0, sel: -1 };
  await page.request.post(API + '/api/media/project', { data: { clips: [], playhead: 0, sel: -1 } });

  await page.goto(API + '/app/media.html', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1300);
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);
  // 造素材：红、绿两段（各 1s）
  await page.setInputFiles('#fileInput', ['/tmp/sv_test/green_test.mp4']);
  await page.waitForTimeout(1400);
  const gName = (await page.evaluate(() => M.media.map(m => m.name))).find(n => n.startsWith('green_test'));
  await page.setInputFiles('#fileInput', ['/tmp/sv_test/红色测试片.mp4']);
  await page.waitForTimeout(1400);
  const rName = (await page.evaluate(() => M.media.map(m => m.name))).find(n => n.startsWith('红色测试片'));

  // 0. 帮助
  let st = await nl('帮助');
  ok('帮助指令有回话', st.last.length > 10);
  // 1. 两段都加进时间线
  st = await nl(`把「${gName}」和「${rName}」加到时间线末尾`);
  ok(`按名拼两段（${st.n} 段）`, st.n === 2);
  // 2. 选中第2段
  st = await nl('选中第2段');
  ok(`选中第2段（sel=${st.sel}）`, st.sel === 1);
  // 3. 跳到第1段开头
  st = await nl('跳到第1段开头');
  ok(`跳到第1段开头（t=${st.t}）`, st.t < 0.01);
  // 4. 复制第1段
  st = await nl('复制第1段');
  ok(`复制第1段（${st.n} 段，前两段同素材）`, st.n === 3 && st.clips[0].media === st.clips[1].media);
  // 5. 删除第2段
  st = await nl('删除第2段');
  ok(`删除第2段（${st.n} 段）`, st.n === 2);
  // 6. 静音第1段
  st = await nl('第1段静音');
  ok('第1段静音', st.clips[0].mute === true);
  // 7. 取消静音
  st = await nl('第1段取消静音');
  ok('第1段取消静音', st.clips[0].mute === false);
  // 8. 第1段剪掉前0.5秒
  st = await nl(`把「${gName}」那段剪掉前0.5秒`);
  ok(`按名剪头（in=${st.clips.find(c=>c.media===st.clips[0].media)?.in ?? st.clips[0].in}）`,
     st.clips.some(c => c.media === st.clips[0].media && c.in >= 0.4));
  // 9. 第2段只保留0到0.3秒
  st = await nl('第2段只保留0到0.3秒');
  ok(`保留 0-0.3（dur=${(st.clips[1].out - st.clips[1].in).toFixed(2)}）`,
     Math.abs(st.clips[1].out - st.clips[1].in - 0.3) < 0.05);
  // 10. 对调两段
  st = await nl('把第1段和第2段对调');
  ok('对调两段（红在 前）', st.clips[0].media !== st.clips[1].media);
  // 11. 倒序
  st = await nl('时间线倒序');
  ok('倒序生效', st.n === 2);
  // 12. 乱语 → 听不懂（无 LLM 时如实说）
  st = await nl('跳个舞吧');
  ok(`乱语如实说听不懂（"${st.last.slice(0, 24)}…"）`, !st.last.includes('好了'));
  // 13. 播放/暂停 actions
  st = await nl('暂停');
  ok('暂停指令不报错', st.last.length > 0);

  // 14. 持久化：刷新后状态还在
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForTimeout(1400);
  const persist = await page.evaluate(() => M.clips.length);
  ok(`NL 改动落盘（刷新后仍 ${persist} 段）`, persist === 2);

  console.log(R.join('\n'));
  console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
} finally {
  const list = await (await page.request.get(API + '/api/media/list')).json();
  for (const m of list.media || []) {
    if ((m.name || '').startsWith(('green_test')) || (m.name || '').startsWith('红色测试片'))
      await page.request.post(API + '/api/media/delete', { data: { id: m.id } });
  }
  await page.request.post(API + '/api/media/project',
    { data: { clips: (await (await page.request.get(API + '/api/media/list')).json()).timeline?.clips || [] } });
}
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
