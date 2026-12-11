
## 默认配音（2026-11-09 定稿，用户拍板）

- **引擎**：`engine: "fish"`（FishSpeech 本地克隆），全局默认已改，content.json 不写 voice 字段即走此引擎
- **音色**：小智台湾腔女孩（`assets/xiaozhi_tw.wav` + 专属 ref_text）
- **服务**：`fish-speech/start_server.sh` 一键启动（127.0.0.1:8080），渲染前确认健康
- **注意**：FishVoice 曾因缺 import 静默降级 edge——引擎降级必须在日志里显式报错并终止构建（待办：把 except 分支改成 raise）
- 字幕数字阿拉伯化（`arabize_numbers`，已接入 sanitize）、断句只用逗号句号、48kHz/-14LUFS
