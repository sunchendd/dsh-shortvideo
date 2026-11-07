import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
import { execSync } from 'node:child_process';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
const R = []; const ok = (n, c) => R.push(`${c ? '✅' : '❌'} ${n}`);
const API = 'http://127.0.0.1:8099';
const FF = '/opt/homebrew/bin/ffmpeg';
const FFP = '/opt/homebrew/bin/ffprobe';
const lib0 = (await (await page.request.get(API + '/api/media/list')).json()).media.length;

try {
  // ============ A. 链接模式抓正文（用工作台自己的页面当抓取目标） ============
  await page.goto(API + '/app/media.html', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1300);
  await page.evaluate(() => { localStorage.removeItem('sv_wiz_draft'); });
  await page.click('#vtab [data-tab="gen"]'); await page.waitForTimeout(300);
  await page.click('#wizModes [data-m="link"]');
  await page.fill('#wizUrl', API + '/app/media.html');
  await page.click('#wizNext'); await page.waitForTimeout(2000);
  const linkDraft = await page.evaluate(() => ({
    mode: WIZ.draft?.mode, title: WIZ.draft?.link_title || '',
    linkLen: WIZ.draft?.link_len ?? -1,
  }));
  ok(`链接模式抓正文（标题="${linkDraft.title.slice(0, 20)}"，正文 ${linkDraft.linkLen} 字）`,
     linkDraft.mode === 'link' && linkDraft.title.length > 3 && linkDraft.linkLen > 0);

  // ============ B. 导出 preset=source：跟随首段分辨率 ============
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);
  for (let k = 0; k < 2; k++) {
    const card = page.locator('#medialist .mcard').nth(0);
    await card.click({ button: 'right' }); await page.waitForTimeout(250);
    await page.locator('#ctxmenu .ctxitem', { hasText: '加到时间线末尾' }).click();
    await page.waitForTimeout(400);
  }
  for (let i = 0; i < 2; i++) {   // 各裁 0.5s 快导
    await page.locator('#track .clip').nth(i).click(); await page.waitForTimeout(200);
    await page.evaluate(() => {
      const fIn = document.getElementById('fIn'), fOut = document.getElementById('fOut');
      fIn.value = 0; fIn.dispatchEvent(new Event('change'));
      fOut.value = 0.5; fOut.dispatchEvent(new Event('change'));
    });
    await page.waitForTimeout(350);
  }
  const firstRes = await page.evaluate(() => {
    const m = M.media.find(x => x.id === M.clips[0].media);
    return { w: m.w, h: m.h };
  });
  await page.keyboard.press('Meta+e'); await page.waitForTimeout(400);
  await page.click('#exPresetSrc'); await page.waitForTimeout(400);
  await page.fill('#exName', 'zz-源分辨率测试');
  await page.click('#exGo');
  await page.waitForFunction(() => document.getElementById('exDown').style.display !== 'none',
    null, { timeout: 120000 });
  ok('source 预设导出完成', true);
  const probe = JSON.parse(execSync(
    `${FFP} -v error -print_format json -show_streams "/Users/sunchendong/Desktop/dsh-plugins/dsh-shortvideo/media/exports/zz-源分辨率测试.mp4"`.toString()).toString());
  const v = probe.streams.find(s => s.codec_type === 'video');
  ok(`跟随首段分辨率（输出 ${v.width}×${v.height}，首段 ${firstRes.w}×${firstRes.h}）`,
     +v.width === firstRes.w && +v.height === firstRes.h);

  // ============ C. 静音段导出：音频流存在且 pipeline 不崩 ============
  // 回剪辑页，把第 1 段静音，再导一次
  await page.keyboard.press('Escape'); await page.waitForTimeout(250);
  await page.locator('#track .clip').first().click(); await page.waitForTimeout(200);
  await page.keyboard.press('m'); await page.waitForTimeout(300);
  await page.keyboard.press('Meta+e'); await page.waitForTimeout(400);
  await page.fill('#exName', 'zz-静音段测试');
  await page.click('#exGo');
  await page.waitForFunction(() => document.getElementById('exDown').style.display !== 'none',
    null, { timeout: 120000 });
  const probe2 = JSON.parse(execSync(
    `${FFP} -v error -print_format json -show_streams "/Users/sunchendong/Desktop/dsh-plugins/dsh-shortvideo/media/exports/zz-静音段测试.mp4"`.toString()).toString());
  const a2 = probe2.streams.filter(s => s.codec_type === 'audio');
  ok(`静音段导出：音频流仍在（${a2.length} 条，volume=0 静音而非断流）`, a2.length >= 1);

  // ============ D. 服务端历史快照撤销（跨会话） ============
  await page.keyboard.press('Escape'); await page.waitForTimeout(250);
  const nNow = await page.evaluate(() => M.clips.length);
  await page.reload({ waitUntil: 'networkidle' }); await page.waitForTimeout(1600);
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);
  const nReload = await page.evaluate(() => M.clips.length);
  const snapBefore = await page.evaluate(() => JSON.stringify(M.clips));
  await page.keyboard.press('Meta+z'); await page.waitForTimeout(900);
  const snapAfter = await page.evaluate(() => JSON.stringify(M.clips));
  const nUndo = await page.evaluate(() => M.clips.length);
  ok(`服务端撤销跨会话生效（${nReload} 段，⌘Z 恢复了不同的历史快照，现 ${nUndo} 段）`,
     nReload === nNow && snapBefore !== snapAfter);

  console.log(R.join('\n'));
  console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
} finally {
  // 清理测试导出产物与测试时间线（保留用户素材）
  try {
    execSync('rm -f "/Users/sunchendong/Desktop/dsh-plugins/dsh-shortvideo/media/exports/zz-源分辨率测试.mp4" "/Users/sunchendong/Desktop/dsh-plugins/dsh-shortvideo/media/exports/zz-静音段测试.mp4"');
  } catch {}
  const l = await (await page.request.get(API + '/api/media/list')).json();
  await page.request.post(API + '/api/media/project',
    { data: { clips: l.timeline?.clips || [], playhead: 0, sel: -1 } });
}
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
