#!/usr/bin/env python3
"""
YouTube → Audiobook Web Interface
"""

import os, json, uuid, time, shutil, subprocess, tempfile, re, csv
import threading, queue, logging, urllib.request, urllib.error
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from logging.handlers import RotatingFileHandler

from flask import Flask, render_template, request, jsonify, Response, send_file
import yt_dlp
import pandas as pd

# ──────────────────────────────────────────────
# App Setup
# ──────────────────────────────────────────────
app = Flask(__name__)
CONFIG_FILE    = Path('config.json')
DEFAULT_OUTPUT = str(Path('audiobook_output').resolve())
CBR_LADDER     = [64, 96, 128, 160, 192, 256, 320]
NON_AUDIO_EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.csv', '.txt', '.md', '.part', '.ytdl', '.json'}
jobs           = {}

# ──────────────────────────────────────────────
# Logging Setup
# ──────────────────────────────────────────────
LOG_FILE = Path(__file__).parent / 'audiobook.log'

def setup_logging():
    fmt = logging.Formatter(
        fmt='%(asctime)s  %(levelname)-8s  %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )
    fh = RotatingFileHandler(LOG_FILE, maxBytes=5*1024*1024, backupCount=3, encoding='utf-8')
    fh.setFormatter(fmt)
    fh.setLevel(logging.DEBUG)
    ch = logging.StreamHandler()
    ch.setFormatter(fmt)
    ch.setLevel(logging.INFO)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    root.addHandler(fh)
    root.addHandler(ch)
    logging.getLogger('werkzeug').setLevel(logging.WARNING)
    logging.getLogger('urllib3').setLevel(logging.WARNING)

setup_logging()
log = logging.getLogger('audiobook')

# ──────────────────────────────────────────────
# Config
# ──────────────────────────────────────────────
def load_config():
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text())
        except Exception:
            pass
    return {'output_dir': DEFAULT_OUTPUT}

def save_config(cfg):
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2))

def get_cookies_opt():
    cfg  = load_config()
    path = cfg.get('cookies_file', '').strip()
    if path and Path(path).is_file():
        return {'cookiefile': path}
    return {}

Path(load_config()['output_dir']).mkdir(parents=True, exist_ok=True)

# ──────────────────────────────────────────────
# Audiobookshelf Cache
# ──────────────────────────────────────────────
_abs_cache = {'data': None, 'ts': 0.0, 'ttl': 600}   # 10-minute TTL

def _abs_fetch(url, token, path, timeout=10):
    """HTTP GET against ABS API, returns parsed JSON."""
    req = urllib.request.Request(
        f"{url.rstrip('/')}{path}",
        headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'}
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())

def _abs_load(force=False):
    """Fetch all ABS data, cache result. Returns dict or None on error."""
    global _abs_cache
    cfg   = load_config()
    url   = cfg.get('abs_url', '').strip().rstrip('/')
    token = cfg.get('abs_token', '').strip()
    if not url or not token:
        return None

    now = time.time()
    if not force and _abs_cache['data'] and (now - _abs_cache['ts']) < _abs_cache['ttl']:
        return _abs_cache['data']

    try:
        # Fetch all libraries and merge data from ALL of them
        libs    = _abs_fetch(url, token, '/api/libraries')
        log.debug('ABS libraries response keys: %s', list(libs.keys()))
        entries = libs.get('libraries', [])
        if not entries:
            log.warning('ABS: no libraries found in response')
            return None

        log.info('ABS: merging data from %d libraries: %s',
                 len(entries), [e.get('name','?') for e in entries])

        def extract_names(lst):
            """Handle both plain strings and dicts with 'name'/'title' key."""
            out = set()
            for x in (lst or []):
                if not x:
                    continue
                if isinstance(x, dict):
                    n = x.get('name') or x.get('title') or ''
                    if n:
                        out.add(n.strip())
                elif isinstance(x, str) and x.strip():
                    out.add(x.strip())
            return out   # return set for easy merging

        all_authors   = set()
        all_narrators = set()
        all_genres    = set()
        all_series    = set()
        all_tags      = set()

        for entry in entries:
            lib_id = entry.get('id', '')
            if not lib_id:
                continue
            lib_name = entry.get('name', lib_id)
            try:
                filter_raw = _abs_fetch(url, token, f'/api/libraries/{lib_id}/filterdata')
                log.debug('ABS [%s] filterdata keys: %s', lib_name, list(filter_raw.keys()))

                all_narrators |= extract_names(filter_raw.get('narrators', []))
                all_series    |= extract_names(filter_raw.get('series',    []))
                all_genres    |= extract_names(filter_raw.get('genres',    []))
                all_tags      |= extract_names(filter_raw.get('tags',      []))

                # Authors from dedicated endpoint
                try:
                    authors_raw = _abs_fetch(url, token, f'/api/libraries/{lib_id}/authors')
                    all_authors |= extract_names(authors_raw.get('authors', []))
                except Exception:
                    all_authors |= extract_names(filter_raw.get('authors', []))

            except Exception as lib_err:
                log.warning('ABS: skipping library "%s": %s', lib_name, lib_err)

        result = {
            'authors':   sorted(all_authors),
            'narrators': sorted(all_narrators),
            'genres':    sorted(all_genres),
            'series':    sorted(all_series),
            'tags':      sorted(all_tags),
            'lib_id':    entries[0].get('id', ''),   # kept for debug route
        }
        _abs_cache['data'] = result
        _abs_cache['ts']   = now
        log.info('ABS data loaded: %d authors, %d narrators, %d genres, %d series, %d tags',
                 len(all_authors), len(all_narrators), len(all_genres), len(all_series), len(all_tags))
        return result
    except Exception as e:
        log.warning('ABS load failed: %s', e)
        return None

# ──────────────────────────────────────────────
# FFmpeg / Encoder Detection
# ──────────────────────────────────────────────
def detect_ffmpeg():
    for c in [shutil.which('ffmpeg'), '/opt/homebrew/bin/ffmpeg', '/usr/local/bin/ffmpeg', '/usr/bin/ffmpeg']:
        if c and os.path.exists(c):
            return c
    return None

def detect_ffprobe(ffmpeg_path):
    p = shutil.which('ffprobe')
    if p: return p
    return ffmpeg_path.replace('ffmpeg', 'ffprobe') if ffmpeg_path else None

FFMPEG    = detect_ffmpeg()
FFPROBE   = detect_ffprobe(FFMPEG) if FFMPEG else None
CPU_COUNT = os.cpu_count() or 2

def detect_encoder():
    if not FFMPEG:
        return ('aac', False, 'FFmpeg not found')
    candidates = [
        ('aac_at',     True,  'Apple AudioToolbox (Hardware)'),
        ('libfdk_aac', False, 'Fraunhofer FDK AAC'),
        ('aac',        False, 'FFmpeg AAC'),
    ]
    try:
        res = subprocess.run([FFMPEG, '-hide_banner', '-encoders'],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=5)
        available = res.stdout
    except Exception:
        return ('aac', False, 'FFmpeg AAC')
    for enc, hw, desc in candidates:
        if enc not in available:
            continue
        try:
            v = subprocess.run(
                [FFMPEG, '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=mono',
                 '-t', '0.1', '-c:a', enc, '-b:a', '64k', '-f', 'null', '-'],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
            if v.returncode == 0:
                return (enc, hw, desc)
        except Exception:
            continue
    return ('aac', False, 'FFmpeg AAC')

ENCODER_INFO = detect_encoder()

# ──────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────
class QuietLog:
    def debug(self, m): pass
    def warning(self, m): pass
    def error(self, m): pass

class CapturingLog:
    def __init__(self):
        self.lines = []
    def debug(self, m):
        if m.strip(): self.lines.append(m)
    def warning(self, m):
        if m.strip(): self.lines.append(f'WARN: {m}')
    def error(self, m):
        if m.strip(): self.lines.append(f'ERR: {m}')

def get_media_duration_sec(file_path):
    if not FFPROBE: return 0
    try:
        out = subprocess.run(
            [FFPROBE, '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'default=noprint_wrappers=1:nokey=1', str(file_path)],
            capture_output=True, text=True, timeout=15)
        return float(out.stdout.strip())
    except Exception:
        return 0

def get_media_bitrate(file_path):
    if not FFPROBE: return 0
    try:
        out = subprocess.run(
            [FFPROBE, '-v', 'error', '-show_entries', 'format=bit_rate',
             '-of', 'default=noprint_wrappers=1:nokey=1', str(file_path)],
            capture_output=True, text=True, timeout=15)
        return int(out.stdout.strip()) // 1000
    except Exception:
        return 0

def pick_bitrate(source_kbps):
    if source_kbps <= 0: return '192k'
    ceiling = source_kbps * 1.10
    for kbps in reversed(CBR_LADDER):
        if kbps <= ceiling:
            return f'{kbps}k'
    return '64k'

def find_audio_file(folder, files_before=None):
    all_files = set(f for f in folder.glob('*') if f.is_file())
    new_files = (all_files - files_before) if files_before else all_files
    def is_audio(f):
        return (f.suffix.lower() not in NON_AUDIO_EXTS
                and not f.name.endswith('.part')
                and not f.name.endswith('.ytdl')
                and f.suffix != '')
    candidates = [f for f in new_files if is_audio(f)]
    if candidates: return candidates[0]
    candidates = [f for f in all_files if is_audio(f)]
    if candidates: return candidates[0]
    return None

def encode_with_progress(ffmpeg, audio_file, encoded, enc_name, target_br, duration_sec, push_progress_cb):
    timeout_sec = max(600, int(duration_sec * 3)) if duration_sec > 0 else 600

    # Leave cores free for OS, Audiobookshelf, and Flask.
    # AAC encoding doesn't scale usefully beyond 4 threads anyway.
    enc_threads = str(max(1, min(4, CPU_COUNT - 2)))
    log.debug('ENCODE  file=%s  enc=%s  br=%s  dur=%.0fs  timeout=%ds  threads=%s',
              audio_file.name, enc_name, target_br, duration_sec, timeout_sec, enc_threads)

    enc_cmd = [
        ffmpeg, '-y', '-threads', enc_threads,
        '-i', str(audio_file), '-vn',
        '-c:a', enc_name, '-b:a', target_br,
        '-threads', enc_threads,
        '-progress', 'pipe:1', '-nostats',
        str(encoded)
    ]

    def _run(cmd):
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            for line in proc.stdout:
                line = line.strip()
                if line.startswith('out_time_us='):
                    try:
                        us = int(line.split('=')[1])
                        if duration_sec > 0:
                            pct = min(99, int((us / 1_000_000) / duration_sec * 100))
                            push_progress_cb(pct)
                    except Exception:
                        pass
            try:
                proc.wait(timeout=timeout_sec)
            except subprocess.TimeoutExpired:
                log.error('ENCODE TIMEOUT after %ds — killing FFmpeg (file=%s)', timeout_sec, audio_file.name)
                proc.kill()
                proc.wait()
                return False
            return proc.returncode == 0
        except Exception:
            return False

    ok = _run(enc_cmd)
    if not ok and enc_name != 'aac':
        fb_cmd = [('aac' if c == enc_name else c) for c in enc_cmd]
        ok = _run(fb_cmd)
    return ok

# ──────────────────────────────────────────────
# Conversion Worker
# ──────────────────────────────────────────────
def process_single_video(video_url, idx, total, metadata, chapters_text, tmp, push, push_progress, output_dir):
    label = f'[{idx}/{total}] ' if total > 1 else ''

    with yt_dlp.YoutubeDL({'quiet': True, 'logger': QuietLog(), **get_cookies_opt()}) as ydl:
        vinfo = ydl.extract_info(video_url, download=False)

    raw_title = (metadata.get('title') if not (total > 1) else None) or vinfo.get('title', 'Audiobook')
    raw_title = raw_title.replace('/', '-')
    duration  = vinfo.get('duration', 0) or 0

    folder = tmp / f'job_{idx}'
    folder.mkdir(exist_ok=True)

    # ── Thumbnail ────────────────────────────
    push('log', f'{label}🖼️  Thumbnail...')
    thumb_out = str(folder / 'thumb')
    try:
        with yt_dlp.YoutubeDL({'skip_download': True, 'writethumbnail': True,
                                'outtmpl': f'{thumb_out}.%(ext)s',
                                'quiet': True, 'logger': QuietLog(), **get_cookies_opt()}) as ydl:
            ydl.download([video_url])
    except Exception:
        pass
    cover = None
    for ext in ['jpg', 'jpeg', 'png', 'webp']:
        p = Path(f'{thumb_out}.{ext}')
        if p.exists():
            jpg = Path(f'{thumb_out}.jpg')
            subprocess.run([FFMPEG, '-i', str(p), str(jpg), '-y'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if p != jpg and p.exists(): p.unlink()
            cover = jpg
            break

    # ── Chapters ─────────────────────────────
    chapters_data = vinfo.get('chapters', [])
    csv_path = None
    if chapters_data:
        push('log', f'{label}📖 {len(chapters_data)} Kapitel')
        csv_path = folder / 'chapters.csv'
        with open(csv_path, 'w', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            w.writerow(['start', 'end', 'title'])
            for i, ch in enumerate(chapters_data):
                s = ch['start_time']
                start = f"{int(s//3600):02}:{int(s%3600//60):02}:{int(s%60):02}"
                if i < len(chapters_data) - 1:
                    e = chapters_data[i+1]['start_time']
                    end = f"{int(e//3600):02}:{int(e%3600//60):02}:{int(e%60):02}"
                else:
                    end = ""
                w.writerow([start, end, ch['title']])

    if chapters_text and chapters_text.strip() and chapters_text.strip() != '__none__':
        pattern = re.compile(r'(\d{1,2}:\d{2}:\d{2})\s*[-–]\s*(.+)')
        parsed = []
        for line in chapters_text.strip().splitlines():
            m = pattern.match(line.strip())
            if m: parsed.append((m.group(1), m.group(2).strip()))
        if parsed:
            def hms_s(t):
                p = [int(x) for x in t.split(':')]
                return p[0]*3600 + p[1]*60 + p[2]
            def s_hms(s):
                h, r = divmod(int(s), 3600); mi, sc = divmod(r, 60)
                return f"{h:02}:{mi:02}:{sc:02}"
            sc = sorted(parsed, key=lambda x: hms_s(x[0]))
            csv_path = folder / 'chapters.csv'
            with open(csv_path, 'w', newline='', encoding='utf-8') as f:
                w = csv.writer(f)
                w.writerow(['start', 'end', 'title'])
                for i, (t, title) in enumerate(sc):
                    end_sec = hms_s(sc[i+1][0]) if i < len(sc)-1 else duration
                    w.writerow([t, s_hms(end_sec), title])
            push('log', f'{label}✏️  {len(parsed)} benutzerdefinierte Kapitel')

    # ── Download ──────────────────────────────
    push('log', f'{label}⬇️  Lade Audio herunter...')
    files_before = set(f for f in folder.glob('*') if f.is_file())
    audio_file   = None

    ck = get_cookies_opt()
    if ck:
        push('log', f'{label}🍪 Cookies aktiv: {ck["cookiefile"]}')
    else:
        push('log', f'{label}⚠️  Keine Cookies konfiguriert (bei Bot-Fehler: Cookies einrichten)')

    # Base options shared by all attempts
    base_dl_opts = {
        'outtmpl':          str(folder / 'audio.%(ext)s'),
        'quiet':            True,
        'no_warnings':      True,
        'logger':           None,       # replaced per attempt
        'postprocessors':   [],
        # Do NOT set check_formats or extractor_args here —
        # DASH is the only audio format many videos offer,
        # skipping it or pre-checking URLs breaks downloads silently.
        **ck,
    }

    # Attempt list — from most specific to most permissive
    attempts = [
        # 1. Best audio-only, any container including DASH/WebM
        {'format': 'bestaudio/best'},
        # 2. Any audio-only explicitly
        {'format': 'bestaudio'},
        # 3. Any stream (FFmpeg strips video with -vn)
        {'format': 'best'},
        # 4. Absolute fallback — let yt-dlp pick freely
        {'format': None},
    ]

    for attempt in attempts:
        log_cap = CapturingLog()
        dl_opts = {**base_dl_opts, 'logger': log_cap}
        dl_opts.update({k: v for k, v in attempt.items() if v is not None})
        if attempt.get('format') is None:
            dl_opts.pop('format', None)

        fmt_label = attempt.get('format') or 'auto'
        try:
            with yt_dlp.YoutubeDL(dl_opts) as ydl:
                ret = ydl.download([video_url])
            # yt-dlp returns 0 on success, 1 on error (without raising)
            if ret != 0:
                raise RuntimeError(f'yt-dlp exit code {ret}')
        except Exception as e:
            err_lines = [l for l in log_cap.lines
                         if any(k in l for k in ['ERROR', 'Sign in', 'bot',
                                                  'unavailable', 'blocked', 'private', 'format'])]
            for line in (err_lines or log_cap.lines)[-3:]:
                push('log', f'   {line}')
            push('log', f'   ⚠️ [{fmt_label}] {e}')
            log.debug('[job:%s] download attempt "%s" failed: %s', job_id[:8] if "job_id" in dir() else "?", fmt_label, e)
            continue

        audio_file = find_audio_file(folder, files_before)
        if audio_file:
            push('log', f'{label}✅ Download [{fmt_label}]: {audio_file.name}')
            break
        else:
            push('log', f'   ⚠️ [{fmt_label}] kein Fehler, aber keine Datei erstellt')

    if not audio_file:
        hint = '' if ck else ' → Cookies einrichten (Bereich "YouTube-Authentifizierung")'
        # Suggest yt-dlp update as likely fix
        raise RuntimeError(
            f'{label}Download fehlgeschlagen (alle Formate versucht).{hint}\n'
            f'Tipp: yt-dlp aktualisieren →  pip install --upgrade yt-dlp'
        )

    # ── Encode ────────────────────────────────
    push('log', f'{label}⚙️  Kodiere Audio...')
    source_kbps  = get_media_bitrate(audio_file)
    duration_sec = get_media_duration_sec(audio_file) or duration
    target_br    = pick_bitrate(source_kbps)
    enc_name, _, enc_desc = ENCODER_INFO
    push('log', f'{label}📊 {source_kbps} kbps → {target_br}  [{enc_desc}]')

    out_dir = folder / 'out'
    out_dir.mkdir(exist_ok=True)
    encoded = out_dir / 'encoded.m4a'

    def enc_progress(pct):
        push_progress(int(40 + pct * 0.40), f'{label}Kodierung {pct}%')

    ok = encode_with_progress(FFMPEG, audio_file, encoded, enc_name, target_br, duration_sec, enc_progress)
    if not ok:
        raise RuntimeError(f'{label}Encoding fehlgeschlagen')
    push('log', f'{label}✅ Kodierung abgeschlossen')

    # ── Mux ───────────────────────────────────
    push('log', f'{label}📦 Erstelle M4B...')
    push_progress(82, f'{label}Muxing...')

    safe_title = re.sub(r'[<>:"/\\|?*]', '_', raw_title)[:200]
    final_m4b  = out_dir / f'{safe_title}.m4b'

    # Standard + extended metadata
    # grouping  → ABS reads this as Series
    # genre     → Genre/Kategorie combined (fallback)
    book_meta = {
        'title':        metadata.get('title') or raw_title,
        'artist':       metadata.get('author', ''),
        'album':        metadata.get('title') or raw_title,
        'album_artist': metadata.get('author', ''),
        'composer':     metadata.get('narrator', ''),
        'date':         metadata.get('year', ''),
        'genre':        metadata.get('genre', 'Audiobook'),
        'grouping':     metadata.get('series', ''),   # ABS: Series
        'comment':      metadata.get('description', ''),
    }
    # category stored as subtitle tag
    if metadata.get('category'):
        book_meta['subtitle'] = metadata['category']

    has_chapters = csv_path and csv_path.exists()
    meta_file = out_dir / 'metadata.txt'

    if has_chapters:
        try:
            df = pd.read_csv(csv_path)
            def parse_t(t):
                clean = str(t).replace(',', '.').strip()
                parts = list(map(float, clean.split(':')))
                mults = [1000, 60000, 3600000]
                return int(sum(p * mults[i] for i, p in enumerate(reversed(parts))))
            segs = []
            for _, row in df.iterrows():
                s = parse_t(row['start'])
                e = parse_t(row['end']) if pd.notna(row.get('end')) and str(row.get('end','')) not in ('','nan') else None
                segs.append((s, e, str(row['title']).strip()))
            if segs and segs[-1][1] is None:
                segs[-1] = (segs[-1][0], int(duration_sec * 1000), segs[-1][2])
            with open(meta_file, 'w', encoding='utf-8-sig') as mf:
                mf.write(';FFMETADATA1\n')
                for k, v in book_meta.items():
                    if v: mf.write(f'{k}={v}\n')
                mf.write('\n')
                for s, e, t in segs:
                    mf.write(f'[CHAPTER]\nTIMEBASE=1/1000\nSTART={s}\nEND={e}\ntitle={t}\n\n')
        except Exception as ce:
            push('log', f'⚠️ Kapitel: {ce}')
            has_chapters = False

    if not has_chapters:
        with open(meta_file, 'w', encoding='utf-8-sig') as mf:
            mf.write(';FFMETADATA1\n')
            for k, v in book_meta.items():
                if v: mf.write(f'{k}={v}\n')

    if not cover or not cover.exists():
        cover = out_dir / 'cover.jpg'
        subprocess.run([FFMPEG, '-y', '-f', 'lavfi', '-i',
                        'color=c=e8e0d4:size=500x500:rate=1', '-frames:v', '1', str(cover)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    mux_cmd = [FFMPEG, '-y',
               '-i', str(encoded), '-i', str(cover),
               '-f', 'ffmetadata', '-i', str(meta_file),
               '-map_metadata', '2']
    if has_chapters:
        mux_cmd += ['-map_chapters', '2']
    mux_cmd += ['-map', '0:a', '-map', '1:v', '-c', 'copy',
                '-disposition:v:0', 'attached_pic',
                '-movflags', '+faststart', '-brand', 'M4B ', '-f', 'mp4',
                str(final_m4b)]
    r = subprocess.run(mux_cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f'Muxing fehlgeschlagen: {r.stderr[-300:]}')

    dest = Path(output_dir) / final_m4b.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(str(final_m4b), str(dest))
    size_mb = dest.stat().st_size / (1024 * 1024)
    push('log', f'{label}✅ Gespeichert: {dest.name} ({size_mb:.1f} MB)')
    return str(dest)


def run_conversion(job_id, videos, shared_meta, chapters_text, output_dir):
    q = jobs[job_id]['queue']

    def push(type_, text):
        q.put({'type': type_, 'text': text})
        # Mirror to job state for reconnecting clients
        job = jobs.get(job_id, {})
        if type_ in ('log', 'stage'):
            lines = job.get('log', [])
            lines.append({'type': type_, 'text': text})
            job['log'] = lines[-200:]   # keep last 200 lines
        if type_ == 'error':
            log.error('[job:%s] %s', job_id[:8], text)
            job['status'] = 'error'
        elif type_ == 'stage':
            log.info('[job:%s] STAGE  %s', job_id[:8], text)
            job['label'] = text
        elif type_ == 'log':
            log.debug('[job:%s] %s', job_id[:8], text)
        elif type_ == 'done':
            log.info('[job:%s] DONE   %s', job_id[:8], text)
            job['status'] = 'done'
            try:
                job['files'] = json.loads(text)
            except Exception:
                pass

    def push_progress(pct, label=''):
        q.put({'type': 'progress', 'pct': pct, 'label': label})
        job = jobs.get(job_id, {})
        job['pct']   = pct
        job['label'] = label
        log.debug('[job:%s] PROG   %3d%%  %s', job_id[:8], pct, label)

    if not FFMPEG:
        push('error', '❌ FFmpeg nicht gefunden.')
        return

    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp   = Path(tmp)
            total = len(videos)
            produced = []
            push_progress(2, 'Gestartet')

            for idx, vid in enumerate(videos, 1):
                push('stage', f'Video {idx}/{total}: {vid.get("title","") or "…"}')
                push_progress(int(2 + (idx-1)/total * 95), f'{idx}/{total}')

                meta = {
                    'title':       vid.get('title', ''),
                    'author':      vid.get('author', ''),
                    'narrator':    shared_meta.get('narrator', ''),
                    'year':        shared_meta.get('year', ''),
                    'genre':       shared_meta.get('genre', 'Audiobook'),
                    'description': shared_meta.get('description', ''),
                    # Per-video series takes priority; fall back to shared series
                    'series':      vid.get('series', '') or shared_meta.get('series', ''),
                    'category':    shared_meta.get('category', ''),
                }

                try:
                    dest = process_single_video(
                        vid['url'], idx, total,
                        meta, chapters_text,
                        tmp, push, push_progress, output_dir
                    )
                    produced.append(dest)
                    push_progress(int(2 + idx/total * 95), f'{idx}/{total} fertig')
                except Exception as vid_err:
                    push('log', f'[{idx}/{total}] ❌ Übersprungen: {vid_err}')
                    push_progress(int(2 + idx/total * 95), f'{idx}/{total} fehlgeschlagen — weiter')

            push_progress(100, 'Fertig')
            push('done', json.dumps(produced))

    except Exception as e:
        push('error', f'❌ {str(e)}')

# ──────────────────────────────────────────────
# Routes
# ──────────────────────────────────────────────
@app.route('/')
def index():
    cfg          = load_config()
    cookies_file = cfg.get('cookies_file', '')
    cookies_ok   = bool(cookies_file and Path(cookies_file).is_file())
    abs_url      = cfg.get('abs_url', '')
    abs_token    = cfg.get('abs_token', '')
    abs_ok       = bool(abs_url and abs_token)
    return render_template('index.html',
                           ffmpeg_ok=bool(FFMPEG),
                           encoder=ENCODER_INFO[2],
                           output_dir=cfg['output_dir'],
                           cpu_count=CPU_COUNT,
                           cookies_file=cookies_file,
                           cookies_ok=cookies_ok,
                           abs_url=abs_url,
                           abs_token=abs_token,
                           abs_ok=abs_ok)

@app.route('/api/system')
def api_system():
    cfg          = load_config()
    cookies_file = cfg.get('cookies_file', '')
    return jsonify({
        'ffmpeg':       bool(FFMPEG),
        'encoder':      ENCODER_INFO[2],
        'encoder_name': ENCODER_INFO[0],
        'cpu_count':    CPU_COUNT,
        'output_dir':   cfg['output_dir'],
        'cookies_ok':   bool(cookies_file and Path(cookies_file).is_file()),
        'abs_ok':       bool(cfg.get('abs_url') and cfg.get('abs_token')),
    })

# ── ABS Config ────────────────────────────────
@app.route('/api/abs-config', methods=['POST'])
def api_abs_config():
    data  = request.json
    url   = data.get('url', '').strip().rstrip('/')
    token = data.get('token', '').strip()

    cfg = load_config()
    cfg['abs_url']   = url
    cfg['abs_token'] = token
    cfg.pop('abs_library_id', None)  # reset cached library on config change
    save_config(cfg)

    # Invalidate cache
    _abs_cache['data'] = None
    _abs_cache['ts']   = 0.0

    if not url or not token:
        return jsonify({'ok': True, 'active': False})

    try:
        libs      = _abs_fetch(url, token, '/api/libraries')
        lib_names = [l.get('name', '') for l in libs.get('libraries', [])]
        log.info('ABS connected: %s  libraries=%s', url, lib_names)
        return jsonify({'ok': True, 'active': True, 'libraries': lib_names})
    except Exception as e:
        log.warning('ABS connection test failed: %s', e)
        return jsonify({'error': f'Verbindung fehlgeschlagen: {e}'}), 400

@app.route('/api/abs-data')
def api_abs_data():
    force  = request.args.get('refresh') == '1'
    result = _abs_load(force=force)
    if result is None:
        cfg = load_config()
        if not cfg.get('abs_url') or not cfg.get('abs_token'):
            return jsonify({'error': 'Audiobookshelf nicht konfiguriert', 'unconfigured': True}), 200
        return jsonify({'error': 'ABS nicht erreichbar — Details im Log prüfen'}), 503
    return jsonify(result)

@app.route('/api/abs-debug')
def api_abs_debug():
    """Raw ABS API responses for debugging — accessible at /api/abs-debug in browser."""
    cfg   = load_config()
    url   = cfg.get('abs_url', '').strip().rstrip('/')
    token = cfg.get('abs_token', '').strip()
    lib_id = cfg.get('abs_library_id', '')
    if not url or not token:
        return jsonify({'error': 'ABS nicht konfiguriert'}), 400
    try:
        out = {}
        out['libraries']  = _abs_fetch(url, token, '/api/libraries')
        if lib_id:
            out['filterdata'] = _abs_fetch(url, token, f'/api/libraries/{lib_id}/filterdata')
            out['authors_ep'] = _abs_fetch(url, token, f'/api/libraries/{lib_id}/authors')
        return jsonify(out)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

# ── Cookies ───────────────────────────────────
@app.route('/api/set-cookies', methods=['POST'])
def api_set_cookies():
    path = request.json.get('path', '').strip()
    cfg  = load_config()
    if not path:
        cfg['cookies_file'] = ''
        save_config(cfg)
        return jsonify({'ok': True, 'active': False})
    p = Path(path)
    if not p.is_file():
        return jsonify({'error': f'Datei nicht gefunden: {path}'}), 400
    cfg['cookies_file'] = path
    save_config(cfg)
    return jsonify({'ok': True, 'active': True, 'path': path})

@app.route('/api/upload-cookies', methods=['POST'])
def api_upload_cookies():
    data    = request.json
    content = data.get('content', '').strip()
    if not content:
        cfg = load_config()
        cfg['cookies_file'] = ''
        save_config(cfg)
        return jsonify({'ok': True, 'active': False})
    lines = [l for l in content.splitlines() if l.strip()]
    if not any('youtube.com' in l or 'google.com' in l or 'yt' in l.lower() for l in lines):
        return jsonify({'error': 'Keine YouTube-Cookies gefunden. Bitte vollständige cookies.txt einfügen.'}), 400
    if not content.startswith('# Netscape HTTP Cookie File'):
        content = '# Netscape HTTP Cookie File\n' + content
    cookies_path = Path(__file__).parent / 'cookies.txt'
    cookies_path.write_text(content, encoding='utf-8')
    cfg = load_config()
    cfg['cookies_file'] = str(cookies_path)
    save_config(cfg)
    yt_lines = [l for l in lines if 'youtube.com' in l or 'google.com' in l]
    return jsonify({'ok': True, 'active': True, 'path': str(cookies_path), 'yt_count': len(yt_lines)})

# ── Directory Browser ─────────────────────────
@app.route('/api/browse')
def api_browse():
    path = request.args.get('path', '/')
    try:
        p = Path(path).resolve()
        if not p.is_dir(): p = p.parent
        entries = []
        if p != p.parent:
            entries.append({'name': '..', 'path': str(p.parent), 'is_dir': True})
        for child in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
            if child.name.startswith('.'): continue
            try:
                entries.append({'name': child.name, 'path': str(child), 'is_dir': child.is_dir()})
            except PermissionError:
                continue
        return jsonify({'current': str(p), 'entries': entries})
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/mkdir', methods=['POST'])
def api_mkdir():
    path = request.json.get('path', '').strip()
    if not path:
        return jsonify({'error': 'Kein Pfad angegeben'}), 400
    try:
        Path(path).mkdir(parents=True, exist_ok=True)
        return jsonify({'ok': True, 'path': path})
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/set-output', methods=['POST'])
def api_set_output():
    path = request.json.get('path', '').strip()
    if not path:
        return jsonify({'error': 'Kein Pfad angegeben'}), 400
    try:
        Path(path).mkdir(parents=True, exist_ok=True)
        cfg = load_config()
        cfg['output_dir'] = path
        save_config(cfg)
        return jsonify({'ok': True, 'path': path})
    except Exception as e:
        return jsonify({'error': str(e)}), 400

# ── Video Info ────────────────────────────────
def fmt_dur(sec):
    if not sec: return ''
    h, r = divmod(int(sec), 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"

@app.route('/api/info', methods=['POST'])
def api_info():
    url = request.json.get('url', '').strip()
    if not url:
        return jsonify({'error': 'Keine URL'}), 400
    log.info('INFO  url=%s', url)
    try:
        opts = {'quiet': True, 'logger': QuietLog(), 'no_warnings': True,
                'extract_flat': True, **get_cookies_opt()}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)

        if info.get('_type') == 'playlist':
            entries = info.get('entries', [])
            videos  = []
            for e in entries:
                if not e: continue
                vid_id = e.get('id', '')
                thumb  = e.get('thumbnail') or (f"https://i.ytimg.com/vi/{vid_id}/mqdefault.jpg" if vid_id else '')
                videos.append({
                    'id':       vid_id,
                    'url':      e.get('url') or e.get('webpage_url') or f"https://www.youtube.com/watch?v={vid_id}",
                    'title':    e.get('title', ''),
                    'uploader': e.get('uploader') or e.get('channel', ''),
                    'duration': fmt_dur(e.get('duration')),
                    'thumbnail': thumb,
                })
            return jsonify({
                'is_playlist':         True,
                'playlist_title':      info.get('title', 'Playlist'),
                'playlist_uploader':   info.get('uploader') or info.get('channel', ''),
                'count':               len(videos),
                'videos':              videos,
            })

        dur = info.get('duration', 0)
        h, r = divmod(int(dur), 3600)
        m, s = divmod(r, 60)
        return jsonify({
            'is_playlist': False,
            'title':       info.get('title', ''),
            'duration':    f"{h:02}:{m:02}:{s:02}",
            'thumbnail':   info.get('thumbnail', ''),
            'uploader':    info.get('uploader', ''),
            'upload_date': info.get('upload_date', ''),
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 400

# ── Convert ───────────────────────────────────
@app.route('/api/convert', methods=['POST'])
def api_convert():
    data       = request.json
    cfg        = load_config()
    output_dir = data.get('output_dir') or cfg['output_dir']

    videos = data.get('videos')
    if not videos:
        url = data.get('url', '').strip()
        if not url:
            return jsonify({'error': 'Keine URL'}), 400
        videos = [{'url': url, 'title': data.get('title',''), 'author': data.get('author','')}]

    if not videos:
        return jsonify({'error': 'Keine Videos angegeben'}), 400

    shared_meta = {
        'narrator':    data.get('narrator', ''),
        'year':        data.get('year', ''),
        'genre':       data.get('genre', 'Audiobook'),
        'description': data.get('description', ''),
        'series':      data.get('series', ''),
        'category':    data.get('category', ''),
    }

    job_id = str(uuid.uuid4())
    jobs[job_id] = {
        'queue':  queue.Queue(),
        'files':  [],
        'status': 'running',   # running | done | error
        'pct':    0,
        'label':  'Gestartet',
        'log':    [],          # last 200 lines for reconnect replay
    }
    log.info('CONVERT job=%s  videos=%d  output=%s', job_id[:8], len(videos), output_dir)

    t = threading.Thread(target=run_conversion,
                         args=(job_id, videos, shared_meta, data.get('chapters',''), output_dir),
                         daemon=True)
    t.start()
    return jsonify({'job_id': job_id})

# ── SSE Stream ────────────────────────────────
@app.route('/api/stream/<job_id>')
def api_stream(job_id):
    if job_id not in jobs:
        return jsonify({'error': 'Job nicht gefunden'}), 404

    def generate():
        q = jobs[job_id]['queue']
        while True:
            try:
                msg = q.get(timeout=20)
            except queue.Empty:
                yield 'data: {"type":"ping"}\n\n'
                continue
            yield f'data: {json.dumps(msg)}\n\n'
            if msg.get('type') in ('done', 'error'):
                if msg.get('type') == 'done':
                    try:
                        jobs[job_id]['files'] = json.loads(msg.get('text', '[]'))
                    except Exception:
                        pass
                break

    return Response(generate(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

@app.route('/api/files/<job_id>')
def api_files(job_id):
    if job_id not in jobs:
        return jsonify({'error': 'Job nicht gefunden'}), 404
    result = []
    for i, f in enumerate(jobs[job_id].get('files', [])):
        p = Path(f)
        if p.exists():
            result.append({'name': p.name, 'path': str(p),
                           'size_mb': round(p.stat().st_size/1024/1024, 1), 'idx': i})
    return jsonify(result)

@app.route('/api/job-status/<job_id>')
def api_job_status(job_id):
    """Lightweight status endpoint for reconnecting clients.
    Returns current progress, recent log lines, and final status.
    Used when the SSE connection was lost (e.g. client sleep) and needs to resync."""
    if job_id not in jobs:
        return jsonify({'error': 'Job nicht gefunden', 'gone': True}), 404
    job = jobs[job_id]
    return jsonify({
        'status': job.get('status', 'running'),
        'pct':    job.get('pct', 0),
        'label':  job.get('label', ''),
        'log':    job.get('log', []),
        'files':  [{'name': Path(f).name,
                    'size_mb': round(Path(f).stat().st_size/1024/1024, 1),
                    'idx': i}
                   for i, f in enumerate(job.get('files', [])) if Path(f).exists()],
    })

if __name__ == '__main__':
    log.info('='*60)
    log.info('YouTube → Audiobook  gestartet')
    log.info('FFmpeg:      %s', FFMPEG or '❌ FEHLT')
    log.info('Encoder:     %s', ENCODER_INFO[2])
    log.info('CPU-Kerne:   %d', CPU_COUNT)
    log.info('Ausgabe:     %s', load_config()["output_dir"])
    log.info('Log-Datei:   %s', LOG_FILE)
    log.info('='*60)
    print(f"🎧  YouTube → Audiobook  |  FFmpeg: {FFMPEG or '❌ FEHLT'}  |  Encoder: {ENCODER_INFO[2]}  |  CPUs: {CPU_COUNT}")
    print(f"📁  Ausgabeordner: {load_config()['output_dir']}")
    print(f"📋  Log-Datei:     {LOG_FILE}")
    print("🌐  http://localhost:5000\n")
    app.run(debug=False, host='0.0.0.0', port=5000, threaded=True)
