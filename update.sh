#!/usr/bin/env bash
set -Eeuo pipefail

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
  echo "Jalankan: sudo ./update.sh" >&2
  exit 1
fi
SOURCE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${STORYBOT_APP_DIR:-/opt/storybot}"
DATA_DIR="${STORYBOT_DATA_DIR:-/var/lib/storybot}"
REPO_USER="${SUDO_USER:-$(stat -c '%U' "$SOURCE_DIR")}"

if [[ ! -d "$SOURCE_DIR/.git" ]]; then
  echo "Folder ini bukan clone git. Ambil versi terbaru dari GitHub dulu, lalu jalankan installer/update." >&2
  exit 1
fi
if [[ -z "$(command -v git || true)" ]]; then echo "git belum terpasang" >&2; exit 1; fi
if [[ -z "$REPO_USER" || "$REPO_USER" == root ]]; then
  echo "Jalankan dari akun pemilik clone: sudo ./update.sh" >&2; exit 1
fi
if [[ -n "$(runuser -u "$REPO_USER" -- git -C "$SOURCE_DIR" status --porcelain)" ]]; then
  echo "Clone Git memiliki perubahan lokal. Simpan/commit dulu sebelum update." >&2; exit 1
fi

# Pull as the clone owner so their GitHub SSH credentials are used.
runuser -u "$REPO_USER" -- git -C "$SOURCE_DIR" pull --ff-only
STORYBOT_DATA_DIR="$DATA_DIR" python3 -m py_compile "$SOURCE_DIR/bot.py"
STORYBOT_DATA_DIR="$DATA_DIR" python3 "$SOURCE_DIR/bot.py" --self-test

BACKUP="$APP_DIR/bot.py.bak.$(date +%Y%m%d-%H%M%S)"
cp -a "$APP_DIR/bot.py" "$BACKUP"
systemctl stop storybot
if ! install -o root -g root -m 0644 "$SOURCE_DIR/bot.py" "$APP_DIR/bot.py" \
  || ! STORYBOT_DATA_DIR="$DATA_DIR" python3 -m py_compile "$APP_DIR/bot.py" \
  || ! STORYBOT_DATA_DIR="$DATA_DIR" python3 "$APP_DIR/bot.py" --self-test; then
  echo "Tes sesudah update gagal, memulihkan backup." >&2
  cp -a "$BACKUP" "$APP_DIR/bot.py"
  systemctl start storybot
  exit 1
fi
systemctl start storybot
sleep 2
if ! systemctl is-active --quiet storybot; then
  echo "Service gagal start; pulihkan manual dari $BACKUP bila diperlukan." >&2
  systemctl status storybot --no-pager || true
  exit 1
fi
echo "Update selesai. bot.env dan data /var/lib/storybot tidak diubah. Backup: $BACKUP"
