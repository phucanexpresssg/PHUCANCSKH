#!/usr/bin/env bash
# VPS Linux: lấy bản bot mới nhất và khởi động lại.  Chạy: bash /opt/phucan-bot/cap_nhat.sh
set -e
cd /opt/phucan-bot
git fetch -q origin main && git reset -q --hard origin/main
.venv/bin/pip install -q --disable-pip-version-check -r requirements.txt
chmod +x chay_ngrok.sh
systemctl restart phucan-bot phucan-ngrok
echo "=== XONG: bot đã chạy bản mới nhất ==="
