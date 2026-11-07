import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
page.on('console', (m) => { if (m.type() === 'error') errors.push('console: ' + m.text()); });
const R = []; const ok = (n, c) => R.push(`${c ? '✅' : '❌'} ${n}`);
const API = 'http://127.0.0.1:8099';

try {
  const init = await (await page.request.get(API + '/api/media/list')).json();
  const backup = init.timeline || { clips: [], playhead: 0, sel: -1 };
  await page.request.post(API + '/api/media/project', { data: { clips: [], playhead: 0, sel: -1 } });

  await page.goto(API + '/app/media.html', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1400);
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);
  for (let k = 0; k < 2; k++) {
    const card = page.locator('#medialist .mcard').nth(k);
    await card.click({ button: 'right' }); await page.waitForTimeout(250);
    await page.locator('#ctxmenu .ctxitem', { hasText: '加到时间线末尾' }).click();
    await page.waitForTimeout(400);
  }
  // 两段各裁到 0.6s（检查器数值输入）
  for (let i = 0; i < 2; i++) {
    await page.locator('#track .clip').nth(i).click(); await page.waitForTimeout(250);
    await page.evaluate((idx) => {
      const c = M.clips[idx];
      const fIn = document.getElementById('fIn'), fOut = document.getElementById('fOut');
      fIn.value = 0; fIn.dispatchEvent(new Event('change'));
      fOut.value = 0.6; fOut.dispatchEvent(new Event('change'));
    }, i);
    await page.waitForTimeout(400);
  }
  ok('准备：两段各 0.6s', await page.evaluate(() =>
    M.clips.length === 2 && M.clips.every(c => Math.abs(c.out - c.in - 0.6) < 0.05)));

  // ⌘E 打开：默认推荐卡选中，meta 正确
  await page.keyboard.press('Meta+e'); await page.waitForTimeout(400);
  const open1 = await page.evaluate(() => ({
    on: document.querySelector('#exportScrim').classList.contains('on'),
    xhs: document.getElementById('exPresetXhs').getAttribute('aria-checked'),
    meta: document.getElementById('exMeta').textContent,
  }));
  ok(`⌘E 弹层默认推荐卡（meta="${open1.meta}"）`, open1.on && open1.xhs === 'true' && open1.meta.includes('1080×1920'));

  // 命名 → 无警示；开始导出 → 等完成 → 下载链接出现
  await page.fill('#exName', 'zz-导出测试');
  await page.waitForTimeout(300);
  ok('新名字无覆盖警示', !(await page.locator('#exNameWarn').isVisible()));
  await page.click('#exGo');
  await page.waitForFunction(() => {
    const a = document.getElementById('exDown');
    return a && a.style.display !== 'none';
  }, null, { timeout: 180000 });
  const doneLog = await page.evaluate(() => document.getElementById('exLog').textContent);
  ok(`导出完成且下载链接出现（日志尾：${doneLog.slice(-40).replace(/\n/g, ' ')}）`, doneLog.includes('✅'));
  // 成果放大：完成态嵌入成片预览
  await page.waitForFunction(() => {
    const v = document.getElementById('exPrev');
    return v && v.src && v.readyState >= 1;
  }, null, { timeout: 20000 });
  const pvOn = await page.evaluate(() => {
    const v = document.getElementById('exPrev');
    return { vis: !v.hidden && v.style.display !== 'none', src: v.src.includes('export-file') };
  });
  ok(`完成态嵌入成片预览（src 指向导出文件=${pvOn.src}）`, pvOn.vis && pvOn.src);
  await page.screenshot({ path: '/tmp/sv_test/export_done_preview.png' });

  // 再开同名 → 覆盖警示出现
  await page.keyboard.press('Escape'); await page.waitForTimeout(250);
  await page.keyboard.press('Meta+e'); await page.waitForTimeout(500);
  await page.fill('#exName', 'zz-导出测试'); await page.waitForTimeout(400);
  const warnTxt = await page.locator('#exNameWarn').textContent();
  ok(`同名覆盖警示（"${warnTxt.slice(0, 24)}…"）`, await page.locator('#exNameWarn').isVisible());

  // 规格卡切换 → meta 跟随
  await page.click('#exPresetSrc'); await page.waitForTimeout(400);
  const meta2 = await page.evaluate(() => ({
    meta: document.getElementById('exMeta').textContent,
    src: document.getElementById('exPresetSrc').getAttribute('aria-checked'),
    val: document.getElementById('exPreset').value,
  }));
  ok(`切「跟随首段」卡生效（meta="${meta2.meta}"）`, meta2.src === 'true' && meta2.val === 'source' && meta2.meta.includes('第一段'));
  // 高级说明折叠
  await page.click('.explain summary'); await page.waitForTimeout(200);
  ok('导出说明可展开', await page.locator('.explain ul').isVisible());
  await page.screenshot({ path: '/tmp/sv_test/export_modal.png' });
  await page.keyboard.press('Escape');

  // 清理测试成片 + 恢复现场
  await page.request.post(API + '/api/media/project',
    { data: { clips: backup.clips || [], playhead: backup.playhead || 0, sel: backup.sel ?? -1 } });
} finally {
  const { execSync } = await import('node:child_process');
  try { execSync('rm -f "/Users/sunchendong/Desktop/dsh-plugins/dsh-shortvideo/media/exports/zz-导出测试.mp4"'); } catch {}
}
console.log(R.join('\n'));
console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
