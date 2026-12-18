#!/usr/bin/env bash
set -Eeuo pipefail

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
  echo "Jalankan: sudo ./install.sh" >&2
  exit 1
fi

SOURCE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${STORYBOT_APP_DIR:-/opt/storybot}"
DATA_DIR="${STORYBOT_DATA_DIR:-/var/lib/storybot}"
ENV_DIR="/etc/storybot"
ENV_FILE="$ENV_DIR/bot.env"
SERVICE_FILE="/etc/systemd/system/storybot.service"

if [[ ! -f "$SOURCE_DIR/bot.py" ]]; then
  echo "bot.py tidak ditemukan di $SOURCE_DIR" >&2
  exit 1
fi

if ! command -v apt-get >/dev/null 2>&1; then
  echo "Installer ini mendukung Debian/Ubuntu (apt). Untuk distro lain, ikuti daftar paket di README.md." >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y python3 ffmpeg librsvg2-bin espeak-ng espeak-ng-data fonts-dejavu-core yt-dlp git ca-certificates

python3 - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit("StoryBot memerlukan Python 3.10 atau lebih baru")
PY

for cmd in ffmpeg ffprobe rsvg-convert espeak-ng yt-dlp; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Perintah wajib tidak ditemukan setelah instalasi paket: $cmd" >&2
    exit 1
  fi
done

if ! id storybot >/dev/null 2>&1; then
  useradd --system --home-dir "$DATA_DIR" --create-home --shell /usr/sbin/nologin storybot
fi
install -d -o root -g root -m 0755 "$APP_DIR"
install -d -o storybot -g storybot -m 0700 "$DATA_DIR"
install -d -o root -g root -m 0755 "$ENV_DIR"

if [[ ! -f "$ENV_FILE" ]]; then
  if [[ ! -t 0 ]]; then
    echo "Belum ada $ENV_FILE dan terminal tidak interaktif. Jalankan installer dari terminal agar token/key dimasukkan secara aman." >&2
    exit 1
  fi
  echo "Masukkan konfigurasi langsung di terminal server. Nilai rahasia tidak ditampilkan dan jangan kirim lewat chat."
  read -r -s -p "Telegram bot token: " TELEGRAM_BOT_TOKEN; echo
  if [[ ! "$TELEGRAM_BOT_TOKEN" =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]]; then
    echo "Format Telegram bot token tidak valid." >&2; exit 1
  fi
  read -r -s -p "OpenRouter API key: " OPENROUTER_API_KEY; echo
  if [[ -z "$OPENROUTER_API_KEY" ]]; then
    echo "OpenRouter API key harus diisi untuk fitur AI/cerita." >&2; exit 1
  fi
  read -r -p "Telegram owner ID (kosongkan untuk mendapatkannya dengan /id): " OWNER_IDS
  if [[ -n "$OWNER_IDS" && ! "$OWNER_IDS" =~ ^[0-9]+(,[0-9]+)*$ ]]; then
    echo "OWNER_IDS harus angka Telegram, dipisahkan koma tanpa spasi." >&2; exit 1
  fi
  umask 077
  {
    printf 'TELEGRAM_BOT_TOKEN=%s\n' "$TELEGRAM_BOT_TOKEN"
    printf 'OWNER_IDS=%s\n' "$OWNER_IDS"
    printf 'OPENROUTER_API_KEY=%s\n' "$OPENROUTER_API_KEY"
    printf 'FREE_MODELS=\nFREE_MODEL_PREFERRED=\nOPENROUTER_SITE_URL=https://localhost\nTTS_VOICE=id\nTTS_SPEED=145\n'
  } > "$ENV_FILE"
  unset TELEGRAM_BOT_TOKEN OPENROUTER_API_KEY OWNER_IDS
  chmod 0600 "$ENV_FILE"
  chown root:root "$ENV_FILE"
else
  echo "Konfigurasi lama dipertahankan: $ENV_FILE"
fi

chmod 0600 "$ENV_FILE"
chown root:root "$ENV_FILE"

# Check candidate before touching the running installation.
STORYBOT_DATA_DIR="$DATA_DIR" python3 -m py_compile "$SOURCE_DIR/bot.py"
STORYBOT_DATA_DIR="$DATA_DIR" python3 "$SOURCE_DIR/bot.py" --self-test

if [[ -f "$APP_DIR/bot.py" ]]; then
  cp -a "$APP_DIR/bot.py" "$APP_DIR/bot.py.bak.$(date +%Y%m%d-%H%M%S)"
fi
if systemctl is-active --quiet storybot 2>/dev/null; then
  systemctl stop storybot
fi
install -o root -g root -m 0644 "$SOURCE_DIR/bot.py" "$APP_DIR/bot.py"
install -o root -g root -m 0644 "$SOURCE_DIR/systemd/storybot.service" "$SERVICE_FILE"


systemctl daemon-reload
systemctl enable storybot
systemctl restart storybot
sleep 2
if ! systemctl is-active --quiet storybot; then
  echo "Service gagal start. Cek: sudo journalctl -u storybot -n 80 --no-pager" >&2
  exit 1
fi

echo "StoryBot terpasang dan service aktif."
echo "Cek status: sudo systemctl status storybot --no-pager"
echo "Log:        sudo journalctl -u storybot -f"
if ! grep -Eq '^OWNER_IDS=[0-9]' "$ENV_FILE"; then
  echo "Setup owner belum selesai: chat bot dengan /id, lalu isi OWNER_IDS di $ENV_FILE dan jalankan sudo systemctl restart storybot."
fi
