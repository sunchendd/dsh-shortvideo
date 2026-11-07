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
  const card = page.locator('#medialist .mcard').nth(0);
  await card.click({ button: 'right' }); await page.waitForTimeout(250);
  await page.locator('#ctxmenu .ctxitem', { hasText: '加到时间线末尾' }).click();
  await page.waitForTimeout(500);

  // 1. 滑杆改 40 → volume 0.4 且持久化
  await page.locator('#vol').fill('40');
  await page.waitForTimeout(250);
  const v1 = await page.evaluate(() => ({ vol: M.vol, vid: VA.volume, ls: localStorage.getItem('sv_vol') }));
  ok(`滑杆改音量（M.vol=${v1.vol}，video=${v1.vid}，ls=${v1.ls}）`, Math.abs(v1.vol - 0.4) < 0.01 && Math.abs(v1.vid - 0.4) < 0.01 && v1.ls === '40');

  // 2. 喇叭按钮 → 全局静音，图标换静音形
  await page.click('#btnVol'); await page.waitForTimeout(250);
  const m1 = await page.evaluate(() => ({
    mute: M.muteGlobal, vidMuted: VA.muted, icon: document.getElementById('volIcon').innerHTML.includes('M16 9'),
  }));
  ok('按钮全局静音（video.muted=true，图标切换）', m1.mute && m1.vidMuted && m1.icon);

  // 3. 段静音叠加：全局开时取消段静音 → 仍无声；全局关后有声
  await page.locator('#track .clip').first().click(); await page.waitForTimeout(250);
  await page.keyboard.press('m'); await page.waitForTimeout(300);     // 段静音 on
  const both = await page.evaluate(() => VA.muted);
  await page.keyboard.press('m'); await page.waitForTimeout(300);     // 段静音 off
  await page.click('#btnVol'); await page.waitForTimeout(250);        // 全局静音 off
  const clipMuted = await page.evaluate(() => ({ gm: M.muteGlobal, cm: !!M.clips[M.sel]?.mute, vid: VA.muted }));
  ok(`段静音与全局静音独立（段开+全局开→muted=${both}；都关→muted=${clipMuted.vid}）`,
     both && !clipMuted.gm && !clipMuted.cm && !clipMuted.vid);

  // 4. 刷新持久化：音量 40 + 静音关
  await page.reload({ waitUntil: 'networkidle' }); await page.waitForTimeout(1500);
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);
  const v2 = await page.evaluate(() => ({ vol: M.vol, slider: document.getElementById('vol').value, mute: M.muteGlobal }));
  ok(`刷新持久化（vol=${v2.vol}，滑杆=${v2.slider}，mute=${v2.mute}）`, Math.abs(v2.vol - 0.4) < 0.01 && v2.slider === '40' && !v2.mute);

  console.log(R.join('\n'));
  console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
  // 恢复现场 + 默认音量
  await page.evaluate(() => { localStorage.setItem('sv_vol', '100'); localStorage.removeItem('sv_mute'); });
  await page.request.post(API + '/api/media/project',
    { data: { clips: backup.clips || [], playhead: backup.playhead || 0, sel: backup.sel ?? -1 } });
} finally {}
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
