# StoryBot Telegram

Bot Telegram private untuk membuat cerita berseri menjadi MP4 vertikal 120–180 detik, plus downloader dan utilitas ARIA yang tidak khusus WhatsApp. Repo ini privat di akun GitHub `NOVABOTV1F`.

## Yang sudah dan belum

- Naskah memakai OpenRouter dengan model gratis saja (`:free` / `openrouter/free`). Fallback tidak memuat model berbayar. Jika keluaran terpotong, jawaban dilanjutkan model gratis lain dan disimpan ke disk agar perintah yang sama bisa dilanjutkan lagi setelah kuota pulih.
- Video dibuat lokal: ilustrasi storybook 2.5D dari renderer Python portabel, gerak kamera FFmpeg, dan subtitle. eSpeak-ng memberi narasi offline jika tersedia; pada container tanpa eSpeak, video tetap bisa dibuat sebagai video subtitle-only (bisa ditambah musik yang kamu unggah). Tidak memakai API video berbayar. Hasilnya bukan animasi AI 3D atau lip-sync.
- Model gratis dan batas pemakaiannya dapat berubah atau penuh. Saat semua model gratis gagal/limit, StoryBot berhenti dan menyimpan progres, tidak pindah ke model berbayar. OpenRouter key dan Telegram token tetap perlu disiapkan pemilik di server.
- `yt-dlp` dipakai untuk YouTube/TikTok publik. Ketersediaan unduhan dipengaruhi perubahan situs dan hak konten. Bot tidak memakai cookies, tidak login, dan tidak melewati akses privat.
- Kode ini sudah lolos `py_compile`, self-test lokal termasuk resume/fallback free-only, dan uji render lokal MP4 120 detik. Belum ada tes live dengan token Telegram, API OpenRouter, downloader situs, atau VPS.

## Perintah

- Cerita: `/buatkan durasi=150 episode=1 Tema bajak laut, tokoh Asep dan Budi`, `/status`, `/batal`, `/resetseri`, `/musik`, `/musikoff`.
- Downloader: `/play <query/URL YouTube>` untuk audio, `/ytmp4 <URL YouTube>` untuk video, `/tt <URL TikTok>` untuk video + audio, `/ytmch <query>` atau `/ytscan <query>` untuk hasil pencarian YouTube.
- Umum: `/search`, `/ai`, `/artikan`, `/kamus`, `/infocuaca`.
- Media yang dibalas: `/tad`, `/hd`, `/hdv`; teks: `/brat`, `/bratpjg`.
- `/help` menampilkan bantuan. `/id` menunjukkan ID pengirim saat bot masih setup-only.

Semua command selain `/id` memerlukan `OWNER_IDS` dan private chat. Saat `OWNER_IDS` kosong, bot hanya membalas `/id`.

## Pasang di Debian 12 / Ubuntu

### 1. Beri server akses ke repo privat

Repo ini sengaja privat. Di VPS, buat SSH key untuk akun Linux yang akan menjalankan Git lalu tambahkan **public key** ke GitHub: Settings → SSH and GPG keys → New SSH key. Private key tetap di VPS dan jangan dikirim lewat chat.

```bash
ssh-keygen -t ed25519 -C "storybot-vps"
cat ~/.ssh/id_ed25519.pub
ssh -T git@github.com
git clone git@github.com:NOVABOTV1F/storybot-telegram.git
cd storybot-telegram
```

Kalau akun server belum disetujui GitHub, tambahkan public key ke akun GitHub yang punya akses ke repo. Alternatifnya, unduh ZIP repo lewat browser yang sudah login lalu salin foldernya ke server.

### 2. Jalankan installer

Installer untuk VPS root memasang Python 3, FFmpeg/ffprobe, `librsvg`, eSpeak-ng, font, `yt-dlp`, dan Git. Di hosting container tanpa `sudo`, jangan jalankan `install.sh`; lihat petunjuk panel di bawah. Renderer cerita kini bisa berjalan tanpa `librsvg`/eSpeak, tetapi tanpa eSpeak hasilnya tidak memiliki suara narasi.

```bash
sudo ./install.sh
```

Installer akan meminta token bot Telegram dan key OpenRouter **langsung di terminal server dengan input tersembunyi**. Jangan taruh rahasia di GitHub, file `.env` repo, screenshot, atau chat. Konfigurasi tersimpan di `/etc/storybot/bot.env` dengan izin `0600`; kode bot di `/opt/storybot`; data/resume di `/var/lib/storybot`.

Buat token Telegram lewat `@BotFather`. Buat OpenRouter key di `https://openrouter.ai/keys`. Naskah memakai rute model gratis saja, tapi kuota model gratis dapat berubah/limit; tidak ada fallback berbayar.

### 3. Daftarkan owner Telegram

Jika owner ID belum diketahui, installer boleh dikosongkan. Bot mulai dalam mode setup yang hanya melayani `/id`.

1. Buka bot di Telegram dan kirim `/id`.
2. Di VPS, isi ID yang tampil:

```bash
sudo nano /etc/storybot/bot.env
```

Isi, misalnya `OWNER_IDS=123456789`; beberapa owner pisahkan koma tanpa spasi. Lalu:

```bash
sudo chmod 600 /etc/storybot/bot.env
sudo systemctl restart storybot
sudo systemctl status storybot --no-pager
```

### 4. Verifikasi

```bash
sudo journalctl -u storybot -n 60 --no-pager
```

Self-test lokal (tidak butuh token):

```bash
python3 -m py_compile bot.py
python3 bot.py --self-test
```

## Update aman dari GitHub

Dari folder clone yang sama:

```bash
sudo ./update.sh
```

Script melakukan `git pull --ff-only`, tes file baru, membuat backup source, mengganti kode, tes ulang, lalu start service. `/etc/storybot/bot.env` dan `/var/lib/storybot` tidak dihapus atau ditimpa. Pastikan perubahan lokal di clone sudah disimpan sebelum update. Log service:

```bash
sudo journalctl -u storybot -f
```


## Hosting container tanpa sudo (seperti panel game server)

Tidak perlu `sudo` atau `apt` untuk membuat cerita/video jika `python3`, `ffmpeg`, dan `ffprobe` tersedia. Renderer ilustrasi memakai Python standard library; `librsvg` tidak wajib. Tanpa executable `espeak-ng`/`espeak`, episode tetap dirender dengan subtitle tetapi tanpa narasi suara. Jika ingin suara latar, unggah audio sendiri ke bot dengan caption `/musik`.

1. Dari terminal panel, masuk ke clone repo dan cek `python3 --version`, `ffmpeg -version`, `ffprobe -version`.
2. Di panel, isi **Startup Command** `python3 bot.py` dan **Working Directory** dengan path folder repo (contoh `/home/container/storybot-telegram`). Jika panel tidak punya pilihan working directory, command-nya `cd /home/container/storybot-telegram && python3 bot.py`.
3. Masukkan variabel di bagian **Environment Variables / Startup Variables** panel, jangan menulis nilainya ke command atau commit file ke GitHub:
   - `TELEGRAM_BOT_TOKEN` = token dari @BotFather
   - `OPENROUTER_API_KEY` = key dari openrouter.ai/keys
   - `OWNER_IDS` = kosong dulu untuk setup `/id`, lalu isi ID Telegram owner setelah restart
   - `STORYBOT_DATA_DIR` = path folder yang bisa ditulis akun panel, mis. `/home/container/storybot_data`
4. Start server dari panel. Kirim `/id` ke bot, catat ID, masukkan angka itu pada `OWNER_IDS` di panel, lalu restart.
5. Cek `/detectkey` untuk status keberadaan token/key, bukan validitasnya. Jalankan `/buatkan durasi=2m ...` untuk uji cerita; output container tanpa TTS adalah subtitle-only.

Pastikan variabel rahasia di panel hanya bisa dilihat/diedit admin. Jangan kirim isi token/key ke chat dan jangan simpan di file repo. Kalau panel tidak mendukung proses Python yang terus berjalan atau environment variables, minta provider mengaktifkan fitur itu. Untuk memperbarui clone publik tanpa root: `git pull --ff-only` dari folder repo melalui terminal panel, lalu restart server dari panel. Jangan gunakan `sudo ./update.sh` di container terbatas.

## Daftar paket sistem

| Debian/Ubuntu package | Dipakai untuk |
|---|---|
| `python3` (3.10+) | Bot, standard library saja |
| `ffmpeg` | Render MP4, ekstrak audio, upscale |
| `librsvg2-bin` | Renderer SVG untuk `/brat`; renderer cerita punya fallback portable tanpa ini |
| `espeak-ng`, `espeak-ng-data` | Narasi offline Bahasa Indonesia, opsional untuk container |
| `fonts-dejavu-core` | Font video/stiker |
| `yt-dlp` | Fitur unduh/cari YouTube/TikTok |
| `git`, `ca-certificates` | Clone/update repo dan koneksi HTTPS |

Di Ubuntu, nama paket `librsvg2-bin`/`espeak-ng-data` dapat berbeda sesuai versi rilis. Bila downloader error karena `yt-dlp` distro terlalu lama, perbarui paket `yt-dlp` dari sumber tepercaya lalu coba lagi.

## Privasi dan keamanan

- Jangan commit `bot.env`, API key, token, cookies, `storybot_data`, atau file hasil media. `.gitignore` sudah mencakup data/konfigurasi lokal.
- Install script menyimpan rahasia lokal di `/etc/storybot/bot.env`; jangan pernah mengunggahnya ke repo.
- User bot sistem `storybot` tidak punya shell login; service hanya boleh menulis `/var/lib/storybot`.
- Bot hanya mengunduh URL publik yang dikenali dan outputnya dibatasi. Unduh hanya konten yang kamu punya hak untuk simpan.
- Biaya OpenRouter untuk model gratis dipaksa $0 oleh allowlist routing, namun kuota dapat terbatas. VPS, trafik jaringan, dan penyimpanan tetap dapat berbiaya.
