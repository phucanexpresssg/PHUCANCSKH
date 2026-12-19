#!/usr/bin/env bash
# Cài bot Phúc An lên VPS Linux (Ubuntu/Debian). Chạy bằng root:  bash cai_linux.sh /root/chuyen_may.zip
# Chạy lại nhiều lần không sao (cập nhật bản mới, giữ .env và dữ liệu).
set -euo pipefail
DIR=/opt/phucan-bot
ZIP="${1:-/root/chuyen_may.zip}"
REPO=https://github.com/phucanexpresssg/PHUCANCSKH.git
say() { echo; echo "=== $* ==="; }

[ "$(id -u)" = 0 ] || { echo "[LOI] Hãy đăng nhập bằng tài khoản root."; exit 1; }
command -v apt-get >/dev/null || { echo "[LOI] VPS không phải Ubuntu/Debian. Báo người cài bot."; exit 1; }
export DEBIAN_FRONTEND=noninteractive

say "[1/7] Cài phần mềm cần thiết"
apt-get update -q
apt-get install -y -q git python3 python3-venv python3-pip unzip curl ca-certificates fonts-dejavu-core fonts-noto-core
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || { echo "[LOI] Python quá cũ (cần 3.10 trở lên). Nhờ Vietnix cài lại Ubuntu 22.04 hoặc 24.04."; exit 1; }
timedatectl set-timezone Asia/Ho_Chi_Minh 2>/dev/null || true
MEM=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
if [ "$MEM" -lt 3500 ] && [ -z "$(swapon --show)" ]; then
  echo "RAM ${MEM}MB: tạo thêm 2GB bộ nhớ ảo (swap) cho trình duyệt Vexere"
  { fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile \
    && echo '/swapfile none swap sw 0 0' >> /etc/fstab; } || echo "[CHU Y] Không tạo được swap"
fi

say "[2/7] Tải bot từ GitHub"
if [ -d "$DIR/.git" ]; then
  git -C "$DIR" fetch -q origin main && git -C "$DIR" reset -q --hard origin/main
else
  git clone -q "$REPO" "$DIR"
fi
cd "$DIR"

say "[3/7] Dữ liệu từ máy cũ"
if [ -f "$ZIP" ]; then
  unzip -o -q "$ZIP" -d "$DIR"
  # hồ sơ trình duyệt của Windows không dùng được trên Linux (phiên Vexere nạp lại ở bước 6)
  rm -rf "$DIR"/data/vexere_profile*
  mv "$ZIP" "$ZIP.da_cai"
  echo "Đã giải nén $ZIP"
else
  echo "[CHU Y] Không thấy $ZIP (bỏ qua nếu đã cài trước đó)"
fi
[ -f .env ] || { echo "[LOI] Chưa có file .env. Gửi chuyen_may.zip lên VPS rồi chạy lại."; exit 1; }
sed -i 's/\r$//' .env

say "[4/7] Thư viện Python và trình duyệt (vài phút)"
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/pip install -q --disable-pip-version-check --upgrade pip
.venv/bin/pip install -q --disable-pip-version-check -r requirements.txt
.venv/bin/python -m playwright install --with-deps chromium

say "[5/7] ngrok"
if ! command -v ngrok >/dev/null; then
  curl -fsSL https://bin.equinox.io/c/bNyj1mQVY4c/ngrok-v3-stable-linux-amd64.tgz | tar -xz -C /usr/local/bin
fi
if [ -f ngrok_cfg/ngrok.yml ]; then
  mkdir -p /root/.config/ngrok
  tr -d '\r' < ngrok_cfg/ngrok.yml > /root/.config/ngrok/ngrok.yml
fi
grep -q authtoken /root/.config/ngrok/ngrok.yml 2>/dev/null \
  || echo "[CHU Y] Chưa có mã ngrok. Chạy: ngrok config add-authtoken <MÃ> (lấy ở dashboard.ngrok.com)"

say "[6/7] Đăng nhập Vexere"
systemctl stop phucan-bot 2>/dev/null || true
if [ -f data/vexere_state.json ]; then
  .venv/bin/python nhap_dang_nhap_vexere.py || true
elif [ ! -d data/vexere_profile ]; then
  echo "[CHU Y] Chưa có phiên Vexere: trên máy văn phòng chạy gui_dang_nhap_vexere.bat"
fi

say "[7/7] Cài bot tự chạy (kể cả khi VPS khởi động lại)"
chmod +x chay_ngrok.sh
cat > /etc/systemd/system/phucan-bot.service <<UNIT
[Unit]
Description=Bot Phuc An
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=$DIR
Environment=HOME=/root
Environment=PYTHONIOENCODING=utf-8
ExecStart=$DIR/.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT
cat > /etc/systemd/system/phucan-ngrok.service <<UNIT
[Unit]
Description=Ngrok cho bot Phuc An
After=network-online.target phucan-bot.service
Wants=network-online.target

[Service]
WorkingDirectory=$DIR
Environment=HOME=/root
ExecStart=$DIR/chay_ngrok.sh
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable -q phucan-bot phucan-ngrok
systemctl restart phucan-bot phucan-ngrok

echo "Đang chờ bot khởi động..."
for i in $(seq 1 30); do
  curl -fs -o /dev/null http://127.0.0.1:8000/privacy && break
  sleep 2
done
echo
if curl -fs -o /dev/null http://127.0.0.1:8000/privacy; then echo "[OK] Bot đang chạy"; else echo "[LOI] Bot chưa chạy. Xem lỗi: journalctl -u phucan-bot -n 50"; fi
if systemctl is-active -q phucan-ngrok; then echo "[OK] ngrok đang chạy"; else echo "[LOI] ngrok chưa chạy. Xem lỗi: journalctl -u phucan-ngrok -n 30"; fi
echo
echo "=== XONG. Bot chạy trên VPS và tự bật lại khi VPS khởi động lại. ==="
echo "Trang điều hành: https://$(grep -m1 '^NGROK_DOMAIN=' .env | cut -d= -f2- | tr -d "\"' ")/admin"
