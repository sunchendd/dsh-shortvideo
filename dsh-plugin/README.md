# dsh-plugin：在 DSH 侧边栏里打开短视频工作台

这个目录是给 DeepSeek Harness 用的插件源码，让工作台有一个**侧边栏入口**，
点开就在 Harness 窗口里用 —— 不需要记 IP 和端口。

## 它做了什么

| 半边 | 职责 |
|---|---|
| 宿主 `index.js` | 按需拉起编辑器进程（`ui/preview.py`）；把 `/shortvideo/*` 反代到它；提供 `/api/shortvideo` 动作路由和 `shortvideo` 工具 |
| 浏览器 `client.js` | 侧边栏一项「视频工作台」，页面就是工作台本身（同源 iframe 铺满），没有跳出去的出口 |

**为什么是反代而不是直接嵌 `http://host:8099`**：Harness 常常是通过隧道或端口映射打开的，
浏览器里的 `127.0.0.1:8099` 指的不是同一台机器；同源反代之后，工作台跟着 Harness 走，
隧道、反向代理、HTTPS 都自动继承。

反代会把文本资源里以引号/括号开头的 `/api/`、`/files/`、`/app/`、`/batch` 重写成带前缀的形式；
`<video>` 的 Range 请求原样透传，mp4 可以拖动进度条。

## 装（macOS，本机推荐路径）

仓库与本插件在 `/Users/sunchendong/Desktop/dsh-plugins/dsh-shortvideo`，`DSH_HOME=/Users/sunchendong/.dsh`。

1. **先跑通仓库主链路**（一次即可，主链路 = 仓库直跑 + 插件反代，见架构报告 §6.3）：

   ```bash
   cd /Users/sunchendong/Desktop/dsh-plugins/dsh-shortvideo
   ./install.sh          # 建仓库 .venv + Pillow/edge-tts/imageio-ffmpeg + 字体检查 + 冒烟
   ./verify.sh           # 全仓门禁
   ./sv                  # 手动开剪辑台：http://127.0.0.1:8099（Ctrl-C 停）
   ```

2. **把插件装进 desktop profile**（macOS 的 GUI 跑 desktop profile；CLI 禁止管理该 profile，
   所以用「脚本准备 + 用户重启」的方式，与 dsh-plugins/scripts/activate-desktop.sh 一致）：

   ```bash
   PROFILE=$HOME/.dsh/profiles/desktop
   # ① dependencies 加一行（幂等，已存在则跳过）
   node -e '
     const fs = require("fs"); const p = process.argv[1] + "/package.json";
     const j = JSON.parse(fs.readFileSync(p, "utf8"));
     j.dependencies ??= {};
     j.dependencies["@local/dsh-shortvideo"] =
       "link:/Users/sunchendong/Desktop/dsh-plugins/dsh-shortvideo/dsh-plugin";
     j.dsh ??= {}; j.dsh.profile ??= {}; j.dsh.profile.bundles ??= [];
     if (!j.dsh.profile.bundles.includes("@local/dsh-shortvideo"))
       j.dsh.profile.bundles.push("@local/dsh-shortvideo");
     fs.writeFileSync(p, JSON.stringify(j, null, 2) + "\n");
   ' "$PROFILE"
   # ② 物化 link
   pnpm --dir "$PROFILE" install
   # ③ 用户自己退出并重开 DeepSeek Harness（⌘Q → Dock 重开），刷新后侧边栏出现「短视频」
   ```

   会话/脚本**绝不 kill 或重启 Harness 进程**；重启时机归用户。

3. Linux / web profile 仍可用 CLI（原路径保留）：

   ```bash
   dsh plugin --profile web add link:/path/to/this/repo/dsh-plugin
   ```

   `dsh plugin add` 会把这个包同时写进 profile 的 `dependencies` 和 `dsh.profile.bundles`，
   然后重启 web 服务（systemd：`sudo systemctl restart dsh-web.service`，或
   `python3 /root/.dsh/dsh-web-restart.py`），再刷新浏览器页面。

## 配置

`cordis.patch.yml` 里的字段（都有开箱即用的默认值）：

```yaml
# repo 默认自动探测：插件在仓库 dsh-plugin/ 里，index.js 用 import.meta.url 上两级
# 得到仓库根（link: 安装后 symlink 被 realpath 解析，探测结果仍是真实仓库路径）。
# 仅在插件被挪出仓库时才需要显式指定：
# repo: /Users/sunchendong/Desktop/dsh-plugins/dsh-shortvideo
port: 8099                   # 编辑器监听端口，只在 127.0.0.1 上，外部一律走反代
# python: /Users/sunchendong/Desktop/dsh-plugins/dsh-shortvideo/.venv/bin/python
# 不填则自动挑一个「能 import PIL 且（有 imageio_ffmpeg 或系统 ffmpeg）」的解释器；
# macOS 上 ./install.sh 建好的仓库 .venv 优先命中。
```

服务不会随 Harness 启动：第一次有人打开 `/shortvideo/*` 时才拉起，进程 detached，
日志写在 `$DSH_HOME/shortvideo/server.log`（本机即 `/Users/sunchendong/.dsh/shortvideo/server.log`）。

## 验证

```bash
# 反代是否通（在 Harness 的 GUI 端口上，同源；本机 GUI 地址以实际为准）
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:<gui-port>/shortvideo/api/projects

# 动作路由
curl -s -X POST http://127.0.0.1:<gui-port>/api/shortvideo \
  -H 'content-type: application/json' -d '{"action":"status"}'
# status 返回的 repo 字段应等于真实仓库路径
```

直连服务本体也可以单独验（不经过插件）：

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8099/api/projects
```

侧边栏里点「短视频」应该看到完整的片库与剪辑台，**就在 Harness 窗口里**，地址栏一直是 Harness 的地址。
面板里没有"新窗口打开""复制链接"这类按钮，iframe 也不允许弹出窗口或改写顶层地址
（`sandbox` 只给 `allow-scripts allow-same-origin allow-forms allow-modals allow-downloads`）。

## 排查

| 症状 | 首查 |
|---|---|
| 侧边栏没有「短视频」 | 重启是否真的发生（⌘Q 非关窗）；`~/.dsh/profiles/desktop/package.json` bundles 是否含 `@local/dsh-shortvideo`；`node_modules/@local/dsh-shortvideo` symlink 是否指向仓库 `dsh-plugin/` |
| 面板开了但 503 JSON | `tail ~/.dsh/shortvideo/server.log`；`POST /api/shortvideo {"action":"status"}` 看 repo/installed；缺依赖就先跑仓库 `./install.sh` |
| 端口 8099 被占 | `lsof -nP -iTCP:8099 -sTCP:LISTEN`；杀占用进程，或改 cordis.patch.yml `config.port` 后重启 DSH |
| 页面白屏/样式丢失 | `curl -s http://127.0.0.1:<gui-port>/shortvideo/app/ \| head`：链接应带 `/shortvideo` 前缀 |

## 已知边界

- 反代只处理 `/api/`、`/files/`、`/app/`、`/batch` 四个前缀；如果以后编辑器新增了别的
  绝对路径入口，要同步加到 `index.js` 的 `REWRITE_PREFIXES`。
- 反代路由本身不额外做鉴权，安全性依赖 Harness 的监听地址（默认只绑回环）。
  要暴露到公网时，先在 Harness 前面加一层反向代理与鉴权。
- 插件只管"把工作台打开"；导出、质检等重活仍然由编辑器自己的流水线完成。
