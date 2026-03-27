#!/usr/bin/env python3
"""
Cookie diagnosis and test script for youtube-audiobook-web
Run on the server:
  cd /opt/youtube-audiobook-web
  source venv/bin/activate
  python3 test_cookies.py
"""

import sys, json
from pathlib import Path

# ── 1.Read config ──────────────────────────────────────────────────────────
CONFIG_FILE = Path('config.json')
if not CONFIG_FILE.exists():
    print("❌ config.json not found — app never started or wrong directory?")
    print(f"   Current directory: {Path('.').resolve()}")
    sys.exit(1)

cfg = json.loads(CONFIG_FILE.read_text())
print(f"📄 config.json: {CONFIG_FILE.resolve()}")
print(f"   output_dir:   {cfg.get('output_dir', '(nicht gesetzt)')}")
print(f"   cookies_file: {cfg.get('cookies_file', '(nicht gesetzt)')}")
print()

# ── 2. Check cookie file ───────────────────────────────────────────────────
cookies_path = cfg.get('cookies_file', '').strip()
if not cookies_path:
    print("⚠️  No cookies_file in config.json — Set up cookies in the web interface.")
    sys.exit(1)

p = Path(cookies_path)
if not p.is_file():
    print(f"❌ Cookies file not found: {cookies_path}")
    print(f"   Current path resolved: {p.resolve()}")
    sys.exit(1)

size = p.stat().st_size
print(f"✅ Cookies file: {cookies_path}  ({size} Bytes)")

# check format
lines = p.read_text(errors='ignore').splitlines()
first = lines[0] if lines else ''
if 'Netscape' in first or 'HTTP Cookie' in first:
    print(f"✅ Format: Netscape HTTP Cookie File ✓")
    # Count youtube.com cookie entries
    yt_cookies = [l for l in lines if 'youtube.com' in l or 'google.com' in l]
    print(f"   YouTube/Google Cookie count: {len(yt_cookies)}")
    if len(yt_cookies) == 0:
        print("   ⚠️  No youtube.com cookies found — were you logged in to youtube.com?")
else:
    print(f"⚠️  Unknown format. First line: {first!r}")
    print("   Expected: '# Netscape HTTP Cookie File'")
print()

# ── 3. yt-dlp Check ─────────────────────────────────────────────────────────
try:
    import yt_dlp # pyright: ignore[reportMissingModuleSource]
    print(f"✅ yt-dlp Version: {yt_dlp.version.__version__}")
except ImportError:
    print("❌ yt-dlp cannot be imported. Venv activated?  source venv/bin/activate")
    sys.exit(1)

# ── 4. Test information retrieval WITH cookies ─────────────────────────────────────────
TEST_URL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
print(f"\n🔍 Info test WITH cookies: {TEST_URL}")

errors_seen = []

class VerboseLog:
    def debug(self, m):
        pass  # too much output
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
    print(f"✅ Successful! Title: {info.get('title', '?')}")
    cookie_test_ok = True
except Exception as e:
    print(f"❌ Error: {e}")
    cookie_test_ok = False

# ── 5. Information retrieval WITHOUT cookies (comparison) ───────────────────────────────────
print(f"\n🔍 Info test WITHOUT cookies (comparison):")
opts_no_ck = {k: v for k, v in opts.items() if k != 'cookiefile'}
try:
    with yt_dlp.YoutubeDL(opts_no_ck) as ydl:
        ydl.extract_info(TEST_URL, download=False)
    print("✅ Can also be accessed without cookies (public video)")
except Exception as e2:
    print(f"   Failed without cookies: {e2}")

# ── 6. Evaluation ────────────────────────────── ───────────────────────────────
print("\n" + "="*60)
if cookie_test_ok:
    print("✅ EVERYTHING OK — cookies work correctly!")
    print("   The app can download YouTube videos.")
else:
    e_str = str(errors_seen)
    print("❌ COOKIES DO NOT WORK\n")
    if 'Sign in' in e_str or 'bot' in e_str:
        print("Cause: YouTube does not accept these cookies.")
        print()
        print("Solution:")
        print("  1. Cookies have probably expired → re-export")
        print("  2. Log in to youtube.com in your browser")
        print("  3. Use Plugin to 'Get cookies.txt LOCALLY' (Firefox/Chrome)")
        print("  4. Export as Netscape format")
        print("  5. Copy to server:")
        print("     scp cookies.txt user@SERVER:/opt/youtube-audiobook-web/cookies.txt")
        print("  6. Or use Web-Interface to save them.")
    elif 'not found' in e_str.lower() or 'No such file' in e_str:
        print("Cause: Cookie file not readable")
        print(f"  path: {cookies_path}")
        print("  Check file path and access rights: ls -la " + cookies_path)
