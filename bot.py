#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""StoryBot: Telegram story builder + free-only AI fallback/resume + downloader/utilities.
One source file; runtime uses FFmpeg, yt-dlp, and OpenRouter free chat models. PPM art is generated in pure Python; speech is optional.
"""
import hashlib, html, json, math, os, re, shlex, shutil, subprocess, sys, tempfile, threading, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("STORYBOT_DATA_DIR", ROOT / "storybot_data")).expanduser()
DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
os.chmod(DATA, 0o700)
DEFAULT_STYLE = ("vertical 9:16 cinematic illustrated storybook, colorful consistent Indonesian characters, layered 2.5D scene "
                 "with gentle camera motion, warm dramatic lighting, clear readable composition, emotional storytelling; "
                 "not photorealistic, no logos, no watermark.")

class ApiError(Exception):
    def __init__(self, status, message="API request failed"):
        self.status, self.message = status, message
        super().__init__(f"HTTP {status}: {message}" if status else message)

class Cancelled(Exception):
    pass


def load_env_file(path=None):
    p = Path(path or os.environ.get("BOT_ENV_FILE", ROOT / "bot.env"))
    if not p.exists():
        return
    try:
        for raw in p.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip("\"'")
            if k and k not in os.environ:
                os.environ[k] = v
    except OSError as e:
        print("Could not read env file:", type(e).__name__)


def cfg(name, default=""):
    return os.environ.get(name, default).strip()


def atomic_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def json_read(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def post_json(url, payload, headers=None, timeout=120):
    data = json.dumps(payload, ensure_ascii=False).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type":"application/json", **(headers or {})}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as e:
        # Never return/log provider response bodies; they can contain sensitive data.
        raise ApiError(e.code, "provider rejected request; check model, quota, endpoint, and key") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ApiError(None, f"network/timeout ({type(e).__name__})") from None


def get_json(url, headers=None, timeout=120):
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ApiError(e.code, "provider rejected request; check model, quota, endpoint, and key") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ApiError(None, f"network/timeout ({type(e).__name__})") from None


def endpoint(base, suffix):
    b = base.rstrip("/")
    s = suffix.lstrip("/")
    if b.endswith("/v1") and s.startswith("v1/"):
        s = s[3:]
    return b + "/" + s


def configured_free_models():
    """Return only explicitly free OpenRouter model IDs; never infer a paid fallback."""
    raw = [x.strip() for x in cfg("FREE_MODELS").split(",") if x.strip()]
    if raw:
        bad = [x for x in raw if x != "openrouter/free" and not x.endswith(":free")]
        if bad:
            raise ApiError(None, "FREE_MODELS hanya boleh berisi ID berakhiran :free atau openrouter/free")
        raw = list(dict.fromkeys(raw))
        if len(raw) >= 2:
            return raw[:24]
    # Discover current :free variants from the public OpenRouter model catalog.
    catalog = get_json("https://openrouter.ai/api/v1/models", timeout=30)
    found = []
    for item in catalog.get("data", []):
        model_id = item.get("id", "")
        pricing = item.get("pricing") or {}
        if model_id.endswith(":free") and pricing.get("prompt") in ("0", 0, "0.0") and pricing.get("completion") in ("0", 0, "0.0"):
            found.append(model_id)
    if raw:
        found = list(dict.fromkeys(raw + [x for x in found if x not in raw]))
    preferred = cfg("FREE_MODEL_PREFERRED")
    if preferred:
        if preferred != "openrouter/free" and not preferred.endswith(":free"):
            raise ApiError(None, "FREE_MODEL_PREFERRED harus openrouter/free atau ID :free")
        if preferred not in found and preferred != "openrouter/free":
            raise ApiError(None, "model pilihan tidak terdaftar sebagai model :free saat dicek")
        found = [preferred] + [x for x in found if x != preferred]
    if not found:
        raise ApiError(None, "OpenRouter tidak menemukan model gratis aktif; isi FREE_MODELS dengan ID :free yang tersedia")
    # A single configured model is supplemented by the public free catalog so continuation can switch models.
    return found[:24]


def free_chat_request(prompt, model, fallbacks=(), system=None, max_tokens=6500):
    key = cfg("OPENROUTER_API_KEY")
    if not key:
        raise ApiError(None, "OPENROUTER_API_KEY belum diisi")
    payload = {"model":model,"temperature":0.75,"max_tokens":max_tokens,
               "messages":[{"role":"system","content":system or "Kamu asisten penulis berbahasa Indonesia."},
                           {"role":"user","content":prompt}]}
    # OpenRouter may try alternatives on provider/availability errors; all IDs are prevalidated as free.
    if fallbacks:
        payload["models"] = list(fallbacks)
    data = post_json("https://openrouter.ai/api/v1/chat/completions", payload,
                     {"Authorization":"Bearer "+key,"HTTP-Referer":cfg("OPENROUTER_SITE_URL","https://localhost"),"X-Title":"StoryBot Free"}, timeout=180)
    try:
        choice = data["choices"][0]
        content = choice["message"]["content"]
        finish = choice.get("finish_reason", "stop")
        served = str(data.get("model") or model)
    except (KeyError, IndexError, TypeError):
        raise ApiError(None, "respons OpenRouter tidak dikenali") from None
    if isinstance(content, list):
        content = "".join(x.get("text", "") for x in content if isinstance(x, dict))
    # If an alias unexpectedly resolves to a non-free model, do not use the result.
    if not (served == "openrouter/free" or served.endswith(":free")):
        raise ApiError(None, "OpenRouter mengembalikan model yang tidak terverifikasi gratis; hasil ditolak")
    return str(content or ""), str(finish or "stop"), served


def generate_resumable(prompt, *, system=None, max_tokens=6500, json_output=False, max_parts=6):
    """Free-only fallback and durable continuation; partial output survives quota exhaustion/restart."""
    models = configured_free_models()
    resume_key = hashlib.sha256(((system or "") + "\0" + prompt).encode("utf-8")).hexdigest()
    resume_path = DATA / ("resume_" + resume_key + ".json")
    saved = json_read(resume_path, {})
    partial = saved.get("partial", "") if saved.get("prompt_hash") == resume_key else ""
    used = saved.get("used", []) if partial else []
    start_index = int(saved.get("next_model", 0)) if partial else 0
    for part_no in range(max_parts):
        if partial:
            task = ("PERMINTAAN ASLI:\n" + prompt + "\n\n"
                    "Lanjutkan output yang belum selesai berikut ini tepat dari karakter terakhir. "
                    "Jangan mengulang bagian sebelumnya, jangan merangkum, dan jangan mengubah teks yang sudah ada. "
                    "Jika ini JSON, lanjutkan sintaks JSON yang sama hingga lengkap, tanpa code fence.\n\n"
                    "OUTPUT SEBELUMNYA (hanya konteks, jangan salin ulang):\n" + partial[-26000:] +
                    "\n\nLanjutkan sekarang tepat setelah karakter terakhir.")
        else:
            task = prompt
        errors = []
        result = None
        # One OpenRouter request already tries the entire free-only fallback list server-side.
        # Limit extra attempts so a platform-wide 429 does not burn the daily quota needlessly.
        for offset in range(min(3, len(models))):
            index = (start_index + offset) % len(models)
            model = models[index]
            fallback_order = [models[(index + j) % len(models)] for j in range(1, len(models)) if models[(index + j) % len(models)] != model]
            try:
                result = free_chat_request(task, model, fallback_order, system, max_tokens)
                used.append(result[2])
                served_index = models.index(result[2]) if result[2] in models else index
                start_index = (served_index + 1) % len(models)
                break
            except ApiError as e:
                errors.append(e)
                if e.status in (402,403,429):
                    break
        if result is None:
            atomic_json(resume_path, {"prompt_hash":resume_key,"partial":partial,"used":used,"next_model":(start_index+1)%len(models),"updated":int(time.time())})
            raise ApiError(errors[-1].status if errors else None,
                           "semua model gratis sedang limit/gagal; progres tersimpan, perintah yang sama akan melanjutkan nanti")
        chunk, finish, served = result
        if not chunk.strip():
            continue
        partial += chunk
        atomic_json(resume_path, {"prompt_hash":resume_key,"partial":partial,"used":used,"next_model":start_index,"updated":int(time.time())})
        if not json_output and finish not in ("length", "max_tokens"):
            try: resume_path.unlink()
            except OSError: pass
            return partial.strip(), list(dict.fromkeys(used))
        if json_output:
            try:
                parsed = json.loads(strip_json(partial))
                try: resume_path.unlink()
                except OSError: pass
                return parsed, list(dict.fromkeys(used))
            except (json.JSONDecodeError, TypeError):
                pass
    if json_output:
        recovery = ("Rapikan draf berikut menjadi JSON valid sesuai permintaan awal. Pertahankan isi dan alur, "
                   "jangan hilangkan scene. Balas JSON saja.\nDRAF:\n" + partial[-26000:])
        for model in models:
            try:
                chunk, finish, served = free_chat_request(recovery, model, [m for m in models if m != model], system, max_tokens)
                try:
                    parsed=json.loads(strip_json(chunk))
                    try: resume_path.unlink()
                    except OSError: pass
                    return parsed, list(dict.fromkeys(used+[served]))
                except Exception:
                    continue
            except ApiError:
                continue
    atomic_json(resume_path, {"prompt_hash":resume_key,"partial":partial,"used":used,"next_model":start_index,"updated":int(time.time())})
    raise ApiError(None, "jawaban masih terpotong; progres tersimpan dan akan dilanjutkan model gratis berikutnya saat perintah yang sama diulang")

def get_chat_completion(prompt, system=None, max_tokens=3500):
    return generate_resumable(prompt, system=system, max_tokens=max_tokens, json_output=False)

def strip_json(text):
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*```$", "", text)
    m = re.search(r"\{.*\}", text, re.S)
    return m.group(0) if m else text


def build_story(idea, seconds, episode, style, previous=None, mode="auto"):
    scenes_n = max(6, min(12, round(seconds / 15)))
    words = int(seconds * 2.05)
    context = ""
    if episode > 1 and previous:
        context = "\nKONTINUITAS EPISODE SEBELUMNYA (jaga tokoh, lokasi, dan konflik):\n" + json.dumps(previous, ensure_ascii=False)[:4000]
    prompt = f"""Buat paket serial cerita Bahasa Indonesia episode {episode}.
IDE: {idea}
GAYA: {style}{context}
Balas sebagai JSON valid saja, skema:
{{"title":"...","characters":"...","episode_summary":"...","scenes":[{{"narration":"...","caption":"...","visual_prompt":"..."}}]}}
Harus tepat {scenes_n} scene. Target total naskah {words} kata (toleransi +/-20%), cukup untuk narasi episode {seconds} detik. Tiap scene narasi kira-kira {max(25,words//scenes_n-15)} sampai {words//scenes_n+15} kata. Mulai dengan hook, konflik meningkat, penutup cliffhanger yang nyambung ke episode berikutnya. Pertahankan nama dan penampilan tokoh utama. Caption singkat untuk subtitle, visual_prompt satu kalimat deskripsi adegan.
"""
    system = "Kamu penulis skenario Indonesia. Keluarkan hanya satu objek JSON yang valid, tanpa markdown. Jika output terpotong, lanjutkan sintaks JSON persis dari titik terakhir."
    doc, used_models = generate_resumable(prompt, system=system, max_tokens=6500, json_output=True)
    validation_error = ""
    for repair in range(2):
        if not isinstance(doc, dict):
            validation_error = "output bukan objek JSON"
        else:
            scenes = doc.get("scenes")
            if not isinstance(scenes, list) or len(scenes) != scenes_n:
                validation_error = f"perlu tepat {scenes_n} scene"
            else:
                bad = next((i for i,scene in enumerate(scenes) if not isinstance(scene,dict) or not all(isinstance(scene.get(k),str) and scene[k].strip() for k in ("narration","caption","visual_prompt"))), None)
                if bad is not None: validation_error = f"scene {bad+1} belum memiliki narration/caption/visual_prompt"
                else:
                    missing = [key for key in ("title","characters","episode_summary") if not isinstance(doc.get(key),str) or not doc[key].strip()]
                    if missing: validation_error = "field wajib kurang: "+", ".join(missing)
                    else: validation_error = ""
        if not validation_error: break
        repair_prompt = (f"Perbaiki JSON cerita berikut sesuai permintaan awal. Kesalahan: {validation_error}. "
                         f"Wajib ada tepat {scenes_n} scene dan semua field lengkap. Jangan hilangkan alur; balas JSON valid saja.\n"+
                         json.dumps(doc,ensure_ascii=False)[:24000])
        doc, repair_models = generate_resumable(repair_prompt,system=system,max_tokens=6500,json_output=True)
        used_models=list(dict.fromkeys(used_models+repair_models))
    if validation_error:
        raise ApiError(None,"model gratis belum menghasilkan paket cerita sesuai skema; progres jawaban tersimpan jika terpotong")
    doc["provider_used"] = ", ".join(used_models)
    return doc

def synthesize(text, workdir):
    """Offline, no-API-cost Indonesian speech; requires espeak-ng and its id voice data."""
    exe = shutil.which("espeak-ng") or shutil.which("espeak")
    if not exe:
        return None
    out = workdir / "voice.wav"
    # Do not log narration text or secrets.
    try:
        proc=subprocess.run([exe,"-v",cfg("TTS_VOICE","id"),"-s",cfg("TTS_SPEED","145"),"-p","48","-f",str(workdir/"naskah-baca.txt"),"-w",str(out)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=300)
    except subprocess.TimeoutExpired:
        raise RuntimeError("TTS offline melewati batas waktu") from None
    if proc.returncode or not out.exists() or out.stat().st_size < 1000:
        raise RuntimeError("TTS offline gagal menghasilkan audio Indonesia; pastikan voice id tersedia")
    return out


def make_scene_art(scene, characters, index, out_svg):
    """Create deterministic, stylized storybook art locally; no paid generative video API."""
    text = (scene.get("visual_prompt", "") + " " + scene.get("narration", "")).lower()
    if any(w in text for w in ("laut","kapal","bajak","ombak","pantai","harta","pulau")):
        sky1, sky2, ground = "#172746", "#F09A61", "#145A79"; theme = "sea"
    elif any(w in text for w in ("hutan","pohon","rimba","daun","gunung")):
        sky1, sky2, ground = "#26374B", "#F0A66C", "#275B48"; theme = "forest"
    elif any(w in text for w in ("malam","gelap","bintang","bulan")):
        sky1, sky2, ground = "#090E2B", "#574274", "#252742"; theme = "night"
    elif any(w in text for w in ("kota","rumah","jalan","sekolah","gedung")):
        sky1, sky2, ground = "#354C70", "#E7A06E", "#35425D"; theme = "city"
    else:
        sky1, sky2, ground = "#294C70", "#F2AE77", "#3C6473"; theme = "story"
    sun = "<circle cx='440' cy='190' r='74' fill='#FFD58A' opacity='.9'/>" if theme != "night" else "<circle cx='440' cy='180' r='54' fill='#EDE4C8'/>"
    clouds = "".join(f"<g fill='#FFF1D9' opacity='.25'><ellipse cx='{x}' cy='{y}' rx='{rx}' ry='20'/><ellipse cx='{x+25}' cy='{y-10}' rx='32' ry='27'/></g>" for x,y,rx in [(80,220,58),(320,300,76),(520,220,65)])
    if theme == "sea":
        land = "<path d='M0 625 Q80 580 150 610 Q230 550 310 620 Q420 560 576 610 L576 1024 L0 1024Z' fill='#0D3F58'/><path d='M0 690 Q110 640 210 695 T430 690 T650 680 L650 1100 L0 1100Z' fill='#16718A'/>"
        ship = f"<g transform='translate({195+(index*29)%110} 560)'><path d='M-180 55 L180 55 L135 125 L-125 125Z' fill='#58392F'/><rect x='-14' y='-115' width='16' height='170' fill='#4B342D'/><path d='M-5 -105 L-120 15 L-5 15Z' fill='#F3D9A5'/><path d='M8 -95 L125 10 L8 10Z' fill='#C95D45'/><path d='M-170 48 H170' stroke='#F2B97A' stroke-width='9'/></g>"
    elif theme == "forest":
        land = "<path d='M0 760 Q100 630 190 750 Q310 540 415 750 Q510 630 620 760 L620 1100 L0 1100Z' fill='#183F3A'/><path d='M0 830 Q100 710 180 835 T370 820 T620 800 L620 1100 L0 1100Z' fill='#39704E'/>"
        ship = "<g fill='#194A42'><path d='M60 760 L145 430 L230 760Z'/><path d='M360 760 L450 390 L550 760Z'/></g><g fill='#F4B571'><circle cx='150' cy='490' r='9'/><circle cx='450' cy='450' r='9'/></g>"
    elif theme == "city":
        land = "<path d='M0 580 H95 V390 H190 V500 H290 V330 H385 V450 H470 V360 H576 V1024 H0Z' fill='#34435D'/><path d='M0 720 H576 V1024 H0Z' fill='#242D43'/>"
        ship = "<g fill='#F8D08A' opacity='.8'>" + "".join(f"<rect x='{x}' y='{y}' width='22' height='34' rx='4'/>" for x,y in [(30,620),(130,440),(230,620),(320,380),(420,520),(520,430),(70,760),(260,760),(470,760)]) + "</g>"
    else:
        land = "<path d='M0 760 Q100 650 200 720 T390 700 T620 740 L620 1100 L0 1100Z' fill='#384567'/><path d='M0 830 Q120 750 260 830 T560 810 L620 1100 L0 1100Z' fill='#6B5972'/>"
        ship = "<g fill='#FFD899'><circle cx='110' cy='700' r='6'/><circle cx='450' cy='640' r='7'/><circle cx='330' cy='780' r='5'/></g>"
    details = ""
    if theme == "sea" and any(w in text for w in ("badai", "petir", "hujan", "gelombang")):
        details += "<g stroke='#C9D9E8' stroke-width='4' opacity='.46'>" + "".join(f"<path d='M{x} {y} l-35 80'/>" for x,y in [(45,360),(130,420),(250,350),(390,400),(520,330),(75,510),(480,520)]) + "</g><path d='M370 250 l-45 90 42 -5 -34 84 92 -121 -49 9 28 -57Z' fill='#FFE791' opacity='.9'/>"
    elif any(w in text for w in ("harta", "peti", "emas", "berlian")):
        details += "<g transform='translate(65 730)'><path d='M0 30 Q48 -45 100 30 L93 95 H8Z' fill='#9A4D32' stroke='#F4C16E' stroke-width='8'/><rect x='6' y='48' width='92' height='18' fill='#EAB849'/><circle cx='53' cy='58' r='9' fill='#FFF0A3'/><path d='M26 20 L50 -10 L75 20Z' fill='#FFF3A2'/></g>"
    elif theme == "sea" and any(w in text for w in ("pulau", "pantai", "pasir")):
        details += "<path d='M5 650 Q70 565 155 640 Q205 665 244 620 L250 740 H0Z' fill='#D6B477'/><path d='M64 625 Q80 540 98 610 M93 610 Q118 548 126 610' fill='none' stroke='#34543E' stroke-width='10' stroke-linecap='round'/>"
    # Reusable expressive storybook characters; keep consistent shapes across scenes.
    chars = """<g transform='translate(170 820)'><ellipse cx='0' cy='110' rx='70' ry='112' fill='#86523E'/><ellipse cx='0' cy='-10' rx='77' ry='84' fill='#E7B17C'/><path d='M-75 -28 Q-65 -110 5 -97 Q71 -94 76 -28 Q20 -49 -75 -28Z' fill='#30242A'/><path d='M-92 -45 Q0 -111 92 -46 L75 -66 Q0 -140 -75 -68Z' fill='#523446'/><circle cx='-25' cy='-7' r='9' fill='#221C22'/><circle cx='28' cy='-7' r='9' fill='#221C22'/><path d='M-20 32 Q0 48 23 30' fill='none' stroke='#75443B' stroke-width='6' stroke-linecap='round'/><path d='M-50 100 L50 100' stroke='#E9C38F' stroke-width='12'/></g><g transform='translate(400 825)'><ellipse cx='0' cy='110' rx='66' ry='110' fill='#3F687A'/><ellipse cx='0' cy='-10' rx='74' ry='82' fill='#F0C291'/><path d='M-73 -15 Q-77 -111 3 -101 Q77 -96 73 -8 Q36 -54 -73 -15Z' fill='#291F26'/><path d='M-92 -38 Q0 -123 94 -40 L80 -64 Q0 -153 -78 -64Z' fill='#65483C'/><circle cx='-24' cy='-8' r='9' fill='#201A20'/><circle cx='26' cy='-8' r='9' fill='#201A20'/><path d='M-20 34 Q0 47 20 33' fill='none' stroke='#804C42' stroke-width='6' stroke-linecap='round'/><path d='M-52 99 L52 99' stroke='#C8E7E6' stroke-width='11'/></g>"""
    if theme == "sea":
        chars += "<path d='M84 750 Q170 680 255 750 L235 770 Q170 740 105 770Z' fill='#3A2B2A'/><path d='M330 748 Q400 675 480 748 L462 768 Q400 738 348 768Z' fill='#3A2B2A'/>"
    title = html.escape(str(scene.get("caption", ""))[:90])
    svg = f"""<svg xmlns='http://www.w3.org/2000/svg' width='576' height='1024' viewBox='0 0 576 1024'><defs><linearGradient id='sky' x1='0' y1='0' x2='0' y2='1'><stop stop-color='{sky1}'/><stop offset='1' stop-color='{sky2}'/></linearGradient><linearGradient id='shade' x1='0' y1='0' x2='0' y2='1'><stop stop-color='#000' stop-opacity='.02'/><stop offset='1' stop-color='#061022' stop-opacity='.45'/></linearGradient></defs><rect width='576' height='1024' fill='url(#sky)'/>{sun}{clouds}{land}{ship}{details}{chars}<rect width='576' height='1024' fill='url(#shade)'/><text x='30' y='72' fill='#FFF2DE' font-family='sans-serif' font-size='19' font-weight='bold' letter-spacing='2'>EPISODE {index:02d}</text><text x='30' y='970' fill='#FFF2DE' font-family='sans-serif' font-size='17' opacity='.8'>{title}</text></svg>"""
    Path(out_svg).write_text(svg, encoding="utf-8")


def _hex_rgb(value):
    value = value.lstrip("#")
    return tuple(int(value[i:i+2], 16) for i in (0, 2, 4))


def make_scene_ppm(scene, index, out_ppm):
    """Portable illustrated background using only Python stdlib, no SVG renderer."""
    w, h = 576, 1024
    text = (scene.get("visual_prompt", "") + " " + scene.get("narration", "")).lower()
    if any(word in text for word in ("laut", "kapal", "bajak", "ombak", "pantai", "harta", "pulau")):
        theme = "sea"; top, bottom = (22,39,70), (240,154,97)
    elif any(word in text for word in ("hutan", "pohon", "rimba", "daun", "gunung")):
        theme = "forest"; top, bottom = (38,55,75), (240,166,108)
    elif any(word in text for word in ("malam", "gelap", "bintang", "bulan")):
        theme = "night"; top, bottom = (9,14,43), (87,66,116)
    elif any(word in text for word in ("kota", "rumah", "jalan", "sekolah", "gedung")):
        theme = "city"; top, bottom = (53,76,112), (231,160,110)
    else:
        theme = "story"; top, bottom = (41,76,112), (242,174,119)
    pixels = bytearray(w*h*3)
    for y in range(h):
        t = y/(h-1)
        color = tuple(int(top[c]*(1-t)+bottom[c]*t) for c in range(3))
        row = bytes(color)*w
        start = y*w*3
        pixels[start:start+w*3] = row

    def dot(x, y, color):
        if 0 <= x < w and 0 <= y < h:
            i = (y*w+x)*3; pixels[i:i+3] = bytes(color)

    def rect(x0, y0, x1, y1, color):
        x0=max(0,int(x0)); x1=min(w,int(x1)); y0=max(0,int(y0)); y1=min(h,int(y1))
        row=bytes(color)*max(0,x1-x0)
        for yy in range(y0,y1):
            i=(yy*w+x0)*3; pixels[i:i+len(row)]=row

    def ellipse(cx, cy, rx, ry, color):
        rx=max(1,int(rx)); ry=max(1,int(ry))
        for yy in range(max(0,int(cy-ry)),min(h,int(cy+ry+1))):
            dy=(yy-cy)/ry
            span=int(rx*math.sqrt(max(0,1-dy*dy)))
            rect(cx-span,yy,cx+span+1,yy+1,color)

    def polygon(points, color):
        ymin=max(0,min(y for _,y in points)); ymax=min(h-1,max(y for _,y in points))
        for yy in range(ymin,ymax+1):
            xs=[]
            for i,(x1,y1) in enumerate(points):
                x2,y2=points[(i+1)%len(points)]
                if (y1<=yy<y2) or (y2<=yy<y1):
                    xs.append(int(x1+(yy-y1)*(x2-x1)/(y2-y1)))
            xs.sort()
            for i in range(0,len(xs)-1,2): rect(xs[i],yy,xs[i+1]+1,yy+1,color)

    # Sun/moon and clouds.
    ellipse(440,190,72,72,(255,213,138) if theme!="night" else (237,228,200))
    for x,y,rx in ((80,220,58),(320,300,76),(520,220,65)):
        cloud=(255,241,217)
        ellipse(x,y,rx,17,cloud); ellipse(x+25,y-10,32,25,cloud)
    if theme=="sea":
        polygon([(0,620),(90,580),(180,610),(280,565),(390,615),(490,580),(575,610),(575,1024),(0,1024)],(13,63,88))
        polygon([(0,700),(110,650),(220,705),(330,670),(450,700),(575,675),(575,1024),(0,1024)],(22,113,138))
        # Small sailing ship.
        sx=260+(index*29)%95
        polygon([(sx-130,620),(sx+130,620),(sx+100,680),(sx-95,680)],(88,57,47))
        rect(sx-6,470,sx+7,625,(75,52,45))
        polygon([(sx,482),(sx-85,605),(sx,605)],(243,217,165))
        polygon([(sx+7,495),(sx+90,600),(sx+7,600)],(201,93,69))
        if any(word in text for word in ("badai","petir","hujan","gelombang")):
            for x in (35,120,235,360,500):
                polygon([(x,350),(x-26,410),(x-18,410),(x-40,465),(x+4,407),(x-5,407)],(255,231,145))
    elif theme=="forest":
        polygon([(0,760),(95,620),(190,760),(310,540),(425,760),(515,630),(575,760),(575,1024),(0,1024)],(24,63,58))
        polygon([(0,850),(120,720),(230,840),(370,690),(500,830),(575,770),(575,1024),(0,1024)],(57,112,78))
        for x,y in ((100,600),(450,570),(520,690)):
            polygon([(x,y-130),(x-70,y+40),(x+70,y+40)],(25,74,62))
    elif theme=="city":
        for x,yy,bw,bh in ((0,390,95,380),(95,480,95,290),(190,330,100,440),(290,450,95,320),(385,360,90,410),(475,420,101,350)):
            rect(x,yy,x+bw,1024,(49,62,85))
            for wy in range(yy+35,760,70):
                for wx in range(x+18,x+bw-10,34): rect(wx,wy,wx+13,wy+22,(248,208,138))
        rect(0,800,w,h,(36,45,67))
    else:
        polygon([(0,760),(100,650),(200,730),(320,680),(420,730),(520,660),(575,730),(575,1024),(0,1024)],(56,69,103))
        polygon([(0,850),(120,760),(260,850),(390,760),(520,840),(575,800),(575,1024),(0,1024)],(107,89,114))
    # Two friendly storybook figures, consistent across episodes.
    for cx,shirt,skin,hair in ((205,(134,82,62),(231,177,124),(48,36,42)),(390,(63,104,122),(240,194,145),(41,31,38))):
        ellipse(cx,845,68,110,shirt)
        ellipse(cx,775,68,76,skin)
        ellipse(cx,735,69,35,hair)
        ellipse(cx-23,774,5,7,(34,28,34)); ellipse(cx+23,774,5,7,(34,28,34))
        rect(cx-40,850,cx+40,862,(230,195,143))
    Path(out_ppm).write_bytes(f"P6\n{w} {h}\n255\n".encode("ascii") + pixels)


def create_illustrated_clip(scene, characters, index, duration, workdir):
    ppm = workdir / f"scene_{index:02d}.ppm"
    mp4 = workdir / f"scene_{index:02d}.mp4"
    rsvg = shutil.which("rsvg-convert")
    if rsvg:
        svg = workdir / f"scene_{index:02d}.svg"
        png = workdir / f"scene_{index:02d}.png"
        make_scene_art(scene, characters, index, svg)
        run_cmd([rsvg,"-o",str(png),str(svg)], timeout=60)
        still = png
    else:
        make_scene_ppm(scene, index, ppm)
        still = ppm
    frames = max(1, int(duration*24))
    run_cmd(["ffmpeg","-hide_banner","-loglevel","error","-y","-loop","1","-i",str(still),"-vf",
             f"zoompan=z='min(zoom+0.0005,1.08)':d={frames}:s=576x1024:fps=24,format=yuv420p","-t",f"{duration:.3f}",
             "-an","-c:v","libx264","-preset","veryfast","-crf","24","-movflags","+faststart",str(mp4)], timeout=300)
    return mp4


def run_cmd(args, timeout=900):
    try:
        p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout)
    except FileNotFoundError:
        raise RuntimeError("ffmpeg/ffprobe belum terpasang") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError("proses FFmpeg melewati batas waktu") from None
    if p.returncode:
        # Do not include arbitrary command output in Telegram replies.
        raise RuntimeError("FFmpeg gagal memproses media; periksa ffmpeg, codec H.264, dan libass")
    return p.stdout.strip()


def media_duration(path):
    out = run_cmd(["ffprobe","-v","error","-show_entries","format=duration","-of","default=noprint_wrappers=1:nokey=1",str(path)], timeout=60)
    try: return float(out)
    except ValueError: raise RuntimeError("durasi audio tidak terbaca") from None


def srt_timestamp(seconds):
    millis = int(max(0, seconds) * 1000)
    h, millis = divmod(millis, 3600000); m, millis = divmod(millis, 60000); s, millis = divmod(millis, 1000)
    return f"{h:02}:{m:02}:{s:02},{millis:03}"


def write_script_and_srt(doc, seconds, workdir):
    lines = [doc["title"], f"Episode {doc.get('episode', 1)}", "", "KARAKTER", doc["characters"], "", "NASKAH"]
    for i, scene in enumerate(doc["scenes"], 1):
        lines += [f"\nSCENE {i}", scene["narration"]]
    lines += ["\nRINGKASAN EPISODE", doc["episode_summary"]]
    (workdir / "naskah.txt").write_text("\n".join(lines), encoding="utf-8")
    (workdir / "naskah-baca.txt").write_text("\n".join(scene["narration"] for scene in doc["scenes"]), encoding="utf-8")
    chunk = seconds / len(doc["scenes"])
    srt = []
    for i, scene in enumerate(doc["scenes"]):
        start = i * chunk; end = min(seconds, (i+1) * chunk)
        caption = scene["caption"].replace("\n", " ").strip()
        srt += [str(i+1), f"{srt_timestamp(start)} --> {srt_timestamp(end)}", caption, ""]
    (workdir / "captions.srt").write_text("\n".join(srt), encoding="utf-8")


def render_final(clips, voice, output, srt, seconds, music=None, workdir=None):
    workdir = workdir or output.parent
    concat = workdir / "clips.txt"
    concat.write_text("".join("file '" + str(p).replace("'", "'\\''") + "'\n" for p in clips), encoding="utf-8")
    joined = workdir / "joined.mp4"
    run_cmd(["ffmpeg","-hide_banner","-loglevel","error","-y","-f","concat","-safe","0","-i",str(concat),"-c","copy",str(joined)])
    voice_ok = bool(voice and Path(voice).exists())
    music_ok = bool(music and Path(music).exists())
    atempo = 1.0
    if voice_ok:
        audio_secs = media_duration(voice)
        atempo = audio_secs / seconds
        if not (0.5 <= atempo <= 2.0):
            raise RuntimeError("panjang suara AI terlalu jauh dari durasi video; coba buat ulang atau ganti durasi")
    subtitle_filter = "subtitles='" + str(srt).replace("\\","\\\\").replace(":","\\:").replace("'","\\'") + "':force_style='FontName=DejaVu Sans,FontSize=20,Outline=2,Shadow=1,Alignment=2,MarginV=76'"
    cmd=["ffmpeg","-hide_banner","-loglevel","error","-y","-i",str(joined)]
    audio_inputs=[]
    if voice_ok:
        cmd += ["-i",str(voice)]; audio_inputs.append("voice")
    if music_ok:
        cmd += ["-stream_loop","-1","-i",str(music)]; audio_inputs.append("music")
    if voice_ok and music_ok:
        graph=(f"[1:a]atempo={atempo:.5f},volume=1.0[v];[2:a]volume=0.13[m];"
               f"[v][m]amix=inputs=2:duration=longest:dropout_transition=2,apad,atrim=0:{seconds}[a]")
        cmd += ["-filter_complex",graph,"-map","0:v:0","-map","[a]"]
    elif voice_ok:
        cmd += ["-filter_complex",f"[1:a]atempo={atempo:.5f},apad,atrim=0:{seconds}[a]","-map","0:v:0","-map","[a]"]
    elif music_ok:
        cmd += ["-filter_complex",f"[1:a]volume=0.13,apad,atrim=0:{seconds}[a]","-map","0:v:0","-map","[a]"]
    else:
        cmd += ["-map","0:v:0","-an"]
    cmd += ["-vf",subtitle_filter,"-t",str(seconds),"-c:v","libx264","-preset","veryfast","-crf","25","-r","24","-pix_fmt","yuv420p"]
    if voice_ok or music_ok:
        cmd += ["-c:a","aac","-b:a","128k"]
    cmd += ["-movflags","+faststart",str(output)]
    run_cmd(cmd, timeout=1800)


def telegram_api(method, payload=None, files=None, timeout=70):
    token = cfg("TELEGRAM_BOT_TOKEN")
    if not token: raise RuntimeError("TELEGRAM_BOT_TOKEN belum diisi")
    url = f"https://api.telegram.org/bot{token}/{method}"
    payload = payload or {}
    if not files:
        req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode(), headers={"Content-Type":"application/json"}, method="POST")
    else:
        boundary = "----StoryBot" + str(int(time.time()*1000))
        body = bytearray()
        for k, v in payload.items():
            body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        for field, (filename, content, mime) in files.items():
            body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{filename}\"\r\nContent-Type: {mime}\r\n\r\n".encode() + content + b"\r\n"
        body += f"--{boundary}--\r\n".encode()
        req = urllib.request.Request(url, data=bytes(body), headers={"Content-Type":f"multipart/form-data; boundary={boundary}"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode())
        if not data.get("ok"):
            raise RuntimeError("Telegram menolak permintaan; cek chat dan ukuran berkas")
        return data["result"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Telegram API HTTP {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"Telegram network/timeout ({type(e).__name__})") from None


def send_text(chat_id, text):
    # Keep plain text, avoiding HTML injection from story/user text.
    for i in range(0, len(text), 3800):
        telegram_api("sendMessage", {"chat_id":chat_id,"text":text[i:i+3800]})


def download_telegram_file(file_id, dest):
    meta = telegram_api("getFile", {"file_id":file_id})
    path = meta.get("file_path", "")
    if not path: raise RuntimeError("Telegram tidak memberikan lokasi berkas")
    token = cfg("TELEGRAM_BOT_TOKEN")
    url = f"https://api.telegram.org/file/bot{token}/{path}"
    try:
        with urllib.request.urlopen(url, timeout=120) as r:
            content = r.read(20*1024*1024 + 1)
        if len(content) > 20*1024*1024: raise RuntimeError("Berkas maksimal 20 MB")
        dest.write_bytes(content)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Gagal mengunduh berkas Telegram (HTTP {e.code})") from None


def send_document(chat_id, path, caption=""):
    raw = Path(path).read_bytes()
    telegram_api("sendDocument", {"chat_id":chat_id,"caption":caption[:900]}, {"document":(Path(path).name,raw,"application/octet-stream")}, timeout=180)


def send_video(chat_id, path, caption=""):
    raw = Path(path).read_bytes()
    if len(raw) > 49*1024*1024:
        send_document(chat_id, path, caption + " (dikirim sebagai dokumen karena ukuran video >49 MB)")
    else:
        telegram_api("sendVideo", {"chat_id":chat_id,"caption":caption[:900],"supports_streaming":"true"}, {"video":(Path(path).name,raw,"video/mp4")}, timeout=240)


def parse_request(text):
    words = shlex.split(text)
    duration, episode, style, idea = 150, 1, DEFAULT_STYLE, []
    for word in words:
        if word.lower().startswith("durasi="):
            val = word.split("=",1)[1].lower()
            if val.endswith("m"): duration = int(val[:-1]) * 60
            else: duration = int(val)
        elif word.lower().startswith("episode="):
            episode = int(word.split("=",1)[1])
        elif word.lower().startswith("gaya="):
            style = word.split("=",1)[1]
        else: idea.append(word)
    if duration < 120 or duration > 180: raise ValueError("Durasi wajib 120-180 detik. Contoh: durasi=150 atau durasi=2m")
    if not 1 <= episode <= 999: raise ValueError("Nomor episode 1-999 ya.")
    if not idea: raise ValueError("Isi idenya setelah /buatkan.")
    return " ".join(idea), duration, episode, style


JOBS = {}
JOBS_LOCK = threading.Lock()
JOB_CANCEL = {}

def work_job(chat_id, idea, seconds, episode, style, mode="free", music_path=None):
    with JOBS_LOCK: JOBS[chat_id] = {"state":"menyusun naskah", "start":time.time()}
    cancel = threading.Event(); JOB_CANCEL[chat_id] = cancel
    work = Path(tempfile.mkdtemp(prefix="story_", dir=str(DATA)))
    try:
        series_path = DATA / f"series_{chat_id}.json"
        previous = json_read(series_path, None) if episode > 1 else None
        doc = build_story(idea, seconds, episode, style, previous, mode)
        doc["episode"] = episode
        full_text = "\n\n".join(scene["narration"] for scene in doc["scenes"])
        write_script_and_srt(doc, seconds, work)
        telegram_api("sendMessage", {"chat_id":chat_id,"text":f"Naskah episode {episode} siap. Model gratis: {doc['provider_used']}. Visual dibuat sebagai ilustrasi storybook 2.5D lokal, tanpa API video berbayar."})
        send_document(chat_id, work / "naskah.txt", f"Naskah: {doc['title']} | Episode {episode}")
        with JOBS_LOCK: JOBS[chat_id]["state"] = "menyiapkan suara/subtitle"
        voice = synthesize(full_text, work)
        if voice is None:
            send_text(chat_id, "espeak-ng tidak tersedia, video akan dibuat dengan subtitle saja (tanpa suara narasi). Kirim audio musik dengan caption /musik kalau ingin suara latar.")
        chunk = seconds / len(doc["scenes"])
        clips = []
        with JOBS_LOCK: JOBS[chat_id]["state"] = "membuat ilustrasi dan gerak kamera"
        for i, scene in enumerate(doc["scenes"], 1):
            if cancel.is_set(): raise Cancelled()
            telegram_api("sendMessage", {"chat_id":chat_id,"text":f"Membuat ilustrasi/animasi kamera {i}/{len(doc['scenes'])}…"})
            clips.append(create_illustrated_clip(scene, doc["characters"], i, chunk, work))
        with JOBS_LOCK: JOBS[chat_id]["state"] = "menyinkronkan subtitle, suara, dan musik"
        out = work / f"episode-{episode}.mp4"
        render_final(clips, voice, out, work / "captions.srt", seconds, music_path, work)
        if cancel.is_set(): raise Cancelled()
        atomic_json(series_path, {"title":doc["title"],"episode":episode,"characters":doc["characters"],"last_summary":doc["episode_summary"],"updated":int(time.time())})
        mb = out.stat().st_size / (1024*1024)
        send_video(chat_id, out, f"{doc['title']} | Episode {episode} | {seconds//60}:{seconds%60:02} | storybook 2.5D | {mb:.1f} MB")
        send_text(chat_id, f"Selesai. Lanjut: /buatkan episode={episode+1} durasi={seconds} ide lanjutan. Ini ilustrasi vektor dengan gerak kamera, bukan animasi generatif frame-by-frame atau lip-sync.")
        with JOBS_LOCK: JOBS[chat_id]["state"] = "selesai"
    except Cancelled:
        try: send_text(chat_id, "Job dibatalkan.")
        except Exception: pass
        with JOBS_LOCK: JOBS[chat_id]["state"] = "dibatalkan"
    except Exception as e:
        try: send_text(chat_id, f"Belum selesai: {str(e)[:400]}\nNaskah mungkin sudah terkirim. Coba lagi saat model gratis tersedia, atau periksa paket server.")
        except Exception: pass
        with JOBS_LOCK: JOBS[chat_id]["state"] = "gagal"
    finally:
        JOB_CANCEL.pop(chat_id, None)
        shutil.rmtree(work, ignore_errors=True)

def owner_ids():
    return {x.strip() for x in cfg("OWNER_IDS").split(",") if x.strip().isdigit()}


def safe_chat_allowed(msg):
    return str((msg.get("from") or {}).get("id", "")) in owner_ids() and (msg.get("chat") or {}).get("type") == "private"


def send_audio(chat_id, path, caption=""):
    raw = Path(path).read_bytes()
    if len(raw) > 49*1024*1024:
        raise RuntimeError("Audio terlalu besar untuk dikirim; batas aman 49 MB")
    telegram_api("sendAudio", {"chat_id":chat_id,"caption":caption[:900],"title":Path(path).stem[:60]},
                 {"audio":(Path(path).name,raw,"audio/mpeg")}, timeout=240)


def send_photo(chat_id, path, caption=""):
    raw = Path(path).read_bytes()
    telegram_api("sendPhoto", {"chat_id":chat_id,"caption":caption[:900]},
                 {"photo":(Path(path).name,raw,"image/png")}, timeout=180)


def ytdlp_exe():
    exe = shutil.which("yt-dlp")
    if not exe:
        raise RuntimeError("Downloader belum terpasang. Instal yt-dlp pada server (tidak perlu API berbayar).")
    return exe


def is_supported_media_url(value):
    parsed = urllib.parse.urlparse(value)
    host = (parsed.hostname or "").lower()
    allowed = ("youtube.com", "youtu.be", "youtube-nocookie.com", "tiktok.com", "vm.tiktok.com", "vt.tiktok.com")
    return parsed.scheme in ("https", "http") and any(host == d or host.endswith("."+d) for d in allowed)


def yt_info(query, search_prefix=None):
    exe = ytdlp_exe()
    target = query
    if search_prefix:
        target = search_prefix + query
    elif not is_supported_media_url(query):
        raise ValueError("Kirim URL YouTube/TikTok yang didukung, atau gunakan perintah pencarian YouTube.")
    try:
        command=[exe,"--dump-single-json","--no-warnings"]
        command += ["--flat-playlist"] if search_prefix else ["--no-playlist"]
        command.append(target)
        p = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=90)
        if p.returncode or not p.stdout.strip(): raise RuntimeError("Platform menolak/tidak memberi hasil. Coba URL lain atau perbarui yt-dlp.")
        return json.loads(p.stdout)
    except subprocess.TimeoutExpired:
        raise RuntimeError("Pencarian media melewati batas waktu") from None
    except json.JSONDecodeError:
        raise RuntimeError("yt-dlp memberikan metadata yang tidak dikenali") from None


def ytdlp_download(url, output_template, audio=False):
    exe = ytdlp_exe()
    args = [exe,"--no-warnings","--no-playlist","--max-filesize","45M","--retries","2","--socket-timeout","20","-o",str(output_template)]
    if audio:
        args += ["-x","--audio-format","mp3","--audio-quality","5"]
    else:
        args += ["-f","bv*[height<=1080]+ba/b[height<=1080]/best","--merge-output-format","mp4"]
    args.append(url)
    try:
        p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        raise RuntimeError("Unduhan melewati batas waktu") from None
    if p.returncode:
        raise RuntimeError("Unduhan gagal, URL mungkin privat/tidak didukung, kena pembatasan, atau berkas >45 MB. Tidak memakai cookies atau melewati login.")
    result = Path(output_template.replace("%(ext)s", "mp3" if audio else "mp4"))
    if not result.exists():
        candidates = list(result.parent.glob(result.stem + ".*"))
        candidates = [p for p in candidates if p.suffix.lower() in ((".mp3",) if audio else (".mp4", ".mkv", ".webm"))]
        if not candidates: raise RuntimeError("Unduhan selesai tetapi berkas hasil tidak ditemukan")
        result = candidates[0]
    if result.stat().st_size > 45*1024*1024: raise RuntimeError("Hasil melebihi batas aman Telegram 45 MB")
    return result


def download_from_message(msg, workdir):
    media_msg = msg.get("reply_to_message") or msg
    media = media_msg.get("video") or media_msg.get("animation") or media_msg.get("audio") or media_msg.get("document")
    if not media and media_msg.get("photo"):
        media = media_msg["photo"][-1]
    if not media or not media.get("file_id"):
        raise ValueError("Balas (reply) video/file/foto itu dengan command ini.")
    name = media.get("file_name") or "media.bin"
    suffix = Path(name).suffix or (".mp4" if media_msg.get("video") else ".bin")
    dest = workdir / ("input"+suffix)
    download_telegram_file(media["file_id"], dest)
    return dest


def make_brat_image(text, workdir):
    text = text.strip()[:220]
    escaped = html.escape(text)
    words = text.split()
    rows=[]; row=""
    for word in words:
        cand=(row+" "+word).strip()
        if len(cand)>18 and row:
            rows.append(row); row=word
        else: row=cand
    if row: rows.append(row)
    rows=rows[:8] or [" "]
    size=max(24,min(76,820//max(10,max(map(len,rows)))))
    start=540-(len(rows)-1)*size*0.63
    tspan="".join(f"<text x='512' y='{start+i*size*1.25:.1f}' text-anchor='middle'>{html.escape(line)}</text>" for i,line in enumerate(rows))
    svg=workdir/"brat.svg"; png=workdir/"brat.png"
    svg.write_text(f"<svg xmlns='http://www.w3.org/2000/svg' width='1024' height='1024'><rect width='100%' height='100%' fill='white'/><g fill='black' font-family='DejaVu Sans,sans-serif' font-weight='900' font-size='{size}'>{tspan}</g></svg>",encoding="utf-8")
    exe=shutil.which("rsvg-convert")
    if not exe: raise RuntimeError("Fitur gambar teks perlu librsvg2-bin")
    run_cmd([exe,"-o",str(png),str(svg)],timeout=60)
    return png


def get_weather(query):
    geo=get_json("https://geocoding-api.open-meteo.com/v1/search?name="+urllib.parse.quote(query)+"&count=1&language=id&format=json",timeout=30)
    results=geo.get("results") or []
    if not results: return "Lokasi tidak ditemukan. Coba nama kota yang lebih spesifik."
    place=results[0]
    url=("https://api.open-meteo.com/v1/forecast?latitude="+str(place["latitude"])+"&longitude="+str(place["longitude"])+"&current=temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m&timezone=auto")
    data=get_json(url,timeout=30); now=data.get("current",{})
    return (f"Cuaca {place.get('name','')} {place.get('admin1','')}: {now.get('temperature_2m','?')}°C, terasa {now.get('apparent_temperature','?')}°C, "
            f"kelembapan {now.get('relative_humidity_2m','?')}%, angin {now.get('wind_speed_10m','?')} km/j, hujan {now.get('precipitation','?')} mm. Data Open-Meteo.")


class _SearchParser(__import__("html.parser", fromlist=["HTMLParser"]).HTMLParser):
    def __init__(self):
        super().__init__(); self.rows=[]; self.current=None; self.in_text=False
    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        if tag=="a" and "result__a" in attrs.get("class",""):
            self.current={"href":attrs.get("href", ""),"text":""}; self.in_text=True
    def handle_data(self,data):
        if self.in_text and self.current is not None: self.current["text"] += data
    def handle_endtag(self,tag):
        if tag=="a" and self.in_text and self.current is not None:
            self.rows.append(self.current); self.current=None; self.in_text=False


def web_search(query):
    url="https://html.duckduckgo.com/html/?q="+urllib.parse.quote(query)
    req=urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0 StoryBot/1.0"})
    try:
        with urllib.request.urlopen(req,timeout=30) as r: page=r.read(2_000_000).decode("utf-8","replace")
    except Exception:
        raise RuntimeError("Pencarian web tidak tersedia sekarang") from None
    parser=_SearchParser(); parser.feed(page)
    rows=[]
    for item in parser.rows[:8]:
        href=item["href"]
        if href.startswith("//duckduckgo.com/l/"):
            q=urllib.parse.parse_qs(urllib.parse.urlparse("https:"+href).query)
            href=urllib.parse.unquote((q.get("uddg") or [href])[0])
        rows.append(f"• {item['text'].strip()}\n{href}")
    return "Hasil pencarian:\n"+"\n\n".join(rows) if rows else "Tidak ada hasil yang terbaca. Coba query lain."


def handle_update(update):
    msg=update.get("message") or update.get("edited_message")
    if not msg: return
    chat=msg.get("chat",{}); chat_id=str(chat.get("id","")); text=(msg.get("text") or msg.get("caption") or "").strip()
    user_id=str((msg.get("from") or {}).get("id",""))
    if text and text.split(maxsplit=1)[0].split("@")[0].lower() == "/id":
        send_text(chat_id,f"Telegram ID kamu: {user_id}. Isi angka ini ke OWNER_IDS di konfigurasi server, lalu restart bot."); return
    if not owner_ids():
        if text.startswith("/start") or text.startswith("/help"):
            send_text(chat_id,"Setup aman: bot hanya membagikan ID melalui /id. Isi OWNER_IDS di konfigurasi server setelah itu, baru perintah owner aktif.")
        return
    if not safe_chat_allowed(msg):
        if text.startswith("/start"): send_text(chat_id,"Bot ini private dan hanya untuk ID owner yang diizinkan.")
        return
    command=text.split(maxsplit=1)[0].split("@")[0].lower() if text else ""
    args=text.split(maxsplit=1)[1] if len(text.split(maxsplit=1))>1 else ""
    if command in ("/start","/help"):
        send_text(chat_id,"StoryBot private siap. Teks memakai model gratis OpenRouter dengan fallback dan resume bila terpotong. Video dibuat lokal sebagai ilustrasi storybook 2.5D + gerak kamera dan subtitle; suara offline opsional (jika eSpeak tersedia), tanpa API video berbayar.\n\n"
          "/buatkan durasi=150 episode=1 Tema bajak laut, tokoh Asep dan Budi\n"
          "/status /batal /resetseri /musikoff\n"
          "Unduh: /play <query/URL YouTube> (audio), /ytmp4 <URL YouTube> (video), /tt <URL TikTok> (video+audio), /ytmch <query> (15 hasil)\n"
          "Tools: /search <query>, /artikan <teks>, /ai <teks>, /kamus <kata>, /infocuaca <kota>\n"
          "Media reply: /tad (ambil audio), /hd, /hdv, /brat <teks>, /bratpjg <teks>\n"
          "Musik latar: kirim audio/file dengan caption /musik. Downloader memerlukan yt-dlp, maksimal hasil 45 MB; hanya konten yang kamu berhak unduh.")
    elif command=="/status":
        with JOBS_LOCK: state=JOBS.get(chat_id,{}).get("state","tidak ada job")
        send_text(chat_id,"Status: "+state)
    elif command=="/batal":
        ev=JOB_CANCEL.get(chat_id)
        if ev: ev.set(); send_text(chat_id,"Diterima. Proses berhenti setelah bagian yang sedang berjalan.")
        else: send_text(chat_id,"Tidak ada job aktif.")
    elif command=="/resetseri":
        try: (DATA/f"series_{chat_id}.json").unlink()
        except FileNotFoundError: pass
        send_text(chat_id,"Konteks serial direset.")
    elif command=="/musikoff":
        try: (DATA/f"music_{chat_id}.mp3").unlink(); send_text(chat_id,"Musik latar dihapus.")
        except FileNotFoundError: send_text(chat_id,"Belum ada musik tersimpan.")
    elif command=="/musik":
        media=msg.get("audio") or msg.get("document")
        if not media: send_text(chat_id,"Kirim MP3/audio sebagai lampiran dengan caption /musik (maksimal 20 MB).")
        else:
            dest=DATA/f"music_{chat_id}.mp3"
            try: download_telegram_file(media["file_id"],dest); send_text(chat_id,"Musik tersimpan untuk video berikutnya.")
            except Exception as e: send_text(chat_id,"Gagal menyimpan musik: "+str(e)[:200])
    elif command=="/buatkan":
        try: idea,seconds,episode,style=parse_request(args)
        except (ValueError,IndexError) as e: send_text(chat_id,str(e)); return
        with JOBS_LOCK:
            if JOBS.get(chat_id,{}).get("state") not in (None,"selesai","gagal","dibatalkan"):
                send_text(chat_id,"Masih ada proses aktif. Cek /status atau /batal dulu."); return
            music=DATA/f"music_{chat_id}.mp3"; music=music if music.exists() else None
            JOBS[chat_id]={"state":"antre","start":time.time()}
        threading.Thread(target=work_job,args=(chat_id,idea,seconds,episode,style,"free",music),daemon=True).start()
        send_text(chat_id,f"Job mulai, episode {episode}, target {seconds}s. /status untuk progres. Semua model teks dibatasi pada model gratis; fallback berbayar dimatikan.")
    elif command in ("/ytmch","/ytscan"):
        if not args: send_text(chat_id,"Pakai: /ytmch kata pencarian"); return
        try:
            info=yt_info(args,search_prefix="ytsearch15:"); entries=info.get("entries") or [info]
            lines=["Hasil Pencarian YouTube (15):"]
            for i,item in enumerate(entries[:15],1):
                title=item.get("title","(judul tidak ada)"); channel=item.get("channel") or item.get("uploader") or "channel tidak diketahui"
                link=item.get("webpage_url") or ("https://youtu.be/"+item["id"] if item.get("id") else "")
                lines.append(f"{i}. {title}\n   {channel}\n   {link}")
            send_text(chat_id,"\n".join(lines))
        except Exception as e: send_text(chat_id,"Pencarian gagal: "+str(e)[:300])
    elif command=="/play":
        if not args: send_text(chat_id,"Pakai: /play judul lagu atau URL YouTube yang kamu berhak unduh."); return
        work=Path(tempfile.mkdtemp(prefix="dl_",dir=str(DATA)))
        try:
            info=yt_info(args,search_prefix="ytsearch1:" if not is_supported_media_url(args) else None)
            if info.get("entries"): info=next((x for x in info["entries"] if x),{})
            url=info.get("webpage_url") or ("https://www.youtube.com/watch?v="+info["id"] if info.get("id") else args)
            if not is_supported_media_url(url): raise RuntimeError("Sumber hasil tidak dikenali sebagai YouTube/TikTok")
            path=ytdlp_download(url,str(work/"audio.%(ext)s"),audio=True)
            send_audio(chat_id,path,f"{info.get('title','Audio')} | {info.get('uploader') or info.get('channel') or ''}".strip())
        except Exception as e: send_text(chat_id,"/play gagal: "+str(e)[:350])
        finally: shutil.rmtree(work,ignore_errors=True)
    elif command in ("/ytmp4","/dl"):
        if not is_supported_media_url(args) or "youtube.com" not in (urllib.parse.urlparse(args).hostname or "") and "youtu.be" not in (urllib.parse.urlparse(args).hostname or ""):
            send_text(chat_id,"Pakai: /ytmp4 URL YouTube publik yang boleh kamu unduh."); return
        work=Path(tempfile.mkdtemp(prefix="ytvideo_",dir=str(DATA)))
        try:
            info=yt_info(args); path=ytdlp_download(args,str(work/"video.%(ext)s"),audio=False)
            send_video(chat_id,path,info.get("title","Video YouTube"))
        except Exception as e: send_text(chat_id,"/ytmp4 gagal: "+str(e)[:350])
        finally: shutil.rmtree(work,ignore_errors=True)
    elif command=="/tt":
        if not is_supported_media_url(args) or "tiktok.com" not in (urllib.parse.urlparse(args).hostname or ""):
            send_text(chat_id,"Pakai: /tt URL TikTok publik."); return
        work=Path(tempfile.mkdtemp(prefix="tt_",dir=str(DATA)))
        try:
            info=yt_info(args)
            path=ytdlp_download(args,str(work/"video.%(ext)s"),audio=False)
            send_video(chat_id,path,f"{info.get('title','TikTok')} | {info.get('uploader') or info.get('creator') or ''}".strip())
            mp3=work/"audio.mp3"
            run_cmd(["ffmpeg","-hide_banner","-loglevel","error","-y","-i",str(path),"-vn","-ac","2","-b:a","128k",str(mp3)],timeout=240)
            send_audio(chat_id,mp3,"Audio dari video TikTok")
        except Exception as e: send_text(chat_id,"/tt gagal: "+str(e)[:350])
        finally: shutil.rmtree(work,ignore_errors=True)
    elif command=="/search":
        if not args: send_text(chat_id,"Pakai: /search kata kunci"); return
        try: send_text(chat_id,web_search(args)[:3500])
        except Exception as e: send_text(chat_id,"Pencarian gagal: "+str(e)[:250])
    elif command in ("/ai","/artikan","/kamus"):
        if not args: send_text(chat_id,"Tambahkan teks/kata setelah command."); return
        if command=="/artikan": prompt="Terjemahkan teks berikut ke Bahasa Indonesia yang natural. Pertahankan maksud dan nada. Jika sudah Indonesia, rapikan saja.\n\n"+args
        elif command=="/kamus": prompt="Jelaskan arti kata dalam Bahasa Indonesia secara singkat, beri satu contoh kalimat. Kata: "+args
        else: prompt=args
        try:
            answer,models=get_chat_completion(prompt,system="Jawab ringkas, akurat, dan dalam Bahasa Indonesia. Jika output terpotong, lanjutkan tanpa mengulang.",max_tokens=3000)
            send_text(chat_id,answer[:12000]+("\n\nModel gratis: "+", ".join(models) if models else ""))
        except Exception as e: send_text(chat_id,"Model gratis belum bisa menjawab: "+str(e)[:300])
    elif command=="/infocuaca":
        if not args: send_text(chat_id,"Pakai: /infocuaca nama kota"); return
        try: send_text(chat_id,get_weather(args))
        except Exception as e: send_text(chat_id,"Info cuaca gagal: "+str(e)[:200])
    elif command=="/brat":
        if not args: send_text(chat_id,"Pakai: /brat teks pendek"); return
        work=Path(tempfile.mkdtemp(prefix="brat_",dir=str(DATA)))
        try: send_photo(chat_id,make_brat_image(args,work),"Gambar teks latar putih")
        except Exception as e: send_text(chat_id,"/brat gagal: "+str(e)[:220])
        finally: shutil.rmtree(work,ignore_errors=True)
    elif command=="/bratpjg":
        if not args: send_text(chat_id,"Pakai: /bratpjg kata satu|kata dua"); return
        work=Path(tempfile.mkdtemp(prefix="bratpjg_",dir=str(DATA)))
        try:
            phrases=[x.strip() for x in args.split("|") if x.strip()][:12]
            images=[make_brat_image(x,work) for x in phrases]
            clips=[]
            for i,img in enumerate(images):
                clip=work/f"{i}.mp4"
                run_cmd(["ffmpeg","-hide_banner","-loglevel","error","-y","-loop","1","-i",str(img),"-t","1.0","-vf","scale=512:512,fps=24,format=yuv420p","-an","-c:v","libx264","-preset","veryfast",str(clip)],timeout=120); clips.append(clip)
            listfile=work/"list.txt"; listfile.write_text("".join(f"file '{x}'\n" for x in clips),encoding="utf-8")
            out=work/"brat.mp4"; run_cmd(["ffmpeg","-hide_banner","-loglevel","error","-y","-f","concat","-safe","0","-i",str(listfile),"-c","copy",str(out)],timeout=180)
            send_video(chat_id,out,"Video teks gaya brat")
        except Exception as e: send_text(chat_id,"/bratpjg gagal: "+str(e)[:220])
        finally: shutil.rmtree(work,ignore_errors=True)
    elif command=="/tad":
        work=Path(tempfile.mkdtemp(prefix="tad_",dir=str(DATA)))
        try:
            source=download_from_message(msg,work); mp3=work/"audio.mp3"
            run_cmd(["ffmpeg","-hide_banner","-loglevel","error","-y","-i",str(source),"-vn","-ac","2","-b:a","128k",str(mp3)],timeout=240)
            send_audio(chat_id,mp3,"Audio hasil ekstrak")
        except Exception as e: send_text(chat_id,"/tad gagal: "+str(e)[:250])
        finally: shutil.rmtree(work,ignore_errors=True)
    elif command in ("/hd","/hdv"):
        work=Path(tempfile.mkdtemp(prefix="upscale_",dir=str(DATA)))
        try:
            source=download_from_message(msg,work)
            isvideo=command=="/hdv" or source.suffix.lower() in (".mp4",".mov",".mkv",".webm")
            out=work/("hasil.mp4" if isvideo else "hasil.png")
            if isvideo:
                run_cmd(["ffmpeg","-hide_banner","-loglevel","error","-y","-i",str(source),"-vf","scale='min(1920,iw*2)':'min(1920,ih*2)':flags=lanczos,unsharp=5:5:0.45","-c:v","libx264","-preset","veryfast","-crf","23","-c:a","aac","-movflags","+faststart",str(out)],timeout=600)
                send_video(chat_id,out,"Di-scale dan di-sharpen lokal, bukan AI detail restoration")
            else:
                run_cmd(["ffmpeg","-hide_banner","-loglevel","error","-y","-i",str(source),"-vf","scale='min(4096,iw*2)':'min(4096,ih*2)':flags=lanczos,unsharp=5:5:0.45","-frames:v","1",str(out)],timeout=300)
                send_photo(chat_id,out,"Di-scale dan di-sharpen lokal, bukan AI detail restoration")
        except Exception as e: send_text(chat_id,command+" gagal: "+str(e)[:250])
        finally: shutil.rmtree(work,ignore_errors=True)
    else:
        send_text(chat_id,"Perintah tidak dikenal. Kirim /help.")

def self_test():
    global DATA, configured_free_models, free_chat_request, post_json
    assert endpoint("https://host/v1", "v1/chat/completions") == "https://host/v1/chat/completions"
    assert endpoint("https://host", "v1/chat/completions") == "https://host/v1/chat/completions"
    assert parse_request('durasi=2m episode=3 gaya="kartun 3D" bajak laut Asep dan Budi') == ("bajak laut Asep dan Budi",120,3,"kartun 3D")
    try: parse_request("durasi=181 ide"); raise AssertionError("duration limit")
    except ValueError: pass
    assert srt_timestamp(61.234) == "00:01:01,234"
    assert is_supported_media_url("https://youtu.be/example")
    assert is_supported_media_url("https://www.tiktok.com/@x/video/1")
    assert not is_supported_media_url("file:///etc/passwd")
    assert not is_supported_media_url("https://evil.example/video")
    assert configured_free_models.__name__ == "configured_free_models"
    saved_post=post_json
    had_key="OPENROUTER_API_KEY" in os.environ
    old_key=os.environ.get("OPENROUTER_API_KEY")
    try:
        os.environ["OPENROUTER_API_KEY"]="test-key-not-real"
        def mock_post(url,payload,headers=None,timeout=120):
            assert url=="https://openrouter.ai/api/v1/chat/completions"
            assert payload["model"].endswith(":free") and all(x.endswith(":free") for x in payload.get("models",[]))
            assert headers["Authorization"]=="Bearer test-key-not-real"
            return {"model":"beta/model:free","choices":[{"finish_reason":"stop","message":{"content":"ok"}}]}
        post_json=mock_post
        assert free_chat_request("test","alpha/model:free",["beta/model:free"])[0]=="ok"
        def mock_paid(*args,**kwargs): return {"model":"provider/paid-model","choices":[{"finish_reason":"stop","message":{"content":"not free"}}]}
        post_json=mock_paid
        try: free_chat_request("test","alpha/model:free",["beta/model:free"]); raise AssertionError("paid result must be rejected")
        except ApiError: pass
    finally:
        post_json=saved_post
        if had_key: os.environ["OPENROUTER_API_KEY"]=old_key
        else: os.environ.pop("OPENROUTER_API_KEY",None)
    old = dict(os.environ)
    try:
        os.environ["FREE_MODELS"]="provider/model:free,other/model:free"
        assert configured_free_models()[:2]==["provider/model:free","other/model:free"]
        os.environ["FREE_MODELS"]="provider/paid-model"
        try: configured_free_models(); raise AssertionError("paid model must be rejected")
        except ApiError: pass
    finally:
        os.environ.clear(); os.environ.update(old)
    doc={"title":"Tes","episode":1,"characters":"Asep dan Budi","episode_summary":"Tes", "scenes":[{"narration":"Cerita pembuka.","caption":"Pembuka","visual_prompt":"bajak laut di kapal"}]}
    with tempfile.TemporaryDirectory() as td:
        d=Path(td); write_script_and_srt(doc,120,d)
        assert (d/"captions.srt").exists() and "Cerita pembuka" in (d/"naskah-baca.txt").read_text()
        make_scene_art(doc["scenes"][0],doc["characters"],1,d/"test.svg")
        assert "<svg" in (d/"test.svg").read_text()
        make_scene_ppm(doc["scenes"][0],1,d/"test.ppm")
        assert (d/"test.ppm").read_bytes().startswith(b"P6\n576 1024\n255\n")
        if shutil.which("rsvg-convert"):
            run_cmd([shutil.which("rsvg-convert"),"-o",str(d/"test.png"),str(d/"test.svg")])
            assert (d/"test.png").stat().st_size>1000
            brat=make_brat_image("Teks uji",d); assert brat.exists()
        old_data,old_models,old_request=DATA,configured_free_models,free_chat_request
        DATA=d/"resume"; DATA.mkdir()
        configured_free_models=lambda:["alpha/model:free","beta/model:free"]
        try:
            calls=[]
            def mock_json(prompt,model,fallbacks=(),system=None,max_tokens=6500):
                calls.append(model)
                if len(calls)==1: return '{"title":"Tes",',"length",model
                assert model=="beta/model:free" and "OUTPUT SEBELUMNYA" in prompt
                return '"characters":"Asep", "episode_summary":"uji", "scenes":[]}',"stop",model
            free_chat_request=mock_json
            parsed,used=generate_resumable("buat JSON",system="json",json_output=True,max_parts=3)
            assert parsed["title"]=="Tes" and used==["alpha/model:free","beta/model:free"]
            assert not list(DATA.glob("resume_*.json"))
            # Exhaustion after a partial response persists the exact output for a later retry.
            calls2=[]
            def mock_limited(prompt,model,fallbacks=(),system=None,max_tokens=6500):
                calls2.append((model,prompt))
                if len(calls2)==1:return "PARTIAL","length",model
                raise ApiError(429,"limited")
            free_chat_request=mock_limited
            try: generate_resumable("resume me",system="test",max_parts=2); raise AssertionError("must persist on exhausted models")
            except ApiError: pass
            progress=list(DATA.glob("resume_*.json")); assert len(progress)==1 and json_read(progress[0],{})["partial"]=="PARTIAL"
            resumed=[]
            def mock_resume(prompt,model,fallbacks=(),system=None,max_tokens=6500):
                resumed.append((model,prompt)); assert "PARTIAL" in prompt; return " DONE","stop",model
            free_chat_request=mock_resume
            result,_=generate_resumable("resume me",system="test",max_parts=2)
            assert result=="PARTIAL DONE" and resumed and resumed[0][0]=="alpha/model:free"
            assert not list(DATA.glob("resume_*.json"))
        finally:
            DATA,configured_free_models,free_chat_request=old_data,old_models,old_request
    print("Self-test PASS: parser, free-only fallback, truncated-output continuation, durable resume, URL safety, SVG/SRT")

def main():
    load_env_file()
    if "--self-test" in sys.argv:
        self_test(); return
    if not cfg("TELEGRAM_BOT_TOKEN"):
        print("ERROR: set TELEGRAM_BOT_TOKEN in environment or bot.env"); sys.exit(2)
    if not owner_ids():
        print("WARNING: OWNER_IDS is empty; setup-only mode is active (/id works, jobs are blocked).")
    for exe in ("ffmpeg", "ffprobe"):
        if not shutil.which(exe):
            print("ERROR: missing", exe, "; minta provider memasang atau menyediakan paket ini"); sys.exit(2)
    if not shutil.which("espeak-ng") and not shutil.which("espeak"):
        print("INFO: eSpeak tidak tersedia; video cerita akan memakai subtitle saja (narasi suara nonaktif).")
    if not shutil.which("rsvg-convert"):
        print("INFO: librsvg tidak tersedia; renderer ilustrasi portable Python akan digunakan.")
    print("StoryBot started. Secrets are not printed.")
    offset = int(json_read(DATA / "telegram_offset.json", {}).get("offset", 0))
    while True:
        try:
            updates = telegram_api("getUpdates", {"offset":offset,"timeout":50,"allowed_updates":["message"]}, timeout=70)
            for upd in updates:
                offset = max(offset, int(upd["update_id"])+1)
                atomic_json(DATA / "telegram_offset.json", {"offset":offset})
                try: handle_update(upd)
                except Exception as e:
                    msg = upd.get("message") or {}
                    try: send_text(str(msg.get("chat",{}).get("id","")), "Terjadi kendala aman: " + str(e)[:250])
                    except Exception: pass
                    print("Update failed:", type(e).__name__)
        except KeyboardInterrupt:
            break
        except Exception as e:
            print("Polling issue:", type(e).__name__)
            time.sleep(5)

if __name__ == "__main__":
    load_env_file()
    main()
