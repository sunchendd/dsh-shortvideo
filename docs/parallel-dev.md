# 并行开发与 Git 管理约定

> 背景：多个 AI 会话（或人 + 会话）同时开发这个仓库。曾经两个会话各自在
> 工作树上直接改 `media.js`，一个会话从编辑器缓冲保存旧版本，把另一个会话
> 刚写好的功能整个覆盖掉。本约定就是为了不再发生这种事。

## 核心原则

**一个会话 = 一个 worktree = 一个分支 = 一个端口。**
主干（main）只进通过验证的提交，随时可以发布。

## 1. 用 git worktree 做目录隔离（不要共享同一个工作树）

git worktree 把同一个仓库 checkout 成多个独立目录，各自分支互不覆盖：

```bash
# 在主目录里执行：给新会话开一个独立工作目录 + 分支
git worktree add ../dsh-shortvideo-<特性名> -b feat/<特性名>
cd ../dsh-shortvideo-<特性名>
```

- 主目录 `~/Desktop/dsh-plugins/dsh-shortvideo` 留给 main：DSH 短视频入口
  （8099）从这里起，永远跑稳定版。
- 每个并行会话只在自己 worktree 目录里改代码。
- worktree 不会带 `.venv`（被 ignore）：复用主目录解释器
  `PY=../dsh-shortvideo/.venv/bin/python ./verify.sh`，或各自 `uv venv .venv`。
- 收工合并：`git checkout main && git merge feat/<特性名>`，有远端时走
  push + PR。合并后 `git worktree remove ../dsh-shortvideo-<特性名>`。

## 2. 提交纪律

- **小步提交**：每完成一个可验证的小步就 commit，别让工作成果长时间裸奔
  在工作树上（覆盖事故只发生在未提交状态）。
- commit message 用 `feat:/fix:/style(ui): ` 前缀，一句话说清做了什么。
- **不要盲目 `git add -A`**：先 `git status` 看清单，确认没有别人的半成品；
  只 `git add` 自己改的文件。同文件混入别人改动时用 `git add -p` 按块挑。
- 合并进 main 前：`./verify.sh --no-slow` 过了再合。

## 3. 热点文件的冲突面

`ui/app/media.js`、`ui/app/media.html`、`ui/preview.py` 是人人都要碰的
热点文件，约定：

- **动手前先看一眼**：`git log --oneline -5` + `git diff HEAD` 确认别人是否
  刚动过你要改的区域。
- **大功能新开文件**：比如新页面逻辑放 `ui/app/xxx.js`，HTML 里只加一行
  `<script>`、服务端新接口集中放自己一段，把冲突面压到最小行数。
- 真冲突时，合并以「**两边的功能都还在、都过验证**」为准，不是以"谁改得
  多听谁的"为准；解决后把对方的验证用例也跑一遍。

## 4. 服务与验证隔离

- 自己端口起服务：`./sv app --port 810x`（8100 起，**8099 是 DSH 入口，
  别占**）。改了 `ui/preview.py` 才需要重启；`ui/app/*` 静态文件刷新即生效。
- 验证：`./verify.sh` 可并行跑，慢门禁用 `--no-slow`；界面自检（selftest）
  用固定端口，多个会话同时跑时错开。
- UI 自动化用 Playwright 打自己端口的服务，别打 8099。

## 5. 事故复盘记录

- 2026-11-06：素材库文件夹功能写入后，被并行会话的编辑器缓冲保存覆盖丢失
  过一次（幸好有 grep 巡检发现）。此后：所有会话开工前先建 worktree，
  work 收尾立刻 commit。
