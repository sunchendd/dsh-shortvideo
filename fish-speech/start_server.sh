#!/bin/bash
# FishSpeech TTS 服务一键启动（小智台湾腔配音依赖）
# 用法: ./start_server.sh   （模型已在 checkpoints/fish-speech-1.5/）
cd "$(dirname "$0")"
if curl -s --max-time 3 -o /dev/null -w "%{http_code}" http://127.0.0.1:8080/v1/health 2>/dev/null | grep -q 200; then
  echo "[fish] 服务已在运行"; exit 0
fi
nohup .venv/bin/python -m tools.api_server \
  --listen 127.0.0.1:8080 \
  --llama-checkpoint-path "checkpoints/fish-speech-1.5" \
  --decoder-checkpoint-path "checkpoints/fish-speech-1.5/firefly-gan-vq-fsq-8x1024-21hz-generator.pth" \
  --decoder-config-name firefly_gan_vq \
  > /tmp/fish_api.log 2>&1 &
for i in $(seq 1 30); do
  sleep 3
  CODE=$(curl -s -o /dev/null -w "%{http_code}" --max-time 3 http://127.0.0.1:8080/v1/health 2>/dev/null)
  [ "$CODE" = "200" ] && { echo "[fish] API UP (127.0.0.1:8080)"; exit 0; }
done
echo "[fish] 启动失败，日志："; tail -10 /tmp/fish_api.log; exit 1
