# @local/dsh-board · 视频看板（只读）

人 ──对话──> DSH agent ──文件+CLI──> 视频工作台插件（流水线）
                                    └── 本插件：侧边栏「视频看板」（只读看板）

## 它是什么

- 侧边栏一个入口：`/boardview/app/board.html`——项目 × 五道工序灯、成片在线播放、
  封面条、agent.log 实时 tail、门禁报告。**纯 GET、零操作**。
- 复用同一条 shortvideo 后端（默认 8099）。后端没跑时本插件会以 **SV_VIEWER=1
  只读模式**兜底拉起（绝不杀已占用端口的进程——那是视频工作台插件 / `sv app` 的领地）。
- 只读闸：`SV_VIEWER=1` 下后端所有 POST 返回 403，制作物理上只能走 DSH agent。

## 安装

```bash
dsh plugin --profile <name> add link:$(pwd)/dsh-plugin-board
```

（desktop profile 由 Electron 应用管理：在应用内插件市场/设置里添加，或按
`~/.dsh/profiles/desktop/package.json` 的 dependencies + dsh.profile.bundles 手工挂。）

## 制作端（agent）

```bash
sv status            # 五道工序状态
sv run <slug>        # 缺哪步跑哪步，日志写 out/<slug>/agent.log
sv report <slug>     # 人话门禁报告 → out/<slug>/report.md
```

细节见仓库 `docs/user-guide.md` 与 `skills/shortvideo/SKILL.md` 的「Agent 交互」节。

## 发版前必跑（事故防线）

```bash
node tools/host-sim.mjs   # 9 项断言：textual rewrite / 二进制 / 405 / down 兜底
```

2026-11-08 事故：index.js 重写丢了模块级函数，textual 路径 ReferenceError 未捕获，
把 DSH 宿主打崩。此后任何 index.js/client.js 改动，先过这个模拟测试再发。
