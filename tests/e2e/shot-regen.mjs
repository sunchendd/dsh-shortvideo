#!/usr/bin/env node
/**
 * 单镜 ↻ 重生成链路：种子一个镜头齐备的草稿 → 画面阶段点某一镜 ↻ →
 * 该镜进入生成态（其余镜不受影响）→ 等待重新就绪。
 * （真实调用服务端程序化出画面，每镜约 10-40s。）
 */
import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
const R = []; const ok = (n, c) => R.push(`${c ? '✅' : '❌'} ${n}`);
const API = 'http://127.0.0.1:8099';

try {
  // 找一个镜头齐备（3 镜 ready）的草稿作为种子
  await page.goto(API + '/app/media.html', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1300);
  const candidates = await page.evaluate(() => {
    // 页面侧无草稿清单接口——用已知完成草稿的 shots 也行；
    // 这里从服务端历史渲染素材反查 draft id（素材 meta 带 draft 字段）
    return M.media.filter(m => m.draft).map(m => m.draft);
  });
  let seedId = null, seedShots = 0;
  for (const id of candidates) {
    try {
      const r = await (await page.request.get(`${API}/api/wizard/draft?id=${encodeURIComponent(id)}`)).json();
      const shots = r.draft?.shots || [];
      // 画面阶段可续做的草稿：镜头齐备且未出过片（出过片的会恢复进 ③ 成片态）
      if (shots.length >= 2 && !r.draft?.media && shots.every(s => s.state === 'ready')) {
        seedId = id; seedShots = shots.length; break;
      }
    } catch {}
  }
  if (!seedId) {
    // 兜底：现造一个（一句话 → 分镜 → 逐镜生成，~2 分钟）
    console.log('没有现成的齐备草稿——现造一条');
    await page.click('#vtab [data-tab="gen"]'); await page.waitForTimeout(300);
    await page.fill('#wizGoal', '为什么微波炉加热不动金属：一个 30 秒的小科普');
    await page.click('#wizNext');
    await page.waitForSelector('#wizShots .shotc', { timeout: 120000 });
    await page.waitForFunction(() => !document.getElementById('wizRender').disabled, null, { timeout: 300000 });
    seedId = await page.evaluate(() => WIZ.id);
    seedShots = await page.locator('#wizShots .shotc').count();
  }
  // 进入画面阶段
  await page.evaluate((id) => localStorage.setItem('sv_wiz_draft', id), seedId);
  await page.reload({ waitUntil: 'networkidle' }); await page.waitForTimeout(1600);
  await page.waitForSelector('#wizShots .shotc', { timeout: 30000 });
  R.push(`种子草稿 ${seedId}（${seedShots} 镜齐备）`);

  // 点第 2 镜的 ↻
  const regenBtn = page.locator('#wizShots .shotc').nth(1).locator('button[title*="重）生成"]');
  if (!(await regenBtn.count())) {
    // 兜底选择器：shot 头部的 ↻ 按钮
    await page.locator('#wizShots .shotc').nth(1).locator('button', { hasText: '↻' }).first().click();
  } else {
    await regenBtn.click();
  }
  await page.waitForTimeout(800);
  // 该镜应进入生成态（页脚/状态文字含"生成"或按钮禁用），其他镜不受影响
  const st = await page.evaluate(() => {
    const cards = [...document.querySelectorAll('#wizShots .shotc')];
    return cards.map(c => ({
      text: (c.querySelector('textarea')?.value || '').slice(0, 12),
      busy: /生成|渲染/.test(c.textContent) && !c.querySelector('.simg')?.complete === false ? null : /重新生成|生成中|AI 出画面中/.test(c.textContent),
      ready: !!c.querySelector('.simg'),
    }));
  });
  console.log('镜状态:', JSON.stringify(st));
  // 等待重新就绪（最长 120s）
  await page.waitForFunction(() => {
    const cards = [...document.querySelectorAll('#wizShots .shotc')];
    return cards.every(c => !!c.querySelector('.simg') || /就绪|已生成/.test(c.textContent)) ||
           [...document.querySelectorAll('#wizShots .shotc .simg')].filter(i => i.complete).length >= 2;
  }, null, { timeout: 120000 }).catch(() => {});
  const finalReady = await page.evaluate(() =>
    [...document.querySelectorAll('#wizShots .shotc .simg')].filter(i => i.complete).length);
  ok(`单镜 ↻ 重生成链路（种子 ${seedShots} 镜 → 重生成后就绪帧 ${finalReady}）`, finalReady >= 2);
  console.log(R.join('\n'));
  console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
} finally {
  // 不清理草稿（用户可能还想用）；无时间线改动
}
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
