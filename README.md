# dsh-shortvideo

# 一句话，一条片，两分钟，零成本。

**你想做短视频，但不想学剪辑、不想买 GPU、不想一条一条等渲染。**
这个工作台就是干这个的：你出选题，剩下的交给我们——写脚本、配音、做画面、
配封面、查质量，交到你手上的就是一条**能直接点发布的成片**。

![成片演示](docs/screens/demo.gif)

<sub>↑ 这不是 demo 素材，是工作台产出的一条真实成片：五段式分镜、逐词字幕、配乐，全自动。
想看带声音的完整成片（1080p / 48 秒）->[点这里](examples/out/gb10-promo/gb10-promo.mp4)</sub>

## 先说结果

| | 以前 | 现在 |
|---|---|---|
| 做一条 60 秒讲解片 | 2~4 小时 | **约 2 分钟** |
| 需要的设备 | 高配电脑 + 付费软件 | **随便一台笔记本，0 元** |
| 画质不稳、封面糊、没 AI 标注被限流 | 自己踩坑才知道 | **13 道自动检查，不合格不许出门** |
| 配套的封面、图文、标题 | 手工另做 | **一次性给全，发就行** |

每一行都是仓库里实测出来的数字，怎么测的写在[这里](docs/award-intro.md)。

## 四张图看懂你会怎么用它

<table>
<tr>
<td width="50%"><img src="docs/screens/studio.png" alt="极简工作室"></td>
<td width="50%"><img src="docs/screens/media-new.png" alt="完整工作台"></td>
</tr>
<tr>
<td align="center"><sub><b>① 说一句话</b>：输入你的选题，选免费出片或 AI 视频</sub></td>
<td align="center"><sub><b>② 挑素材剪一剪</b>：剪映式粗剪、拖拽裁剪，一句话搞定</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/screens/editor-new.png" alt="剪辑台"></td>
<td width="50%"><img src="docs/screens/boardview.png" alt="看板"></td>
</tr>
<tr>
<td align="center"><sub><b>③ 精修</b>：不满意？说"第2镜改成3秒"就改</sub></td>
<td align="center"><sub><b>④ 验收</b>：盯进度、看成片、挑封面、决定发不发</sub></td>
</tr>
</table>

<sub>你要做的只有两件事：**出选题、做决定**。中间所有苦活，都是工作台的。</sub>

## 现在就能试，三行命令

```bash
git clone https://github.com/sunchendd/dsh-shortvideo.git
cd dsh-shortvideo && ./install.sh
sv      # 浏览器自动打开工作台
```

不需要显卡、不需要付费账号。第一条片输进你自己的选题试试——
**两分钟后回来，你会回来点 star 的。**

## 谁该用它

- **自媒体 / 知识博主**：日更不再靠肝。钩子、节奏、封面这些"玄学"，工作台按爆款标准自动把关
- **企业市场 / 运营**：批量出内容 + 质量稳定，两条鱼与熊掌这次可以兼得；A/B 封面数据自动记账
- **课程 / 科普作者**：把知识讲清楚是它的看家本领——数字对不对、口播念没念，机器替你检查
- **想试试 AI 干活的人**：这里是"人只出决策、AI 包办工序"的完整体验，免费

## 常见疑问，直说

**免费路线真的一分钱不花？**
真的。画面是程序算出来的，配音走本地或免费引擎，全流程没有付费 API。
想要实拍质感的镜头再切 AI 视频引擎，按量付费，花不花自己定。

**质量靠什么保证？**
13 道自动检查：钩子够不够抓人、画面空不空、封面缩略图里能不能看清、
有没有按平台要求标 AI 配音、标题超没超字数……不合格的片子根本出不了门。
而且我们敢把"预览和成片差 0.2 秒"这种细节写在界面上——工具不忽悠你，片子才不忽悠观众。

**我不会写脚本怎么办？**
五套现成的叙事模板（讲解 / 对比 / 清单 / 深挖 / 复盘），填空就行；
还带六位"AI 员工"——创意总监、美术指导、短视频大师……选题丢给他们打分
（各自的职责定义见 [docs/architecture.md](docs/architecture.md)）。

**和剪映有什么不同？**
剪映给你工具，你要会干活。这里给你**结果**：脚本、配音、画面、封面、质检
一条龙，你只验收。顺便，它还能被 AI Agent 直接调用，全自动批量生产。

**我要会编程吗？**
不用。全程点界面、说人话。会终端的话，`sv new "选题"` 一行命令开一条片，更爽。

## 想看门道的

架构、回归测试、LLM 桥、诚实边界声明，这些给工程师和评审看的内容都在
[docs/architecture.md](docs/architecture.md)；创新点与实测数据在
[docs/award-intro.md](docs/award-intro.md)；点开就能照着做的操作手册在
[docs/user-guide.md](docs/user-guide.md)（含全部截图）。

装了 [DeepSeek Harness](https://github.com/deepseek-ai) 的，一行命令进侧边栏：
`dsh plugin --profile desktop add link:$(pwd)/dsh-plugin`。

## 许可

MIT —— 随便用，商用也行。
