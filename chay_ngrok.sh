#!/usr/bin/env bash
# Dùng cho VPS Linux (dịch vụ phucan-ngrok): mở đường hầm ngrok cố định tới bot.
cd "$(dirname "$0")"
D=$(grep -m1 '^NGROK_DOMAIN=' .env | cut -d= -f2- | tr -d "\r\"' ")
if [ -z "$D" ]; then echo "Thiếu dòng NGROK_DOMAIN=... trong .env"; sleep 60; exit 1; fi
exec ngrok http --url="$D" http://127.0.0.1:8000 --log stdout
