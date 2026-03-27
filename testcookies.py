#!/usr/bin/env python3
"""
Cookie-Diagnose und Test-Skript für youtube-audiobook-web
Ausführen auf dem Server:
  cd /opt/youtube-audiobook-web
  source venv/bin/activate
  python3 test_cookies.py
"""

import sys, json
from pathlib import Path

# ── 1. Config lesen ──────────────────────────────────────────────────────────
CONFIG_FILE = Path('config.json')
if not CONFIG_FILE.exists():
    print("❌ config.json nicht gefunden — App noch nie gestartet oder falsches Verzeichnis?")
    print(f"   Aktuelles Verzeichnis: {Path('.').resolve()}")
    sys.exit(1)

cfg = json.loads(CONFIG_FILE.read_text())
print(f"📄 config.json: {CONFIG_FILE.resolve()}")
print(f"   output_dir:   {cfg.get('output_dir', '(nicht gesetzt)')}")
print(f"   cookies_file: {cfg.get('cookies_file', '(nicht gesetzt)')}")
print()

# ── 2. Cookie-Datei prüfen ───────────────────────────────────────────────────
cookies_path = cfg.get('cookies_file', '').strip()
if not cookies_path:
    print("⚠️  Kein cookies_file in config.json — Cookies im Web-Interface einrichten.")
    sys.exit(1)

p = Path(cookies_path)
if not p.is_file():
    print(f"❌ Cookies-Datei nicht gefunden: {cookies_path}")
    print(f"   Aktueller Pfad aufgelöst: {p.resolve()}")
    sys.exit(1)

size = p.stat().st_size
print(f"✅ Cookies-Datei: {cookies_path}  ({size} Bytes)")

# Format prüfen
lines = p.read_text(errors='ignore').splitlines()
first = lines[0] if lines else ''
if 'Netscape' in first or 'HTTP Cookie' in first:
    print(f"✅ Format: Netscape HTTP Cookie File ✓")
    # Count youtube.com cookie entries
    yt_cookies = [l for l in lines if 'youtube.com' in l or 'google.com' in l]
    print(f"   YouTube/Google Cookie-Zeilen: {len(yt_cookies)}")
    if len(yt_cookies) == 0:
        print("   ⚠️  Keine youtube.com Cookies gefunden — bist du auf youtube.com eingeloggt gewesen?")
else:
    print(f"⚠️  Unbekanntes Format. Erste Zeile: {first!r}")
    print("   Erwartet: '# Netscape HTTP Cookie File'")
print()

# ── 3. yt-dlp prüfen ─────────────────────────────────────────────────────────
try:
    import yt_dlp
    print(f"✅ yt-dlp Version: {yt_dlp.version.__version__}")
except ImportError:
    print("❌ yt-dlp nicht importierbar. Venv aktiviert?  source venv/bin/activate")
    sys.exit(1)

# ── 4. Info-Abruf MIT Cookies testen ─────────────────────────────────────────
TEST_URL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
print(f"\n🔍 Info-Test MIT Cookies: {TEST_URL}")

errors_seen = []

class VerboseLog:
    def debug(self, m):
        pass  # zu viel Output
    def warning(self, m):
        if m.strip():
            print(f"   WRN: {m}")
    def error(self, m):
        if m.strip():
            errors_seen.append(m)
            print(f"   ERR: {m}")

opts = {
    'quiet':         True,
    'no_warnings':   False,
    'logger':        VerboseLog(),
    'cookiefile':    cookies_path,
    'extract_flat':  True,
    'skip_download': True,
}

try:
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(TEST_URL, download=False)
    print(f"✅ Erfolgreich! Titel: {info.get('title', '?')}")
    cookie_test_ok = True
except Exception as e:
    print(f"❌ Fehler: {e}")
    cookie_test_ok = False

# ── 5. Info-Abruf OHNE Cookies (Vergleich) ───────────────────────────────────
print(f"\n🔍 Info-Test OHNE Cookies (Vergleich):")
opts_no_ck = {k: v for k, v in opts.items() if k != 'cookiefile'}
try:
    with yt_dlp.YoutubeDL(opts_no_ck) as ydl:
        ydl.extract_info(TEST_URL, download=False)
    print("✅ Auch ohne Cookies erreichbar (öffentliches Video)")
except Exception as e2:
    print(f"   Ohne Cookies fehlgeschlagen: {e2}")

# ── 6. Auswertung ─────────────────────────────────────────────────────────────
print("\n" + "="*60)
if cookie_test_ok:
    print("✅ ALLES OK — Cookies funktionieren korrekt!")
    print("   Die App kann YouTube-Videos herunterladen.")
else:
    e_str = str(errors_seen)
    print("❌ COOKIES FUNKTIONIEREN NICHT\n")
    if 'Sign in' in e_str or 'bot' in e_str:
        print("Ursache: YouTube akzeptiert diese Cookies nicht.")
        print()
        print("Lösung:")
        print("  1. Cookies sind wahrscheinlich abgelaufen → neu exportieren")
        print("  2. Im Browser auf youtube.com einloggen")
        print("  3. Extension 'Get cookies.txt LOCALLY' (Firefox/Chrome) verwenden")
        print("  4. Als Netscape-Format exportieren")
        print("  5. Auf den Server kopieren:")
        print("     scp cookies.txt user@SERVER:/opt/youtube-audiobook-web/cookies.txt")
        print("  6. Im Web-Interface Pfad speichern und erneut versuchen")
    elif 'not found' in e_str.lower() or 'No such file' in e_str:
        print("Ursache: Cookie-Datei nicht lesbar")
        print(f"  Pfad: {cookies_path}")
        print("  Prüfe Dateipfad und Zugriffsrechte: ls -la " + cookies_path)
