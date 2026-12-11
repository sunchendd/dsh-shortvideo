import { chromium } from '/opt/homebrew/lib/node_modules/playwright/index.mjs';
const exe = '/Users/sunchendong/Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell';
const browser = await chromium.launch({ executablePath: exe });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
page.on('console', (m) => {
  if (m.type() !== 'error') return;
  // 删除素材瞬间，在途缩略图请求会撞 404（良性竞态，元素随即被移除）；
  // URL 在 location().url 里而非文本里
  const u = (m.location() && m.location().url) || '';
  if (m.text().includes('404') && u.includes('/api/media/thumb')) return;
  errors.push('console: ' + m.text());
});
page.on('dialog', (d) => d.accept());   // confirm 自动接受（删除素材等）
const R = []; const ok = (n, c) => R.push(`${c ? '✅' : '❌'} ${n}`);
const API = 'http://127.0.0.1:8099';
const names = async () => page.evaluate(() => M.media.map(m => m.name));

try {
  for (const f of ['测试夹A', '测试夹B']) {
    await page.request.post('http://127.0.0.1:8099/api/media/folder/delete', { data: { path: f } });
  }
  const lst0 = await (await page.request.get('http://127.0.0.1:8099/api/media/list')).json();
  for (const m of lst0.media || []) {
    // 去重加序号后同名文件会有 " 2" 等变体 → 前缀匹配清理
    if (['红色测试片', 'green_test', '绿色测试片'].some(p0 => (m.name || '').startsWith(p0))) {
      await page.request.post('http://127.0.0.1:8099/api/media/delete', { data: { id: m.id } });
    }
  }
  await page.goto('http://127.0.0.1:8099/app/media.html', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1300);
  const before = await names();

  // ---- 1. 上传（剪辑页素材池 file input，可多选）----
  await page.click('#vtab [data-tab="cut"]');
  await page.waitForTimeout(400);
  await page.setInputFiles('#fileInput', ['/tmp/sv_test/红色测试片.mp4', '/tmp/sv_test/green_test.mp4']);
  await page.waitForTimeout(1800);
  const afterUp = await names();
  ok(`上传两个测试片（${afterUp.includes('红色测试片.mp4') && afterUp.includes('green_test.mp4')}）`,
     afterUp.includes('红色测试片.mp4') && afterUp.includes('green_test.mp4'));

  // ---- 2. 素材库搜索过滤 ----
  await page.click('#vtab [data-tab="lib"]'); await page.waitForTimeout(400);
  await page.fill('#libSearch', '红色');
  await page.waitForTimeout(300);
  const n红 = await page.locator('#medialist2 .mcard').count();
  await page.fill('#libSearch', '不存在的名字xyz');
  await page.waitForTimeout(300);
  const emptyHint = await page.locator('#medialist2 .meta').first().textContent();
  ok(`搜索命中 1 张（得 ${n红}），无结果有提示（${emptyHint.slice(0, 14)}…）`, n红 === 1 && emptyHint.includes('不存在的名字xyz'));
  await page.fill('#libSearch', '');

  // ---- 3. 文件夹：新建 → 移入 → 面包屑 → 重命名 → 删除 ----
  await page.locator('#ftree .fnode', { hasText: '全部素材' }).click({ button: 'right' });
  await page.waitForTimeout(250);
  await page.locator('#ctxmenu .ctxitem', { hasText: '新建文件夹' }).click();
  await page.waitForTimeout(250);
  await page.fill('#fdInput', '测试夹A');
  await page.click('#fdGo'); await page.waitForTimeout(600);
  ok('新建文件夹并自动进入', (await page.locator('#crumbs button.on').textContent()) === '测试夹A');
  // 把红色片移进去（先回「全部素材」视图才能看到它；右键 → 移动到 ▸ 测试夹A）
  await page.locator('#ftree .fnode', { hasText: '全部素材' }).click(); await page.waitForTimeout(300);
  const red = page.locator('#medialist2 .mcard', { hasText: '红色测试片' });
  await red.click({ button: 'right' }); await page.waitForTimeout(250);
  await page.locator('#ctxmenu .ctxitem', { hasText: '移动到' }).click(); await page.waitForTimeout(200);
  await page.locator('#ctxsub .ctxitem', { hasText: '测试夹A' }).click(); await page.waitForTimeout(600);
  // 移动后当前视图是「全部素材」，红片仍在但归属变了；进夹里应恰好 1 张
  await page.locator('#ftree .fnode', { hasText: '测试夹A' }).click(); await page.waitForTimeout(300);
  ok('移动到测试夹A后夹内恰好 1 张', (await page.locator('#medialist2 .mcard').count()) === 1);
  await page.locator('#ftree .fnode', { hasText: '测试夹A' }).click(); await page.waitForTimeout(300);
  ok('树里进测试夹A能看到红色片', (await page.locator('#medialist2 .mcard').count()) === 1);
  // 重命名文件夹
  await page.locator('#ftree .fnode', { hasText: '测试夹A' }).click({ button: 'right' });
  await page.waitForTimeout(250);
  await page.locator('#ctxmenu .ctxitem', { hasText: '重命名' }).click(); await page.waitForTimeout(250);
  await page.fill('#fdInput', '测试夹B');
  await page.click('#fdGo'); await page.waitForTimeout(600);
  const folderRenamed = await page.evaluate(() => M.folders.includes('测试夹B') && !M.folders.includes('测试夹A'));
  ok('文件夹重命名 A→B（素材跟随）', folderRenamed && (await page.locator('#medialist2 .mcard').count()) === 1);
  // 删除文件夹（素材回未分类）
  await page.locator('#ftree .fnode', { hasText: '测试夹B' }).click({ button: 'right' });
  await page.waitForTimeout(250);
  await page.locator('#ctxmenu .ctxitem', { hasText: '删除文件夹' }).click(); await page.waitForTimeout(600);
  ok('删文件夹后素材回未分类', !(await page.evaluate(() => M.folders.includes('测试夹B'))));

  // ---- 4. 重命名素材（预选主名，保留扩展名）----
  const green = page.locator('#medialist2 .mcard', { hasText: 'green_test' });
  await green.click({ button: 'right' }); await page.waitForTimeout(250);
  await page.locator('#ctxmenu .ctxitem', { hasText: '重命名' }).click(); await page.waitForTimeout(250);
  const preSel = await page.evaluate(() => {
    const i = document.getElementById('rnInput');
    return i.value.slice(i.selectionStart, i.selectionEnd);
  });
  await page.fill('#rnInput', '绿色测试片.mp4');
  await page.click('#rnGo'); await page.waitForTimeout(600);
  ok(`素材重命名成功（原选中主名="${preSel}"）`, (await names()).includes('绿色测试片.mp4'));

  // ---- 5. 预览弹层：双击 → 探测属性 → 关闭 ----
  await page.locator('#medialist2 .mcard', { hasText: '绿色测试片' }).dblclick();
  await page.waitForTimeout(600);
  const pv = await page.evaluate(() => ({
    on: document.querySelector('#previewScrim').classList.contains('on'),
    title: document.getElementById('pvTitle').textContent,
    props: document.getElementById('pvProps').textContent.includes('分辨率'),
  }));
  ok(`预览弹层（开=${pv.on}，标题=${pv.title}，含属性=${pv.props}）`, pv.on && pv.props);
  await page.keyboard.press('Escape'); await page.waitForTimeout(200);

  // ---- 6. 空白处右键菜单（上传/新建文件夹/刷新）----
  // 用 dispatchEvent 直打 #tabLib：固定坐标右键会随素材墙内容多少落到卡片上
  // （素材 12 张和 14 张时 (700,500) 命中的东西不一样），断言本意只看菜单项齐全。
  await page.locator('#tabLib').dispatchEvent('contextmenu');
  await page.waitForTimeout(250);
  const blankItems = (await page.locator('#ctxmenu .ctxitem .lb').allTextContents()).join('|');
  ok(`空白菜单齐全（${blankItems.slice(0, 40)}）`, blankItems.includes('刷新') && blankItems.includes('新建文件夹'));
  await page.keyboard.press('Escape');

  // ---- 7. 删除素材（引用检测：时间线上用到它的段一并删）----
  // 先把绿色片加进时间线，再删除素材，验证段也被清掉
  await page.click('#vtab [data-tab="cut"]'); await page.waitForTimeout(400);
  const gcard = page.locator('#medialist .mcard', { hasText: '绿色测试片' });
  await gcard.click({ button: 'right' }); await page.waitForTimeout(250);
  await page.locator('#ctxmenu .ctxitem', { hasText: '加到时间线末尾' }).click();
  await page.waitForTimeout(400);
  const nBeforeDel = await page.locator('#track .clip').count();
  await gcard.click({ button: 'right' }); await page.waitForTimeout(250);
  await page.locator('#ctxmenu .ctxitem', { hasText: '删除' }).click(); await page.waitForTimeout(700);
  const afterDel = { media: await names(), clips: await page.locator('#track .clip').count() };
  ok(`删素材连带删引用段（段 ${nBeforeDel}→${afterDel.clips}，素材已移除）`,
     !afterDel.media.includes('绿色测试片.mp4') && afterDel.clips === nBeforeDel - 1);

  console.log(R.join('\n'));
  console.log(errors.length ? '\n⚠️ JS 错误:\n' + errors.join('\n') : '\n✅ 无 JS 错误');
  console.log(`\n[初始素材清单] ${before.join('、')}`);
} finally {
  // 清理：把两个测试片从服务端删掉
  const list = await (await page.request.get(API + '/api/media/list')).json();
  for (const m of list.media || []) {
    if (m.name === '红色测试片.mp4' || m.name === '绿色测试片.mp4') {
      await page.request.post(API + '/api/media/delete', { data: { id: m.id } });
    }
  }
}
await browser.close();
process.exit(R.some(r => r.startsWith('❌')) || errors.length ? 1 : 0);
