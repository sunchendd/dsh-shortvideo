# htmlfx：AI 生成 HTML 动效引擎

> 解决什么：Pillow 程序化渲染表达力有上限——像素网格组装、毛玻璃卡片、大数字滚动
> 这类「网页级动效」用 Pillow 画又慢又丑。htmlfx 让动效写成 **HTML 页面**，
> 由 headless Chrome 按 `seek(t)` 契约逐帧截屏，作为一类新镜头（`kind: "fx"`）
> 接进既有管线。视觉基准：**小红书 vLLM 官方账号的横屏快讯风**
> （白底 + 像素矩阵 + 巨型黑字 + 品牌蓝 #30A2FF / 琥珀 #FDB515）。

## 数据流

```
content.json (deck[shot].kind = "fx")
  ├─ 页面文件约定：examples/fx/<slug>/<shot>.html
  │    来源：① fx 模板填充（离线，htmlfx.py gen）② LLM 生成（/api/fx/ai）
  │    ③ 手写：把任意符合契约的 HTML 放到这个路径即可
  └─ 渲染前钩子：make.py / preview_render.py → htmlfx.prerender()
       └─ ui/tools/htmlfx_render.js（CDP：seek(t) → captureScreenshot）
            └─ examples/out/<slug>/build/fx/<shot>/f_XXXX.png（帧缓存）
                 └─ deck._fx 按帧号取图贴上画布（字幕/进度条/合规标识照常叠加）
```

## 页面契约

```html
<script>
window.__fx = {
  duration: 6.0,              // 页面时长（秒）；镜头被配音撑长时用末帧定格
  seek(t) {                   // 第 t 秒长什么样，只由 t 决定
    document.getElementById("title").style.opacity = clamp((t - 1.2) / 0.6, 0, 1);
  }
};
</script>
```

**seek(t) 必须是确定性的**：

- 禁止 `requestAnimationFrame` / `Date.now()` / `performance.now()` / setTimeout 驱动状态
- 禁止依赖 CSS animation/transition 自动播放（页面没写 seek 时渲染器会兜底：
  `document.getAnimations()` 全部 pause 后拨 `currentTime`，对纯 CSS 动画同样精确；
  但契约仍要求显式 seek，兜底只是容错不是许可）
- 缓动自己写（`1 - Math.pow(1 - p, 3)` 就够用），别引动画库

## 渲染器（ui/tools/htmlfx_render.js）

- 零 npm 依赖：Node 22 内置 WebSocket/fetch，直接说 CDP
- 一个 headless Chrome 实例内完成整段截帧：实测 1920×1080 约 130ms/帧
  （Chrome 冷启动另计，一次 2~40s 不等——所以帧缓存按 html mtime 失效，
  缓存命中时整段跳过）
- Chrome 探测顺序：`SV_CHROME` 环境变量 > Google Chrome > Chromium；
  探测时实跑 `--version`，因为 homebrew 的 chromium 可能是指向已卸载 app 的死链
- 失败如实报错：页面缺契约、Chrome 缺失都直接抛，绝不静默黑屏

## 诚实约束

- fx 帧是位图：门禁的"图形事实链"对 fx 镜头只查参数 JSON 与 HTML 字面量一致性，
  不查像素（像素归 hookaudit 的冻结检测管）
- **fx 镜头首次预览/导出要等截帧**（一个镜头几秒到几十秒，取决于时长与 Chrome 冷启动），
  之后命中缓存秒开；改一个字节 HTML 就整段重渲。这条写在导出面板与动效面板上
- fx 页面自带完整构图与底色，deck 页眉/ghost 水印不叠加（避免在别人的构图上盖章）；
  字幕、进度条、顶部分段点、AI 合规标识仍由管线叠加——横屏布局见下

## 横屏（16:9）布局适配

参考 vLLM 官方横屏视觉，竖屏参数不能硬套（首渲实测踩过的坑）：

| 项 | 竖屏（1080×1920） | 横屏（1920×1080） |
|---|---|---|
| 字号折算 | 50 × W/1080 | 50 × **H**/1080（按宽折算会到 89px，直接压过底边裁字） |
| 字幕锚点 | y = 0.856H（1645/1920） | y = **0.79H**（两行字幕底边 ≈ 0.79H+164，给进度条让位） |
| 合规标识 | 右下（进度条上方） | **右上角**（底部被字幕带占住，右下会盖住高亮词） |
| 进度条 | y = 1868（写死） | y = H−52（写死 1868 会掉到画布外整条消失） |
| 新建项目 | `size:[1080,1920]` | brief 里 `orientation:"landscape"` → `size:[1920,1080]` + 主题默认 vllm-tech |

全部走 `runtime.type_scale()`（竖屏恒等于 1.0，竖屏坐标与旧版逐像素一致）。

## fx 模板（skills/shortvideo/tools/fx_templates/）

| 模板 | 画面 | 适用镜头 |
|---|---|---|
| `pixel-title` | 细网格底 + 顶栏元信息（角标/面包屑/版本/呼吸灯）+ 像素矩阵组装 + 中型标题裁切显形 + 三枚规格条 + 漂浮粒子/扫描线 | hook / 定场 |
| `day0-card` | 中型标题 + 右侧数据卡×2 + 4 行要点（标题/说明/状态徽标）+ 底部进度分段 + 微粒子；要点兼容旧纯文本格式 | 规则/原理（要点清单） |
| `metric-count` | 中等主数 tabular 卷动 + 自绘迷你折线（终点脉冲）+ 2×2 指标卡 + 微粒子 | 硬数据镜头 |

设计密度原则（2026-11 用户对比官方视频后的反馈）：**字号降一档、每帧元素翻倍**——
顶栏元信息、角标、状态徽标、数据卡、底部分段进度都是常驻元素；微动效（漂浮粒子、
呼吸灯、扫描线、自绘折线）全部是 `t` 的解析函数，逐帧确定。

## 清晰度与分辨率档位

- **超采样**：fx 帧按 DPR=2 截图（1080p 设计 → 物理 3840×2160），LANCZOS 缩回目标
  尺寸——小字抗锯齿的主要来源；单帧预览 DPR=1（快）
- **导出分辨率档**（导出面板可选，按项目画幅方向自动取宽高）：
  | 档 | 横屏 | 竖屏 | 说明 |
  |---|---|---|---|
  | 项目规格 | 1920×1080 / 1080×1920 | 同左 | 默认，CRF 18 |
  | 2K | 2560×1440 | 1440×2560 | 直接缩用 dpr2 帧缓存，不重截 |
  | 4K | 3840×2160 | 2160×3840 | 与 dpr2 缓存 1:1，零重截零缩放 |
  2K/4K 档 fx 超采样自适应降为 DPR=1（原生已够细，避免物理 5K/8K 白费）；
  帧缓存带 meta.json 记录物理分辨率，跨档位导出时物理尺寸不足才重截。
- **编码**：make.py 默认 CRF 18（20 会糊掉细线和粒子，对比实测后下调）
- 模板头部右侧预留 24vw 给平台 AI 标识，模板元素不与之打架

模板元数据在 `fx_templates/templates.json`（id / 名称 / 参数默认值 / 适用说明），
参数用 `{{KEY}}` 占位，`htmlfx.py gen --template … --set '{"TITLE":…}'` 填充。

## AI 生成（剪辑台 → 动效面板 → AI 生成）

- 端点：`POST /api/fx/ai {slug, shot, brief, dur}`
- 系统提示词写死契约（确定性 seek / 禁 rAF / 设计 token / 动效词汇表），
  生成后**立即截 t=0.2 一帧冒烟**：契约坏在这一步就报 502，不等导出才发现
- LLM 未配置时按钮禁用并如实标「模板模式」，与工作台"规则模式"同一哲学
- 生成结果就是普通 fx.html，用户可以在面板里继续改参数重渲，或手工编辑文件

## 编辑器集成

- 检查器「镜头类型」新增 **动效（HTML）**；选中 fx 镜头时"画面文字"区变成动效面板：
  模板下拉 + 参数表单 + 重渲按钮 + AI 一句话生成 + 单帧预览
- 画布按项目 `size` 等比缩放（横屏项目自动变 16:9）
- 导出预设：`按项目规格`（横屏项目出 1920×1080）/ 快速预览（竖 720×1280 / 横 1280×720）

## 自检

```bash
.venv/bin/python skills/shortvideo/tools/shortvideo/htmlfx.py --selftest
# PASS: htmlfx 自检 3 帧 / 613ms（chrome=Google Chrome）
```
