# 横屏 1920×1080 信息密度设计规格（deck v3）

> 适用：`topics/deck.py` 全部 kind 的横屏化与新增。坐标系 1920×1080，`ts()=H/1080=1.0`，下述 px 直读。颜色/字号 token 唯一出处 `runtime.py`，语义边界与"三处一致"遵守 `visual-system.md`；动效遵守 `motion-choreography.md`（入场 ease-out、位移 ≤8px、stagger ≤80ms、每镜一个签名动效）。新 kind 依旧注册进 `_KINDS`，未知名回退 `_big`。

## A. 横屏 16:9 网格系统

- **安全边距 96px**（四边；横屏平台裁切比竖屏宽，GUTTER 72 不够）。
- **12 列栅格**：内容宽 1728 = 12×122 列宽 + 11×24 gutter；第 i 列 x = 96+i×146；跨 s 列宽 = 122s+24(s−1)。行栅格基线 24px；diagram/swimlane 另吸附 92px 行。
- **纵向分区**：标题区 y96–200（kicker 24px BRAND.500 + 主标题单行，左对齐 x96，≤8 列宽）；内容区 y216–744（高 528）；注脚区 y744–792（note 24px DIM 左对齐一行）；y≥800 字幕禁区（caption 锚 0.80H=864，两行字幕上缘约 800）。
- **多栏规则**：对称 2 栏=6/6（各 852）；非对称默认 **8/4**（主 1144 + 侧 560）或 7/5（974+706）；3 栏=4/4/4（各 560）。相邻镜头禁同栏型（Variance Mandate）；50/50 只留给 compare 的对抗语义。
- **间距刻度**：沿用 SPACE 8/16/24/40/64/96；栏 gutter 24、卡内 padding 24、图标-文字 16、表格行间 12。
- **标题字号**：默认 88（h2）、短标题上限 104（h1），超宽自动缩（复用 `_fit_size`，下限 64）。

## B. 横屏字号阶梯

原则：竖屏字号按 240px 信息流缩略图"抢眼"校准；横屏是全屏沉浸观看，按"可读"校准，整体 ×0.72~0.76，**省出的纵向空间就是表格/图表/多栏的预算**。

| token | 竖屏 | 横屏 | 缩幅 | 用途 |
|---|---|---|---|---|
| mega | 208 | 152 | −27% | stat 巨数 |
| display | 172 | 120 | −30% | big 单行大字 |
| h1 | 144 | 104 | −28% | 标题上限 |
| h2 | 120 | 88 | −27% | 默认标题 |
| h3 | 100 | 72 | −28% | 分区题 / 图表结论数 |
| lead | 68 | 52 | −24% | 引文 / 结论行 |
| body | 58 | 44 | −24% | 正文默认 |
| label | 48 | 36 | −25% | 图例 / 卡片小标 |
| caption | 40 | 30 | −25% | 轴 / 数据标签 |
| note(=micro) | 32 | 24 | −25% | 注脚 / 端口标签 |

**可读性数学**：6 寸 20:9 手机横屏满屏，1080px ↔ 屏短边 62.4mm → 1px≈0.058mm；30cm 观看距离下 1px≈0.66 角分。20/20 视力分辨极限 1 角分，扫读正文要求笔画（CJK 黑体 ≈ size/12，见 visual-system §8）≥1.5 角分 ⇒ **正文下限 28px**（≈屏高 2.6%）；辅助注脚下限 24px；**<20px 禁止承载信息**。口播字幕不动：`scenes.caption` 横屏 44px ≈ 屏高 1/25，正是广播字幕惯例。table/chart 内文字可自适应收缩，地板 24。

## C. 新增版式（7 种 kind）

全部遵守 deck2 纪律（无圆角面板堆叠、左对齐、单强调色）；绘制前先算总高，超内容区 528 即 raise（§9.3 教训：静默溢出比报错危险）。

**1. table 数据表**——参数对比 / 速查。
构成：内容区画 1728 宽表：表头行高 56（label 36 BRAND.500，底 2px BRAND.500 线），数据行高 ≤64、≤7 行；斑马纹偶数行 INK.800 alpha0.5；高亮行 BRAND.700 实填+首格字 INK.0；文本列左对齐、数值列右对齐等宽数字。
schema：`{"kind":"table","columns":[{"k":"模型","w":4},{"k":"P99","w":2,"align":"r","unit":"ms"}],"rows":[{"cells":["…","38"],"hl":false}],"note":""}`（w=跨列数，总和 12）
动效：表头 0s 淡入，行自上而下 stagger 80ms，高亮行最后压入。
关系：复用 bars 的峰值强调；bars 保留给"比例感"，多维属性归 table。

**2. chart 图表（subtype: area / donut，一 kind 两面）**——趋势与构成。
area 构成：绘图区 1160×440 @x96,y240；横向 4 条网格线 1px INK.600 alpha0.6（禁纵向网格与外框）；折线 4px BRAND.500 + 线下 12% alpha 面积；只标首/尾/峰值 3 个数据标签（caption 30，端点外 8px）；结论数 h3 72 AMBER.500 放右上；x 轴标签 ≤8 个。
donut 构成：环心 x640,y480，外径 220/内径 140；≤5 段（超出并入"其他" INK.550），段色按 BRAND.500→BRAND.600→STATE.500→AMBER.500→GREEN.500 取；中心总值 h3 72 + 标签 label 36；图例右栏 x1320 宽 504（16×16 色块+名称 label 36+百分比右对齐）。
schema：`{"kind":"chart","subtype":"area|donut","series":[{"name":"","points":[…]}],"labels":["Q1"…],"items":[{"name":"","v":38}],"center":{"v":"","t":""},"unit":"%","peak":5}`
动效：area 折线沿 x 生长 1.6s ease-out、峰值标签最后 pop；donut 各段按占比扫角（共 1.8s）、图例 stagger 80ms。
关系：复用 bars 的 reveal/_ease；新增轴与标签系统。**象限散点不做**（标注密度低、拥挤难控）。

**3. diagram 模块图**——架构 / 数据流。
构成：吸附 12 列×92px 行（内容区 5 行）；节点=直角块（圆角 4px）INK.900 填 + 1.5px INK.600 描边，结论节点换 BRAND.500 2.5px 描边；节点内名称 body 44 INK.50 + 右上规格角标 note 24 BRAND.500；连线曼哈顿走线 3px BRAND.500，端口 8×8 方点，边标签 note 24 装 INK.950 alpha0.85 小胶囊。
schema：`{"kind":"diagram","nodes":[{"id":"a","t":"Encoder","col":0,"row":1,"w":3,"h":1,"tag":"7B"}],"edges":[{"from":"a","to":"b","label":"KV"}]}`
动效：节点按拓扑序 fade+上移 8px（80ms 步进），连线沿路径生长 0.4s/条。
关系：flow 是其单列退化特例（保留）；diagram 接管网状结构。

**4. kpi 指标盘**——一屏 3/4/6 个指标。
构成：3 栏 1~2 行，单行卡高 528、双行各 252；卡间 1px INK.600 竖分隔线（不画卡片框）；卡内自上而下：指标名 label 36 DIM → 数值 h1 104/h2 88 INK.0（滚动计数）→ 单位 label 36 DIM → 环比行 ▲/▼+delta caption 30，颜色只按语义：正向 GREEN.500、负向 STATE.500、中性 INK.300。
schema：`{"kind":"kpi","items":[{"t":"P99","v":"38","unit":"ms","delta":-12,"suffix":"%","good":false}],"cols":3}`
动效：数字复用 stat 的 count（60% 起跳），卡间 stagger 120ms。
关系：stat 多实例化；compare 留给双方对抗。

**5. iconcallout 图标要点**——机制归因 / 三要素。
构成：3 栏（4/4/4）或 2×2；每格 96×96 图标 + 右侧标题 body 44 INK.50、说明 caption 30 INK.300（两行截断）；格间 gutter 24，无框。图标库 12 个起步：gear/drop/bolt/chip/db/shield/clock/arrow-up/arrow-down/eye/scale/lock。
schema：`{"kind":"iconcallout","items":[{"icon":"gear","t":"","d":""}]}`
动效：图标 pop 0.3s 先行，文字延 80ms。
关系：cards 的图标版（序号→符号语义）；cards/list 保留纯文字场景。

**6. split 主侧栏**——一个主角 + 配角要点。
构成：左 8 列（1144）单主角：mega 152 数字（复用 stat 计数）或大符号/色块；右 4 列（560）3~5 条要点：标题 body 44 + 说明 caption 30，条间 1px INK.600 分隔线（上下距 12），右栏顶部 2px BRAND.500 短横线起头。
schema：`{"kind":"split","ratio":"8/4","left":{"mode":"stat","v":"70","unit":"%","t":""},"right":{"items":[{"t":"","d":""}]}}`
动效：左侧 0s 砸入（签名动效），右栏 stagger 80ms，全出后右栏细扫线一次。
关系：非对称版 compare（design-taste 禁恒等对称）；compare 只留"对抗/翻倍"。

**7. quote 引用卡**——权威论断 / 论文结论。
构成：装饰引号字形 240px BRAND.500 alpha0.15 @x96,y216（几何画，禁 emoji）；引文 lead 52 INK.50，measure ≤900px（≈17 字/行，≤3 行），关键词下划线 6px AMBER.500（`highlight_bar`）；来源行底部：2×24px BRAND 短横 + note 24 INK.300（出处+年份）。**禁左侧竖色条**（anti-slop）。
schema：`{"kind":"quote","text":"","source":"","hl":["关键词"]}`
动效：引号淡入→引文逐行 fade→下划线扫出 0.8s。
关系：big 的引语变体。swimlane 暂缓（=diagram 网格特例，先用 diagram+steps 覆盖）。

## D. 元素级细节

- **图标几何（Pillow）**：统一 96px 视框，4× 超采样后缩小抗锯齿；优先描边不实心（线宽 6px、`joint="curve"` 圆角拐点）；齿轮=12 齿 polygon 环+中心 24px 圆孔；水滴=两段 arc+底圆 pieslice 拼合；闪电=7 点 polygon；箭头=矩形杆+三角头；芯片=方框+四边引脚线+内框。描边色 BRAND.500（结构语义）或 INK.400（次级图形），同色 12% alpha 填底；STATE/GREEN 只给升/降/达标；AMBER.500 每屏一处给"当前项"。
- **图表规范**：条形零基线（必须从 0 起）；折线可截断但必须画断轴符；网格只留横向 4~5 条 1px INK.600 alpha0.6；数据标签只标首/尾/极值，其余靠轴读；每图必有 unit（轴端或数值后缀），无单位不上屏；峰值/结论唯一强调色，其余系列 INK.300/400。
- **fx 通道（HTML→Chrome 截帧，dpr=2@1920）**：适合——流光/粒子/辉光氛围层、canvas 数据动画、3D 透视卡片、CSS 排版 Kinetic；**不适合**——承载必读正文（qa 字幕检测管不到、且与 Pillow 版式两套排版语言）、同帧内与 Pillow 元素混拼、依赖 hover 的状态、>8s 无限循环。fx 帧仍须过边距/luma 检查。

## E. 反模式清单（一条一句判定）

1. 清单类一屏要点 >4 条 → 拆镜。
2. 图表/数字无单位或无基准（"提升 3 倍"没说相对什么）→ 不上屏。
3. 图标删掉不影响理解（不承载语义）→ 删。
4. 用单侧色条/胶囊当层级 → 换全边框或 1px 分隔线。
5. 三张同尺寸同权重卡片并列 → 改 8/4 密度或 kpi 行。
6. 表格 >7 行 → 拆镜或转 chart。
7. 一镜 >2 种强调色 → 中性说话，强调只给结论。
8. 字 <24px 承载信息 → 禁（<20 绝对禁）。
9. 全点数据标签 → 只标首/尾/极值。
10. 圆角面板套圆角面板 → 直角 + 细线（deck2 纪律）。
11. 一屏文字 >40 字且无结构 → 转 cards/quote/table。
12. 相邻镜头同栏型同构图 → 违反 Variance Mandate，换栏型。
