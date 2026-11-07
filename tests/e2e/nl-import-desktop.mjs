// ⚠ 会在真实桌面放置/清理 2 个测试文件——不进 run-all 默认清单，手动执行：
//   node tests/e2e/nl-import-desktop.mjs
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
  await page.waitForTimeout(900);
  return page.evaluate(() => ({
    n: M.clips.length,
    names: M.media.map(m => m.name),
    last: [...document.querySelectorAll('#nlLog .nlrow')].pop()?.textContent || '',
  }));
};
const cleanAll = async () => {
  const l = await (await page.request.get(API + '/api/media/list')).json();
  for (const m of l.media || []) if ((m.name || '').startsWith('nl_e2e'))
    await page.request.post(API + '/api/media/delete', { data: { id: m.id } });
};
try {
  await cleanAll();
  await page.goto(API + '/app/media.html', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1300);
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);

  // 1. 按名导入桌面文件
  let st = await nl('导入桌面上的 nl_e2e.mp4');
  const hasNamed = st.names.includes('nl_e2e.mp4');
  ok(`按名导入（${st.names.filter(n => n.startsWith('nl_e2e')).join(' / ') || '无'}；回复="${st.last.slice(0, 30)}"）`,
     hasNamed);
  // 2. 导入桌面最新
  st = await nl('导入桌面上的最新视频');
  const latestOk = st.names.includes('nl_e2e_最新.mp4');
  ok(`导入桌面最新（${st.names.filter(n => n.startsWith('nl_e2e')).join(' / ')}）`, latestOk);
  // 3. 导入不进时间线（入池语义），时间线仍空
  ok(`导入只进素材池不改时间线（${st.n} 段）`, st.n === 0);

  console.log(R.join('\n'));
  console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
} finally {
  await cleanAll();
  const { execSync } = await import('node:child_process');
  try { execSync('rm -f ~/Desktop/nl_e2e.mp4 ~/Desktop/nl_e2e_最新.mp4'); } catch {}
  const l = await (await page.request.get(API + '/api/media/list')).json();
  await page.request.post(API + '/api/media/project',
    { data: { clips: l.timeline?.clips || [], playhead: 0, sel: -1 } });
}
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
